@echo off
set LLM_URL=http://localhost:1234/v1

rem "ai" on its own goes straight to the chat
if "%1"=="" goto bibi
if /i "%1"=="bibi" goto bibi
if /i "%1"=="web" goto web
if /i "%1"=="agenda" goto agenda
if /i "%1"=="/options" goto options
if /i "%1"=="options" goto options
if /i "%1"=="/?" goto options
if /i "%1"=="help" goto options

echo.
echo   Unknown option: %1
goto options

:options
echo.
echo   Usage:
echo     ai               straight to the chat (same as ai bibi)
echo     ai /options      show this list
echo.
echo     ai bibi          your companion who remembers you
echo     ai bibi admin    admin: personalities, work rights, PIN, Bibi's behaviour, safe mode
echo     ai bibi tasks    run the agent tasks you queued in ai bibi admin (menu 10)
echo     ai bibi safe     show safe mode, or: ai bibi safe on / ai bibi safe off (off needs your PIN)
echo     ai agenda        Bibi sees your Google agenda: summaries and adding events
echo     ai web           use Bibi from your phone (over Tailscale)
echo.
goto :eof

:bibi
set LLM_MODEL=google/gemma-4-e4b
rem Whatever is typed after "bibi" (admin, tasks, safe...) goes to bibi.py
python "%~dp0bibi.py" %2 %3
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