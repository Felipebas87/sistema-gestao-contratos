"""
Motor analítico de gestão de contratos:
- Visão BI (Síntese, Detalhes, Estatísticas de Prazos)
- Diagnóstico profundo de gargalos (etapas, responsáveis, macro-fases, WIP atual)
- Tempo médio de contratação (lead time real vs normativo)
- Análise de contratações mal sucedidas (causas-raiz mineradas das observações SEI, etapa de falha, risco)
- Mapa de documentação necessária por modalidade + Simulador de prazos (com feriados TSE e ajuste realista)
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import mean, median
from typing import Any, Dict, List, Optional, Set, Tuple

from data_loader import ContractStore, classify_macro_phase

FAILED_STATUSES = {"Interrompida", "Frustrada", "Deserta"}
AT_RISK_STATUSES = {"Interrompida", "Frustrada", "Deserta", "Suspensa"}


def filter_contracts(
    contracts: List[Dict[str, Any]],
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
) -> List[Dict[str, Any]]:
    res = contracts
    if plan and plan != "Todos":
        res = [c for c in res if c["plan"] == plan]
    if demandante and demandante != "Todos":
        res = [c for c in res if c["demandante"] == demandante]
    if modalidade and modalidade != "Todos":
        res = [c for c in res if c["modalidade"] == modalidade]
    if categoria and categoria != "Todos":
        res = [c for c in res if c["categoria"] == categoria]
    if status and status != "Todos":
        res = [c for c in res if c["status"] == status]
    if cumprimento and cumprimento != "Todos":
        res = [c for c in res if c["cumprimento"] == cumprimento]
    if deadline_ym and deadline_ym != "Todos":
        res = [c for c in res if c["deadline_ym"] == deadline_ym]
    if fluxo and fluxo != "Todos":
        res = [c for c in res if c["fluxo"] == fluxo]
    if risco and risco != "Todos":
        res = [c for c in res if c["nivel_risco"] == risco]
    if search:
        q = search.strip().lower()
        if q:
            res = [
                c
                for c in res
                if q in c["sei"].lower()
                or q in c["code"].lower()
                or q in c["objeto"].lower()
                or q in c["titulo"].lower()
                or q in c["demandante"].lower()
                or q in c["observacoes"].lower()
                or q in c["proxima_entrega"].lower()
            ]
    return res


def get_filter_options(store: ContractStore, plan: Optional[str] = None) -> Dict[str, Any]:
    base = filter_contracts(store.all_contracts, plan=plan)
    deadlines = sorted({c["deadline_ym"] for c in base if c["deadline_ym"] and c["deadline_ym"] != "Sem prazo"})
    if any(c["deadline_ym"] == "Sem prazo" for c in base):
        deadlines.append("Sem prazo")

    return {
        "plans": ["Todos"] + list(store.datasets.keys()),
        "demandantes": sorted({c["demandante"] for c in base if c["demandante"]}),
        "modalidades": sorted({c["modalidade"] for c in base if c["modalidade"]}),
        "categorias": sorted({c["categoria"] for c in base if c["categoria"]}),
        "statuses": sorted({c["status"] for c in base if c["status"]}),
        "cumprimentos": sorted({c["cumprimento"] for c in base if c["cumprimento"]}),
        "deadlines": deadlines,
        "fluxos": sorted({c["fluxo"] for c in base if c["fluxo"]}),
        "riscos": ["Crítico", "Alto", "Moderado", "Pequeno", "Não classificado"],
        "meta": store.get_summary_meta(),
    }


def _pct(part: int, total: int) -> float:
    return round((part / total) * 100.0, 1) if total > 0 else 0.0


def _group_breakdown(contracts: List[Dict[str, Any]], key: str) -> List[Dict[str, Any]]:
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for c in contracts:
        buckets[c.get(key) or "Não informado"].append(c)

    out = []
    total = len(contracts)
    for name, items in buckets.items():
        cnt = len(items)
        val = sum(c["valor_anual"] for c in items)
        delayed = sum(1 for c in items if c["cumprimento"] == "Atrasada")
        completed = sum(1 for c in items if c["status"] == "Concluída")
        failed = sum(1 for c in items if c["status"] in FAILED_STATUSES)
        suspended = sum(1 for c in items if c["status"] == "Suspensa")
        in_progress = sum(1 for c in items if c["status"] == "Em andamento")
        lead_times = [c["lead_time_days"] for c in items if c["status"] == "Concluída" and c["lead_time_days"] is not None]
        avg_lt = round(mean(lead_times), 1) if lead_times else None
        out.append({
            "name": name,
            "count": cnt,
            "pct": _pct(cnt, total),
            "value": round(val, 2),
            "delayed_count": delayed,
            "delayed_pct": _pct(delayed, cnt),
            "completed_count": completed,
            "completed_pct": _pct(completed, cnt),
            "failed_count": failed,
            "failed_pct": _pct(failed, cnt),
            "suspended_count": suspended,
            "in_progress_count": in_progress,
            "avg_lead_time_days": avg_lt,
        })
    out.sort(key=lambda x: (-x["count"], -x["value"]))
    return out


def compute_overview(contracts: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(contracts)
    total_value = sum(c["valor_anual"] for c in contracts)
    delayed_items = [c for c in contracts if c["cumprimento"] == "Atrasada"]
    completed_items = [c for c in contracts if c["status"] == "Concluída"]
    failed_items = [c for c in contracts if c["status"] in FAILED_STATUSES]
    suspended_items = [c for c in contracts if c["status"] == "Suspensa"]
    on_time_active = [c for c in contracts if c["cumprimento"] == "Em dia"]

    # Lead time das concluídas (dias corridos)
    completed_lts = [c["lead_time_days"] for c in completed_items if c["lead_time_days"] is not None and c["lead_time_days"] > 0]
    all_lts = [c["lead_time_days"] for c in contracts if c["lead_time_days"] is not None and c["lead_time_days"] > 0]

    # Entregas agregadas
    del_on_time = 0
    del_delayed = 0
    del_pending = 0
    delay_magnitudes: List[int] = []
    for c in contracts:
        for d in c["deliveries"]:
            if d["status"] == "on_time":
                del_on_time += 1
            elif d["status"] == "delayed":
                del_delayed += 1
                if d["compliance_days"] is not None and d["compliance_days"] < 0:
                    delay_magnitudes.append(abs(d["compliance_days"]))
            else:
                del_pending += 1

    # Fluxo padrão vs alternativo
    fluxo_counts = Counter(c["fluxo"] for c in contracts)
    fluxo_dist = [
        {"name": k, "count": v, "pct": _pct(v, total)}
        for k, v in fluxo_counts.most_common()
    ]

    # Tipo de demanda (Nova contratação vs Prorrogação)
    tipo_counts = Counter(c["tipo_demanda"] for c in contracts)
    tipo_dist = [
        {"name": k, "count": v, "pct": _pct(v, total)}
        for k, v in tipo_counts.most_common()
    ]

    # Status
    status_order = ["Em andamento", "Concluída", "Interrompida", "Suspensa", "A iniciar", "Frustrada", "Deserta"]
    status_counts = Counter(c["status"] for c in contracts)
    status_vals: Dict[str, float] = defaultdict(float)
    for c in contracts:
        status_vals[c["status"]] += c["valor_anual"]
    status_dist = []
    seen_st = set()
    for st in status_order + list(status_counts.keys()):
        if st in status_counts and st not in seen_st:
            seen_st.add(st)
            status_dist.append({
                "name": st,
                "count": status_counts[st],
                "pct": _pct(status_counts[st], total),
                "value": round(status_vals[st], 2),
            })
    status_dist.sort(key=lambda x: -x["count"])

    # Cumprimento do prazo
    cump_counts = Counter(c["cumprimento"] for c in contracts)
    cump_vals: Dict[str, float] = defaultdict(float)
    for c in contracts:
        cump_vals[c["cumprimento"]] += c["valor_anual"]
    cump_dist = [
        {
            "name": k,
            "count": v,
            "pct": _pct(v, total),
            "value": round(cump_vals[k], 2),
        }
        for k, v in cump_counts.most_common()
    ]

    # Timeline por prazo de conclusão (Ano-Mês)
    ym_buckets: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "delayed": 0, "completed": 0, "value": 0.0})
    for c in contracts:
        ym = c["deadline_ym"]
        if ym == "Sem prazo":
            continue
        ym_buckets[ym]["count"] += 1
        ym_buckets[ym]["value"] += c["valor_anual"]
        if c["cumprimento"] == "Atrasada":
            ym_buckets[ym]["delayed"] += 1
        if c["status"] == "Concluída":
            ym_buckets[ym]["completed"] += 1

    timeline = [
        {
            "ym": ym,
            "label": _format_ym_pt(ym),
            "count": data["count"],
            "delayed": data["delayed"],
            "completed": data["completed"],
            "value": round(data["value"], 2),
        }
        for ym, data in sorted(ym_buckets.items())
    ]

    return {
        "kpis": {
            "total_contracts": total,
            "total_value": round(total_value, 2),
            "completed_count": len(completed_items),
            "completed_pct": _pct(len(completed_items), total),
            "delayed_count": len(delayed_items),
            "delayed_pct": _pct(len(delayed_items), total),
            "delayed_value": round(sum(c["valor_anual"] for c in delayed_items), 2),
            "on_time_active_count": len(on_time_active),
            "failed_count": len(failed_items),
            "failed_pct": _pct(len(failed_items), total),
            "failed_value": round(sum(c["valor_anual"] for c in failed_items), 2),
            "suspended_count": len(suspended_items),
            "at_risk_total": len(failed_items) + len(suspended_items),
            "avg_lead_time_completed_days": round(mean(completed_lts), 1) if completed_lts else None,
            "median_lead_time_completed_days": round(median(completed_lts), 1) if completed_lts else None,
            "avg_lead_time_all_days": round(mean(all_lts), 1) if all_lts else None,
            "deliveries_on_time": del_on_time,
            "deliveries_delayed": del_delayed,
            "deliveries_pending": del_pending,
            "delivery_delay_rate_pct": _pct(del_delayed, del_on_time + del_delayed),
            "avg_stage_delay_bdays": round(mean(delay_magnitudes), 1) if delay_magnitudes else 0.0,
        },
        "fluxo_dist": fluxo_dist,
        "tipo_dist": tipo_dist,
        "status_dist": status_dist,
        "cumprimento_dist": cump_dist,
        "timeline": timeline,
        "by_categoria": _group_breakdown(contracts, "categoria"),
        "by_modalidade": _group_breakdown(contracts, "modalidade"),
        "by_demandante": _group_breakdown(contracts, "demandante"),
    }


def _format_ym_pt(ym: str) -> str:
    months = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
    try:
        y, m = ym.split("-")
        return f"{months[int(m) - 1]}-{y[2:]}"
    except Exception:
        return ym


def compute_bottlenecks(contracts: List[Dict[str, Any]], store: ContractStore) -> Dict[str, Any]:
    """
    Calcula:
    - Estatísticas por Responsável (exatamente como o BI + taxa de atraso + atraso médio)
    - Estatísticas por Etapa / Produto (exatamente como o BI + atraso médio + P90 + índice de gargalo)
    - Gargalos por Macro-Fase
    - WIP / Fila Atual (onde os contratos ativos estão travados hoje)
    - Lead Time médio por Modalidade, Categoria e Demandante (Real vs Normativo)
    """
    std_contracts = [c for c in contracts if c["fluxo"] == "Fluxo padrão"]

    resp_stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "on_time": 0, "delayed": 0, "pending": 0, "pending_overdue": 0, "delay_days": []
    })
    stage_stats: Dict[str, Dict[str, Any]] = {}
    phase_stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "on_time": 0, "delayed": 0, "pending": 0, "pending_overdue": 0, "delay_days": []
    })

    for c in std_contracts:
        for d in c["deliveries"]:
            resp = d["responsible"]
            art = d["artifact"]
            phase = d["macro_phase"]
            st_key = f"{art}||{resp}"

            if st_key not in stage_stats:
                stage_stats[st_key] = {
                    "id": d["id"],
                    "code": d["code"],
                    "artifact": art,
                    "responsible": resp,
                    "macro_phase": phase,
                    "standard_days": d["standard_days"],
                    "on_time": 0,
                    "delayed": 0,
                    "pending": 0,
                    "pending_overdue": 0,
                    "delay_days": [],
                }

            for bucket in (resp_stats[resp], stage_stats[st_key], phase_stats[phase]):
                if d["status"] == "on_time":
                    bucket["on_time"] += 1
                elif d["status"] == "delayed":
                    bucket["delayed"] += 1
                    if d["compliance_days"] is not None and d["compliance_days"] < 0:
                        bucket["delay_days"].append(abs(d["compliance_days"]))
                elif d["status"] == "pending_overdue":
                    bucket["pending"] += 1
                    bucket["pending_overdue"] += 1
                else:
                    bucket["pending"] += 1

    def _finalize_row(base: Dict[str, Any]) -> Dict[str, Any]:
        done = base["on_time"] + base["delayed"]
        d_rate = _pct(base["delayed"], done)
        delays = sorted(base["delay_days"])
        avg_d = round(mean(delays), 1) if delays else 0.0
        med_d = round(median(delays), 1) if delays else 0.0
        p90_d = round(delays[int(0.9 * (len(delays) - 1))], 1) if delays else 0.0
        max_d = max(delays) if delays else 0
        tot_d = sum(delays)
        # Índice de gargalo combina volume de atrasos, taxa de atraso e severidade (log-scaled)
        score = round(base["delayed"] * (d_rate / 100.0) * math.log1p(avg_d + 1), 1)
        out = {k: v for k, v in base.items() if k != "delay_days"}
        out.update({
            "completed_deliveries": done,
            "delay_rate_pct": d_rate,
            "avg_delay_days": avg_d,
            "median_delay_days": med_d,
            "p90_delay_days": p90_d,
            "max_delay_days": max_d,
            "total_delay_days": tot_d,
            "bottleneck_score": score,
        })
        return out

    by_responsible = [
        {"responsible": k, **_finalize_row(v)}
        for k, v in resp_stats.items()
    ]
    by_responsible.sort(key=lambda x: (-x["delayed"], -x["delay_rate_pct"]))

    by_stage = [_finalize_row(v) for v in stage_stats.values()]
    by_stage_ordered = sorted(by_stage, key=lambda x: (x["id"], x["artifact"]))
    top_bottlenecks = sorted(
        [s for s in by_stage if s["delayed"] > 0],
        key=lambda x: (-x["bottleneck_score"], -x["delayed"], -x["avg_delay_days"]),
    )[:15]

    by_phase = [
        {"phase": k, **_finalize_row(v)}
        for k, v in sorted(phase_stats.items())
    ]

    # WIP / Fila atual: onde os processos ativos (Em andamento / A iniciar / Suspensa) estão parados
    wip_stage: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "stage": "", "responsible": "", "count": 0, "delayed_count": 0, "value": 0.0
    })
    active_contracts = [c for c in contracts if c["status"] in ("Em andamento", "A iniciar", "Suspensa")]
    for c in active_contracts:
        st_lbl = c["proxima_entrega"] or "Etapa não informada"
        resp_lbl = c["responsavel_atual"] or "-"
        key = f"{st_lbl}||{resp_lbl}"
        wip_stage[key]["stage"] = st_lbl
        wip_stage[key]["responsible"] = resp_lbl
        wip_stage[key]["count"] += 1
        wip_stage[key]["value"] += c["valor_anual"]
        if c["cumprimento"] == "Atrasada" or c["cumprimento_entrega_atual"] == "Atrasada":
            wip_stage[key]["delayed_count"] += 1

    current_wip = sorted(
        [
            {**v, "value": round(v["value"], 2)}
            for v in wip_stage.values()
        ],
        key=lambda x: (-x["delayed_count"], -x["count"], -x["value"]),
    )[:15]

    # Lead time real vs normativo por modalidade
    normative_bdays: Dict[str, int] = {}
    for ds in store.datasets.values():
        for mod, steps in ds.get("modality_flows", {}).items():
            if steps:
                normative_bdays[mod] = steps[-1]["cumulative_days"]

    def _lead_time_by(field: str, include_normative: bool = False) -> List[Dict[str, Any]]:
        grp: Dict[str, List[int]] = defaultdict(list)
        grp_all: Dict[str, List[int]] = defaultdict(list)
        for c in contracts:
            val = c.get(field) or "Não informado"
            if c["lead_time_days"] is not None and c["lead_time_days"] > 0:
                grp_all[val].append(c["lead_time_days"])
                if c["status"] == "Concluída":
                    grp[val].append(c["lead_time_days"])
        rows = []
        for k in sorted(set(grp.keys()) | set(grp_all.keys())):
            lts = grp[k]
            lts_all = grp_all[k]
            if not lts and not lts_all:
                continue
            norm_bd = normative_bdays.get(k) if include_normative else None
            # Converter dias úteis normativos para dias corridos aproximados (~1.43x incluindo fins de semana e feriados)
            norm_cal = round(norm_bd * 1.43) if norm_bd else None
            avg_comp = round(mean(lts), 1) if lts else None
            rows.append({
                "name": k,
                "completed_sample": len(lts),
                "avg_days_completed": avg_comp,
                "median_days_completed": round(median(lts), 1) if lts else None,
                "min_days": min(lts) if lts else None,
                "max_days": max(lts) if lts else None,
                "avg_days_all": round(mean(lts_all), 1) if lts_all else None,
                "normative_bdays": norm_bd,
                "normative_calendar_est": norm_cal,
                "excess_days": round(avg_comp - norm_cal, 1) if (avg_comp is not None and norm_cal is not None) else None,
            })
        rows.sort(key=lambda x: -(x["avg_days_completed"] or x["avg_days_all"] or 0))
        return rows

    return {
        "standard_flow_count": len(std_contracts),
        "active_wip_count": len(active_contracts),
        "by_responsible": by_responsible,
        "by_stage": by_stage_ordered,
        "top_bottlenecks": top_bottlenecks,
        "by_phase": by_phase,
        "current_wip": current_wip,
        "lead_time_by_modalidade": _lead_time_by("modalidade", include_normative=True),
        "lead_time_by_categoria": _lead_time_by("categoria"),
        "lead_time_by_demandante": _lead_time_by("demandante"),
    }


def _classify_failure_reason(contract: Dict[str, Any]) -> str:
    """Combina o campo explícito de motivo com mineração textual das observações SEI."""
    motivo = (contract.get("motivo_insucesso") or "").strip()
    obs = (contract.get("observacoes") or "").lower()

    if motivo and motivo.lower() not in ("outro", "outros"):
        return motivo

    if any(k in obs for k in ["contemplad", "abarcad", "outro processo", "unificad", "incorporad", "mesmo objeto"]):
        return "Absorvida / unificada em outro processo"
    if any(k in obs for k in ["desist", "não há mais necessidade", "não persist", "cancelad", "sem interesse", "perda de objeto"]):
        return "Desistência / perda de objeto"
    if any(k in obs for k in ["anula", "fracass", "deserta", "repetição do certame", "revogad", "frustrad", "reabertura"]):
        return "Certame fracassado / anulado / deserto"
    if any(k in obs for k in ["iphan", "inpe", "light", "concession", "órgão externo", "aguarda resposta", "aguardando manifestação"]):
        return "Dependência de órgão externo / terceiros"
    if any(k in obs for k in ["propostas válidas", "pesquisa de preço", "estimativa", "orçamento", "recurso orçament", "disponibilidade orçament"]):
        return "Entrave de preços / orçamento"
    if any(k in obs for k in ["sobrest", "suspens", "depende da finalização", "depende de", "aguarda conclusão"]):
        return "Sobrestamento / dependência interna"
    if any(k in obs for k in ["sem andamento", "pendente", "não envi", "inércia", "questiona a persistência"]):
        return "Paralisação / pendência de instrução"
    if any(k in obs for k in ["2025", "2026", "2027", "próximo exercício", "reprogramad", "postergad"]):
        return "Reprogramação para exercício futuro"
    if motivo:
        return motivo
    return "Não especificado nas observações"


def compute_failures_and_risks(contracts: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(contracts)
    failed = [c for c in contracts if c["status"] in FAILED_STATUSES]
    suspended = [c for c in contracts if c["status"] == "Suspensa"]
    unsuccessful = failed + suspended

    # Causas-raiz
    reason_buckets: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "value": 0.0, "statuses": Counter()})
    for c in unsuccessful:
        reason = _classify_failure_reason(c)
        reason_buckets[reason]["count"] += 1
        reason_buckets[reason]["value"] += c["valor_anual"]
        reason_buckets[reason]["statuses"][c["status"]] += 1

    by_reason = sorted(
        [
            {
                "reason": r,
                "count": d["count"],
                "pct": _pct(d["count"], len(unsuccessful)),
                "value": round(d["value"], 2),
                "breakdown": dict(d["statuses"]),
            }
            for r, d in reason_buckets.items()
        ],
        key=lambda x: (-x["count"], -x["value"]),
    )

    # Em qual macro-fase e etapa o processo parou / morreu (desperdício de esforço)
    death_phase: Counter = Counter()
    death_stage: Counter = Counter()
    wasted_deliveries_total = 0
    for c in unsuccessful:
        done_dels = [d for d in c["deliveries"] if d["actual_date"]]
        wasted_deliveries_total += len(done_dels)
        if done_dels:
            last_d = done_dels[-1]
            death_phase[last_d["macro_phase"]] += 1
            death_stage[f"{last_d['code']} - {last_d['artifact']}"] += 1
        else:
            death_phase["0. Antes da 1ª Entrega (Não iniciado)"] += 1
            death_stage["Antes da 1ª entrega (DOD / Inicialização)"] += 1

    by_death_phase = [
        {"phase": p, "count": cnt, "pct": _pct(cnt, len(unsuccessful))}
        for p, cnt in sorted(death_phase.items())
    ]
    by_death_stage = [
        {"stage": s, "count": cnt, "pct": _pct(cnt, len(unsuccessful))}
        for s, cnt in death_stage.most_common(12)
    ]

    # Insucesso por demandante, modalidade e categoria
    def _fail_rate_by(field: str) -> List[Dict[str, Any]]:
        tot_map = Counter(c.get(field) or "Não informado" for c in contracts)
        fail_map = Counter(c.get(field) or "Não informado" for c in failed)
        susp_map = Counter(c.get(field) or "Não informado" for c in suspended)
        val_map: Dict[str, float] = defaultdict(float)
        for c in unsuccessful:
            val_map[c.get(field) or "Não informado"] += c["valor_anual"]
        rows = []
        for k, tot_k in tot_map.items():
            f_k = fail_map[k]
            s_k = susp_map[k]
            if f_k + s_k == 0:
                continue
            rows.append({
                "name": k,
                "total": tot_k,
                "failed": f_k,
                "suspended": s_k,
                "unsuccessful_total": f_k + s_k,
                "unsuccessful_rate_pct": _pct(f_k + s_k, tot_k),
                "value_impacted": round(val_map[k], 2),
            })
        rows.sort(key=lambda x: (-x["unsuccessful_total"], -x["unsuccessful_rate_pct"]))
        return rows

    # Matriz Risco x Status
    risk_counts = Counter(c["nivel_risco"] for c in contracts)
    risk_order = ["Crítico", "Alto", "Moderado", "Pequeno", "Não classificado"]
    by_risk = [
        {
            "risk": r,
            "count": risk_counts[r],
            "pct": _pct(risk_counts[r], total),
            "value": round(sum(c["valor_anual"] for c in contracts if c["nivel_risco"] == r), 2),
        }
        for r in risk_order
        if risk_counts[r] > 0
    ]

    # Lista detalhada de contratações mal sucedidas
    items_list = sorted(
        [
            {
                "uid": c["uid"],
                "plan": c["plan"],
                "sei": c["sei"],
                "demandante": c["demandante"],
                "modalidade": c["modalidade"],
                "categoria": c["categoria"],
                "titulo": c["titulo"],
                "valor_anual": c["valor_anual"],
                "status": c["status"],
                "nivel_risco": c["nivel_risco"],
                "evolucao": c["evolucao"],
                "deliveries_done": c["deliveries_done"],
                "deliveries_total": c["deliveries_total"],
                "proxima_entrega": c["proxima_entrega"],
                "classified_reason": _classify_failure_reason(c),
                "observacoes": c["observacoes"],
            }
            for c in unsuccessful
        ],
        key=lambda x: (-x["valor_anual"], -x["deliveries_done"]),
    )

    return {
        "summary": {
            "failed_count": len(failed),
            "suspended_count": len(suspended),
            "unsuccessful_total": len(unsuccessful),
            "unsuccessful_pct": _pct(len(unsuccessful), total),
            "value_failed": round(sum(c["valor_anual"] for c in failed), 2),
            "value_suspended": round(sum(c["valor_anual"] for c in suspended), 2),
            "value_unsuccessful_total": round(sum(c["valor_anual"] for c in unsuccessful), 2),
            "wasted_deliveries_total": wasted_deliveries_total,
            "avg_deliveries_before_stop": round(wasted_deliveries_total / len(unsuccessful), 1) if unsuccessful else 0.0,
        },
        "by_reason": by_reason,
        "by_death_phase": by_death_phase,
        "by_death_stage": by_death_stage,
        "by_demandante": _fail_rate_by("demandante"),
        "by_modalidade": _fail_rate_by("modalidade"),
        "by_categoria": _fail_rate_by("categoria"),
        "by_risk": by_risk,
        "items": items_list,
    }


def compute_documentation_and_flow(
    store: ContractStore,
    contracts: List[Dict[str, Any]],
    plan: Optional[str] = None,
    modalidade: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Retorna a lista completa de documentos/artefatos necessários por modalidade,
    enriquecida com estatísticas históricas reais de atraso para cada artefato.
    """
    # Selecionar catálogo da planilha escolhida (padrão: PCA 2026 se disponível ou o primeiro)
    chosen_plan = plan if (plan and plan in store.datasets) else ("PCA 2026" if "PCA 2026" in store.datasets else next(iter(store.datasets.keys()), None))
    ds = store.datasets.get(chosen_plan, {}) if chosen_plan else {}
    flows = ds.get("modality_flows", {})

    available_modalities = list(flows.keys())
    selected_mod = modalidade if (modalidade and modalidade in flows) else (available_modalities[0] if available_modalities else None)
    steps = flows.get(selected_mod, []) if selected_mod else []

    # Calcular estatísticas históricas por nome de artefato (no recorte de contratos filtrado)
    art_metrics: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"on_time": 0, "delayed": 0, "delay_days": []})
    for c in contracts:
        if selected_mod and c["modalidade"] != selected_mod:
            continue
        for d in c["deliveries"]:
            key = d["artifact"].strip().lower()
            if d["status"] == "on_time":
                art_metrics[key]["on_time"] += 1
            elif d["status"] == "delayed":
                art_metrics[key]["delayed"] += 1
                if d["compliance_days"] is not None and d["compliance_days"] < 0:
                    art_metrics[key]["delay_days"].append(abs(d["compliance_days"]))

    # Fallback para estatísticas globais da modalidade caso o recorte filtrado seja muito pequeno
    global_art_metrics: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"on_time": 0, "delayed": 0, "delay_days": []})
    for c in store.all_contracts:
        for d in c["deliveries"]:
            key = d["artifact"].strip().lower()
            if d["status"] == "on_time":
                global_art_metrics[key]["on_time"] += 1
            elif d["status"] == "delayed":
                global_art_metrics[key]["delayed"] += 1
                if d["compliance_days"] is not None and d["compliance_days"] < 0:
                    global_art_metrics[key]["delay_days"].append(abs(d["compliance_days"]))

    enriched_steps = []
    phase_summary: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"steps": 0, "standard_days": 0, "estimated_extra_days": 0.0})
    total_realistic_bdays = 0.0

    for st in steps:
        key = st["artifact"].strip().lower()
        m = art_metrics.get(key)
        if not m or (m["on_time"] + m["delayed"]) == 0:
            m = global_art_metrics.get(key, {"on_time": 0, "delayed": 0, "delay_days": []})
        done = m["on_time"] + m["delayed"]
        delay_rate = _pct(m["delayed"], done)
        avg_delay = round(mean(m["delay_days"]), 1) if m["delay_days"] else 0.0
        med_delay = round(median(m["delay_days"]), 1) if m["delay_days"] else 0.0
        # Atraso esperado ponderado baseado na mediana (resistente a outliers extremos)
        expected_extra = round(min(med_delay, 25.0) * (delay_rate / 100.0), 1)
        total_realistic_bdays += st["standard_days"] + expected_extra

        risk_level = "Crítico" if (delay_rate >= 55 or med_delay >= 15) else ("Atenção" if (delay_rate >= 35 or med_delay >= 7) else "Controlado")

        low_art = st["artifact"].lower()
        if any(k in low_art for k in [
            "contrato ou ata", "contrato ou arp", "termo aditivo assinado",
            "inicialização do processo de prorrogação", "publicação de empenho",
        ]) or re.match(r"^empenho\b", low_art) or "empenho emitido" in low_art or "empenho (dispensa" in low_art:
            lc_phase = "3. Gestão e Fiscalização do Contrato (Execução Contratual)"
        elif (
            "edital" in low_art and "minuta" not in low_art
        ) or any(k in low_art for k in [
            "dispensa eletrônica", "relatório da fase", "relatório de licitação",
            "regularidade do certame", "resultado do certame", "homologação",
            "resultado publicado", "publicação do resultado",
        ]):
            lc_phase = "2. Seleção do Fornecedor (Fase Externa)"
        else:
            lc_phase = "1. Planejamento da Contratação (Fase Interna)"

        enriched_steps.append({
            **st,
            "lifecycle_phase": lc_phase,
            "hist_on_time": m["on_time"],
            "hist_delayed": m["delayed"],
            "hist_delay_rate_pct": delay_rate,
            "hist_avg_delay_bdays": avg_delay,
            "hist_median_delay_bdays": med_delay,
            "expected_extra_bdays": expected_extra,
            "realistic_days": round(st["standard_days"] + expected_extra, 1),
            "risk_level": risk_level,
        })
        ph = st["macro_phase"]
        phase_summary[ph]["steps"] += 1
        phase_summary[ph]["standard_days"] += st["standard_days"]
        phase_summary[ph]["estimated_extra_days"] += expected_extra

    total_std_days = steps[-1]["cumulative_days"] if steps else 0
    return {
        "plan_catalog": chosen_plan,
        "available_plans": list(store.datasets.keys()),
        "available_modalities": available_modalities,
        "selected_modality": selected_mod,
        "total_steps": len(enriched_steps),
        "total_standard_bdays": total_std_days,
        "total_realistic_bdays": round(total_realistic_bdays, 1),
        "phases": [
            {
                "phase": ph,
                "steps": v["steps"],
                "standard_days": v["standard_days"],
                "estimated_extra_days": round(v["estimated_extra_days"], 1),
            }
            for ph, v in sorted(phase_summary.items())
        ],
        "steps": enriched_steps,
    }


def _add_business_days(start: date, bdays: int, holidays: Set[str]) -> date:
    """Adiciona (ou subtrai se negativo) dias úteis considerando fins de semana e feriados TSE."""
    if bdays == 0:
        cur = start
        while cur.weekday() >= 5 or cur.isoformat() in holidays:
            cur += timedelta(days=1)
        return cur
    step = 1 if bdays > 0 else -1
    remaining = abs(bdays)
    cur = start
    while remaining > 0:
        cur += timedelta(days=step)
        if cur.weekday() < 5 and cur.isoformat() not in holidays:
            remaining -= 1
    return cur


def simulate_schedule(
    store: ContractStore,
    plan: Optional[str],
    modalidade: str,
    target_date_str: str,
    mode: str = "backward",
) -> Dict[str, Any]:
    """
    Simulador de prazos com feriados oficiais do TSE.
    - mode='backward': a partir da Data Desejada de Conclusão, calcula retroativamente quando iniciar e cada entrega.
    - mode='forward': a partir da Data de Início, projeta a data de conclusão normativa e realista.
    """
    doc_info = compute_documentation_and_flow(store, store.all_contracts, plan=plan, modalidade=modalidade)
    steps = doc_info["steps"]
    if not steps:
        return {"error": f"Fluxo não encontrado para a modalidade '{modalidade}'."}

    ref_date = date.fromisoformat(target_date_str)
    holidays = store.holidays
    total_std = doc_info["total_standard_bdays"]
    total_real = int(round(doc_info["total_realistic_bdays"]))

    schedule_rows = []
    if mode == "backward":
        norm_start = _add_business_days(ref_date, -total_std, holidays)
        real_start = _add_business_days(ref_date, -total_real, holidays)
        cur_norm = norm_start
        cur_real = real_start
        for st in steps:
            cur_norm = _add_business_days(cur_norm, st["standard_days"], holidays)
            cur_real = _add_business_days(cur_real, int(round(st["realistic_days"])), holidays)
            schedule_rows.append({
                "sequence": st["sequence"],
                "code": st["code"],
                "artifact": st["artifact"],
                "responsible": st["responsible"],
                "macro_phase": st["macro_phase"],
                "standard_days": st["standard_days"],
                "realistic_days": st["realistic_days"],
                "normative_date": cur_norm.isoformat(),
                "realistic_date": cur_real.isoformat(),
                "risk_level": st["risk_level"],
            })
        summary = {
            "mode": "backward",
            "target_conclusion_date": ref_date.isoformat(),
            "recommended_start_normative": norm_start.isoformat(),
            "recommended_start_realistic": real_start.isoformat(),
            "total_standard_bdays": total_std,
            "total_realistic_bdays": total_real,
            "extra_buffer_bdays": max(0, total_real - total_std),
        }
    else:
        cur_norm = ref_date
        cur_real = ref_date
        for st in steps:
            cur_norm = _add_business_days(cur_norm, st["standard_days"], holidays)
            cur_real = _add_business_days(cur_real, int(round(st["realistic_days"])), holidays)
            schedule_rows.append({
                "sequence": st["sequence"],
                "code": st["code"],
                "artifact": st["artifact"],
                "responsible": st["responsible"],
                "macro_phase": st["macro_phase"],
                "standard_days": st["standard_days"],
                "realistic_days": st["realistic_days"],
                "normative_date": cur_norm.isoformat(),
                "realistic_date": cur_real.isoformat(),
                "risk_level": st["risk_level"],
            })
        summary = {
            "mode": "forward",
            "start_date": ref_date.isoformat(),
            "projected_end_normative": cur_norm.isoformat(),
            "projected_end_realistic": cur_real.isoformat(),
            "total_standard_bdays": total_std,
            "total_realistic_bdays": total_real,
            "extra_buffer_bdays": max(0, total_real - total_std),
        }

    return {
        "plan_catalog": doc_info["plan_catalog"],
        "modalidade": doc_info["selected_modality"],
        "summary": summary,
        "schedule": schedule_rows,
    }


def compute_critical_processes(contracts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Lista todos os processos críticos prioritários do recorte (atrasados, interrompidos,
    frustrados, desertos, suspensos ou classificados como risco Crítico), ordenados por criticidade e valor.
    """
    critical = [
        c for c in contracts
        if c["cumprimento"] == "Atrasada"
        or c["status"] in ("Interrompida", "Frustrada", "Deserta", "Suspensa")
        or c["nivel_risco"] == "Crítico"
    ]

    risk_rank = {"Crítico": 0, "Alto": 1, "Moderado": 2, "Pequeno": 3, "Não classificado": 4}
    critical.sort(
        key=lambda c: (
            risk_rank.get(c["nivel_risco"], 4),
            0 if c["cumprimento"] == "Atrasada" else 1,
            -c["valor_anual"],
        )
    )

    crit_risk_count = sum(1 for c in critical if c["nivel_risco"] == "Crítico")
    delayed_count = sum(1 for c in critical if c["cumprimento"] == "Atrasada")
    failed_susp_count = sum(1 for c in critical if c["status"] in ("Interrompida", "Frustrada", "Deserta", "Suspensa"))
    total_val = sum(c["valor_anual"] for c in critical)

    items = [
        {
            "uid": c["uid"],
            "plan": c["plan"],
            "sei": c["sei"],
            "code": c["code"],
            "demandante": c["demandante"],
            "modalidade": c["modalidade"],
            "categoria": c["categoria"],
            "titulo": c["titulo"],
            "valor_anual": c["valor_anual"],
            "prazo_conclusao": c["prazo_conclusao"],
            "status": c["status"],
            "cumprimento": c["cumprimento"],
            "nivel_risco": c["nivel_risco"],
            "prioridade": c["prioridade"],
            "evolucao": c["evolucao"],
            "proxima_entrega": c["proxima_entrega"],
            "responsavel_atual": c["responsavel_atual"],
            "observacoes": c["observacoes"],
        }
        for c in critical
    ]

    return {
        "summary": {
            "total_critical": len(items),
            "risk_critical_count": crit_risk_count,
            "delayed_count": delayed_count,
            "failed_suspended_count": failed_susp_count,
            "total_value": round(total_val, 2),
        },
        "items": items,
    }
