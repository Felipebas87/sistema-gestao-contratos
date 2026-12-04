"""
ETL e normalização das planilhas de gestão de contratos (PGC 2024 e Cronograma Integrado PCA 2026).
Suporta carregamento automático da pasta data/ e importação de novas planilhas .xlsx.
"""
from __future__ import annotations

import gzip
import hashlib
import json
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


def canonicalize_stage_code(artifact_name: str, fallback_id: int = 0) -> str:
    """
    Padroniza a numeração de entregas entre PGC 2024 (E1..E37) e PCA 2026 (Entrega 00..48)
    para permitir comparação direta de gargalos entre planos diferentes.
    """
    low = (artifact_name or "").lower()
    if "inicialização da contratação" in low:
        return "STD-00"
    if "oficialização da demanda" in low or "dod" in low:
        if "análise" in low:
            return "STD-02"
        if "ajustad" in low or "corrigid" in low:
            return "STD-03"
        if "valida" in low:
            return "STD-04"
        return "STD-01"
    if "equipe de planejamento" in low:
        return "STD-05"
    if "estudo técnico preliminar" in low or "etp" in low:
        if "análise" in low:
            return "STD-07"
        if "corrigid" in low or "ajustad" in low:
            return "STD-08"
        if "valida" in low or "final" in low:
            return "STD-09"
        if "ratific" in low or "aprovad" in low:
            return "STD-10"
        return "STD-06"
    if "termo de referência" in low or "projeto básico" in low or " tr" in low or "tr " in low:
        if "análise" in low:
            return "STD-12"
        if "ajustad" in low or "corrigid" in low:
            return "STD-13"
        if "valida" in low:
            return "STD-14"
        return "STD-11"
    if "pesquisa de preço" in low:
        if "análise" in low or "valida" in low:
            return "STD-16"
        if "ajustad" in low:
            return "STD-17"
        return "STD-15"
    if "disponibilidade orçamentária" in low:
        return "STD-19"
    if "estimativa de despesa" in low or "estimativa de preço" in low:
        return "STD-20"
    if "autorização de despesa" in low:
        return "STD-21"
    if "pré-empenho" in low:
        return "STD-22"
    if "dispensa eletrônica" in low:
        return "STD-23"
    if "irp" in low or "intenção de registro" in low:
        return "STD-24"
    if "minuta" in low:
        if "ajustad" in low or "corrigid" in low or "final" in low:
            return "STD-29"
        return "STD-25"
    if "parecer" in low and ("minuta" in low or "processo" in low or "aprovação" in low):
        return "STD-27"
    if "considerações jurídicas" in low:
        return "STD-28"
    if "edital" in low:
        if "assinad" in low:
            return "STD-32"
        if "publicad" in low:
            return "STD-33"
        return "STD-31"
    if "relatório" in low and ("licitação" in low or "aceitação" in low or "lances" in low):
        return "STD-34"
    if "regularidade do certame" in low:
        return "STD-35"
    if "homologação" in low:
        return "STD-36"
    if "resultado" in low and ("certame" in low or "publicad" in low or "publicação" in low):
        return "STD-37"
    if "empenho" in low and "publicação" not in low:
        return "STD-38"
    if "contrato" in low or "ata de registro" in low or "arp" in low:
        if "assinad" in low:
            return "STD-40"
        if "publicad" in low or "publicação" in low:
            return "STD-41"
        return "STD-39"
    if "prorrogação" in low:
        return "STD-42"
    if "manifestação do fiscal" in low:
        return "STD-43"
    if "manifestação da empresa" in low:
        return "STD-44"
    if "vantajosidade" in low:
        return "STD-45"
    if "termo aditivo" in low:
        return "STD-46"
    return f"STD-{fallback_id:02d}"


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


def reconcile_status_with_evolution(status: str, evolucao: float) -> str:
    """
    Bivalência Status x Evolução: se a contratação estiver com status ativo
    ('Em andamento', 'A iniciar', 'Não informado') e já atingiu 100% de evolução,
    promove o status para 'Concluída'. Status terminais ou impeditivos
    ('Interrompida', 'Frustrada', 'Deserta', 'Suspensa', 'Concluída') são preservados.
    """
    if status in ("Em andamento", "A iniciar", "Não informado") and (evolucao or 0.0) >= 100.0:
        return "Concluída"
    return status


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
                    "canonical_code": canonicalize_stage_code(prod, eid),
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
    plan_slug = re.sub(r"[^A-Za-z0-9]", "", plan_label).upper() or "PGC"
    header_row = next(ws.iter_rows(min_row=6, max_row=6, values_only=True), ())
    col6_hdr = clean_str(header_row[6]).lower() if len(header_row) > 6 else ""
    has_codigo_pca = ("código" in col6_hdr or "codigo" in col6_hdr or "pca" in col6_hdr) and "anterior" not in col6_hdr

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
        codigo_pca = clean_str(r[6]) if has_codigo_pca else ""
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
                "canonical_code": canonicalize_stage_code(artifact, eid),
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

        status = reconcile_status_with_evolution(status, evolucao)

        contracts.append({
            "uid": f"{plan_slug}-{row_idx}",
            "plan": plan_label,
            "sei": sei or f"S/N-{row_idx}",
            "code": codigo_pca or f"{plan_slug}-{row_idx}",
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
                    "canonical_code": canonicalize_stage_code(art, eid),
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

    # Mapeamento dinâmico de colunas pelo cabeçalho da linha 2 (suporta PCA 2025 com Código Orçamentário e PCA 2026)
    hdr_row = next(ws.iter_rows(min_row=2, max_row=2, values_only=True), ())
    hdr_norm = [re.sub(r"\s+", " ", clean_str(h)).rstrip("*").strip().lower() for h in hdr_row]

    def _find_col(prefixes: Tuple[str, ...], default_idx: int) -> int:
        for idx, h in enumerate(hdr_norm):
            if any(h == p or h.startswith(p) for p in prefixes):
                return idx
        return default_idx

    c_codigo = _find_col(("código do item", "codigo do item"), 0)
    c_sei = _find_col(("nº sei", "no sei", "protocolo sei"), 1)
    c_dem = _find_col(("unidade requisitante",), 2)
    c_sub = _find_col(("unidade de negócio subordinada",), 3)
    c_cat = _find_col(("categoria do objeto",), 5)
    c_tit = _find_col(("título do objeto", "titulo do objeto"), 6)
    c_ct_atual = _find_col(("n° do contrato atual", "nº do contrato atual"), 7)
    c_obj = _find_col(("descrição do objeto", "descricao do objeto"), 9)
    c_just = _find_col(("justificativa",), 10)
    c_obj_est = _find_col(("objetivo estratégico", "objetivo estrategico"), 11)
    c_obs = _find_col(("observação", "observacao"), 12)
    c_prio = _find_col(("prioridade",), 13)
    c_val_anual = _find_col(("valor anual estimado",), 14)
    c_val_total = _find_col(("valor total estimado",), 15)
    c_prazo = _find_col(("data de conclusão planejada",), 16)
    c_mod = _find_col(("modalidade",), 19)
    c_status = _find_col(("status",), 20)
    c_tipo = _find_col(("tipo de demanda",), 22)
    c_cump = _find_col(("cumprimento do cronograma",), 23)
    c_dias = _find_col(("dias úteis para a data de conclusão",), 25)
    c_ent_atual = _find_col(("entrega atual",), 26)
    c_art_atual = _find_col(("artefato da entrega atual",), 27)
    c_cump_atual = _find_col(("cumprimento do prazo na entrega atual",), 28)
    art00_idx = _find_col(("artefato 00",), 31)

    plan_slug = re.sub(r"[^A-Za-z0-9]", "", plan_label).upper() or "PCA"
    contracts: List[Dict[str, Any]] = []
    for row_idx, r in enumerate(ws.iter_rows(min_row=3, values_only=True), start=3):
        if len(r) <= art00_idx:
            continue
        codigo = clean_str(r[c_codigo])
        sei = clean_str(r[c_sei])
        objeto = clean_str(r[c_obj])
        titulo = clean_str(r[c_tit])
        if not codigo and not sei and not objeto:
            continue

        demandante = clean_str(r[c_dem]) or "Não informado"
        sub_unit = clean_str(r[c_sub])
        categoria = clean_str(r[c_cat]) or "Não informada"
        contrato_atual = clean_str(r[c_ct_atual])
        justificativa = clean_str(r[c_just])
        obj_estrategico = clean_str(r[c_obj_est])
        observacoes = clean_str(r[c_obs])
        prioridade = clean_str(r[c_prio]) or "Não definida"
        valor_anual = parse_currency(r[c_val_anual])
        valor_total = parse_currency(r[c_val_total]) or valor_anual
        prazo_conclusao = parse_date(r[c_prazo])
        modalidade = normalize_modality(clean_str(r[c_mod]))
        status = normalize_status(clean_str(r[c_status]))
        tipo_demanda = clean_str(r[c_tipo]) or ("Prorrogação" if "Prorrogação" in modalidade else "Nova contratação")
        cumprimento = normalize_compliance(clean_str(r[c_cump]), status)
        dias_para_conclusao = int(round(r[c_dias])) if isinstance(r[c_dias], (int, float)) else None
        entrega_atual = clean_str(r[c_ent_atual])
        artefato_atual = clean_str(r[c_art_atual])
        cump_atual = normalize_compliance(clean_str(r[c_cump_atual]), status)

        # Extrair blocos de entrega 00..37 (9 colunas por bloco a partir de Artefato 00)
        deliveries: List[Dict[str, Any]] = []
        next_resp = ""
        for b in range(38):
            base = art00_idx + b * 9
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
                "canonical_code": canonicalize_stage_code(art, b),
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

        status = reconcile_status_with_evolution(status, evolucao)

        contracts.append({
            "uid": f"{plan_slug}-{row_idx}",
            "plan": plan_label,
            "sei": sei or codigo or f"S/N-{row_idx}",
            "code": codigo or f"{plan_slug}-{row_idx}",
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


def validate_workbook_data(ds: Dict[str, Any]) -> Dict[str, Any]:
    """Valida qualidade dos dados importados (prazos implausíveis, risco vazio, valor zerado, evolução 100% sem conclusão)."""
    contracts = ds.get("contracts", [])
    if not contracts:
        raise ValueError("A planilha não possui registros de contratações válidos para importação.")

    implausible_dates = 0
    empty_risk = 0
    zero_value = 0
    inconsistent_100 = 0

    for c in contracts:
        pz = c.get("prazo_conclusao")
        if pz:
            try:
                yr = int(pz[:4])
                if yr < 2018 or yr > 2035:
                    implausible_dates += 1
            except ValueError:
                implausible_dates += 1
        if not c.get("nivel_risco") or c.get("nivel_risco") == "Não classificado":
            empty_risk += 1
        if (c.get("valor_anual") or 0) <= 0:
            zero_value += 1
        if (c.get("evolucao") or 0) >= 100.0 and c.get("status") != "Concluída":
            inconsistent_100 += 1

    issues = []
    if implausible_dates:
        issues.append(f"{implausible_dates} registro(s) com prazo de conclusão implausível (<2018 ou >2035)")
    if empty_risk:
        issues.append(f"{empty_risk} registro(s) com nível de risco não classificado")
    if zero_value:
        issues.append(f"{zero_value} registro(s) com valor anual zerado ou ausente")
    if inconsistent_100:
        issues.append(f"{inconsistent_100} registro(s) com evolução 100% sem status 'Concluída'")

    return {
        "total_checked": len(contracts),
        "implausible_dates": implausible_dates,
        "empty_risk": empty_risk,
        "zero_value": zero_value,
        "inconsistent_100": inconsistent_100,
        "issues": issues,
        "has_warnings": len(issues) > 0,
    }


def detect_and_load_workbook(filepath: Path, custom_plan_label: Optional[str] = None) -> Dict[str, Any]:
    """Detecta automaticamente o layout da planilha (.xlsx) e carrega os dados normalizados."""
    wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
    sheets = wb.sheetnames

    m_year = re.search(r"(20\d{2})", filepath.name)
    yr_str = m_year.group(1) if m_year else ""

    def _infer_year_from_sheet(sheet_name: str) -> str:
        if yr_str:
            return yr_str
        try:
            r1 = next(wb[sheet_name].iter_rows(min_row=1, max_row=1, values_only=True), ())
            for cell in r1[3:10]:
                if cell:
                    m = re.search(r"(20\d{2})", str(cell))
                    if m:
                        return m.group(1)
        except Exception:
            pass
        return ""

    target_sheet = None
    is_pgc = False
    if "CONTRATAÇÕES" in sheets:
        target_sheet, is_pgc = "CONTRATAÇÕES", True
    elif "Contratações" in sheets:
        target_sheet, is_pgc = "Contratações", False
    else:
        for s in sheets:
            s_clean = s.strip().lower()
            if "contrata" in s_clean and "plano anual" not in s_clean:
                target_sheet, is_pgc = s, s.isupper()
                break

    if not target_sheet:
        wb.close()
        raise ValueError(
            f"Formato de planilha não reconhecido em '{filepath.name}'. "
            f"Abas encontradas: {sheets}. Esperado 'CONTRATAÇÕES' (PGC) ou 'Contratações' (Cronograma PCA)."
        )

    inferred_yr = _infer_year_from_sheet(target_sheet)
    wb.close()

    if is_pgc:
        label = custom_plan_label or (f"PGC {inferred_yr}" if inferred_yr else filepath.stem[:24])
        return load_pgc_2024(filepath, plan_label=label)
    label = custom_plan_label or (f"PCA {inferred_yr}" if inferred_yr else filepath.stem[:24])
    return load_cronograma_2026(filepath, plan_label=label)


ETL_CACHE_VERSION = 2


def _file_signature(filepath: Path) -> str:
    """Assinatura determinística (tamanho + SHA-256) estável entre máquinas e git clone."""
    h = hashlib.sha256()
    size = 0
    with filepath.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            h.update(chunk)
    return f"{size}:{h.hexdigest()}"


class ContractStore:
    """Repositório em memória carregado a partir da pasta data/ com cache ETL pré-processado."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.labels_file = data_dir / "plan_labels.json"
        self.cache_file = data_dir / "etl_cache.json.gz"
        self.custom_labels: Dict[str, str] = self._load_custom_labels()
        self._cache_entries: Dict[str, Dict[str, Any]] = {}
        self.datasets: Dict[str, Dict[str, Any]] = {}
        self.all_contracts: List[Dict[str, Any]] = []
        self.holidays: set[str] = set()
        self.unit_names: Dict[str, str] = {}
        self.reload()

    def _load_etl_cache(self) -> Dict[str, Dict[str, Any]]:
        if not self.cache_file.exists():
            return {}
        try:
            with gzip.open(self.cache_file, "rt", encoding="utf-8") as gz:
                payload = json.load(gz)
            if isinstance(payload, dict) and payload.get("version") == ETL_CACHE_VERSION:
                entries = payload.get("entries")
                if isinstance(entries, dict):
                    return entries
        except Exception as exc:
            print(f"[WARN] Falha ao ler cache ETL ({self.cache_file.name}): {exc}")
        return {}

    def _save_etl_cache(self) -> None:
        try:
            payload = {
                "version": ETL_CACHE_VERSION,
                "entries": self._cache_entries,
            }
            tmp_cache = self.data_dir / f".tmp_{self.cache_file.name}"
            with gzip.open(tmp_cache, "wt", encoding="utf-8", compresslevel=6) as gz:
                json.dump(payload, gz, ensure_ascii=False, separators=(",", ":"))
            tmp_cache.replace(self.cache_file)
        except Exception as exc:
            print(f"[WARN] Falha ao gravar cache ETL: {exc}")

    def _load_custom_labels(self) -> Dict[str, str]:
        if self.labels_file.exists():
            try:
                data = json.loads(self.labels_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items() if v}
            except Exception:
                pass
        return {}

    def _save_custom_labels(self) -> None:
        try:
            self.labels_file.write_text(
                json.dumps(self.custom_labels, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def rename_plan(self, source_file: str, new_label: str) -> Dict[str, Any]:
        lbl = new_label.strip()
        if not lbl:
            raise ValueError("Informe um rótulo válido para a base.")
        target_key = None
        for k, ds in self.datasets.items():
            if ds.get("source_file") == source_file:
                target_key = k
                break
        if target_key is None:
            raise ValueError(f"Base '{source_file}' não encontrada.")

        ds = self.datasets.pop(target_key)
        final_key = lbl
        if final_key in self.datasets:
            final_key = f"{lbl} ({Path(source_file).stem[:8]})"
        ds["plan"] = final_key
        for c in ds["contracts"]:
            c["plan"] = final_key
        self.datasets[final_key] = ds
        self.custom_labels[source_file] = final_key
        self._save_custom_labels()
        if source_file in self._cache_entries:
            self._cache_entries[source_file]["custom_label"] = final_key
            self._cache_entries[source_file]["dataset"] = ds
            self._save_etl_cache()
        self._rebuild_index()
        return {"source_file": source_file, "plan": final_key}

    def _rebuild_index(self) -> None:
        """Reconstrói listas consolidadas em memória a partir de self.datasets (sem reler Excel do disco)."""
        self.all_contracts = []
        self.holidays = set()
        self.unit_names = {}
        for ds in self.datasets.values():
            self.all_contracts.extend(ds["contracts"])
            self.holidays.update(ds.get("holidays", []))
            self.unit_names.update(ds.get("unit_names", {}))
        for c in self.all_contracts:
            c["status"] = reconcile_status_with_evolution(c["status"], c.get("evolucao") or 0.0)
            if c["demandante"] in self.unit_names:
                c["demandante_full"] = self.unit_names[c["demandante"]]

    def reload(self) -> None:
        self.datasets = {}
        self.all_contracts = []
        self.holidays = set()
        self.unit_names = {}

        if not self.data_dir.exists():
            return

        cached = self._load_etl_cache()
        new_cache: Dict[str, Dict[str, Any]] = {}
        cache_dirty = False

        xlsx_files = sorted(self.data_dir.glob("*.xlsx"))
        for fp in xlsx_files:
            if fp.name.startswith("~$") or fp.name.startswith(".tmp_"):
                continue
            try:
                saved_lbl = self.custom_labels.get(fp.name)
                sig = _file_signature(fp)
                entry = cached.get(fp.name)
                if (
                    isinstance(entry, dict)
                    and entry.get("sig") == sig
                    and entry.get("custom_label") == saved_lbl
                    and isinstance(entry.get("dataset"), dict)
                ):
                    ds = entry["dataset"]
                else:
                    ds = detect_and_load_workbook(fp, custom_plan_label=saved_lbl)
                    cache_dirty = True

                plan_key = ds["plan"]
                if plan_key in self.datasets:
                    plan_key = f"{plan_key} ({fp.stem[:12]})"
                    ds["plan"] = plan_key
                    for c in ds["contracts"]:
                        c["plan"] = plan_key
                self.datasets[plan_key] = ds
                new_cache[fp.name] = {
                    "sig": sig,
                    "custom_label": saved_lbl,
                    "dataset": ds,
                }
            except Exception as exc:
                print(f"[WARN] Falha ao carregar {fp.name}: {exc}")

        if set(new_cache.keys()) != set(cached.keys()):
            cache_dirty = True
        self._cache_entries = new_cache
        if cache_dirty and new_cache:
            self._save_etl_cache()

        self._rebuild_index()

    def add_uploaded_file(
        self,
        filename: str,
        raw_bytes: bytes,
        custom_plan_label: Optional[str] = None,
        strict: bool = False,
    ) -> Dict[str, Any]:
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
        if not safe_name.lower().endswith(".xlsx"):
            raise ValueError("Envie um arquivo Excel (.xlsx).")

        tmp_dest = self.data_dir / f".tmp_{safe_name}"
        tmp_dest.write_bytes(raw_bytes)
        try:
            ds = detect_and_load_workbook(tmp_dest, custom_plan_label=custom_plan_label)
            validation = validate_workbook_data(ds)
            if strict and validation["has_warnings"]:
                raise ValueError(
                    "Importação bloqueada pela validação estrita antes de gravar: "
                    + "; ".join(validation["issues"])
                )
        except Exception:
            if tmp_dest.exists():
                tmp_dest.unlink(missing_ok=True)
            raise

        dest = self.data_dir / safe_name
        tmp_dest.replace(dest)
        ds["source_file"] = safe_name

        # Atualização incremental em memória (evita reler todas as planilhas existentes)
        plan_key = ds["plan"]
        # Se já existe um dataset originado do mesmo arquivo, substitui
        for existing_k, existing_ds in list(self.datasets.items()):
            if existing_ds.get("source_file") == safe_name:
                del self.datasets[existing_k]
                break
        if plan_key in self.datasets:
            plan_key = f"{plan_key} ({dest.stem[:10]})"
            ds["plan"] = plan_key
            for c in ds["contracts"]:
                c["plan"] = plan_key

        # Garantir UIDs únicos para o novo plano
        plan_slug = re.sub(r"[^A-Za-z0-9]", "", plan_key).upper() or "PLAN"
        for idx, c in enumerate(ds["contracts"], start=1):
            c["uid"] = f"{plan_slug}-{idx}"

        self.datasets[plan_key] = ds
        if custom_plan_label and custom_plan_label.strip():
            self.custom_labels[safe_name] = plan_key
            self._save_custom_labels()
        self._cache_entries[safe_name] = {
            "sig": _file_signature(dest),
            "custom_label": self.custom_labels.get(safe_name),
            "dataset": ds,
        }
        self._save_etl_cache()
        self._rebuild_index()
        return {
            "plan": ds["plan"],
            "source_file": safe_name,
            "contracts_loaded": len(ds["contracts"]),
            "last_updated": ds["last_updated"],
            "validation": validation,
        }

    def get_summary_meta(self) -> Dict[str, Any]:
        def _plan_sort_key(item: Tuple[str, Dict[str, Any]]) -> Tuple[int, str, str]:
            name, ds = item
            m_yr = re.search(r"(20\d{2})", name)
            yr = int(m_yr.group(1)) if m_yr else 9999
            return (yr, ds.get("last_updated") or "9999-99-99", name.lower())

        ordered = sorted(self.datasets.items(), key=_plan_sort_key)
        today = date.today()
        plans_meta = []
        for k, v in ordered:
            lu = v.get("last_updated")
            days_old: Optional[int] = None
            if lu:
                try:
                    days_old = max(0, (today - date.fromisoformat(lu[:10])).days)
                except ValueError:
                    days_old = None
            plans_meta.append({
                "name": k,
                "source_file": v["source_file"],
                "last_updated": lu,
                "days_since_update": days_old,
                "is_stale": bool(days_old is not None and days_old > 90),
                "count": len(v["contracts"]),
            })
        return {
            "plans": plans_meta,
            "total_contracts": len(self.all_contracts),
            "holidays_count": len(self.holidays),
        }
