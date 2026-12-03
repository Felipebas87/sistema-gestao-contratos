"""
ETL e normalização das planilhas de gestão de contratos (PGC 2024 e Cronograma Integrado PCA 2026).
Suporta carregamento automático da pasta data/ e importação de novas planilhas .xlsx.
"""
from __future__ import annotations

import os
import re
import warnings
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")


# Mapeamento de macro-fases para agrupar os artefatos/entregas na visão de documentação e gargalos
def classify_macro_phase(artifact_name: str, delivery_order: int = 0) -> str:
    low = (artifact_name or "").lower()
    if any(k in low for k in ["inicializa", "dod", "oficializa", "equipe de planejamento", "etp", "estudo técnico"]):
        return "1. Planejamento & ETP"
    if any(k in low for k in ["termo de referência", " tr", "tr ", "projeto básico", "pesquisa de preço", "vantajosidade", "manifestação do fiscal", "manifestação da empresa"]):
        return "2. Termo de Referência & Preços"
    if any(k in low for k in ["orçament", "estimativa", "autorização de despesa", "empenho", "pré-empenho", "irp", "intenção de registro"]):
        return "3. Orçamento & Autorização"
    if any(k in low for k in ["minuta", "parecer", "jurídic", "asjur", "considerações jurídicas", "dispensa eletrônica"]):
        return "4. Jurídico & Minutas"
    if any(k in low for k in ["edital", "certame", "licitação", "lances", "aceitação", "homologação", "resultado"]):
        return "5. Licitação & Certame"
    if any(k in low for k in ["contrato", "ata de registro", "arp", "termo aditivo", "publicação de empenho", "assinad"]):
        return "6. Formalização & Publicação"
    if delivery_order <= 7:
        return "1. Planejamento & ETP"
    if delivery_order <= 18:
        return "2. Termo de Referência & Preços"
    if delivery_order <= 24:
        return "4. Jurídico & Minutas"
    if delivery_order <= 33:
        return "5. Licitação & Certame"
    return "6. Formalização & Publicação"


def parse_currency(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        return float(val) if val == val else 0.0  # NaN guard
    s = str(val).strip()
    if not s or s.startswith("#"):
        return 0.0
    # Ex: "R$ 18.130,00" ou "1626198.79"
    s = re.sub(r"[R$\s]", "", s)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_date(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    if not s or s.startswith("#"):
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).replace("\xa0", " ").strip()
    if s.startswith("#") and s.endswith("!"):
        return ""
    return s


def normalize_modality(mod: str) -> str:
    s = clean_str(mod)
    if not s:
        return "Não informada"
    low = s.lower()
    if "pregão" in low and "srp" in low:
        return "Pregão eletrônico (SRP)"
    if "pregão" in low:
        return "Pregão eletrônico (padrão)"
    if "dispensa" in low and "contrato" in low:
        return "Dispensa (com contrato)"
    if "dispensa" in low and ("ne" in low or "empenho" in low):
        return "Dispensa (apenas por NE)"
    if "inexigibilidade" in low:
        return "Inexigibilidade"
    if "prorrogação" in low:
        return "Prorrogação de contrato"
    if "concorrência" in low:
        return "Concorrência"
    if "outra" in low:
        return "Outra"
    return s


def normalize_status(status: str) -> str:
    s = clean_str(status)
    if not s:
        return "Não informado"
    low = s.lower()
    if "conclu" in low or "finaliz" in low:
        return "Concluída"
    if "andamento" in low:
        return "Em andamento"
    if "interromp" in low:
        return "Interrompida"
    if "suspen" in low:
        return "Suspensa"
    if "frustra" in low:
        return "Frustrada"
    if "deserta" in low:
        return "Deserta"
    if "iniciar" in low:
        return "A iniciar"
    return s


def normalize_compliance(cump: str, status: str) -> str:
    s = clean_str(cump)
    low = s.lower()
    if "atrasad" in low:
        return "Atrasada"
    if "em dia" in low or "no prazo" in low:
        return "Em dia"
    if "finaliz" in low or "conclu" in low:
        return "Finalizada"
    if "interromp" in low:
        return "Interrompida"
    if "frustra" in low:
        return "Frustrada"
    if "deserta" in low:
        return "Deserta"
    if "fluxo alt" in low:
        return "Não se aplica (fluxo alt.)"
    if "modalidade" in low or "não se aplica" in low:
        if status in ("Interrompida", "Frustrada", "Deserta"):
            return status
        return "Não se aplica"
    if "preencher" in low or not s:
        if status == "Concluída":
            return "Finalizada"
        if status in ("Interrompida", "Frustrada", "Deserta"):
            return status
        return "Sem prazo definido"
    return s


def normalize_responsible(resp: str) -> str:
    s = clean_str(resp)
    if not s or len(s) < 2:
        return "Não definido"
    low = s.lower()
    if low in ("demandante", "requisitante"):
        return "DEMANDANTE / REQUISITANTE"
    s = s.replace("SAD / ", "").replace("SAD/", "").strip()
    s = re.sub(r"\s+", " ", s)
    if len(s) < 2:
        return "Não definido"
    return s.upper() if len(s) <= 10 else s


def parse_modality_order_2024(order_str: str) -> List[int]:
    """Converte strings como '1 a 17; 19 a 24; 35 a 37' em lista de IDs."""
    if not order_str or "sem ordem" in order_str.lower():
        return []
    result: List[int] = []
    # Remove parenthetical notes like "(entrega 29 = 54 dias)"
    cleaned = re.sub(r"\([^)]*\)", "", order_str)
    for part in cleaned.split(";"):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d+)\s+a\s+(\d+)$", part, re.IGNORECASE)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            result.extend(range(a, b + 1))
        elif part.isdigit():
            result.append(int(part))
    return result


def load_pgc_2024(filepath: Path, plan_label: str = "PGC 2024") -> Dict[str, Any]:
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)

    # 1. Metadados de entregas e modalidades da aba MODALIDADES / CONFIGURAÇÕES
    stage_catalog: Dict[int, Dict[str, Any]] = {}
    modality_flows: Dict[str, List[Dict[str, Any]]] = {}
    raw_modality_orders: Dict[str, List[int]] = {}

    if "MODALIDADES" in wb.sheetnames:
        ws_mod = wb["MODALIDADES"]
        for row in ws_mod.iter_rows(min_row=2, values_only=True):
            mod_name = clean_str(row[0]) if len(row) > 0 else ""
            order_str = clean_str(row[1]) if len(row) > 1 else ""
            if mod_name:
                raw_modality_orders[normalize_modality(mod_name)] = parse_modality_order_2024(order_str)
            if len(row) >= 8 and isinstance(row[3], (int, float)):
                eid = int(row[3])
                prod = clean_str(row[4])
                resp = normalize_responsible(clean_str(row[5]))
                dest = clean_str(row[6])
                days = int(row[7]) if isinstance(row[7], (int, float)) else 0
                stage_catalog[eid] = {
                    "id": eid,
                    "code": f"E{eid}",
                    "artifact": prod,
                    "responsible": resp,
                    "recipient": dest,
                    "standard_days": days,
                    "macro_phase": classify_macro_phase(prod, eid),
                }

    for mod_norm, id_list in raw_modality_orders.items():
        steps = []
        cum_days = 0
        for seq_idx, eid in enumerate(id_list, start=1):
            st = stage_catalog.get(eid)
            if st:
                d = 54 if (mod_norm == "Concorrência" and eid == 29) else st["standard_days"]
                cum_days += d
                steps.append({
                    **st,
                    "sequence": seq_idx,
                    "standard_days": d,
                    "cumulative_days": cum_days,
                })
        if steps:
            modality_flows[mod_norm] = steps

    # 2. Feriados da aba CONFIGURAÇÕES
    holidays: List[str] = []
    if "CONFIGURAÇÕES" in wb.sheetnames:
        ws_cfg = wb["CONFIGURAÇÕES"]
        for row in ws_cfg.iter_rows(min_row=2, values_only=True):
            if len(row) > 12 and row[12] is not None:
                dt = parse_date(row[12])
                if dt:
                    holidays.append(dt)

    # 3. Contratações da aba CONTRATAÇÕES
    ws = wb["CONTRATAÇÕES"]
    last_updated = None
    first_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if first_row and len(first_row) > 1:
        last_updated = parse_date(first_row[1])

    contracts: List[Dict[str, Any]] = []
    for row_idx, r in enumerate(ws.iter_rows(min_row=7, values_only=True), start=7):
        if len(r) < 18:
            continue
        sei = clean_str(r[0])
        objeto = clean_str(r[4])
        if not sei and not objeto:
            continue

        demandante = clean_str(r[1]) or "Não informado"
        modalidade_raw = clean_str(r[2])
        modalidade = normalize_modality(modalidade_raw)
        categoria = clean_str(r[3]) or "Não informada"
        valor = parse_currency(r[5])
        codigo_pca = clean_str(r[6])
        contrato_ant = clean_str(r[7])
        prazo_conclusao = parse_date(r[8])
        observacoes = clean_str(r[9])
        fluxo = clean_str(r[10]) or "Fluxo padrão"
        status = normalize_status(clean_str(r[11]))
        motivo = clean_str(r[12])
        nivel_risco = clean_str(r[13])
        prioridade = clean_str(r[14])
        evolucao_raw = r[15]
        evolucao = 0.0
        if isinstance(evolucao_raw, (int, float)) and evolucao_raw == evolucao_raw:
            evolucao = round(float(evolucao_raw) * 100.0, 1) if evolucao_raw <= 1.0 else round(float(evolucao_raw), 1)
        proxima_entrega_raw = clean_str(r[16])
        cumprimento = normalize_compliance(clean_str(r[17]), status)

        # Extrair entregas E1..E37 (colunas 19..166 -> índice 18..165, 4 colunas por entrega)
        deliveries: List[Dict[str, Any]] = []
        applicable_ids = set(raw_modality_orders.get(modalidade, []))
        for eid in range(1, 38):
            base = 18 + (eid - 1) * 4
            if base + 3 >= len(r):
                break
            plan_dt = parse_date(r[base])
            real_dt = parse_date(r[base + 1])
            cump_val = r[base + 2]
            cump_tot = r[base + 3]

            # Ignorar entregas que não se aplicam à modalidade (a menos que tenham data realizada)
            if isinstance(r[base], str) and "não se aplica" in r[base].lower() and not real_dt:
                continue
            if not plan_dt and not real_dt and applicable_ids and eid not in applicable_ids:
                continue

            cump_days: Optional[int] = None
            if isinstance(cump_val, (int, float)) and not isinstance(cump_val, bool):
                iv = int(round(cump_val))
                if abs(iv) <= 750:
                    cump_days = iv

            total_days_var: Optional[int] = None
            if isinstance(cump_tot, (int, float)) and not isinstance(cump_tot, bool):
                tv = int(round(cump_tot))
                if abs(tv) <= 1200:
                    total_days_var = tv

            st_meta = stage_catalog.get(eid, {})
            artifact = st_meta.get("artifact", f"Entrega {eid}")
            resp = st_meta.get("responsible", "Não definido")
            std_days = st_meta.get("standard_days", 0)

            if real_dt:
                d_status = "on_time" if (cump_days is None or cump_days >= 0) else "delayed"
            else:
                d_status = "pending"

            deliveries.append({
                "id": eid,
                "code": f"E{eid}",
                "artifact": artifact,
                "responsible": resp,
                "macro_phase": classify_macro_phase(artifact, eid),
                "standard_days": std_days,
                "planned_date": plan_dt,
                "actual_date": real_dt,
                "compliance_days": cump_days,
                "cumulative_variance_days": total_days_var,
                "status": d_status,
                "note": "",
            })

        # Resolver nome legível e responsável da próxima entrega
        next_artifact = proxima_entrega_raw
        next_responsible = ""
        m_next = re.search(r"(\d+)", proxima_entrega_raw)
        if m_next:
            nid = int(m_next.group(1))
            if nid in stage_catalog:
                next_artifact = f"E{nid} - {stage_catalog[nid]['artifact']}"
                next_responsible = stage_catalog[nid]["responsible"]
        elif status == "Concluída":
            next_artifact = "Concluída"
            next_responsible = "-"

        # Calcular lead time real (dias corridos entre primeira e última entrega realizada)
        real_dates = [d["actual_date"] for d in deliveries if d["actual_date"]]
        lead_time_days: Optional[int] = None
        if len(real_dates) >= 2:
            d_min = date.fromisoformat(min(real_dates))
            d_max = date.fromisoformat(max(real_dates))
            diff = (d_max - d_min).days
            if 0 <= diff <= 2500:
                lead_time_days = diff

        # Calcular progresso se evolução não veio numérica
        total_applicable = len(deliveries)
        done_count = sum(1 for d in deliveries if d["actual_date"])
        if evolucao == 0.0 and total_applicable > 0 and done_count > 0:
            evolucao = round((done_count / total_applicable) * 100.0, 1)
        if status == "Concluída":
            evolucao = 100.0

        # Ano/Mês prazo conclusão
        deadline_ym = prazo_conclusao[:7] if prazo_conclusao else "Sem prazo"

        contracts.append({
            "uid": f"PGC2024-{row_idx}",
            "plan": plan_label,
            "sei": sei or f"S/N-{row_idx}",
            "code": codigo_pca or f"PGC24-{row_idx}",
            "demandante": demandante,
            "demandante_full": demandante,
            "sub_unit": "",
            "modalidade": modalidade,
            "categoria": categoria,
            "titulo": objeto[:90] + ("..." if len(objeto) > 90 else ""),
            "objeto": objeto,
            "valor_anual": valor,
            "valor_total": valor,
            "contrato_anterior": contrato_ant,
            "prazo_conclusao": prazo_conclusao,
            "deadline_ym": deadline_ym,
            "fluxo": fluxo,
            "tipo_demanda": "Nova contratação",
            "status": status,
            "cumprimento": cumprimento,
            "cumprimento_entrega_atual": cumprimento,
            "motivo_insucesso": motivo,
            "nivel_risco": nivel_risco or "Não classificado",
            "prioridade": prioridade or "Não definida",
            "evolucao": evolucao,
            "proxima_entrega": next_artifact,
            "responsavel_atual": next_responsible or "-",
            "dias_para_conclusao": None,
            "observacoes": observacoes,
            "justificativa": "",
            "objetivo_estrategico": "",
            "deliveries": deliveries,
            "deliveries_done": done_count,
            "deliveries_total": total_applicable,
            "lead_time_days": lead_time_days,
        })

    wb.close()
    return {
        "plan": plan_label,
        "source_file": filepath.name,
        "last_updated": last_updated or "2024-12-31",
        "contracts": contracts,
        "stage_catalog": list(stage_catalog.values()),
        "modality_flows": modality_flows,
        "holidays": sorted(set(holidays)),
        "unit_names": {},
    }


def load_cronograma_2026(filepath: Path, plan_label: str = "PCA 2026") -> Dict[str, Any]:
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)

    # 1. Configurações: artefatos, ordem por modalidade, nomes de unidades, feriados
    stage_catalog: List[Dict[str, Any]] = []
    modality_flows: Dict[str, List[Dict[str, Any]]] = {}
    unit_names: Dict[str, str] = {}
    holidays: List[str] = []

    mod_col_map = {
        9: "Pregão eletrônico (padrão)",
        10: "Pregão eletrônico (SRP)",
        11: "Dispensa (com contrato)",
        12: "Dispensa (apenas por NE)",
        13: "Inexigibilidade",
        14: "Prorrogação de contrato",
    }
    mod_buckets: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {m: [] for m in mod_col_map.values()}

    if "Configurações" in wb.sheetnames:
        ws_cfg = wb["Configurações"]
        for row in ws_cfg.iter_rows(min_row=3, values_only=True):
            # Artefatos (col 0..14)
            if len(row) >= 15 and isinstance(row[0], (int, float)):
                eid = int(row[0])
                art = clean_str(row[1])
                resp = normalize_responsible(clean_str(row[2]))
                std_days = int(row[4]) if isinstance(row[4], (int, float)) else 0
                st_obj = {
                    "id": eid,
                    "code": f"E{eid:02d}",
                    "artifact": art,
                    "responsible": resp,
                    "recipient": "",
                    "standard_days": std_days,
                    "macro_phase": classify_macro_phase(art, eid),
                }
                stage_catalog.append(st_obj)
                for col_i, mod_name in mod_col_map.items():
                    order_v = row[col_i]
                    if isinstance(order_v, (int, float)):
                        mod_buckets[mod_name].append((int(order_v), st_obj))

            # Unidades requisitantes (col 16, 17)
            if len(row) > 17 and row[16] and row[17]:
                unit_names[clean_str(row[16])] = clean_str(row[17])

            # Feriados (col 37)
            if len(row) > 37 and row[37] is not None:
                dt = parse_date(row[37])
                if dt:
                    holidays.append(dt)

    for mod_name, items in mod_buckets.items():
        items.sort(key=lambda x: x[0])
        cum = 0
        flow_list = []
        for seq_num, st_obj in items:
            cum += st_obj["standard_days"]
            flow_list.append({
                **st_obj,
                "sequence": seq_num,
                "cumulative_days": cum,
            })
        if flow_list:
            modality_flows[mod_name] = flow_list

    # Mapa rápido de prazo padrão por nome de artefato
    artifact_std_days: Dict[str, int] = {s["artifact"].lower(): s["standard_days"] for s in stage_catalog}

    # 2. Contratações
    ws = wb["Contratações"]
    last_updated = None
    first_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if first_row and len(first_row) > 2:
        last_updated = parse_date(first_row[2])

    contracts: List[Dict[str, Any]] = []
    for row_idx, r in enumerate(ws.iter_rows(min_row=3, values_only=True), start=3):
        if len(r) < 31:
            continue
        codigo = clean_str(r[0])
        sei = clean_str(r[1])
        objeto = clean_str(r[9])
        titulo = clean_str(r[6])
        if not codigo and not sei and not objeto:
            continue

        demandante = clean_str(r[2]) or "Não informado"
        sub_unit = clean_str(r[3])
        categoria = clean_str(r[5]) or "Não informada"
        contrato_atual = clean_str(r[7])
        justificativa = clean_str(r[10])
        obj_estrategico = clean_str(r[11])
        observacoes = clean_str(r[12])
        prioridade = clean_str(r[13]) or "Não definida"
        valor_anual = parse_currency(r[14])
        valor_total = parse_currency(r[15]) or valor_anual
        prazo_conclusao = parse_date(r[16])
        modalidade = normalize_modality(clean_str(r[19]))
        status = normalize_status(clean_str(r[20]))
        tipo_demanda = clean_str(r[22]) or ("Prorrogação" if "Prorrogação" in modalidade else "Nova contratação")
        cumprimento = normalize_compliance(clean_str(r[23]), status)
        dias_para_conclusao = int(round(r[25])) if isinstance(r[25], (int, float)) else None
        entrega_atual = clean_str(r[26])
        artefato_atual = clean_str(r[27])
        cump_atual = normalize_compliance(clean_str(r[28]), status)

        # Extrair blocos de entrega 00..37 (índice 31..372, 9 colunas por bloco)
        deliveries: List[Dict[str, Any]] = []
        next_resp = ""
        for b in range(38):
            base = 31 + b * 9
            if base + 8 >= len(r):
                break
            art = clean_str(r[base])
            if not art or art.lower() == "não se aplica":
                continue
            resp = normalize_responsible(clean_str(r[base + 1]))
            cump_raw = r[base + 3]
            plan_dt = parse_date(r[base + 6])
            real_dt = parse_date(r[base + 7])
            obs_b = clean_str(r[base + 8])

            cump_days: Optional[int] = None
            if isinstance(cump_raw, (int, float)) and not isinstance(cump_raw, bool):
                iv = int(round(cump_raw))
                if abs(iv) <= 750:
                    cump_days = iv

            if real_dt:
                d_status = "on_time" if (cump_days is None or cump_days >= 0) else "delayed"
            else:
                d_status = "pending_overdue" if (cump_days is not None and cump_days < 0) else "pending"
                if not next_resp:
                    next_resp = resp

            std_days = artifact_std_days.get(art.lower(), 0)
            deliveries.append({
                "id": b,
                "code": f"E{b:02d}",
                "artifact": art,
                "responsible": resp,
                "macro_phase": classify_macro_phase(art, b),
                "standard_days": std_days,
                "planned_date": plan_dt,
                "actual_date": real_dt,
                "compliance_days": cump_days,
                "cumulative_variance_days": None,
                "status": d_status,
                "note": obs_b,
            })

        total_applicable = len(deliveries)
        done_count = sum(1 for d in deliveries if d["actual_date"])
        if status == "Concluída":
            evolucao = 100.0
        elif total_applicable > 0:
            evolucao = round((done_count / total_applicable) * 100.0, 1)
        else:
            evolucao = 0.0

        # Lead time real (dias corridos entre primeira e última entrega realizada)
        real_dates = [d["actual_date"] for d in deliveries if d["actual_date"]]
        lead_time_days: Optional[int] = None
        if len(real_dates) >= 2:
            d_min = date.fromisoformat(min(real_dates))
            d_max = date.fromisoformat(max(real_dates))
            diff = (d_max - d_min).days
            if 0 <= diff <= 2500:
                lead_time_days = diff

        if status == "Concluída":
            proxima_label = "Concluída"
            next_resp = "-"
        elif artefato_atual and artefato_atual.lower() != "não se aplica":
            proxima_label = f"{entrega_atual} - {artefato_atual}" if entrega_atual else artefato_atual
            # Buscar responsável exato da entrega atual
            for d in deliveries:
                if d["artifact"].lower() == artefato_atual.lower():
                    next_resp = d["responsible"]
                    break
        else:
            proxima_label = entrega_atual or "Não definida"

        # Inferir nível de risco com base em prioridade + atraso + valor
        if status in ("Interrompida", "Frustrada", "Deserta"):
            nivel_risco = "Crítico"
        elif cumprimento == "Atrasada" and (prioridade == "Alta" or (dias_para_conclusao is not None and dias_para_conclusao < -60)):
            nivel_risco = "Crítico"
        elif cumprimento == "Atrasada":
            nivel_risco = "Alto"
        elif prioridade == "Alta":
            nivel_risco = "Moderado"
        else:
            nivel_risco = "Pequeno"

        deadline_ym = prazo_conclusao[:7] if prazo_conclusao else "Sem prazo"
        fluxo = "Fluxo padrão" if modalidade != "Outra" else "Fluxo alternativo"

        contracts.append({
            "uid": f"PCA2026-{row_idx}",
            "plan": plan_label,
            "sei": sei or codigo or f"S/N-{row_idx}",
            "code": codigo or f"PCA26-{row_idx}",
            "demandante": demandante,
            "demandante_full": unit_names.get(demandante, demandante),
            "sub_unit": sub_unit,
            "modalidade": modalidade,
            "categoria": categoria,
            "titulo": titulo or (objeto[:90] + ("..." if len(objeto) > 90 else "")),
            "objeto": objeto or titulo,
            "valor_anual": valor_anual,
            "valor_total": valor_total,
            "contrato_anterior": contrato_atual,
            "prazo_conclusao": prazo_conclusao,
            "deadline_ym": deadline_ym,
            "fluxo": fluxo,
            "tipo_demanda": tipo_demanda,
            "status": status,
            "cumprimento": cumprimento,
            "cumprimento_entrega_atual": cump_atual,
            "motivo_insucesso": "",
            "nivel_risco": nivel_risco,
            "prioridade": prioridade,
            "evolucao": evolucao,
            "proxima_entrega": proxima_label,
            "responsavel_atual": next_resp or "-",
            "dias_para_conclusao": dias_para_conclusao,
            "observacoes": observacoes,
            "justificativa": justificativa,
            "objetivo_estrategico": obj_estrategico,
            "deliveries": deliveries,
            "deliveries_done": done_count,
            "deliveries_total": total_applicable,
            "lead_time_days": lead_time_days,
        })

    wb.close()
    return {
        "plan": plan_label,
        "source_file": filepath.name,
        "last_updated": last_updated or "2026-11-27",
        "contracts": contracts,
        "stage_catalog": stage_catalog,
        "modality_flows": modality_flows,
        "holidays": sorted(set(holidays)),
        "unit_names": unit_names,
    }


def detect_and_load_workbook(filepath: Path, custom_plan_label: Optional[str] = None) -> Dict[str, Any]:
    """Detecta automaticamente o layout da planilha (.xlsx) e carrega os dados normalizados."""
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    sheets = wb.sheetnames
    wb.close()

    if "CONTRATAÇÕES" in sheets:
        label = custom_plan_label or ("PGC 2024" if "2024" in filepath.name else filepath.stem[:24])
        return load_pgc_2024(filepath, plan_label=label)
    if "Contratações" in sheets:
        label = custom_plan_label or ("PCA 2026" if "2026" in filepath.name else filepath.stem[:24])
        return load_cronograma_2026(filepath, plan_label=label)

    raise ValueError(
        f"Formato de planilha não reconhecido em '{filepath.name}'. "
        f"Abas encontradas: {sheets}. Esperado 'CONTRATAÇÕES' (PGC) ou 'Contratações' (Cronograma PCA)."
    )


class ContractStore:
    """Repositório em memória carregado a partir da pasta data/."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.datasets: Dict[str, Dict[str, Any]] = {}
        self.all_contracts: List[Dict[str, Any]] = []
        self.holidays: set[str] = set()
        self.unit_names: Dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self.datasets = {}
        self.all_contracts = []
        self.holidays = set()
        self.unit_names = {}

        if not self.data_dir.exists():
            return

        xlsx_files = sorted(self.data_dir.glob("*.xlsx"))
        for fp in xlsx_files:
            if fp.name.startswith("~$"):
                continue
            try:
                ds = detect_and_load_workbook(fp)
                plan_key = ds["plan"]
                # Evitar colisão de nomes de plano
                if plan_key in self.datasets:
                    plan_key = f"{plan_key} ({fp.stem[:12]})"
                    ds["plan"] = plan_key
                    for c in ds["contracts"]:
                        c["plan"] = plan_key
                self.datasets[plan_key] = ds
                self.all_contracts.extend(ds["contracts"])
                self.holidays.update(ds.get("holidays", []))
                self.unit_names.update(ds.get("unit_names", {}))
            except Exception as exc:
                print(f"[WARN] Falha ao carregar {fp.name}: {exc}")

        # Preencher demandante_full também nos registros do PGC 2024 usando o dicionário do 2026
        for c in self.all_contracts:
            if c["demandante"] in self.unit_names:
                c["demandante_full"] = self.unit_names[c["demandante"]]

    def add_uploaded_file(self, filename: str, raw_bytes: bytes, custom_plan_label: Optional[str] = None) -> Dict[str, Any]:
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
        if not safe_name.lower().endswith(".xlsx"):
            raise ValueError("Envie um arquivo Excel (.xlsx).")
        dest = self.data_dir / safe_name
        dest.write_bytes(raw_bytes)
        ds = detect_and_load_workbook(dest, custom_plan_label=custom_plan_label)
        self.reload()
        return {
            "plan": ds["plan"],
            "source_file": safe_name,
            "contracts_loaded": len(ds["contracts"]),
            "last_updated": ds["last_updated"],
        }

    def get_summary_meta(self) -> Dict[str, Any]:
        return {
            "plans": [
                {
                    "name": k,
                    "source_file": v["source_file"],
                    "last_updated": v["last_updated"],
                    "count": len(v["contracts"]),
                }
                for k, v in self.datasets.items()
            ],
            "total_contracts": len(self.all_contracts),
            "holidays_count": len(self.holidays),
        }
