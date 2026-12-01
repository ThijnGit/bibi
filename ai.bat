@echo off
set LLM_URL=http://localhost:1234/v1

if /i "%1"=="bibi" goto bibi
if /i "%1"=="web" goto web
if /i "%1"=="agenda" goto agenda

echo.
echo   Usage:
echo     ai bibi          companion that remembers you
echo     ai bibi admin    admin: personalities, profiles, work rights, Bibi's general behaviour
echo     ai bibi tasks    run the agent tasks you queued in ai bibi admin (menu 10)
echo     ai agenda        Bibi sees your Google agenda: summaries and adding events
echo     ai web           use Bibi from your phone (over Tailscale)
echo.
goto :eof

:bibi
set LLM_MODEL=google/gemma-4-e4b
rem Whatever is typed after "bibi" (admin, or the older word learn) goes to bibi.py
python "%~dp0bibi.py" %2
goto end

:agenda
set LLM_MODEL=google/gemma-4-e4b
python "%~dp0bibi.py" agenda
goto end

:web
set LLM_MODEL=google/gemma-4-e4b
python "%~dp0bibi_web.py" %2
goto end

:end
pause