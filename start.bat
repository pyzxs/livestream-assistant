@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
rem 前端产物固定在 gui\dist（gui 的 Vite 构建产物），后端按 gui 托管这一份。
cd /d "%~dp0"
if not exist "gui\dist\index.html" (
  echo [提示] 前端还没构建，页面会提示未构建。请先执行：
  echo     cd gui ^&^& npm install --ignore-scripts ^&^& npm run build
)

if exist ".venv\Scripts\python.exe" (
  rem main.py 只负责日志/编码兜底，真正的应用在 src/ 里；用 -m 方式起更省事。
  ".venv\Scripts\python.exe" -m src.main
) else (
  echo 未找到 .venv，请先在本目录执行: uv sync
  pause
)
