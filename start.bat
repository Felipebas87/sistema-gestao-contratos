@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Iniciando Secretaria de Auditoria - Gestao e Diagnostico de Contratacoes...
echo Acesse no navegador: http://127.0.0.1:8050
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 60; $i++) { try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8050/api/meta' -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { Start-Process 'http://127.0.0.1:8050'; break } } catch {}; Start-Sleep -Milliseconds 500 }"
python -m uvicorn app:app --host 127.0.0.1 --port 8050
pause
