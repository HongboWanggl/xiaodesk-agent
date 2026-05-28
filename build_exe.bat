@echo off
setlocal
set ROOT=%~dp0

echo ====================================
echo   XiaoDesk Backend EXE Builder
echo ====================================

REM 清理旧构建
if exist "%ROOT%dist\backend\" rmdir /s /q "%ROOT%dist\backend"
if exist "%ROOT%build\" rmdir /s /q "%ROOT%build"
if exist "%ROOT%backend.spec" del /q "%ROOT%backend.spec"

echo [1/3] Building backend exe...
cd /d "%ROOT%"

pyinstaller ^
  --onedir ^
  --name "xiaodesk_backend" ^
  --distpath "dist\backend" ^
  --add-data ".env;." ^
  --add-data "backend/self_awareness/snapshot.json;backend/self_awareness/" ^
  --add-data "workspace;workspace/" ^
  --collect-all chromadb ^
  --collect-all sentence_transformers ^
  --collect-all langchain_core ^
  --collect-all langchain_chroma ^
  --collect-all langchain_huggingface ^
  --collect-all mcp ^
  --collect-all huggingface_hub ^
  --collect-all httpx ^
  --collect-all yaml ^
  --hidden-import backend.chat ^
  --hidden-import backend.rag ^
  --hidden-import backend.memory ^
  --hidden-import backend.mcp ^
  --hidden-import backend.skills ^
  --hidden-import backend.trace ^
  --hidden-import backend.eval ^
  --hidden-import backend.core ^
  --hidden-import backend.api ^
  --hidden-import backend.self_awareness ^
  --hidden-import backend.chat.cancellation ^
  --hidden-import backend.chat.confirmation ^
  --hidden-import uvicorn ^
  --hidden-import fastapi ^
  --hidden-import pydantic ^
  --hidden-import pydantic_settings ^
  --hidden-import sqlite3 ^
  --hidden-import json ^
  --hidden-import asyncio ^
  --hidden-import threading ^
  backend/main.py

if errorlevel 1 (
    echo [FAIL] PyInstaller build failed
    pause
    exit /b 1
)

echo [2/3] Build complete
echo [3/3] Output: dist\backend\xiaodesk_backend\

echo.
echo ====================================
echo   Backend built successfully!
echo   Run: dist\backend\xiaodesk_backend\xiaodesk_backend.exe
echo ====================================
pause
