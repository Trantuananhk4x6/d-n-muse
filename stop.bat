@echo off
cd /d "%~dp0"
docker compose -f backend\compose.yml --env-file .env down
