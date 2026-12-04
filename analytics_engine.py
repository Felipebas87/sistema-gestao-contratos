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


def effective_value(contract: Dict[str, Any]) -> Tuple[float, str]:
    """Retorna (valor_efetivo, fonte) usando valor_total como fallback quando valor_anual estiver zerado."""
    va = float(contract.get("valor_anual") or 0.0)
    if va > 0:
        return (va, "anual")
    vt = float(contract.get("valor_total") or 0.0)
    if vt > 0:
        return (vt, "total")
    return (0.0, "zerado")


def normalize_sei(raw_sei: Optional[str]) -> str:
    return re.sub(r"\s+", "", raw_sei or "").upper()


def is_valid_sei(norm_sei: str) -> bool:
    """Retorna True apenas para protocolos SEI reais (com dígitos e não-nulos)."""
    if not norm_sei or norm_sei.startswith("S/N") or len(norm_sei) < 6:
        return False
    return any(ch.isdigit() for ch in norm_sei)


def deduplicate_contracts_by_sei(contracts: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """
    Consolida registros que compartilham o mesmo protocolo SEI válido (ex: mesma contratação
    repetida entre PGC 2022/2023/2024 e PCA 2025/2026), mantendo a edição mais recente.
    Em caso de múltiplas linhas no mesmo plano, mantém a última ocorrência na planilha.
    Retorna (lista_consolidada, qtd_duplicados_removidos).
    """
    def _recency_key(idx: int, c: Dict[str, Any]) -> Tuple[int, int]:
        m_yr = re.search(r"(20\d{2})", c.get("plan") or "")
        yr = int(m_yr.group(1)) if m_yr else 0
        return (yr, idx)

    best_by_sei: Dict[str, Tuple[Tuple[int, int], Dict[str, Any]]] = {}
    passthrough: List[Dict[str, Any]] = []
    removed = 0

    for idx, c in enumerate(contracts):
        norm_sei = normalize_sei(c.get("sei"))
        if not is_valid_sei(norm_sei):
            passthrough.append(c)
            continue
        key = _recency_key(idx, c)
        prev = best_by_sei.get(norm_sei)
        if prev is None:
            best_by_sei[norm_sei] = (key, c)
        else:
            removed += 1
            if key > prev[0]:
                best_by_sei[norm_sei] = (key, c)

    return [pair[1] for pair in best_by_sei.values()] + passthrough, removed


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
    dedupe_sei: bool = True,
) -> List[Dict[str, Any]]:
    res = contracts
    if dedupe_sei:
        res, _ = deduplicate_contracts_by_sei(res)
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


# Ordenações canônicas (temporal e por grau do menor para o maior)
RISK_ORDER = {
    "Pequeno": 1,
    "Moderado": 2,
    "Alto": 3,
    "Crítico": 4,
    "Prioritário": 5,
    "Não classificado": 99,
}

STATUS_ORDER = {
    "A iniciar": 1,
    "Em andamento": 2,
    "Concluída": 3,
    "Suspensa": 4,
    "Interrompida": 5,
    "Deserta": 6,
    "Frustrada": 7,
    "Não informado": 99,
}

COMPLIANCE_ORDER = {
    "Finalizada": 1,
    "Em dia": 2,
    "Atrasada": 3,
    "Interrompida": 4,
    "Deserta": 5,
    "Frustrada": 6,
    "Não se aplica": 98,
    "Não se aplica (fluxo alt.)": 99,
}

MODALITY_ORDER = {
    "Prorrogação de contrato": 1,
    "Dispensa (apenas por NE)": 2,
    "Dispensa (com contrato)": 3,
    "Inexigibilidade": 4,
    "Pregão eletrônico (padrão)": 5,
    "Pregão eletrônico (SRP)": 6,
    "Concorrência": 7,
    "Outra": 99,
}

FLUXO_ORDER = {
    "Fluxo padrão": 1,
    "Fluxo alternativo": 2,
}


def _sort_plans_temporal(plan_names: Set[str], store: ContractStore) -> List[str]:
    def _key(name: str) -> Tuple[int, str, str]:
        m_yr = re.search(r"(20\d{2})", name)
        yr = int(m_yr.group(1)) if m_yr else 9999
        ds = store.datasets.get(name, {})
        return (yr, ds.get("last_updated") or "9999-99-99", name.lower())

    return sorted(plan_names, key=_key)


def _sort_deadlines_temporal(values: Set[str]) -> List[str]:
    dated = sorted(v for v in values if v and v != "Sem prazo")
    if "Sem prazo" in values:
        dated.append("Sem prazo")
    return dated


def _sort_by_degree(values: Set[str], rank_map: Dict[str, int]) -> List[str]:
    return sorted(
        (v for v in values if v),
        key=lambda x: (rank_map.get(x, 50), x.lower()),
    )


def _sort_nominal(values: Set[str]) -> List[str]:
    def _key(v: str) -> Tuple[int, str]:
        low = v.lower()
        is_missing = 1 if low in ("não informado", "não informada", "não definida", "não classificado") else 0
        return (is_missing, low)

    return sorted((v for v in values if v), key=_key)


def get_filter_options(
    store: ContractStore,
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
) -> Dict[str, Any]:
    """
    Retorna opções de filtros com:
    1) Correlação bidirecional (leave-one-out): cada filtro exibe apenas valores compatíveis
       com todos os demais filtros ativos (incluindo busca livre por SEI/objeto/observação).
    2) Ordenação temporal (Planos, Ano|Mês Prazo) e por grau crescente (Risco, Status,
       Cumprimento, Modalidade, Fluxo).
    """
    active = {
        "plan": plan,
        "demandante": demandante,
        "modalidade": modalidade,
        "categoria": categoria,
        "status": status,
        "cumprimento": cumprimento,
        "deadline_ym": deadline_ym,
        "fluxo": fluxo,
        "risco": risco,
        "search": search,
    }

    def _subset_excluding(exclude_key: str) -> List[Dict[str, Any]]:
        kwargs = {k: (None if k == exclude_key else v) for k, v in active.items()}
        return filter_contracts(store.all_contracts, dedupe_sei=dedupe_sei, **kwargs)

    sub_plan = _subset_excluding("plan")
    sub_dem = _subset_excluding("demandante")
    sub_mod = _subset_excluding("modalidade")
    sub_cat = _subset_excluding("categoria")
    sub_st = _subset_excluding("status")
    sub_cump = _subset_excluding("cumprimento")
    sub_dl = _subset_excluding("deadline_ym")
    sub_fluxo = _subset_excluding("fluxo")
    sub_risco = _subset_excluding("risco")

    # Planos disponíveis no recorte (ordem temporal); se não houver nenhum filtro ativo além de plan, inclui todos os datasets
    has_other_filters = any(
        v not in (None, "", "Todos") for k, v in active.items() if k != "plan"
    )
    if has_other_filters:
        plan_set = {c["plan"] for c in sub_plan if c.get("plan")}
    else:
        plan_set = set(store.datasets.keys())

    plans_ordered = _sort_plans_temporal(plan_set, store)

    return {
        "plans": ["Todos"] + plans_ordered,
        "demandantes": _sort_nominal({c["demandante"] for c in sub_dem if c.get("demandante")}),
        "modalidades": _sort_by_degree({c["modalidade"] for c in sub_mod if c.get("modalidade")}, MODALITY_ORDER),
        "categorias": _sort_nominal({c["categoria"] for c in sub_cat if c.get("categoria")}),
        "statuses": _sort_by_degree({c["status"] for c in sub_st if c.get("status")}, STATUS_ORDER),
        "cumprimentos": _sort_by_degree({c["cumprimento"] for c in sub_cump if c.get("cumprimento")}, COMPLIANCE_ORDER),
        "deadlines": _sort_deadlines_temporal({c["deadline_ym"] for c in sub_dl if c.get("deadline_ym")}),
        "fluxos": _sort_by_degree({c["fluxo"] for c in sub_fluxo if c.get("fluxo")}, FLUXO_ORDER),
        "riscos": _sort_by_degree({c["nivel_risco"] for c in sub_risco if c.get("nivel_risco")}, RISK_ORDER),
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
        val = sum(effective_value(c)[0] for c in items)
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


def compute_overview(
    contracts: List[Dict[str, Any]],
    store: Optional[ContractStore] = None,
    dedupe_removed: int = 0,
    dedupe_sei: bool = True,
) -> Dict[str, Any]:
    total = len(contracts)
    total_value = 0.0
    fallback_total_count = 0
    zero_value_count = 0
    for c in contracts:
        ev, src = effective_value(c)
        total_value += ev
        if src == "total":
            fallback_total_count += 1
        elif src == "zerado":
            zero_value_count += 1

    delayed_items = [c for c in contracts if c["cumprimento"] == "Atrasada"]
    completed_items = [c for c in contracts if c["status"] == "Concluída"]
    failed_items = [c for c in contracts if c["status"] in FAILED_STATUSES]
    suspended_items = [c for c in contracts if c["status"] == "Suspensa"]
    on_time_active = [c for c in contracts if c["cumprimento"] == "Em dia"]

    # Indicador próprio de Prazo Final Vencido (independente do SLA da etapa atual)
    today_iso = date.today().isoformat()
    overdue_final_items: List[Dict[str, Any]] = []
    on_time_but_overdue_final = 0
    for c in contracts:
        if c["status"] in ("Concluída", "Interrompida", "Frustrada", "Deserta"):
            continue
        pz = c.get("prazo_conclusao")
        if pz and pz < today_iso:
            overdue_final_items.append(c)
            if c.get("cumprimento") == "Em dia":
                on_time_but_overdue_final += 1

    # Alerta de bases históricas congeladas (> 90 dias sem atualização) no recorte ativo
    stale_plans_set: Set[str] = set()
    if store is not None:
        for pm in store.get_summary_meta().get("plans", []):
            if pm.get("is_stale"):
                stale_plans_set.add(pm["name"])
    stale_active_items = [
        c for c in contracts
        if c.get("plan") in stale_plans_set
        and c["status"] not in ("Concluída", "Interrompida", "Frustrada", "Deserta")
    ]
    stale_plans_in_scope = sorted({c["plan"] for c in stale_active_items})

    # Lead time das concluídas (dias corridos)
    completed_lts = [c["lead_time_days"] for c in completed_items if c["lead_time_days"] is not None and c["lead_time_days"] > 0]
    all_lts = [c["lead_time_days"] for c in contracts if c["lead_time_days"] is not None and c["lead_time_days"] > 0]

    # Entregas agregadas — mesma base de cálculo da aba Prazos & Gargalos (Fluxo padrão)
    std_contracts = [c for c in contracts if c["fluxo"] == "Fluxo padrão"]
    alt_deliveries_excluded = sum(
        len(c["deliveries"]) for c in contracts if c["fluxo"] != "Fluxo padrão"
    )
    del_on_time = 0
    del_delayed = 0
    del_pending = 0
    delay_magnitudes: List[int] = []
    for c in std_contracts:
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
        status_vals[c["status"]] += effective_value(c)[0]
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
        cump_vals[c["cumprimento"]] += effective_value(c)[0]
    cump_dist = [
        {
            "name": k,
            "count": v,
            "pct": _pct(v, total),
            "value": round(cump_vals[k], 2),
        }
        for k, v in cump_counts.most_common()
    ]

    # Timeline contínua por prazo de conclusão (preenche meses vazios e marca "Hoje")
    today_ym = date.today().strftime("%Y-%m")
    ym_buckets: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "delayed": 0, "completed": 0, "value": 0.0})
    for c in contracts:
        ym = c["deadline_ym"]
        if ym == "Sem prazo" or not re.match(r"^\d{4}-\d{2}$", ym or ""):
            continue
        ym_buckets[ym]["count"] += 1
        ym_buckets[ym]["value"] += effective_value(c)[0]
        if c["cumprimento"] == "Atrasada":
            ym_buckets[ym]["delayed"] += 1
        if c["status"] == "Concluída":
            ym_buckets[ym]["completed"] += 1

    sorted_yms = sorted(ym_buckets.keys())
    continuous_yms: List[str] = []
    if sorted_yms:
        def _ym_to_idx(ym_str: str) -> int:
            y, m = int(ym_str[:4]), int(ym_str[5:7])
            return y * 12 + (m - 1)

        def _idx_to_ym(idx: int) -> str:
            return f"{idx // 12:04d}-{(idx % 12) + 1:02d}"

        for i, ym in enumerate(sorted_yms):
            if i == 0:
                continuous_yms.append(ym)
            else:
                prev_idx = _ym_to_idx(sorted_yms[i - 1])
                cur_idx = _ym_to_idx(ym)
                # Preenche meses vazios continuamente (evita gerar dezenas de barras vazias em outliers isolados > 18 meses)
                if 1 < (cur_idx - prev_idx) <= 18:
                    for mid in range(prev_idx + 1, cur_idx):
                        continuous_yms.append(_idx_to_ym(mid))
                continuous_yms.append(ym)

    timeline = [
        {
            "ym": ym,
            "label": _format_ym_pt(ym) + (" (Hoje)" if ym == today_ym else ""),
            "is_today": ym == today_ym,
            "count": ym_buckets[ym]["count"] if ym in ym_buckets else 0,
            "delayed": ym_buckets[ym]["delayed"] if ym in ym_buckets else 0,
            "completed": ym_buckets[ym]["completed"] if ym in ym_buckets else 0,
            "value": round(ym_buckets[ym]["value"], 2) if ym in ym_buckets else 0.0,
        }
        for ym in continuous_yms
    ]

    return {
        "kpis": {
            "total_contracts": total,
            "total_value": round(total_value, 2),
            "completed_count": len(completed_items),
            "completed_pct": _pct(len(completed_items), total),
            "delayed_count": len(delayed_items),
            "delayed_pct": _pct(len(delayed_items), total),
            "delayed_value": round(sum(effective_value(c)[0] for c in delayed_items), 2),
            "overdue_final_count": len(overdue_final_items),
            "overdue_final_pct": _pct(len(overdue_final_items), total),
            "overdue_final_value": round(sum(effective_value(c)[0] for c in overdue_final_items), 2),
            "on_time_but_overdue_final_count": on_time_but_overdue_final,
            "on_time_active_count": len(on_time_active),
            "failed_count": len(failed_items),
            "failed_pct": _pct(len(failed_items), total),
            "failed_value": round(sum(effective_value(c)[0] for c in failed_items), 2),
            "suspended_count": len(suspended_items),
            "at_risk_total": len(failed_items) + len(suspended_items),
            "avg_lead_time_completed_days": round(mean(completed_lts), 1) if completed_lts else None,
            "median_lead_time_completed_days": round(median(completed_lts), 1) if completed_lts else None,
            "avg_lead_time_all_days": round(mean(all_lts), 1) if all_lts else None,
            "deliveries_on_time": del_on_time,
            "deliveries_delayed": del_delayed,
            "deliveries_pending": del_pending,
            "deliveries_scope": "Fluxo padrão",
            "alt_flow_deliveries_excluded": alt_deliveries_excluded,
            "delivery_delay_rate_pct": _pct(del_delayed, del_on_time + del_delayed),
            "avg_stage_delay_bdays": round(mean(delay_magnitudes), 1) if delay_magnitudes else 0.0,
            "dedupe_sei": dedupe_sei,
            "dedupe_removed_count": dedupe_removed,
            "fallback_total_value_count": fallback_total_count,
            "zero_value_count": zero_value_count,
            "stale_active_count": len(stale_active_items),
            "stale_plans_in_scope": stale_plans_in_scope,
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
        wip_stage[key]["value"] += effective_value(c)[0]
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
        reason_buckets[reason]["value"] += effective_value(c)[0]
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
            val_map[c.get(field) or "Não informado"] += effective_value(c)[0]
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
            "value": round(sum(effective_value(c)[0] for c in contracts if c["nivel_risco"] == r), 2),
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
                "valor_anual": effective_value(c)[0],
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
            "value_failed": round(sum(effective_value(c)[0] for c in failed), 2),
            "value_suspended": round(sum(effective_value(c)[0] for c in suspended), 2),
            "value_unsuccessful_total": round(sum(effective_value(c)[0] for c in unsuccessful), 2),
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

    available_modalities = _sort_by_degree(set(flows.keys()), MODALITY_ORDER)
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
        # Atraso esperado ponderado baseado na mediana (teto de 25 d.u., resistente a outliers extremos)
        expected_extra = round(min(med_delay, 25.0) * (delay_rate / 100.0), 1)
        total_realistic_bdays += st["standard_days"] + expected_extra

        # Risco ponderado por frequência × mediana com amostra mínima de 5 entregas
        if done < 5:
            risk_level = "Amostra insuf."
        elif expected_extra >= 5.0 or (delay_rate >= 55 and med_delay >= 5):
            risk_level = "Crítico"
        elif expected_extra >= 2.0 or delay_rate >= 35:
            risk_level = "Atenção"
        else:
            risk_level = "Controlado"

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
        "available_plans": _sort_plans_temporal(set(store.datasets.keys()), store),
        "available_modalities": available_modalities,
        "selected_modality": selected_mod,
        "total_steps": len(enriched_steps),
        "total_standard_bdays": total_std_days,
        "total_realistic_bdays": round(total_realistic_bdays, 1),
        "risk_methodology": "Risco = taxa de atraso × mediana (teto 25 d.u.), mínimo de 5 entregas.",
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
    step_real_ints = [int(round(st["realistic_days"])) for st in steps]
    total_real = sum(step_real_ints)

    schedule_rows = []
    if mode == "backward":
        # Subtrai exatamente a soma dos dias inteiros por etapa para que o término coincida com a data-alvo
        norm_start = _add_business_days(ref_date, -total_std, holidays)
        real_start = _add_business_days(ref_date, -total_real, holidays)
        cur_norm = norm_start
        cur_real = real_start
        for st, real_int in zip(steps, step_real_ints):
            cur_norm = _add_business_days(cur_norm, st["standard_days"], holidays)
            cur_real = _add_business_days(cur_real, real_int, holidays)
            schedule_rows.append({
                "sequence": st["sequence"],
                "code": st["code"],
                "artifact": st["artifact"],
                "responsible": st["responsible"],
                "macro_phase": st["macro_phase"],
                "standard_days": st["standard_days"],
                "realistic_days": real_int,
                "normative_date": cur_norm.isoformat(),
                "realistic_date": cur_real.isoformat(),
                "risk_level": st["risk_level"],
            })
        summary = {
            "mode": "backward",
            "target_conclusion_date": ref_date.isoformat(),
            "recommended_start_normative": norm_start.isoformat(),
            "recommended_start_realistic": real_start.isoformat(),
            "projected_end_normative": cur_norm.isoformat(),
            "projected_end_realistic": cur_real.isoformat(),
            "total_standard_bdays": total_std,
            "total_realistic_bdays": total_real,
            "extra_buffer_bdays": max(0, total_real - total_std),
        }
    else:
        cur_norm = ref_date
        cur_real = ref_date
        for st, real_int in zip(steps, step_real_ints):
            cur_norm = _add_business_days(cur_norm, st["standard_days"], holidays)
            cur_real = _add_business_days(cur_real, real_int, holidays)
            schedule_rows.append({
                "sequence": st["sequence"],
                "code": st["code"],
                "artifact": st["artifact"],
                "responsible": st["responsible"],
                "macro_phase": st["macro_phase"],
                "standard_days": st["standard_days"],
                "realistic_days": real_int,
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


def _compute_delay_metrics(c: Dict[str, Any], ref_date: date) -> Tuple[int, int, str, int]:
    """
    Separa 'Prazo Final Vencido' de 'Etapa Atrasada':
    Retorna (final_deadline_overdue_days, stage_delay_days, delay_type, display_delay_days).
    """
    final_overdue = 0
    if c.get("prazo_conclusao") and c["status"] != "Concluída":
        try:
            pz = date.fromisoformat(c["prazo_conclusao"])
            if pz < ref_date:
                diff = (ref_date - pz).days
                if diff <= 2500:
                    final_overdue = diff
        except ValueError:
            pass

    stage_delays = [
        abs(d["compliance_days"])
        for d in c.get("deliveries", [])
        if d.get("compliance_days") is not None and d["compliance_days"] < 0
    ]
    stage_delay = max(stage_delays) if stage_delays else 0

    if final_overdue > 0:
        delay_type = "Prazo Final Vencido"
        display_days = final_overdue
    elif stage_delay > 0 or c.get("cumprimento") == "Atrasada":
        delay_type = "Etapa Atrasada"
        display_days = stage_delay
    else:
        delay_type = "Sem Atraso"
        display_days = 0

    return final_overdue, stage_delay, delay_type, display_days


def _compute_criticality_score(
    c: Dict[str, Any],
    delay_days: int,
    delay_type: str,
) -> int:
    """
    Índice de Criticidade (0 a 100):
    - Nível de Risco (0-30 pts): Crítico=30, Alto=20, Moderado=10, Pequeno=4
    - Dias de Atraso (0-30 pts): min(30, round(delay_days / 12)) + bônus 4 se Prazo Final Vencido
    - Situação / Status (0-20 pts): Interrompida/Frustrada/Deserta=20, Suspensa=15, Em andamento atrasada=12, A iniciar=6
    - Valor Anual (0-12 pts): escala logarítmica até >= R$ 20 mi = 12 pts
    - Estagnação / Baixa Evolução (0-8 pts): proporcional a (100 - evolucao) quando não concluída
    """
    risk_pts = {"Crítico": 30, "Alto": 20, "Moderado": 10, "Pequeno": 4}.get(c.get("nivel_risco", ""), 4)

    delay_pts = min(26.0, delay_days / 10.0) if delay_days > 0 else 0.0
    if delay_type == "Prazo Final Vencido":
        delay_pts = min(30.0, delay_pts + 4.0)

    st = c.get("status", "")
    if st in ("Interrompida", "Frustrada", "Deserta"):
        status_pts = 20
    elif st == "Suspensa":
        status_pts = 15
    elif c.get("cumprimento") == "Atrasada":
        status_pts = 12
    elif st == "A iniciar":
        status_pts = 6
    else:
        status_pts = 0

    val = max(0.0, effective_value(c)[0])
    val_pts = min(12.0, math.log10(val + 1) * 1.65) if val > 0 else 0.0

    evo = float(c.get("evolucao") or 0.0)
    stagnation_pts = ((100.0 - min(100.0, evo)) / 100.0) * 8.0 if st != "Concluída" else 0.0

    score = int(round(min(100.0, max(0.0, risk_pts + delay_pts + status_pts + val_pts + stagnation_pts))))
    return score


def compute_critical_processes(
    contracts: List[Dict[str, Any]],
    include_completed: bool = False,
) -> Dict[str, Any]:
    """
    Lista processos críticos prioritários do recorte:
    - Exclui 'Concluída' por padrão (include_completed=False)
    - Deduplica por protocolo SEI entre planos, consolidando o valor por processo
    - Separa 'Prazo Final Vencido' de 'Etapa Atrasada'
    - Calcula Índice de Criticidade (0-100) e matrizes por Demandante e Responsável
    """
    ref_date = date.today()
    raw_critical = [
        c for c in contracts
        if (include_completed or c["status"] != "Concluída")
        and (
            c["cumprimento"] == "Atrasada"
            or c["status"] in ("Interrompida", "Frustrada", "Deserta", "Suspensa")
            or c["nivel_risco"] == "Crítico"
        )
    ]

    # Deduplicação por protocolo SEI normalizado
    def _plan_priority(p_name: str) -> Tuple[int, str]:
        m_yr = re.search(r"20\d{2}", p_name or "")
        yr = int(m_yr.group(0)) if m_yr else 0
        return (yr, p_name or "")

    dedup_map: Dict[str, Dict[str, Any]] = {}
    plans_per_key: Dict[str, List[str]] = defaultdict(list)
    duplicates_removed = 0

    for c in raw_critical:
        sei_norm = re.sub(r"\s+", "", c.get("sei") or "").upper()
        key = sei_norm if (sei_norm and not sei_norm.startswith("S/N-")) else c["uid"]
        if c["plan"] not in plans_per_key[key]:
            plans_per_key[key].append(c["plan"])
        if key not in dedup_map:
            dedup_map[key] = c
        else:
            duplicates_removed += 1
            cur = dedup_map[key]
            # Prefere o plano mais recente (ex: PCA 2026 sobre PGC 2024), ou maior evolução
            if (_plan_priority(c["plan"]), c["evolucao"]) > (_plan_priority(cur["plan"]), cur["evolucao"]):
                dedup_map[key] = c

    items: List[Dict[str, Any]] = []
    for key, c in dedup_map.items():
        final_overdue, stage_delay, delay_type, display_days = _compute_delay_metrics(c, ref_date)
        score = _compute_criticality_score(c, display_days, delay_type)
        shared_plans = plans_per_key[key]
        items.append({
            "uid": c["uid"],
            "plan": c["plan"],
            "plans_shared": shared_plans,
            "is_multiplan": len(shared_plans) > 1,
            "sei": c["sei"],
            "code": c["code"],
            "demandante": c["demandante"],
            "modalidade": c["modalidade"],
            "categoria": c["categoria"],
            "titulo": c["titulo"],
            "objeto": c["objeto"],
            "valor_anual": effective_value(c)[0],
            "prazo_conclusao": c["prazo_conclusao"],
            "status": c["status"],
            "cumprimento": c["cumprimento"],
            "nivel_risco": c["nivel_risco"],
            "prioridade": c["prioridade"],
            "evolucao": c["evolucao"],
            "proxima_entrega": c["proxima_entrega"],
            "responsavel_atual": c["responsavel_atual"],
            "observacoes": c["observacoes"],
            "final_deadline_overdue_days": final_overdue,
            "stage_delay_days": stage_delay,
            "delay_type": delay_type,
            "delay_days": display_days,
            "criticality_score": score,
        })

    items.sort(key=lambda x: (-x["criticality_score"], -x["delay_days"], -x["valor_anual"]))

    # Matrizes de gargalo por unidade (Demandante e Responsável Atual)
    def _build_unit_matrix(field: str) -> List[Dict[str, Any]]:
        grp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in items:
            grp[it.get(field) or "Não definido"].append(it)
        rows = []
        for k, lst in grp.items():
            delays = [x["delay_days"] for x in lst if x["delay_days"] > 0]
            rows.append({
                "name": k,
                "count": len(lst),
                "overdue_final_count": sum(1 for x in lst if x["delay_type"] == "Prazo Final Vencido"),
                "stage_delayed_count": sum(1 for x in lst if x["delay_type"] == "Etapa Atrasada"),
                "avg_delay_days": round(mean(delays), 1) if delays else 0.0,
                "avg_score": round(mean(x["criticality_score"] for x in lst), 1),
                "value": round(sum(x["valor_anual"] for x in lst), 2),
            })
        rows.sort(key=lambda x: (-x["count"], -x["value"]))
        return rows

    return {
        "summary": {
            "total_critical": len(items),
            "duplicates_removed": duplicates_removed,
            "risk_critical_count": sum(1 for x in items if x["nivel_risco"] == "Crítico"),
            "overdue_final_count": sum(1 for x in items if x["delay_type"] == "Prazo Final Vencido"),
            "stage_delayed_count": sum(1 for x in items if x["delay_type"] == "Etapa Atrasada"),
            "delayed_count": sum(1 for x in items if x["cumprimento"] == "Atrasada" or x["delay_type"] != "Sem Atraso"),
            "failed_suspended_count": sum(1 for x in items if x["status"] in ("Interrompida", "Frustrada", "Deserta", "Suspensa")),
            "avg_score": round(mean(x["criticality_score"] for x in items), 1) if items else 0.0,
            "total_value": round(sum(x["valor_anual"] for x in items), 2),
        },
        "by_demandante": _build_unit_matrix("demandante"),
        "by_responsavel": _build_unit_matrix("responsavel_atual"),
        "items": items,
    }


def _classify_3_phase(artifact_name: str) -> str:
    low_art = (artifact_name or "").lower()
    if any(k in low_art for k in [
        "contrato ou ata", "contrato ou arp", "termo aditivo assinado",
        "inicialização do processo de prorrogação", "publicação de empenho",
    ]) or re.match(r"^empenho\b", low_art) or "empenho emitido" in low_art or "empenho (dispensa" in low_art:
        return "3. Gestão e Fiscalização do Contrato (Execução Contratual)"
    if (
        "edital" in low_art and "minuta" not in low_art
    ) or any(k in low_art for k in [
        "dispensa eletrônica", "relatório da fase", "relatório de licitação",
        "regularidade do certame", "resultado do certame", "homologação",
        "resultado publicado", "publicação do resultado",
    ]):
        return "2. Seleção do Fornecedor (Fase Externa)"
    return "1. Planejamento da Contratação (Fase Interna)"


def compute_process_map_view(
    store: ContractStore,
    filtered_contracts: List[Dict[str, Any]],
    catalog_plan: Optional[str] = None,
    catalog_modality: Optional[str] = None,
    search_active: bool = False,
    search_query: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Retorna o mapeamento BPMN:
    - Se a busca corresponder diretamente a um protocolo SEI único (mesmo que outros processos o citem em Observações)
      OU se o recorte filtrado identificar 1 único processo (SEI único), retorna mode='single_process'
      com os dias reais passados em cada etapa, etapa atual pulsando (em andamento) ou onde parou/morreu.
    - Caso contrário, retorna mode='aggregate' com o fluxo padrão da modalidade + médias históricas.
    """
    candidate_pool = filtered_contracts
    if search_query and search_query.strip():
        q_norm = re.sub(r"\s+", "", search_query).upper()
        exact_matches = [
            c for c in filtered_contracts
            if re.sub(r"\s+", "", c.get("sei") or "").upper() == q_norm
            or re.sub(r"\s+", "", c.get("code") or "").upper() == q_norm
        ]
        if exact_matches:
            candidate_pool = exact_matches

    unique_seis = {
        re.sub(r"\s+", "", c.get("sei") or "").upper() or c["uid"]
        for c in candidate_pool
    }

    if len(unique_seis) == 1 and len(candidate_pool) >= 1 and (search_active or len(candidate_pool) == 1):
        # Se o mesmo SEI aparece em 2024 e 2026, prioriza o plano mais recente (ou o plano filtrado)
        def _plan_prio(c: Dict[str, Any]) -> Tuple[int, int]:
            m_yr = re.search(r"20\d{2}", c.get("plan") or "")
            yr = int(m_yr.group(0)) if m_yr else 0
            return (yr, len(c.get("deliveries") or []))

        proc = sorted(candidate_pool, key=_plan_prio, reverse=True)[0]
        deliveries = proc.get("deliveries") or []
        status = proc.get("status", "")
        is_stopped = status in ("Interrompida", "Frustrada", "Deserta", "Suspensa")
        is_active = status in ("Em andamento", "A iniciar")
        is_completed = status == "Concluída"

        ref_date = date.today()
        # Data de referência do plano (se for PGC 2024 encerrado, usa 2024-12-31 para processos parados/em andamento antigos não inflarem além do fechamento? Não, melhor usar data real ou última atualização do dataset)
        ds_meta = store.datasets.get(proc["plan"], {})
        ds_updated = ds_meta.get("last_updated")
        if ds_updated:
            try:
                ref_date = date.fromisoformat(ds_updated)
            except ValueError:
                pass

        # Encontrar índice da primeira etapa pendente (onde está ou onde parou)
        first_pending_idx: Optional[int] = None
        last_done_idx: Optional[int] = None
        for idx, d in enumerate(deliveries):
            if d.get("actual_date"):
                last_done_idx = idx
            elif first_pending_idx is None:
                first_pending_idx = idx

        # Se há 'proxima_entrega' nomeada, tentar casar com ela se for pendente
        prox_low = (proc.get("proxima_entrega") or "").lower()
        focus_idx: Optional[int] = None
        if not is_completed and deliveries:
            for idx, d in enumerate(deliveries):
                if not d.get("actual_date") and d["artifact"].lower() in prox_low:
                    focus_idx = idx
                    break
            if focus_idx is None:
                if first_pending_idx is not None:
                    focus_idx = first_pending_idx
                elif last_done_idx is not None:
                    focus_idx = last_done_idx
                else:
                    focus_idx = 0

        prev_actual: Optional[date] = None
        first_actual: Optional[date] = None
        last_actual: Optional[date] = None
        steps_out: List[Dict[str, Any]] = []
        cum_std = 0

        for idx, d in enumerate(deliveries):
            std_d = d.get("standard_days") or 0
            cum_std += std_d
            act_str = d.get("actual_date")
            plan_str = d.get("planned_date")
            cump_d = d.get("compliance_days")
            act_dt: Optional[date] = None
            if act_str:
                try:
                    act_dt = date.fromisoformat(act_str)
                except ValueError:
                    act_dt = None

            days_in_stage: Optional[int] = None
            if act_dt is not None:
                if first_actual is None:
                    first_actual = act_dt
                if last_actual is None or act_dt > last_actual:
                    last_actual = act_dt
                if prev_actual is not None:
                    diff = (act_dt - prev_actual).days
                    days_in_stage = max(0, diff) if diff <= 2500 else None
                else:
                    days_in_stage = 0
                prev_actual = act_dt

            # Determinar estado visual da etapa neste processo
            if act_dt is not None:
                stage_state = "done_delayed" if (cump_d is not None and cump_d < 0) else "done_on_time"
            elif focus_idx is not None and idx == focus_idx:
                if is_stopped:
                    stage_state = "stopped_here"
                elif is_active:
                    stage_state = "current"
                else:
                    stage_state = "future"
                # Calcular há quantos dias está parado nesta etapa (desde a última entrega realizada)
                if prev_actual is not None and ref_date >= prev_actual:
                    diff_wait = (ref_date - prev_actual).days
                    if 0 <= diff_wait <= 2500:
                        days_in_stage = diff_wait
                elif plan_str:
                    try:
                        p_dt = date.fromisoformat(plan_str)
                        if ref_date >= p_dt:
                            diff_wait = (ref_date - p_dt).days
                            if 0 <= diff_wait <= 2500:
                                days_in_stage = diff_wait
                    except ValueError:
                        pass
            else:
                stage_state = "future"

            steps_out.append({
                "sequence": idx + 1,
                "id": d["id"],
                "code": d["code"],
                "canonical_code": d.get("canonical_code", d["code"]),
                "artifact": d["artifact"],
                "responsible": d["responsible"],
                "macro_phase": d["macro_phase"],
                "lifecycle_phase": _classify_3_phase(d["artifact"]),
                "standard_days": std_d,
                "cumulative_days": cum_std,
                "planned_date": plan_str,
                "actual_date": act_str,
                "compliance_days": cump_d,
                "days_in_stage": days_in_stage,
                "stage_state": stage_state,
                "note": d.get("note", ""),
            })

        total_elapsed = None
        if first_actual is not None:
            end_ref = last_actual if is_completed and last_actual else ref_date
            diff_tot = (end_ref - first_actual).days
            if 0 <= diff_tot <= 3000:
                total_elapsed = diff_tot

        return {
            "mode": "single_process",
            "plan_catalog": proc["plan"],
            "available_plans": _sort_plans_temporal(set(store.datasets.keys()), store),
            "available_modalities": _sort_by_degree(
                set(store.datasets.get(proc["plan"], {}).get("modality_flows", {}).keys()),
                MODALITY_ORDER,
            ),
            "selected_modality": proc["modalidade"],
            "total_steps": len(steps_out),
            "total_standard_bdays": cum_std,
            "process": {
                "uid": proc["uid"],
                "plan": proc["plan"],
                "sei": proc["sei"],
                "code": proc["code"],
                "demandante": proc["demandante"],
                "modalidade": proc["modalidade"],
                "categoria": proc["categoria"],
                "titulo": proc["titulo"],
                "objeto": proc["objeto"],
                "status": status,
                "cumprimento": proc["cumprimento"],
                "nivel_risco": proc["nivel_risco"],
                "valor_anual": proc["valor_anual"],
                "prazo_conclusao": proc["prazo_conclusao"],
                "evolucao": proc["evolucao"],
                "proxima_entrega": proc["proxima_entrega"],
                "responsavel_atual": proc["responsavel_atual"],
                "deliveries_done": proc["deliveries_done"],
                "deliveries_total": proc["deliveries_total"],
                "total_elapsed_days": total_elapsed,
                "ref_date": ref_date.isoformat(),
                "focus_step_index": focus_idx,
                "is_stopped": is_stopped,
                "is_active": is_active,
                "is_completed": is_completed,
                "observacoes": proc["observacoes"],
            },
            "steps": steps_out,
        }

    # Modo agregado padrão (visão geral da modalidade)
    agg = compute_documentation_and_flow(
        store,
        filtered_contracts,
        plan=catalog_plan,
        modalidade=catalog_modality,
    )
    return {
        "mode": "aggregate",
        **agg,
    }
