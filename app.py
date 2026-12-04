"""
Servidor Web FastAPI — Sistema de Gestão e Diagnóstico de Contratações (Secretaria de Auditoria)
Serve as APIs analíticas, diagnóstico IA, simulador de prazos, importação de planilhas .xlsx e a SPA web.
"""
from __future__ import annotations

import csv
import io
import os
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ai_diagnostics import (
    answer_local_chat,
    generate_rule_based_diagnosis,
    run_gemini_enrichment,
)
from analytics_engine import (
    compute_bottlenecks,
    compute_critical_processes,
    compute_documentation_and_flow,
    compute_failures_and_risks,
    compute_overview,
    compute_process_map_view,
    deduplicate_contracts_by_sei,
    effective_value,
    filter_contracts,
    get_filter_options,
    is_valid_sei,
    normalize_sei,
    simulate_schedule,
)
from data_loader import ContractStore

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"

DATA_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

app = FastAPI(
    title="Secretaria de Auditoria | Gestão e Diagnóstico de Contratações",
    version="1.0.0",
)

# Evita bug de telemetria nativa do FastAPI 0.140+ com opentelemetry-api desatualizado no Render
if hasattr(app, "_native_telemetry"):
    app._native_telemetry.enabled = lambda: False

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

store = ContractStore(DATA_DIR)


def _apply_query_filters(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    dedupe_sei: bool = True,
) -> List[Dict[str, Any]]:
    return filter_contracts(
        store.all_contracts,
        plan=plan,
        demandante=demandante,
        modalidade=modalidade,
        categoria=categoria,
        status=status,
        cumprimento=cumprimento,
        deadline_ym=deadline_ym,
        fluxo=fluxo,
        risco=risco,
        search=search,
        dedupe_sei=dedupe_sei,
    )


@app.get("/api/meta")
def api_meta(
    plan: Optional[str] = Query(default=None),
    demandante: Optional[str] = Query(default=None),
    modalidade: Optional[str] = Query(default=None),
    categoria: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    cumprimento: Optional[str] = Query(default=None),
    deadline_ym: Optional[str] = Query(default=None),
    fluxo: Optional[str] = Query(default=None),
    risco: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    dedupe_sei: bool = Query(default=True),
):
    return {
        **get_filter_options(
            store,
            plan=plan,
            demandante=demandante,
            modalidade=modalidade,
            categoria=categoria,
            status=status,
            cumprimento=cumprimento,
            deadline_ym=deadline_ym,
            fluxo=fluxo,
            risco=risco,
            search=search,
            dedupe_sei=dedupe_sei,
        ),
        "gemini_env_configured": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
    }


@app.get("/api/overview")
def api_overview(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    dedupe_sei: bool = True,
):
    if dedupe_sei:
        filtered = _apply_query_filters(
            plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
            dedupe_sei=True,
        )
        sei_counts: Dict[str, int] = defaultdict(int)
        for c in store.all_contracts:
            norm = normalize_sei(c.get("sei"))
            if is_valid_sei(norm):
                sei_counts[norm] += 1
        removed = sum(
            max(0, sei_counts[normalize_sei(c.get("sei"))] - 1)
            for c in filtered
            if is_valid_sei(normalize_sei(c.get("sei")))
        )
    else:
        filtered = _apply_query_filters(
            plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
            dedupe_sei=False,
        )
        removed = 0
    return compute_overview(filtered, store=store, dedupe_removed=removed, dedupe_sei=dedupe_sei)


@app.get("/api/contracts")
def api_contracts(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    dedupe_sei: bool = True,
    sort_by: str = "prazo_conclusao",
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 50,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
        dedupe_sei=dedupe_sei,
    )

    reverse = sort_dir.lower() == "desc"

    def _sort_key(c: Dict[str, Any]):
        if sort_by == "valor_anual":
            v = effective_value(c)[0]
        else:
            v = c.get(sort_by)
        if v is None or v == "":
            return (1, "") if not reverse else (0, "")
        if isinstance(v, (int, float)):
            return (0, v)
        return (0, str(v).lower())

    ordered = sorted(filtered, key=_sort_key, reverse=reverse)
    total = len(ordered)
    start = max(0, (page - 1) * page_size)
    end = start + page_size
    today = date.today()
    page_items = []
    for c in ordered[start:end]:
        ev, src = effective_value(c)
        pz = c.get("prazo_conclusao")
        is_active = c.get("status") not in ("Concluída", "Interrompida", "Frustrada", "Deserta")
        prazo_vencido = False
        dias_prazo_vencido: Optional[int] = None
        if is_active and pz:
            try:
                diff = (today - date.fromisoformat(pz[:10])).days
                if diff > 0:
                    prazo_vencido = True
                    dias_prazo_vencido = diff
            except ValueError:
                pass
        item = {k: v for k, v in c.items() if k != "deliveries"}
        item["valor_efetivo"] = round(ev, 2)
        item["valor_fonte"] = src
        item["prazo_vencido"] = prazo_vencido
        item["dias_prazo_vencido"] = dias_prazo_vencido
        page_items.append(item)
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": page_items,
    }


@app.get("/api/contracts/{uid}")
def api_contract_detail(uid: str):
    for c in store.all_contracts:
        if c["uid"] == uid:
            return c
    raise HTTPException(status_code=404, detail="Contratação não encontrada.")


@app.get("/api/bottlenecks")
def api_bottlenecks(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    dedupe_sei: bool = True,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
        dedupe_sei=dedupe_sei,
    )
    return compute_bottlenecks(filtered, store)


@app.get("/api/failures")
def api_failures(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    dedupe_sei: bool = True,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
        dedupe_sei=dedupe_sei,
    )
    return compute_failures_and_risks(filtered)


@app.get("/api/critical-processes")
def api_critical_processes(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    include_completed: bool = False,
    dedupe_sei: bool = True,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search,
        dedupe_sei=dedupe_sei,
    )
    return compute_critical_processes(filtered, include_completed=include_completed)


@app.get("/api/documentation")
def api_documentation(
    plan: Optional[str] = None,
    modalidade: Optional[str] = None,
    demandante: Optional[str] = None,
    categoria: Optional[str] = None,
):
    filtered = _apply_query_filters(
        plan=plan, demandante=demandante, modalidade=modalidade, categoria=categoria
    )
    return compute_documentation_and_flow(store, filtered, plan=plan, modalidade=modalidade)


@app.get("/api/process-map")
def api_process_map(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
    catalog_plan: Optional[str] = None,
    catalog_modality: Optional[str] = None,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search
    )
    return compute_process_map_view(
        store,
        filtered,
        catalog_plan=catalog_plan or (plan if plan and plan != "Todos" else None),
        catalog_modality=catalog_modality or (modalidade if modalidade and modalidade != "Todos" else None),
        search_active=bool(search and search.strip()),
        search_query=search,
    )


class SimulatorRequest(BaseModel):
    plan: Optional[str] = None
    modalidade: str
    target_date: str
    mode: str = "backward"


@app.post("/api/simulator")
def api_simulator(req: SimulatorRequest):
    return simulate_schedule(
        store,
        plan=req.plan,
        modalidade=req.modalidade,
        target_date_str=req.target_date,
        mode=req.mode,
    )


class AIDiagnosisRequest(BaseModel):
    plan: Optional[str] = None
    demandante: Optional[str] = None
    modalidade: Optional[str] = None
    categoria: Optional[str] = None
    status: Optional[str] = None
    cumprimento: Optional[str] = None
    deadline_ym: Optional[str] = None
    fluxo: Optional[str] = None
    risco: Optional[str] = None
    search: Optional[str] = None
    use_gemini: bool = False
    api_key: Optional[str] = None


@app.post("/api/ai/diagnose")
def api_ai_diagnose(req: AIDiagnosisRequest):
    filters = req.model_dump(exclude={"use_gemini", "api_key"})
    filtered = _apply_query_filters(**filters)
    base_pool = _apply_query_filters(plan=req.plan) if (req.plan and req.plan != "Todos") else store.all_contracts
    diag = generate_rule_based_diagnosis(filtered, base_pool, store, filters)

    if req.use_gemini or req.api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        if req.use_gemini:
            text, err, used_model = run_gemini_enrichment(diag, api_key=req.api_key)
            if text:
                diag["llm_narrative"] = text
                diag["llm_model"] = used_model
                diag["mode"] = "gemini_enriched"
            elif err:
                diag["llm_error"] = err

    return diag


class AIChatRequest(BaseModel):
    question: str
    plan: Optional[str] = None
    demandante: Optional[str] = None
    modalidade: Optional[str] = None
    categoria: Optional[str] = None
    status: Optional[str] = None
    cumprimento: Optional[str] = None
    deadline_ym: Optional[str] = None
    fluxo: Optional[str] = None
    risco: Optional[str] = None
    search: Optional[str] = None
    api_key: Optional[str] = None


@app.post("/api/ai/chat")
def api_ai_chat(req: AIChatRequest):
    filters = req.model_dump(exclude={"question", "api_key"})
    filtered = _apply_query_filters(**filters)
    base_pool = _apply_query_filters(plan=req.plan) if (req.plan and req.plan != "Todos") else store.all_contracts

    key_present = bool((req.api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip())
    if key_present:
        diag = generate_rule_based_diagnosis(filtered, base_pool, store, filters)
        text, err, used_model = run_gemini_enrichment(diag, api_key=req.api_key, user_question=req.question)
        if text:
            return {"answer": text, "engine": f"Gemini ({used_model})"}
        fallback = answer_local_chat(req.question, filtered, base_pool, store, filters)
        return {"answer": fallback, "engine": "Motor Analítico Local (fallback)", "warning": err}

    answer = answer_local_chat(req.question, filtered, base_pool, store, filters)
    return {"answer": answer, "engine": "Motor Analítico Local"}


class RenamePlanRequest(BaseModel):
    source_file: str
    new_label: str


@app.post("/api/plans/rename")
def api_rename_plan(req: RenamePlanRequest):
    try:
        res = store.rename_plan(req.source_file, req.new_label)
        return {"ok": True, **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/upload")
async def api_upload(
    file: UploadFile = File(...),
    plan_label: Optional[str] = Form(default=None),
    strict: bool = Form(default=False),
):
    try:
        raw = await file.read()
        info = await run_in_threadpool(
            store.add_uploaded_file,
            file.filename or "planilha.xlsx",
            raw,
            plan_label,
            strict,
        )
        return {"ok": True, **info}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/export/csv")
def api_export_csv(
    plan: Optional[str] = None,
    demandante: Optional[str] = None,
    modalidade: Optional[str] = None,
    categoria: Optional[str] = None,
    status: Optional[str] = None,
    cumprimento: Optional[str] = None,
    deadline_ym: Optional[str] = None,
    fluxo: Optional[str] = None,
    risco: Optional[str] = None,
    search: Optional[str] = None,
):
    filtered = _apply_query_filters(
        plan, demandante, modalidade, categoria, status, cumprimento, deadline_ym, fluxo, risco, search
    )
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM para Excel abrir acentos corretamente
    writer = csv.writer(buf, delimiter=";")
    writer.writerow([
        "Plano", "Protocolo SEI", "Código", "Demandante", "Modalidade", "Categoria",
        "Objeto", "Valor Anual Estimado", "Prazo Conclusão", "Status", "Cumprimento",
        "Nível de Risco", "Evolução (%)", "Próxima Entrega", "Responsável Atual",
        "Tempo Real (dias)", "Motivo Insucesso", "Observações"
    ])
    for c in filtered:
        writer.writerow([
            c["plan"], c["sei"], c["code"], c["demandante"], c["modalidade"], c["categoria"],
            c["objeto"].replace("\n", " "), f"{c['valor_anual']:.2f}".replace(".", ","),
            c["prazo_conclusao"] or "", c["status"], c["cumprimento"], c["nivel_risco"],
            c["evolucao"], c["proxima_entrega"], c["responsavel_atual"],
            c["lead_time_days"] or "", c["motivo_insucesso"],
            c["observacoes"].replace("\n", " | "),
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=gestao_contratos_export.csv"},
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/favicon.ico")
def serve_favicon():
    return FileResponse(STATIC_DIR / "favicon.ico")


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8050))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False)
