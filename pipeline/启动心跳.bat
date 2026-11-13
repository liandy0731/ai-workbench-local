@echo off
rem ChaoGe demand pipeline heartbeat launcher (windowless via pythonw)
rem 2026-11-10 CHANGE: double-click now STOPS the running instance first, then starts a new one.
rem Why: watcher.py holds a single-instance lock on 127.0.0.1:47823. A second start only
rem writes "already running" to watcher.log and exits, so updated code never took effect.
cd /d "%~dp0"
set "PYW=C:\Users\10011\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe"

echo [1/3] stopping old heartbeat on port 47823 ...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 47823 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { $p = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -match 'python') { Stop-Process -Id $_ -Force; Write-Host ('    stopped PID ' + $_) } }"
timeout /t 2 >nul

echo [2/3] starting new heartbeat ...
if not exist "%PYW%" goto fallback
start "chaoge-watcher" "%PYW%" watcher.py
goto check
:fallback
start "chaoge-watcher" /min python watcher.py

:check
timeout /t 3 >nul
echo [3/3] verify ...
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 47823 -State Listen -ErrorAction SilentlyContinue; if ($c) { Write-Host ('    OK - listening, PID ' + $c.OwningProcess) } else { Write-Host '    WARN - port 47823 not listening, check watcher.log' }"
echo Done. Log: watcher.log
timeout /t 4 >nul
