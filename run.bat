@echo off
REM ViralForge v2 - education & science Short factory + YouTube auto-publish
REM Usage:
REM   run.bat              -> AUTO: scrape the niche + full pipeline + PUBLISH
REM   run.bat test         -> AUTO without publishing (package only)
REM   run.bat daemon       -> 24/7 scheduler: never misses a publication hour
REM   run.bat window       -> one publication window cycle now
REM   run.bat rescue       -> watchdog: flip any stale private video
REM   run.bat <youtube-url>-> manual URL pipeline + publish
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1

if "%~1"=="" goto auto
if /I "%~1"=="test" goto test
if /I "%~1"=="daemon" goto daemon
if /I "%~1"=="window" goto window
if /I "%~1"=="rescue" goto rescue
goto manual

:auto
echo [run] AUTO mode: scrape best education & science video + full pipeline + publish...
python bot.py --auto --out output --publish yes
goto :eof

:test
echo [run] TEST mode: scrape + pipeline WITHOUT publishing...
python bot.py --auto --out output --publish off
goto :eof

:daemon
echo [run] 24/7 daemon: publication hours are served automatically...
python vf_schedule.py --loop
goto :eof

:window
python vf_schedule.py
goto :eof

:rescue
python vf_schedule.py --rescue
goto :eof

:manual
echo [run] Manual URL: %~1
python bot.py "%~1" --out output --publish yes
goto :eof
