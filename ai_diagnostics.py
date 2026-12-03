"""
Motor de Diagnóstico Inteligente com IA para Gestão de Contratos:
- Gera diagnóstico profundo instantâneo baseado nos dados filtrados (Geral, Demandante, Modalidade, Categoria).
- Evidencia gargalos, atrasos, causas-raiz mineradas das observações SEI, benchmark vs média global e plano de ação.
- Suporta enriquecimento via Google Gemini API (google-genai) quando a chave está disponível (env ou enviada na requisição).
- Inclui assistente conversacional (Chat Diagnóstico) que funciona com ou sem API key.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from analytics_engine import (
    compute_bottlenecks,
    compute_failures_and_risks,
    compute_overview,
)
from data_loader import ContractStore


def _fmt_brl(val: float) -> str:
    s = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _build_scope_label(filters: Dict[str, Optional[str]]) -> str:
    parts = []
    if filters.get("plan") and filters["plan"] != "Todos":
        parts.append(f"Plano: {filters['plan']}")
    else:
        parts.append("Visão Consolidada (Todos os Planos)")
    if filters.get("demandante") and filters["demandante"] != "Todos":
        parts.append(f"Demandante: {filters['demandante']}")
    if filters.get("modalidade") and filters["modalidade"] != "Todos":
        parts.append(f"Modalidade: {filters['modalidade']}")
    if filters.get("categoria") and filters["categoria"] != "Todos":
        parts.append(f"Categoria: {filters['categoria']}")
    if filters.get("status") and filters["status"] != "Todos":
        parts.append(f"Status: {filters['status']}")
    if filters.get("cumprimento") and filters["cumprimento"] != "Todos":
        parts.append(f"Prazo: {filters['cumprimento']}")
    return " | ".join(parts)


def _compute_health_score(kpis: Dict[str, Any], failures: Dict[str, Any]) -> Dict[str, Any]:
    """Calcula índice de saúde de 0 a 100 baseado em atraso, insucesso, atraso por entrega e conclusão."""
    if kpis["total_contracts"] == 0:
        return {"score": 0, "grade": "Sem dados", "level": "neutral"}

    delay_penalty = min(40.0, kpis["delayed_pct"] * 0.65)
    fail_penalty = min(30.0, failures["summary"]["unsuccessful_pct"] * 0.9)
    del_delay_penalty = min(20.0, kpis["delivery_delay_rate_pct"] * 0.35)
    comp_bonus = min(10.0, kpis["completed_pct"] * 0.15)

    score = max(5, min(100, int(round(100 - delay_penalty - fail_penalty - del_delay_penalty + comp_bonus - 5))))
    if score >= 78:
        grade, level = "Saudável", "good"
    elif score >= 60:
        grade, level = "Estável com Pontos de Atenção", "moderate"
    elif score >= 42:
        grade, level = "Atenção Crítica", "warning"
    else:
        grade, level = "Crítico — Intervenção Urgente", "critical"
    return {"score": score, "grade": grade, "level": level}


def classify_lifecycle_phase(artifact_name: str) -> str:
    """Classifica cada artefato nas 3 macro-fases da contratação (Lei 14.133/2021)."""
    low = (artifact_name or "").lower()

    # 3. Gestão e Fiscalização do Contrato (Execução Contratual / Formalização e Aditivos)
    if any(k in low for k in [
        "contrato ou ata", "contrato ou arp", "termo aditivo assinado",
        "inicialização do processo de prorrogação", "publicação de empenho",
    ]) or re.match(r"^empenho\b", low) or "empenho emitido" in low or "empenho (dispensa" in low:
        return "3. Gestão e Fiscalização do Contrato (Execução Contratual)"

    # 2. Seleção do Fornecedor (Fase Externa)
    if (
        "edital" in low and "minuta" not in low
    ) or any(k in low for k in [
        "dispensa eletrônica", "relatório da fase", "relatório de licitação",
        "regularidade do certame", "resultado do certame", "homologação",
        "resultado publicado", "publicação do resultado",
    ]):
        return "2. Seleção do Fornecedor (Fase Externa)"

    # 1. Planejamento da Contratação (Fase Interna)
    return "1. Planejamento da Contratação (Fase Interna)"


def _compute_three_phase_diagnosis(bottlenecks: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Agrupa todas as entregas do recorte nas 3 fases e aponta a etapa crítica e os atrasos de cada uma."""
    phase_order = [
        "1. Planejamento da Contratação (Fase Interna)",
        "2. Seleção do Fornecedor (Fase Externa)",
        "3. Gestão e Fiscalização do Contrato (Execução Contratual)",
    ]
    buckets: Dict[str, List[Dict[str, Any]]] = {p: [] for p in phase_order}

    for st in bottlenecks.get("by_stage", []):
        ph = classify_lifecycle_phase(st["artifact"])
        buckets[ph].append(st)

    result: List[Dict[str, Any]] = []
    for ph in phase_order:
        stages = buckets[ph]
        on_time = sum(s["on_time"] for s in stages)
        delayed = sum(s["delayed"] for s in stages)
        pending = sum(s["pending"] for s in stages)
        done = on_time + delayed
        delay_rate = round((delayed / done) * 100.0, 1) if done > 0 else 0.0
        weighted_delay_sum = sum(s["total_delay_days"] for s in stages)
        avg_delay = round(weighted_delay_sum / delayed, 1) if delayed > 0 else 0.0

        delayed_stages = sorted(
            [s for s in stages if s["delayed"] > 0],
            key=lambda s: (-s["bottleneck_score"], -s["delayed"], -s["avg_delay_days"]),
        )
        critical_stage = delayed_stages[0] if delayed_stages else None

        result.append({
            "phase": ph,
            "on_time": on_time,
            "delayed": delayed,
            "pending": pending,
            "completed_deliveries": done,
            "delay_rate_pct": delay_rate,
            "avg_delay_days": avg_delay,
            "is_most_critical": False,
            "critical_stage": {
                "code": critical_stage["code"],
                "artifact": critical_stage["artifact"],
                "responsible": critical_stage["responsible"],
                "delayed": critical_stage["delayed"],
                "delay_rate_pct": critical_stage["delay_rate_pct"],
                "avg_delay_days": critical_stage["avg_delay_days"],
                "p90_delay_days": critical_stage["p90_delay_days"],
            } if critical_stage else None,
            "delayed_stages": [
                {
                    "code": s["code"],
                    "artifact": s["artifact"],
                    "responsible": s["responsible"],
                    "on_time": s["on_time"],
                    "delayed": s["delayed"],
                    "delay_rate_pct": s["delay_rate_pct"],
                    "avg_delay_days": s["avg_delay_days"],
                    "pending": s["pending"],
                }
                for s in delayed_stages[:7]
            ],
        })

    # Marcar qual das 3 fases concentra o maior volume/gravidade de atrasos
    non_empty = [r for r in result if r["delayed"] > 0]
    if non_empty:
        worst = max(non_empty, key=lambda r: (r["delayed"], r["delay_rate_pct"]))
        worst["is_most_critical"] = True

    return result


def _generate_recommendations(
    kpis: Dict[str, Any],
    bottlenecks: Dict[str, Any],
    failures: Dict[str, Any],
    scope_filters: Dict[str, Optional[str]],
) -> List[Dict[str, Any]]:
    recs: List[Dict[str, Any]] = []

    top_stages = bottlenecks.get("top_bottlenecks", [])
    top_resps = bottlenecks.get("by_responsible", [])
    top_reasons = failures.get("by_reason", [])
    current_wip = bottlenecks.get("current_wip", [])

    # 1. Recomendação direcionada à principal etapa gargalo
    if top_stages:
        st = top_stages[0]
        art_low = st["artifact"].lower()
        if any(k in art_low for k in ["etp", "estudo técnico", "dod", "oficialização"]):
            action = (
                f"Implantar oficina pré-PCA e checklist obrigatório de admissibilidade para '{st['artifact']}' "
                f"com modelos padronizados por categoria, evitando devoluções sucessivas entre Demandante e área revisora."
            )
            kpi_target = f"Reduzir taxa de atraso nesta etapa de {st['delay_rate_pct']}% para <25% e atraso médio abaixo de 5 dias úteis."
        elif any(k in art_low for k in ["termo de referência", "projeto básico", " tr"]):
            action = (
                f"Criar biblioteca de Termos de Referência padrão e revisão colaborativa síncrona (reunião de saneamento de 30 min) "
                f"entre Demandante e {st['responsible']} antes da tramitação formal no SEI."
            )
            kpi_target = f"Diminuir retrabalho e ciclos de correção do TR, cortando o atraso médio atual de {st['avg_delay_days']} dias úteis pela metade."
        elif any(k in art_low for k in ["pesquisa de preço", "estimativa", "vantajosidade"]):
            action = (
                f"Automatizar consulta ao PNCP/Painel de Preços e permitir início paralelo da pesquisa preliminar assim que a 1ª versão do TR for submetida, "
                f"desafogando {st['responsible']}."
            )
            kpi_target = f"Reduzir tempo de resposta de pesquisa de preços em 35% (atual atraso médio: {st['avg_delay_days']} d.u.)."
        elif any(k in art_low for k in ["designação", "equipe", "autorização", "assinado", "homologação"]):
            action = (
                f"Estabelecer despacho em lote (rotina semanal fixa) e delegação de competência para despachos de baixo risco/valor "
                f"em '{st['artifact']}' sob responsabilidade de {st['responsible']}."
            )
            kpi_target = f"Zerar fila de aprovação superior a 3 dias úteis (hoje com {st['delayed']} entregas atrasadas)."
        elif any(k in art_low for k in ["parecer", "jurídic", "minuta", "edital"]):
            action = (
                f"Adotar minutas-padrão pré-aprovadas pela ASJUR com dispensa de análise repetitiva para objetos comuns (art. 53 §5º Lei 14.133/2021) "
                f"e triagem prévia de conformidade documental."
            )
            kpi_target = f"Encurtar ciclo jurídico em até 40% na etapa '{st['artifact']}'."
        else:
            action = (
                f"Realizar mutirão de desbloqueio e revisão de SLA na etapa '{st['artifact']}' ({st['responsible']}), "
                f"que concentra {st['delayed']} atrasos ({st['delay_rate_pct']}%) e média de {st['avg_delay_days']} dias úteis além do prazo."
            )
            kpi_target = f"Reduzir em 30% o tempo de permanência em '{st['artifact']}' no próximo trimestre."

        recs.append({
            "priority": "P1 - Imediato",
            "category": "Gargalo de Etapa",
            "title": f"Destravar etapa crítica: {st['artifact']}",
            "target_area": st["responsible"],
            "evidence": f"{st['delayed']} entregas atrasadas ({st['delay_rate_pct']}% de atraso) | Média de {st['avg_delay_days']} dias úteis de atraso.",
            "action": action,
            "expected_impact": kpi_target,
        })

    # 2. Recomendação sobre área responsável com maior carga de atrasos
    if top_resps:
        r0 = top_resps[0]
        r_second = top_resps[1] if len(top_resps) > 1 else None
        area_txt = r0["responsible"]
        if r_second and r0["responsible"] == "DEMANDANTE / REQUISITANTE":
            recs.append({
                "priority": "P1 - Imediato",
                "category": "Capacidade & Governança",
                "title": f"Apoio dirigido aos Demandantes e fila técnica em {r_second['responsible']}",
                "target_area": f"{area_txt} & {r_second['responsible']}",
                "evidence": (
                    f"Demandantes somam {r0['delayed']} entregas atrasadas ({r0['delay_rate_pct']}%) e "
                    f"{r_second['responsible']} concentra {r_second['delayed']} entregas atrasadas ({r_second['delay_rate_pct']}%)."
                ),
                "action": (
                    f"Instituir alertas automatizados D-5 e D-2 para os Demandantes com trilha de suporte técnico, "
                    f"combinado com balanceamento de carga (SLA escalonado por valor/prioridade) dentro de {r_second['responsible']}."
                ),
                "expected_impact": "Redução de 25% a 40% no acúmulo de entregas vencidas nas duas maiores frentes de atraso.",
            })
        else:
            recs.append({
                "priority": "P1 - Imediato",
                "category": "Capacidade Operacional",
                "title": f"Redistribuição de fila e SLA em {area_txt}",
                "target_area": area_txt,
                "evidence": f"{r0['delayed']} entregas com atraso ({r0['delay_rate_pct']}%), atraso médio de {r0['avg_delay_days']} dias úteis e {r0['pending']} entregas a fazer.",
                "action": (
                    f"Implementar fila priorizada por risco/prazo de vencimento de contrato vigente em {area_txt}, "
                    f"separando processos simples (fast-track) de contratações complexas."
                ),
                "expected_impact": "Aumento imediato na vazão mensal de entregas concluídas no prazo.",
            })

    # 3. Recomendação sobre contratações mal sucedidas e desperdício de esforço
    fail_sum = failures["summary"]
    if fail_sum["unsuccessful_total"] > 0:
        main_reason = top_reasons[0]["reason"] if top_reasons else "Interrupções diversas"
        recs.append({
            "priority": "P2 - Curto Prazo",
            "category": "Redução de Insucesso & Retrabalho",
            "title": f"Estancar perdas por '{main_reason}'",
            "target_area": "Governança do PCA / Unidades Demandantes",
            "evidence": (
                f"{fail_sum['unsuccessful_total']} contratações interrompidas/frustradas/suspensas "
                f"({fail_sum['unsuccessful_pct']}% do recorte), somando {_fmt_brl(fail_sum['value_unsuccessful_total'])} "
                f"e {fail_sum['wasted_deliveries_total']} entregas já executadas antes da paralisação."
            ),
            "action": (
                "Criar um 'Portão de Maturidade (Stage-Gate)' obrigatório antes da abertura do ETP: validar persistência da demanda, "
                "dependências externas (ex: licenças, órgãos externos, contratos predecessores) e reserva orçamentária prévia."
            ),
            "expected_impact": "Redução de até 50% no desperdício de horas técnicas em processos posteriormente interrompidos.",
        })

    # 4. Recomendação sobre WIP atual represado
    if current_wip and current_wip[0]["delayed_count"] > 0:
        w0 = current_wip[0]
        recs.append({
            "priority": "P2 - Curto Prazo",
            "category": "Desbloqueio da Fila Atual (WIP)",
            "title": f"Força-tarefa na fila parada em '{w0['stage']}'",
            "target_area": w0["responsible"],
            "evidence": (
                f"{w0['count']} processos ativos aguardam esta etapa ({w0['delayed_count']} já atrasados), "
                f"represando {_fmt_brl(w0['value'])} em contratações."
            ),
            "action": (
                f"Realizar reunião quinzenal de destravamento (war room) focada nos {w0['delayed_count']} processos atrasados "
                f"em '{w0['stage']}', definindo prazo de saneamento ou decisão formal de reprogramação."
            ),
            "expected_impact": f"Liberação imediata de {_fmt_brl(w0['value'])} no funil de contratações.",
        })

    # 5. Recomendação sobre Lead Time / Planejamento Antecipado
    avg_lt = kpis.get("avg_lead_time_completed_days")
    if avg_lt and avg_lt > 150:
        recs.append({
            "priority": "P3 - Estruturante",
            "category": "Previsibilidade & Cronograma",
            "title": "Calibrar cronogramas com base no Tempo Médio Real de Contratação",
            "target_area": "SAD / Planejamento de Contratações",
            "evidence": (
                f"O tempo médio real das contratações concluídas é de {avg_lt} dias corridos "
                f"(mediana: {kpis.get('median_lead_time_completed_days')} dias), frequentemente superior ao prazo teórico."
            ),
            "action": (
                "Utilizar o Simulador de Prazos com 'Margem Realista' no início do ciclo do PCA, disparando a inicialização "
                "de renovações/substituições com antecedência mínima de 9 a 11 meses antes do vencimento contratual."
            ),
            "expected_impact": "Eliminação de contratações emergenciais e redução de aditivos emergenciais por vencimento de prazo.",
        })

    return recs


def generate_rule_based_diagnosis(
    filtered_contracts: List[Dict[str, Any]],
    all_contracts: List[Dict[str, Any]],
    store: ContractStore,
    filters: Dict[str, Optional[str]],
) -> Dict[str, Any]:
    scope_label = _build_scope_label(filters)
    overview = compute_overview(filtered_contracts)
    bottlenecks = compute_bottlenecks(filtered_contracts, store)
    failures = compute_failures_and_risks(filtered_contracts)
    kpis = overview["kpis"]
    health = _compute_health_score(kpis, failures)

    # Comparativo vs Média Global (quando há algum filtro aplicado)
    is_filtered = len(filtered_contracts) < len(all_contracts)
    benchmark = None
    if is_filtered and len(all_contracts) > 0 and len(filtered_contracts) > 0:
        global_ov = compute_overview(all_contracts)
        gk = global_ov["kpis"]
        benchmark = {
            "scope_delayed_pct": kpis["delayed_pct"],
            "global_delayed_pct": gk["delayed_pct"],
            "delta_delayed_pp": round(kpis["delayed_pct"] - gk["delayed_pct"], 1),
            "scope_failed_pct": kpis["failed_pct"],
            "global_failed_pct": gk["failed_pct"],
            "delta_failed_pp": round(kpis["failed_pct"] - gk["failed_pct"], 1),
            "scope_completed_pct": kpis["completed_pct"],
            "global_completed_pct": gk["completed_pct"],
            "delta_completed_pp": round(kpis["completed_pct"] - gk["completed_pct"], 1),
            "scope_avg_lt": kpis["avg_lead_time_completed_days"],
            "global_avg_lt": gk["avg_lead_time_completed_days"],
        }

    # Evidências chave estruturadas
    key_findings: List[Dict[str, Any]] = []
    if kpis["total_contracts"] == 0:
        return {
            "scope_label": scope_label,
            "mode": "analytical",
            "health": health,
            "executive_summary": "Nenhuma contratação encontrada para os filtros selecionados. Ajuste os filtros na barra lateral para gerar o diagnóstico.",
            "benchmark": None,
            "key_findings": [],
            "recommendations": [],
            "critical_cases": [],
            "llm_narrative": None,
        }

    # Finding 1: Atraso geral
    key_findings.append({
        "severity": "critical" if kpis["delayed_pct"] >= 40 else ("warning" if kpis["delayed_pct"] >= 25 else "info"),
        "title": "Pressão de Prazos no Portfólio",
        "detail": (
            f"{kpis['delayed_count']} de {kpis['total_contracts']} contratações ({kpis['delayed_pct']}%) estão atrasadas, "
            f"representando {_fmt_brl(kpis['delayed_value'])} em valor estimado. "
            f"No nível de entregas intermediárias, {kpis['delivery_delay_rate_pct']}% das entregas concluídas ocorreram fora do prazo "
            f"(atraso médio de {kpis['avg_stage_delay_bdays']} dias úteis por entrega atrasada)."
        ),
    })

    # Finding 2: Maior etapa gargalo e macro-fase
    if bottlenecks["top_bottlenecks"]:
        top3 = bottlenecks["top_bottlenecks"][:3]
        st_desc = "; ".join(
            f"{s['artifact']} ({s['responsible']}: {s['delayed']} atrasos / {s['delay_rate_pct']}% / média {s['avg_delay_days']} d.u.)"
            for s in top3
        )
        worst_phase = max(bottlenecks["by_phase"], key=lambda p: p["delayed"], default=None)
        phase_note = (
            f" A macro-fase mais crítica é '{worst_phase['phase']}', concentrando {worst_phase['delayed']} entregas com atraso ({worst_phase['delay_rate_pct']}%)."
            if worst_phase else ""
        )
        key_findings.append({
            "severity": "critical",
            "title": "Principais Gargalos por Etapa e Responsável",
            "detail": f"Os 3 maiores pontos de estrangulamento identificados são: {st_desc}.{phase_note}",
        })

    # Finding 3: Insucessos e desperdício
    fsum = failures["summary"]
    if fsum["unsuccessful_total"] > 0:
        top_r = failures["by_reason"][:2]
        r_txt = ", ".join(f"'{r['reason']}' ({r['count']} casos)" for r in top_r)
        key_findings.append({
            "severity": "warning" if fsum["unsuccessful_pct"] < 20 else "critical",
            "title": "Contratações Mal Sucedidas e Desperdício de Esforço",
            "detail": (
                f"{fsum['failed_count']} contratações foram Interrompidas/Frustradas/Desertas e {fsum['suspended_count']} estão Suspensas "
                f"({fsum['unsuccessful_pct']}% do total, {_fmt_brl(fsum['value_unsuccessful_total'])}). "
                f"Causas predominantes: {r_txt}. Foram executadas {fsum['wasted_deliveries_total']} entregas intermediárias "
                f"(média de {fsum['avg_deliveries_before_stop']} etapas/processo) antes da paralisação."
            ),
        })

    # Finding 4: Lead Time
    if kpis["avg_lead_time_completed_days"]:
        lt_mods = [m for m in bottlenecks["lead_time_by_modalidade"] if m["avg_days_completed"]]
        slowest_mod = lt_mods[0] if lt_mods else None
        mod_txt = (
            f" A modalidade mais longa é '{slowest_mod['name']}' com média de {slowest_mod['avg_days_completed']} dias corridos"
            + (f" (vs ~{slowest_mod['normative_calendar_est']} dias estimados no rito padrão)." if slowest_mod.get("normative_calendar_est") else ".")
            if slowest_mod else ""
        )
        key_findings.append({
            "severity": "info",
            "title": "Tempo Médio de Contratação (Lead Time Real)",
            "detail": (
                f"As contratações concluídas levaram em média {kpis['avg_lead_time_completed_days']} dias corridos "
                f"(mediana: {kpis['median_lead_time_completed_days']} dias).{mod_txt}"
            ),
        })

    # Casos críticos emblemáticos (atrasados de maior valor ou risco crítico com observações)
    critical_cases = sorted(
        [
            c for c in filtered_contracts
            if c["cumprimento"] == "Atrasada" or c["status"] in ("Interrompida", "Frustrada", "Suspensa")
        ],
        key=lambda c: (0 if c["nivel_risco"] == "Crítico" else 1, -c["valor_anual"]),
    )[:6]

    critical_cases_out = [
        {
            "uid": c["uid"],
            "sei": c["sei"],
            "demandante": c["demandante"],
            "modalidade": c["modalidade"],
            "titulo": c["titulo"],
            "valor_anual": c["valor_anual"],
            "status": c["status"],
            "cumprimento": c["cumprimento"],
            "proxima_entrega": c["proxima_entrega"],
            "responsavel_atual": c["responsavel_atual"],
            "obs_snippet": (c["observacoes"][:260] + "...") if len(c["observacoes"]) > 260 else c["observacoes"],
        }
        for c in critical_cases
    ]

    # Resumo Executivo narrativo
    bench_sentence = ""
    if benchmark:
        if benchmark["delta_delayed_pp"] > 3:
            bench_sentence = (
                f" Em comparação à média geral do órgão ({benchmark['global_delayed_pct']}%), "
                f"este recorte apresenta atraso {benchmark['delta_delayed_pp']} p.p. acima da média, exigindo atenção prioritária."
            )
        elif benchmark["delta_delayed_pp"] < -3:
            bench_sentence = (
                f" Em comparação à média geral do órgão ({benchmark['global_delayed_pct']}%), "
                f"este recorte performa {abs(benchmark['delta_delayed_pp'])} p.p. melhor em cumprimento de prazos."
            )
        else:
            bench_sentence = f" O índice de atraso está alinhado à média geral do órgão ({benchmark['global_delayed_pct']}%)."

    top_stage_name = bottlenecks["top_bottlenecks"][0]["artifact"] if bottlenecks["top_bottlenecks"] else "etapas iniciais de planejamento"
    top_resp_name = bottlenecks["by_responsible"][0]["responsible"] if bottlenecks["by_responsible"] else "Demandante"

    executive_summary = (
        f"No recorte [{scope_label}], foram analisadas {kpis['total_contracts']} contratações totalizando {_fmt_brl(kpis['total_value'])}. "
        f"A taxa de conclusão está em {kpis['completed_pct']}% ({kpis['completed_count']} processos), enquanto {kpis['delayed_pct']}% ({kpis['delayed_count']}) "
        f"encontram-se atrasadas e {fsum['unsuccessful_pct']}% ({fsum['unsuccessful_total']}) foram interrompidas, frustradas ou suspensas. "
        f"O diagnóstico evidencia que o principal ponto de gargalo operacional ocorre em '{top_stage_name}' e concentra maior volume de atrasos sob responsabilidade de '{top_resp_name}'."
        f"{bench_sentence}"
    )

    recommendations = _generate_recommendations(kpis, bottlenecks, failures, filters)
    lifecycle_phases = _compute_three_phase_diagnosis(bottlenecks)

    return {
        "scope_label": scope_label,
        "mode": "analytical",
        "health": health,
        "executive_summary": executive_summary,
        "benchmark": benchmark,
        "lifecycle_phases": lifecycle_phases,
        "key_findings": key_findings,
        "recommendations": recommendations,
        "critical_cases": critical_cases_out,
        "llm_narrative": None,
        "snapshot": {
            "kpis": kpis,
            "lifecycle_phases": [
                {
                    "phase": p["phase"],
                    "delayed": p["delayed"],
                    "delay_rate_pct": p["delay_rate_pct"],
                    "avg_delay_days": p["avg_delay_days"],
                    "critical_stage": p["critical_stage"],
                }
                for p in lifecycle_phases
            ],
            "top_bottlenecks": bottlenecks["top_bottlenecks"][:6],
            "top_responsibles": bottlenecks["by_responsible"][:6],
            "top_reasons": failures["by_reason"][:5],
            "current_wip": bottlenecks["current_wip"][:5],
        },
    }


def _score_gemini_model(model_name: str) -> Tuple[int, int, int, int, int]:
    """
    Ordena modelos Gemini descobertos dinamicamente priorizando:
    1. Modelos estáveis antes de preview/experimental
    2. Versões mais recentes (ex: 3.5 > 3.0 > 2.5)
    3. Variantes flash-lite / flash (ideais para tier gratuito e baixa latência) antes de pro
    """
    low = model_name.lower()
    m_ver = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
    major = int(m_ver.group(1)) if m_ver else 0
    minor = int(m_ver.group(2)) if (m_ver and m_ver.group(2)) else 0

    is_stable = 0 if any(tag in low for tag in ("preview", "exp", "-001", "latest")) else 1
    if "flash-lite" in low:
        tier = 3
    elif "flash" in low:
        tier = 2
    elif "pro" in low:
        tier = 1
    else:
        tier = 0

    is_alias = 1 if ("latest" in low or not re.search(r"-\d{3,}", low)) else 0
    return (is_stable, major, minor, tier, is_alias)


def _discover_gemini_models(client: Any) -> List[str]:
    """Consulta a API Gemini para descobrir os modelos livres/compatíveis disponíveis no momento."""
    excluded = (
        "embedding", "imagen", "veo", "tts", "audio", "robotics",
        "computer-use", "aqa", "bisect", "learnlm", "deep-research",
        "native-audio", "live", "image",
    )
    candidates: List[str] = []
    try:
        for m in client.models.list():
            name = getattr(m, "name", "") or ""
            low = name.lower()
            if "gemini" not in low:
                continue
            if any(bad in low for bad in excluded):
                continue
            actions = [str(a).lower() for a in (getattr(m, "supported_actions", None) or [])]
            if actions and not any("generatecontent" in a or "generate_content" in a for a in actions):
                continue
            clean_name = name.removeprefix("models/")
            if clean_name not in candidates:
                candidates.append(clean_name)
    except Exception:
        pass

    if candidates:
        candidates.sort(key=_score_gemini_model, reverse=True)
        return candidates

    return ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]


def run_gemini_enrichment(
    base_diag: Dict[str, Any],
    api_key: Optional[str] = None,
    user_question: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Descobre dinamicamente o modelo Gemini disponível para a chave informada e gera a análise.
    Retorna (texto_resposta, erro_ou_none, modelo_utilizado).
    """
    key = (api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        return None, None, None

    try:
        from google import genai
        client = genai.Client(api_key=key)

        compact_payload = {
            "recorte": base_diag["scope_label"],
            "saude": base_diag["health"],
            "benchmark_vs_orgao": base_diag["benchmark"],
            "kpis": base_diag["snapshot"]["kpis"],
            "top_gargalos_etapas": base_diag["snapshot"]["top_bottlenecks"],
            "top_responsaveis_atraso": base_diag["snapshot"]["top_responsibles"],
            "principais_motivos_insucesso": base_diag["snapshot"]["top_reasons"],
            "fila_atual_travada": base_diag["snapshot"]["current_wip"],
            "casos_criticos_com_historico_sei": base_diag["critical_cases"],
        }

        if user_question:
            prompt = (
                "Você é um Especialista Sênior em Gestão de Contratações Públicas (Lei 14.133/2021) e Engenharia de Processos do TSE.\n"
                "Responda à pergunta do gestor de forma objetiva, baseada ESTRITAMENTE nos dados reais abaixo (em Português do Brasil, Markdown limpo com bullets e números exatos).\n"
                f"PERGUNTA DO USUÁRIO: {user_question}\n\n"
                f"DADOS DO RECORTE FILTRADO:\n{json.dumps(compact_payload, ensure_ascii=False)}"
            )
        else:
            prompt = (
                "Você é um Consultor Executivo Especialista em Contratações Públicas (Lei 14.133/2021) e Otimização de Processos do TSE.\n"
                "Com base nos dados reais abaixo (incluindo gargalos por etapa, responsáveis, causas de interrupção e trechos reais do histórico SEI), "
                "elabore um **Parecer Diagnóstico Executivo** conciso e de alto impacto em Português do Brasil (Markdown estruturado) contendo:\n"
                "1. **Leitura Estratégica do Cenário** (o que os números realmente revelam)\n"
                "2. **Diagnóstico dos Gargalos e Causa-Raiz dos Atrasos** (correlacionando etapas, responsáveis e ocorrências SEI)\n"
                "3. **Padrões de Contratações Mal Sucedidas / Retrabalho** (onde o esforço está sendo perdido)\n"
                "4. **3 Alavancas Práticas de Melhoria Imediata** (ações específicas com ganho esperado)\n\n"
                f"DADOS REAIS:\n{json.dumps(compact_payload, ensure_ascii=False)}"
            )

        models_to_try = _discover_gemini_models(client)
        errors: List[str] = []
        transient_candidates: List[str] = []

        for model_name in models_to_try[:10]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                )
                if getattr(response, "text", None):
                    return response.text, None, model_name
            except Exception as model_exc:
                err_str = str(model_exc)
                errors.append(f"[{model_name}] {err_str[:160]}")
                if "503" in err_str or "UNAVAILABLE" in err_str:
                    transient_candidates.append(model_name)
                continue

        # Se houve 503 temporário, faz 1 retry breve nos modelos com indisponibilidade momentânea
        if transient_candidates:
            time.sleep(1.5)
            for model_name in transient_candidates[:2]:
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                    )
                    if getattr(response, "text", None):
                        return response.text, None, model_name
                except Exception as retry_exc:
                    errors.append(f"[{model_name} retry] {str(retry_exc)[:160]}")

        summary_err = " | ".join(errors[-3:]) if errors else "Nenhum modelo Gemini disponível respondeu para esta chave."
        return None, summary_err, None
    except Exception as exc:
        return None, str(exc), None


def answer_local_chat(
    question: str,
    filtered_contracts: List[Dict[str, Any]],
    all_contracts: List[Dict[str, Any]],
    store: ContractStore,
    filters: Dict[str, Optional[str]],
) -> str:
    """Assistente analítico local inteligente quando não há chave Gemini configurada."""
    q = question.lower()
    diag = generate_rule_based_diagnosis(filtered_contracts, all_contracts, store, filters)
    ov = compute_overview(filtered_contracts)
    bn = compute_bottlenecks(filtered_contracts, store)
    fl = compute_failures_and_risks(filtered_contracts)
    kpis = ov["kpis"]

    if kpis["total_contracts"] == 0:
        return "Não há contratações no filtro atual. Limpe ou ajuste os filtros na barra lateral para consultar."

    # Perguntas sobre gargalos / etapas / atrasos
    if any(k in q for k in ["gargalo", "atras", "trava", "demora", "etapa", "onde", "lento"]):
        top_st = bn["top_bottlenecks"][:5]
        top_r = bn["by_responsible"][:4]
        lines = [
            f"### Diagnóstico de Atrasos e Gargalos ({diag['scope_label']})",
            f"- **Contratações atrasadas:** {kpis['delayed_count']} de {kpis['total_contracts']} (**{kpis['delayed_pct']}%**), totalizando **{_fmt_brl(kpis['delayed_value'])}**.",
            f"- **Taxa de atraso por entrega:** **{kpis['delivery_delay_rate_pct']}%** (atraso médio de **{kpis['avg_stage_delay_bdays']} dias úteis**).",
            "",
            "**Top 5 Etapas mais Críticas:**",
        ]
        for i, s in enumerate(top_st, 1):
            lines.append(
                f"{i}. **{s['artifact']}** (*{s['responsible']}*): {s['delayed']} atrasos ({s['delay_rate_pct']}%), média de **{s['avg_delay_days']} d.u.** de atraso."
            )
        lines.append("\n**Áreas Responsáveis com maior volume de atrasos:**")
        for r in top_r:
            lines.append(f"- **{r['responsible']}**: {r['delayed']} entregas atrasadas ({r['delay_rate_pct']}%) | {r['pending']} entregas pendentes.")
        return "\n".join(lines)

    # Perguntas sobre mal sucedidas / interrompidas / frustradas / suspensas
    if any(k in q for k in ["frustr", "interromp", "mal suced", "insucess", "cancel", "suspen", "falh", "desist", "motivo"]):
        fs = fl["summary"]
        lines = [
            f"### Contratações Mal Sucedidas e Suspensas ({diag['scope_label']})",
            f"- **Total:** {fs['unsuccessful_total']} processos (**{fs['unsuccessful_pct']}%**), sendo {fs['failed_count']} Interrompidas/Frustradas e {fs['suspended_count']} Suspensas.",
            f"- **Valor impactado:** **{_fmt_brl(fs['value_unsuccessful_total'])}** | **Entregas desperdiçadas antes da parada:** {fs['wasted_deliveries_total']}.",
            "",
            "**Principais Causas-Raiz (mineradas das observações SEI):**",
        ]
        for r in fl["by_reason"][:5]:
            lines.append(f"- **{r['reason']}**: {r['count']} casos ({r['pct']}%) — {_fmt_brl(r['value'])}")
        if fl["by_demandante"]:
            lines.append("\n**Demandantes com mais ocorrências:**")
            for d in fl["by_demandante"][:4]:
                lines.append(f"- **{d['name']}**: {d['unsuccessful_total']} de {d['total']} ({d['unsuccessful_rate_pct']}%)")
        return "\n".join(lines)

    # Perguntas sobre tempo médio / lead time / prazo
    if any(k in q for k in ["tempo", "médio", "medio", "dura", "lead", "dias", "prazo"]):
        lines = [
            f"### Tempo Médio de Contratação ({diag['scope_label']})",
            f"- **Tempo médio (concluídas):** **{kpis['avg_lead_time_completed_days'] or 'N/D'} dias corridos** (mediana: **{kpis['median_lead_time_completed_days'] or 'N/D'} dias**).",
            "",
            "**Tempo Médio por Modalidade (Real vs Normativo estimado):**",
        ]
        for m in bn["lead_time_by_modalidade"][:6]:
            if m["avg_days_completed"]:
                norm_str = f" (normativo ~{m['normative_calendar_est']} dias)" if m.get("normative_calendar_est") else ""
                lines.append(f"- **{m['name']}**: **{m['avg_days_completed']} dias** (mediana {m['median_days_completed']}d, amostra={m['completed_sample']}){norm_str}")
        return "\n".join(lines)

    # Perguntas sobre demandantes / unidades
    if any(k in q for k in ["demandante", "unidade", "setor", "área", "area", "quem"]):
        lines = [
            f"### Ranking por Demandante ({diag['scope_label']})",
            "",
        ]
        for d in ov["by_demandante"][:8]:
            lines.append(
                f"- **{d['name']}**: {d['count']} contratações ({_fmt_brl(d['value'])}) | "
                f"Atrasadas: **{d['delayed_count']} ({d['delayed_pct']}%)** | Insucessos: {d['failed_count']} | Concluídas: {d['completed_count']}"
            )
        return "\n".join(lines)

    # Perguntas sobre melhorias / sugestões / plano de ação
    if any(k in q for k in ["melhor", "sugest", "recomenda", "ação", "acao", "resolver", "otimiz", "plano"]):
        lines = [f"### Recomendações Priorizadas ({diag['scope_label']})", ""]
        for rec in diag["recommendations"]:
            lines.append(f"- **[{rec['priority']}] {rec['title']}** (*{rec['target_area']}*): {rec['action']} *Impacto:* {rec['expected_impact']}")
        return "\n".join(lines)

    # Resposta geral executiva
    lines = [
        f"### Panorama Diagnóstico ({diag['scope_label']})",
        f"**Índice de Saúde:** {diag['health']['score']}/100 ({diag['health']['grade']})",
        "",
        diag["executive_summary"],
        "",
        "**Principais Achados:**",
    ]
    for f in diag["key_findings"]:
        lines.append(f"- **{f['title']}:** {f['detail']}")
    lines.append("\n*Dica: pergunte sobre 'gargalos', 'mal sucedidas', 'tempo médio', 'demandantes' ou 'melhorias', ou informe sua chave Gemini API para análises generativas livres.*")
    return "\n".join(lines)
