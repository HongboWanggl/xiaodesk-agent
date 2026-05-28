@echo off
setlocal

set ROOT=C:\Users\19367\Desktop\XiaoDesk

echo ====================================
echo   XiaoDesk Desktop Launcher
echo ====================================

REM 1. 停掉所有旧进程
echo [1/4] Stopping old processes...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8000') do (
    taskkill /PID %%a /F >nul 2>&1
)
taskkill /f /im rag_desktop.exe >nul 2>&1
timeout /t 2 /nobreak >nul

REM 2. 启动后端
echo [2/4] Starting FastAPI backend...
start "XiaoDesk Backend" cmd /c ^
"cd /d %ROOT% && .venv\Scripts\activate && uvicorn backend.main:app --reload"

REM 3. 等待后端就绪
echo Waiting for backend...
:wait
timeout /t 2 /nobreak >nul
curl -s http://127.0.0.1:8000/api/health >nul 2>&1
if errorlevel 1 goto wait
echo Backend ready.

REM 4. 启动 Tauri 桌面
echo [4/4] Starting Tauri desktop...
start "XiaoDesk Desktop" cmd /c ^
"cd /d %ROOT%\desktop && npm run tauri dev"

echo ====================================
echo   Backend:  http://127.0.0.1:8000
echo   Desktop:  Tauri window opening
echo ====================================
echo Close this window to stop all.
pause
