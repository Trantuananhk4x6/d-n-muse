@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist .env (
  echo Tạo .env với key ngẫu nhiên...
  for /f %%k in ('python -c "import secrets;print('m2a_'+secrets.token_urlsafe(32))"') do set KEY=%%k
  powershell -NoProfile -Command "(Get-Content .env.example) -replace '^MUSE2API_KEY=.*','MUSE2API_KEY=%KEY%' | Where-Object {$_ -notmatch '^#'} | Set-Content -Encoding utf8 .env"
)
if not exist backend\muse2api\app.py (
  echo Tải muse2api...
  git clone https://github.com/czg86389-hub/muse2api backend\muse2api || exit /b 1
)
docker info >nul 2>&1 || (echo [LỖI] Docker Desktop chưa chạy. Mở Docker Desktop rồi chạy lại. & exit /b 1)
echo Khởi động server muse2api (lần đầu build mất vài phút)...
docker compose -f backend\compose.yml --env-file .env up -d --build || exit /b 1
echo Chờ server sẵn sàng...
for /l %%i in (1,1,60) do (
  curl -fsS http://127.0.0.1:18610/healthz >nul 2>&1 && goto ready
  ping -n 3 127.0.0.1 >nul
)
echo [LỖI] Server không lên. Xem log: docker logs muse2api
exit /b 1
:ready
echo Server OK. Mở Muse Studio...
curl -fsS http://127.0.0.1:18620/api/overview >nul 2>&1 && (start "" http://127.0.0.1:18620/ & exit /b 0)
start "Muse Studio" cmd /k call "%~dp0studio.bat"
