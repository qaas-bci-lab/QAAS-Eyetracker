@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "QAAS_PYTHON=.venv\Scripts\python.exe"
if exist ".venv-cuda\Scripts\python.exe" set "QAAS_PYTHON=.venv-cuda\Scripts\python.exe"
if not exist "%QAAS_PYTHON%" (
  echo 未找到项目 Python 环境，请先安装 requirements.txt 中的依赖。
  pause
  exit /b 1
)
"%QAAS_PYTHON%" -X utf8 processor_app.py 2>> processor_startup_errors.log
if errorlevel 1 (
  echo 启动失败，详情在 processor_startup_errors.log。
  type processor_startup_errors.log
  pause
)
