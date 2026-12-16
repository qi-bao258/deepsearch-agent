@echo off
chcp 65001 >nul
title DeepSearch Launcher
cd /d "%~dp0"
echo Starting MySQL (docker) + backend + frontend ...
if not exist ".env" (
  echo [ERROR] Create .env from .env.example and configure the model first.
  pause
  exit /b 1
)
docker start deepsearch-mysql >nul 2>&1
if errorlevel 1 (
  echo [INFO] Starting the optional database with Compose...
  docker compose --env-file .env -f docker/docker-compose.yaml up -d mysql
  if errorlevel 1 echo [WARN] Database unavailable. Other research tools can still run.
)
start "DeepSearch Backend" cmd /k "%~dp0start-backend.bat"
start "DeepSearch Frontend" cmd /k "%~dp0start-frontend.bat"
echo Backend:  http://127.0.0.1:8000
echo Frontend: http://127.0.0.1:5173
echo Close this window when you are done.
pause
