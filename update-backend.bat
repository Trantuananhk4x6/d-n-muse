@echo off
rem Cập nhật muse2api lên bản mới nhất rồi build lại. Chạy khi Muse đổi giao diện làm hỏng job.
cd /d "%~dp0"
git -C backend\muse2api pull --ff-only || exit /b 1
docker compose -f backend\compose.yml --env-file .env up -d --build
