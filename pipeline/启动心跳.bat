@echo off
rem ChaoGe demand pipeline heartbeat launcher (windowless via pythonw)
rem 2026-11-10 CHANGE: double-click now STOPS the running instance first, then starts a new one.
rem Why: watcher.py holds a single-instance lock on 127.0.0.1:47823. A second start only
rem writes "already running" to watcher.log and exits, so updated code never took effect.
rem
rem 2026-11-17 CHANGE: PYW now points at a DEDICATED venv (envs\pipeline-watcher), not the
rem shared binaries python. Why: on 11-16 someone installed faster-whisper into
rem versions\3.13.12 and wiped requests / openai / python-docx / mutagen / lark-oapi /
rem xlsxwriter. watcher.py died on line 37 "import requests"; pythonw has no console, so
rem the traceback was lost - no log line, no error dialog, pipeline silently dead for 3 days.
rem Keep pipeline deps inside this venv; never pip install into versions\3.13.12 again.
rem venv path is machine-specific, see docs/路径配置说明.md if cloning elsewhere.
cd /d "%~dp0"
set "PYW=%USERPROFILE%\.workbuddy\binaries\python\envs\pipeline-watcher\Scripts\pythonw.exe"

echo [1/3] stopping old heartbeat on port 47823 ...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 47823 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { $p = Get-Process -Id $_ -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -match 'python') { Stop-Process -Id $_ -Force; Write-Host ('    stopped PID ' + $_) } }"
timeout /t 2 >nul

echo [2/3] starting new heartbeat ...
if not exist "%PYW%" goto fallback
start "pipeline-watcher" "%PYW%" watcher.py
goto check
:fallback
start "pipeline-watcher" /min python watcher.py

:check
timeout /t 3 >nul
echo [3/3] verify ...
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 47823 -State Listen -ErrorAction SilentlyContinue; if ($c) { Write-Host ('    OK - listening, PID ' + $c.OwningProcess) } else { Write-Host '    WARN - port 47823 not listening, check watcher.log' }"
echo Done. Log: watcher.log
timeout /t 4 >nul
