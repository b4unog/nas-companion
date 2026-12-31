@echo off
setlocal
cd /d "%~dp0\.."

echo ==> Instalando/verificando dependencias...
if exist ".venv\Scripts\pyinstaller.exe" (
    set "PYI=.venv\Scripts\pyinstaller.exe"
) else (
    set "PYI=pyinstaller"
)

echo ==> Gerando executavel Windows (dist\NASMonitor.exe)...
%PYI% --clean --noconfirm NASMonitor.spec
if errorlevel 1 (
    echo Erro ao compilar NASMonitor.exe. Verifique se o PyInstaller esta instalado: pip install pyinstaller
    exit /b 1
)

echo ==> Concluido! Executavel gerado em: dist\NASMonitor.exe
endlocal
