@echo off
REM Text Expander 단일 .exe 빌드 + 버전 번호 자동 증가 + 릴리스 zip 생성 (PyInstaller)
setlocal
cd /d "%~dp0"

echo === 의존성 확인 ===
python -m pip install -r requirements.txt pyinstaller

echo === 버전 번호 갱신 ===
for /f "delims=" %%v in ('python bump_version.py') do set VERSION=%%v
if "%VERSION%"=="" (
    echo 버전 갱신 실패, 빌드를 중단합니다.
    pause
    exit /b 1
)
echo 새 버전: %VERSION%

echo === 빌드 시작 ===
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name TextExpander ^
  --icon appicon.ico ^
  --add-data "appicon.ico;." ^
  --version-file version_info.txt ^
  --hidden-import pystray._win32 ^
  --hidden-import mouse ^
  --exclude-module numpy ^
  app.py
if errorlevel 1 (
    echo 빌드 실패.
    pause
    exit /b 1
)

echo === 릴리스 zip 생성 ===
if not exist releases mkdir releases
set ZIPFILE=releases\TextExpander-v%VERSION%.zip
if exist "%ZIPFILE%" del /f /q "%ZIPFILE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Compress-Archive -Path 'dist\TextExpander.exe','README.md' -DestinationPath '%ZIPFILE%' -Force"

echo === 오래된 릴리스 정리 (최근 3개만 보관) ===
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-ChildItem 'releases\TextExpander-v*.zip' | Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 | Remove-Item -Force -Verbose"

echo === 빌드 캐시 정리 (배포에 불필요, 다음 빌드 때 자동 재생성) ===
if exist build rmdir /s /q build
if exist __pycache__ rmdir /s /q __pycache__

echo.
echo === 완료 ===
echo 버전 : %VERSION%
echo exe  : dist\TextExpander.exe
echo zip  : %ZIPFILE%
pause
