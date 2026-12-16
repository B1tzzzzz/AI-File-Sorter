@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM ============================================================
REM   AI File Sorter — one-click installer (v2, robust)
REM ============================================================

REM --- Нормализуем ROOT и проверяем базовые файлы ---
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

set "LOG=%ROOT%\install.log"
> "%LOG%" echo === AI File Sorter installer ===
>>"%LOG%" echo Start: %DATE% %TIME%
>>"%LOG%" echo ROOT=%ROOT%

if not exist "%ROOT%\pyproject.toml" (
    echo [ERROR] pyproject.toml не найден в "%ROOT%".
    echo         Запустите install.bat из корня проекта.
    pause & exit /b 1
)
if not exist "%ROOT%\gui.py" (
    echo [ERROR] gui.py не найден в "%ROOT%".
    pause & exit /b 1
)

REM --- 1. uv ---
call :find_uv
if not defined UV (
    echo [1/7] Устанавливаю uv...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "irm https://astral.sh/uv/install.ps1 | iex" >>"%LOG%" 2>&1
    set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
    call :find_uv
)
if not defined UV (
    echo [ERROR] uv не установлен и не найден в PATH.
    echo         См. "%LOG%".
    pause & exit /b 1
)
echo [1/7] uv: !UV!

REM --- 2. Python 3.12 ---
echo [2/7] Проверяю Python 3.12...
"!UV!" python install 3.12 >>"%LOG%" 2>&1
if errorlevel 1 (
    echo [ERROR] Не удалось установить Python 3.12. См. "%LOG%".
    pause & exit /b 1
)

REM --- 3. Зависимости ---
echo [3/7] Устанавливаю зависимости (uv sync)...
"!UV!" sync >>"%LOG%" 2>&1
if errorlevel 1 (
    echo [ERROR] uv sync завершился с ошибкой. См. "%LOG%".
    pause & exit /b 1
)

set "PYW=%ROOT%\.venv\Scripts\pythonw.exe"
if not exist "!PYW!" (
    echo [ERROR] pythonw.exe не найден: "!PYW!".
    echo         Проверьте, что uv sync завершился успешно.
    pause & exit /b 1
)

REM --- 4. Ollama ---
call :find_ollama
if not defined OLLAMA (
    echo [4/7] Скачиваю установщик Ollama (может занять несколько минут)...
    set "OLLAMA_SETUP=%TEMP%\OllamaSetup.exe"
    if not exist "!OLLAMA_SETUP!" (
        powershell -NoProfile -ExecutionPolicy Bypass -Command ^
            "Invoke-WebRequest -UseBasicParsing -Uri 'https://ollama.com/download/OllamaSetup.exe' -OutFile '!OLLAMA_SETUP!'" >>"%LOG%" 2>&1
    )
    if not exist "!OLLAMA_SETUP!" (
        echo [ERROR] Не удалось скачать OllamaSetup.exe. См. "%LOG%".
        pause & exit /b 1
    )
    echo      Устанавливаю Ollama в тихом режиме...
    start "" /wait "!OLLAMA_SETUP!" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-
    del "!OLLAMA_SETUP!" >nul 2>&1
    call :find_ollama
)
if not defined OLLAMA (
    set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
    call :find_ollama
)
if not defined OLLAMA (
    echo [ERROR] Ollama не найден после установки.
    pause & exit /b 1
)
echo [4/7] Ollama: !OLLAMA!

REM --- 5. Запуск сервера Ollama ---
call :ollama_alive
if errorlevel 1 (
    echo [5/7] Запускаю сервер Ollama...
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
    echo [ERROR] Ollama не поднялся за 60 секунд.
    echo         Запустите вручную: "!OLLAMA!" serve
    pause & exit /b 1
)
:ollama_up
echo [5/7] API Ollama доступен.

REM --- 6. Модели ---
echo [6/7] Проверяю модели...
"!OLLAMA!" list > "%TEMP%\ollama_list.txt" 2>nul
for %%m in (qwen2.5:7b qwen2.5vl:7b) do (
    findstr /C:"%%m" "%TEMP%\ollama_list.txt" >nul
    if errorlevel 1 (
        echo      Скачиваю %%m ...
        "!OLLAMA!" pull %%m
        if errorlevel 1 (
            echo [ERROR] Не удалось скачать %%m.
            pause & exit /b 1
        )
    ) else (
        echo      Модель %%m уже есть.
    )
)
del "%TEMP%\ollama_list.txt" >nul 2>&1

REM --- 7. Иконка и ярлык ---
if not exist "%ROOT%\app.ico" (
    echo      Генерирую app.ico...
    "!UV!" run python -c ^
        "from PIL import Image, ImageDraw, ImageFont;^
img=Image.new('RGBA',(256,256),(0,0,0,0));^
d=ImageDraw.Draw(img);^
d.rounded_rectangle((16,16,240,240),radius=44,fill=(14,99,156,255));^
d.rounded_rectangle((16,16,240,240),radius=44,outline=(255,255,255,60),width=4);^
f=ImageFont.truetype('arialbd.ttf',130);^
d.text((128,118),'FS',font=f,fill=(255,255,255,255),anchor='mm');^
img.save('app.ico',sizes=[(256,256),(128,128),(64,64),(48,48),(32,32),(16,16)])" >>"%LOG%" 2>&1
)

echo      Создаю ярлык на рабочем столе...
powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command ^
    "$ws = New-Object -ComObject WScript.Shell;^
$desktop = [Environment]::GetFolderPath('Desktop');^
$sc = $ws.CreateShortcut($desktop + '\AI File Sorter.lnk');^
$sc.TargetPath = '!PYW!';^
$sc.Arguments = ('\"' + '!ROOT!\gui.py' + '\"');^
$sc.WorkingDirectory = '!ROOT!';^
$sc.Description = 'AI File Sorter';^
if (Test-Path '!ROOT!\app.ico') { $sc.IconLocation = '!ROOT!\app.ico' };^
$sc.Save()" >>"%LOG%" 2>&1

if errorlevel 1 (
    echo [WARN] Не удалось создать ярлык. См. "%LOG%".
)

echo.
echo === Установка завершена ===
echo.
echo Ярлык "AI File Sorter" создан на рабочем столе.
echo.

set /p "ANS=Запустить AI File Sorter сейчас? [Y/N]: "
if /i "!ANS!"=="Y" (
    start "" "!PYW!" "!ROOT!\gui.py"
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