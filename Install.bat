@echo off
setlocal EnableDelayedExpansion

REM ============================================================
REM   AI File Sorter — one-click installer
REM ============================================================

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
cd /d "%ROOT%"

set "LOG=%ROOT%\install.log"
> "%LOG%" echo === AI File Sorter installer ===
>>"%LOG%" echo Start: %DATE% %TIME%
>>"%LOG%" echo ROOT=%ROOT%

if not exist "%ROOT%\pyproject.toml" (
    echo [ERROR] pyproject.toml not found in "%ROOT%".
    pause & exit /b 1
)
if not exist "%ROOT%\gui.py" (
    echo [ERROR] gui.py not found in "%ROOT%".
    pause & exit /b 1
)

REM ── 1. uv ─────────────────────────────────────────────────────
call :find_uv
if not defined UV (
    echo [1/6] Installing uv...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" >>"%LOG%" 2>&1
    set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
    call :find_uv
)
if not defined UV (
    echo [ERROR] uv install failed. See "%LOG%".
    pause & exit /b 1
)
echo [1/6] uv: !UV!

REM ── 2. Python 3.12 ────────────────────────────────────────────
echo [2/6] Ensuring Python 3.12...
"!UV!" python install 3.12 >>"%LOG%" 2>&1

REM ── 3. Dependencies ───────────────────────────────────────────
echo [3/6] Installing Python dependencies (uv sync)...
"!UV!" sync >>"%LOG%" 2>&1
if errorlevel 1 (
    echo [ERROR] uv sync failed. See "%LOG%".
    pause & exit /b 1
)

set "PYW=%ROOT%\.venv\Scripts\pythonw.exe"
if not exist "!PYW!" (
    echo [ERROR] pythonw.exe not found at "!PYW!" after uv sync.
    pause & exit /b 1
)

REM ── 4. Ollama ─────────────────────────────────────────────────
call :find_ollama
if not defined OLLAMA (
    echo [4/6] Downloading Ollama installer (may take several minutes)...
    set "OLLAMA_SETUP=%TEMP%\OllamaSetup.exe"
    if not exist "!OLLAMA_SETUP!" (
        powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -UseBasicParsing -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile '!OLLAMA_SETUP!'" >>"%LOG%" 2>&1
    )
    if not exist "!OLLAMA_SETUP!" (
        echo [ERROR] Failed to download Ollama. See "%LOG%".
        pause & exit /b 1
    )
    echo      Installing Ollama silently...
    start "" /wait "!OLLAMA_SETUP!" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-
    del "!OLLAMA_SETUP!" >nul 2>&1
    call :find_ollama
)
if not defined OLLAMA (
    set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
    call :find_ollama
)
if not defined OLLAMA (
    echo [ERROR] Ollama still not found after installation.
    pause & exit /b 1
)
echo [4/6] Ollama: !OLLAMA!

REM ── 5. Start Ollama server if not running ─────────────────────
call :ollama_alive
if not errorlevel 1 goto :ollama_up

echo [5/6] Starting Ollama server...
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama app.exe" (
    start "" "%LOCALAPPDATA%\Programs\Ollama\ollama app.exe"
) else (
    start "Ollama" /min "!OLLAMA!" serve
)
set "i=0"
:wait_loop
timeout /t 1 /nobreak >nul
call :ollama_alive
if not errorlevel 1 goto :ollama_up
set /a i+=1
if !i! LSS 60 goto :wait_loop

echo [ERROR] Ollama did not become ready within 60s.
echo         Start it manually: "!OLLAMA!" serve
pause & exit /b 1

:ollama_up
echo [5/6] Ollama API is up.

REM ── 6. Pull models ────────────────────────────────────────────
echo [6/6] Ensuring required models are present...
"!OLLAMA!" list > "%TEMP%\ollama_list.txt" 2>nul
for %%m in (qwen2.5:7b qwen2.5vl:7b) do (
    findstr /C:"%%m" "%TEMP%\ollama_list.txt" >nul
    if errorlevel 1 (
        echo      Pulling %%m ...
        "!OLLAMA!" pull %%m
        if errorlevel 1 (
            echo [ERROR] Failed to pull %%m
            pause & exit /b 1
        )
    ) else (
        echo      Model %%m already present
    )
)
del "%TEMP%\ollama_list.txt" >nul 2>&1

REM ── 7. Icon ───────────────────────────────────────────────────
if not exist "%ROOT%\app.ico" (
    echo      Generating app.ico...
    "!UV!" run python -c "from PIL import Image, ImageDraw, ImageFont; img=Image.new('RGBA',(256,256),(0,0,0,0)); d=ImageDraw.Draw(img); d.rounded_rectangle((16,16,240,240),radius=44,fill=(14,99,156,255)); d.rounded_rectangle((16,16,240,240),radius=44,outline=(255,255,255,60),width=4); f=ImageFont.truetype('arialbd.ttf',130); d.text((128,118),'FS',font=f,fill=(255,255,255,255),anchor='mm'); img.save('app.ico',sizes=[(256,256),(128,128),(64,64),(48,48),(32,32),(16,16)])" >>"%LOG%" 2>&1
)

REM ── 8. Desktop shortcut ───────────────────────────────────────
echo      Creating desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $desktop = [Environment]::GetFolderPath('Desktop'); $sc = $ws.CreateShortcut($desktop + '\AI File Sorter.lnk'); $sc.TargetPath = '%PYW%'; $sc.Arguments = ('\"' + '%ROOT%\gui.py' + '\"'); $sc.WorkingDirectory = '%ROOT%'; $sc.Description = 'AI File Sorter'; if (Test-Path '%ROOT%\app.ico') { $sc.IconLocation = '%ROOT%\app.ico' }; $sc.Save()" >>"%LOG%" 2>&1
if errorlevel 1 (
    echo [WARN] Could not create shortcut. See "%LOG%".
)

echo.
echo === Installation complete ===
echo.
echo Desktop shortcut: "AI File Sorter"
echo.
set /p "ANS=Launch AI File Sorter now? [Y/N]: "
if /i "!ANS!"=="Y" (
    start "" "!PYW!" "%ROOT%\gui.py"
)
exit /b 0

REM ============================================================
:find_uv
set "UV="
for %%u in (uv.exe) do set "UV=%%~$PATH:u"
if not defined UV if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV=%USERPROFILE%\.cargo\bin\uv.exe"
exit /b 0

:find_ollama
set "OLLAMA="
for %%u in (ollama.exe) do set "OLLAMA=%%~$PATH:u"
if not defined OLLAMA if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
exit /b 0

:ollama_alive
curl.exe -s -o nul -w "%%{http_code}" http://localhost:11434/api/tags 2>nul | findstr "200" >nul
exit /b %errorlevel%