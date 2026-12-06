@echo off
rem Workbench dashboard launcher (windowless via pythonw)
rem 2026-11-27 CHANGE: poll /api/ping until it returns 200 BEFORE opening the browser.
rem Why: the old version used a fixed 3-second sleep. Loading data.json often took
rem longer than 3s, so the browser opened first and hit ERR_CONNECTION_REFUSED;
rem a manual refresh worked only because the server had finished starting by then.
rem serve.py has its own readiness wait, but --no-browser disables it, so this
rem launcher polls the ping endpoint itself (up to 40s) and opens the page only once ready.
rem Machine-specific PYW path; see docs/路径配置说明.md if cloning elsewhere.
rem 2026-12-05: use the same dedicated venv as the watcher. The shared
rem versions\3.13.12 env lost requests on 11-16, so /api/req_output
rem (lazy import of demand_agent) returned 400 "No module named 'requests'".
cd /d "%~dp0"
set "PYW=%USERPROFILE%\.workbuddy\binaries\python\envs\pipeline-watcher\Scripts\pythonw.exe"

echo.
echo ==========================================
echo    Workbench dashboard - restart
echo ==========================================
echo.

echo [1/3] stopping old server on port 8765 ...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { $p = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -match 'python') { Stop-Process -Id $_ -Force; Write-Host ('    stopped PID ' + $_) } }"
timeout /t 2 /nobreak >nul

echo [2/3] starting new server ...
if not exist "%PYW%" set "PYW=python"
start "" "%PYW%" serve.py --lan --no-browser

echo [3/3] waiting for server to be ready (up to 40s), then open dashboard ...
powershell -NoProfile -Command "$ok=$false; for($i=0; $i -lt 80; $i++){ try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8765/api/ping'; if ($r.StatusCode -eq 200) { $ok=$true; break } } catch {}; Start-Sleep -Milliseconds 500 }; if ($ok) { Write-Host '    server ready, opening dashboard...'; exit 0 } else { Write-Host '    timeout: check _service.log, or run python.exe serve.py in a console to see the error'; exit 1 }"
if errorlevel 1 goto :fail
start "" http://127.0.0.1:8765/dashboard.html
echo.
echo Page opened. This window closes in 5s; closing it does not stop the service.
timeout /t 5 /nobreak >nul
goto :eof
:fail
echo.
echo Server did not become ready within 40s; browser not opened. See the hint above.
timeout /t 8 /nobreak >nul
goto :eof
