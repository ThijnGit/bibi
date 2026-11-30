@echo off
set LLM_URL=http://localhost:1234/v1

if /i "%1"=="work" goto work
if /i "%1"=="chat" goto chat
if /i "%1"=="bibi" goto bibi
if /i "%1"=="web" goto web

echo.
echo   Usage:
echo     ai work          coding agent, can edit files in this folder (/cd to switch)
echo     ai chat          plain conversation, no file access
echo     ai bibi          companion that remembers you
echo     ai bibi admin    admin: personalities, profiles, work rights, Bibi's general behaviour
echo     ai bibi tasks    run the agent tasks you queued in ai bibi admin (menu 10)
echo     ai web           use Bibi from your phone (over Tailscale)
echo.
goto :eof

:work
set LLM_MODEL=google/gemma-4-e4b
cls
echo ==========================================
echo    WORK MODE - local AI coding agent
echo ==========================================
echo.
echo    Working folder: %cd%
echo    Model:          %LLM_MODEL%
echo.
echo    Tip: type /cd FOLDER to switch folder while working
echo.
python "%~dp0agent.py"
goto end

:chat
set LLM_MODEL=google/gemma-4-e4b
set LLM_SYSTEM=You are a friendly, relaxed conversation partner. Keep answers short and natural unless asked for detail.
cls
echo ==========================================
echo    CHAT MODE - no file access
echo ==========================================
echo.
python "%~dp0chat.py"
goto end

:bibi
set LLM_MODEL=google/gemma-4-e4b
rem Whatever is typed after "bibi" (admin, or the older word learn) goes to bibi.py
python "%~dp0bibi.py" %2
goto end

:web
set LLM_MODEL=google/gemma-4-e4b
python "%~dp0bibi_web.py" %2
goto end

:end
pause