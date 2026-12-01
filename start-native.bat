@echo off
rem Chạy muse2api bằng Python + Chrome có sẵn (không cần Docker), rồi mở Muse Studio.
rem Dữ liệu tài khoản ở backend\data (giống bản Docker). Server chỉ nghe 127.0.0.1.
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
if not exist backend\.venv\Scripts\python.exe (
  echo Cài thư viện cho muse2api lần đầu...
  python -m venv backend\.venv || exit /b 1
  backend\.venv\Scripts\python -m pip install -q -r backend\muse2api\requirements.txt || exit /b 1
)
for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do set "%%a=%%b"
set "MUSE2API_HOME=%~dp0backend"
set MUSE2API_BIND=127.0.0.1
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
if not exist backend\data mkdir backend\data
curl -fsS http://127.0.0.1:18610/healthz >nul 2>&1 && goto ready
echo Khởi động server muse2api...
start "muse2api" /min backend\.venv\Scripts\python backend\boot_multi.py
for /l %%i in (1,1,60) do (
  curl -fsS http://127.0.0.1:18610/healthz >nul 2>&1 && goto ready
  ping -n 3 127.0.0.1 >nul
)
echo [LỖI] Server không lên. Xem cửa sổ "muse2api".
exit /b 1
:ready
echo Server OK. Mở Muse Studio...
curl -fsS http://127.0.0.1:18620/api/overview >nul 2>&1 && (start "" http://127.0.0.1:18620/ & exit /b 0)
start "Muse Studio" cmd /k call "%~dp0studio.bat"
