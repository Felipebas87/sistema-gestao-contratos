@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Iniciando Secretaria de Auditoria | Gestao e Diagnostico de Contratacoes...
echo Acesse no navegador: http://127.0.0.1:8050
start "" /min cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8050"
python -m uvicorn app:app --host 127.0.0.1 --port 8050
pause
