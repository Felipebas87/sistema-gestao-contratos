# Secretaria de Auditoria — Sistema Web de Gestão e Diagnóstico de Contratações

Sistema web analítico e diagnóstico construído sobre as planilhas oficiais de contratações (**PGC 2024** e **Cronograma Integrado PCA 2026**), replicando todos os indicadores do BI atual e aprofundando a visão de gargalos, atrasos por etapa, tempo médio de contratação, contratações mal sucedidas, documentação obrigatória e diagnóstico com IA.

## Como Executar

1. No Windows, dê um duplo clique em `start.bat` **ou** execute no terminal:
   ```powershell
   python -m uvicorn app:app --host 127.0.0.1 --port 8050
   ```
2. Acesse no navegador: **http://127.0.0.1:8050**

## Módulos do Sistema

- **Síntese Executiva (Visão BI+):** KPIs consolidados, Fluxo Padrão vs Alternativo, Status, Cumprimento do Prazo, linha do tempo por prazo de conclusão e rankings interativos por Categoria, Modalidade e Demandante (com alternância entre **Nº de contratações** e **Valor estimado R$**).
- **Detalhes das Contratações & Raio-X:** Tabela filtrável/ordenável com código de cores de prazo, busca livre, exportação CSV e **Drawer Raio-X** exibindo todas as etapas planejadas vs realizadas e o histórico completo de observações SEI.
- **Prazos & Gargalos:** Matrizes heatmap por Responsável e por Etapa/Produto, Top 10 Gargalos Críticos, Gargalos por Macro-Fase, Tempo Médio de Contratação (Lead Time real vs normativo) e Fila Atual travada (WIP).
- **Mal Sucedidas & Riscos:** Análise de contratações Interrompidas, Frustradas e Suspensas, mineração de causas-raiz a partir das observações SEI, desperdício de entregas executadas antes da parada e rankings por Demandante/Modalidade.
- **Documentação & Simulador:** Mapa completo de artefatos/documentos obrigatórios por modalidade com histórico real de atraso e **Simulador de Cronograma** (retroativo ou prospectivo) considerando feriados oficiais do TSE e margem realista.
- **Diagnóstico com IA & Chat:** Índice de Saúde do processo (0–100), benchmark comparativo vs média global do órgão, evidências de gargalos, plano de ação priorizado (P1/P2/P3) e assistente interativo — funcionando imediatamente em modo analítico local e opcionalmente enriquecido com **Google Gemini** (`GEMINI_API_KEY` ou informado na interface).
- **Importação de Planilhas:** Botão na barra lateral para subir novas versões `.xlsx` do PGC ou PCA diretamente pelo navegador.
