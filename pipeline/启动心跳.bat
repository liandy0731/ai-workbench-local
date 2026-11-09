@echo off
rem ChaoGe demand pipeline heartbeat launcher (windowless via pythonw)
rem FIX 2026-11-05: pythonw = no console window at all.
rem Stop heartbeat: taskkill /f /im pythonw.exe   (log: watcher.log)
cd /d "%~dp0"
set "PYW=C:\Users\10011\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe"
if not exist "%PYW%" goto fallback
start "chaoge-watcher" "%PYW%" watcher.py
goto done
:fallback
start "chaoge-watcher" /min python watcher.py
:done
echo Watcher started windowless (single instance lock: 127.0.0.1:47823). Log: watcher.log
timeout /t 2 >nul
