@echo off
chcp 65001 > nul
title 한국 주식 모니터링 - 설치 프로그램
color 0A

echo.
echo  ╔══════════════════════════════════════════════════════════════╗
echo  ║        한국 주식 모니터링 시스템 — 자동 설치 프로그램         ║
echo  ║                  처음 설치할 때만 실행하세요                   ║
echo  ╚══════════════════════════════════════════════════════════════╝
echo.

:: 이 배치 파일이 있는 폴더로 이동
cd /d "%~dp0"

:: ──────────────────────────────────────────
:: STEP 1. Python 설치 확인
:: ──────────────────────────────────────────
echo  [STEP 1/4] Python 설치 확인 중...
python --version > nul 2>&1
if %errorlevel% equ 0 (
    for /f "tokens=*" %%V in ('python --version 2^>^&1') do set PY_VER=%%V
    echo  ✔ Python 설치 확인: %PY_VER%
    goto :step2
)

echo.
echo  ┌──────────────────────────────────────────────────────────────┐
echo  │  Python이 설치되어 있지 않습니다.                              │
echo  │                                                              │
echo  │  지금 Python 다운로드 페이지를 열겠습니다.                     │
echo  │                                                              │
echo  │  설치 방법:                                                   │
echo  │   1. 브라우저에서 "Download Python 3.xx.x" 클릭               │
echo  │   2. 설치 시 반드시 ☑ Add Python to PATH 체크 후 Install Now  │
echo  │   3. 설치 완료 후 이 창에서 엔터를 누르세요                    │
echo  └──────────────────────────────────────────────────────────────┘
echo.
start https://www.python.org/downloads/
echo  Python 설치 완료 후 아무 키나 누르세요...
pause > nul

:: 재확인
python --version > nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo  [오류] Python이 여전히 인식되지 않습니다.
    echo  설치 시 "Add Python to PATH"를 체크했는지 확인하고,
    echo  컴퓨터를 재시작한 뒤 다시 실행해 주세요.
    echo.
    pause
    exit /b 1
)
echo  ✔ Python 설치 확인 완료!

:step2
:: ──────────────────────────────────────────
:: STEP 2. pip 업그레이드
:: ──────────────────────────────────────────
echo.
echo  [STEP 2/4] pip 최신 버전으로 업그레이드 중...
python -m pip install --upgrade pip -q
echo  ✔ pip 업그레이드 완료

:: ──────────────────────────────────────────
:: STEP 3. 필요 라이브러리 설치
:: ──────────────────────────────────────────
echo.
echo  [STEP 3/4] 필요 라이브러리 설치 중... (최초 1회, 2~5분 소요)
echo  (flask, yfinance, pandas, numpy, FinanceDataReader)
echo.
pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo.
    echo  [오류] 라이브러리 설치 실패.
    echo  인터넷 연결을 확인하거나, 회사 방화벽/프록시 설정을 확인하세요.
    echo.
    pause
    exit /b 1
)
echo.
echo  ✔ 모든 라이브러리 설치 완료!

:: ──────────────────────────────────────────
:: STEP 4. 바탕화면 단축아이콘 생성
:: ──────────────────────────────────────────
echo.
echo  [STEP 4/4] 바탕화면에 실행 아이콘 생성 중...

set SHORTCUT_PATH=%USERPROFILE%\Desktop\주식모니터링_시작.lnk
set TARGET_PATH=%~dp0주식모니터링_시작.bat

powershell -Command ^
  "$ws = New-Object -ComObject WScript.Shell; ^
   $sc = $ws.CreateShortcut('%SHORTCUT_PATH%'); ^
   $sc.TargetPath = '%TARGET_PATH%'; ^
   $sc.WorkingDirectory = '%~dp0'; ^
   $sc.Description = '한국 주식 모니터링 시스템'; ^
   $sc.Save()" > nul 2>&1

if exist "%SHORTCUT_PATH%" (
    echo  ✔ 바탕화면에 "주식모니터링_시작" 아이콘이 생성되었습니다.
) else (
    echo  [안내] 단축아이콘 생성 실패 (권한 문제) — "주식모니터링_시작.bat" 직접 실행하세요.
)

:: ──────────────────────────────────────────
:: 설치 완료 안내
:: ──────────────────────────────────────────
echo.
echo  ══════════════════════════════════════════════════════════════
echo.
echo   ✅ 설치가 완료되었습니다!
echo.
echo   앞으로는 바탕화면의 "주식모니터링_시작" 아이콘을 클릭하거나
echo   이 폴더의 "주식모니터링_시작.bat" 파일을 실행하세요.
echo.
echo   지금 바로 시작하시겠습니까?
echo  ══════════════════════════════════════════════════════════════
echo.
set /p START_NOW=  지금 시작하려면 Y, 나중에 시작하려면 N을 입력하세요 [Y/N]:
if /i "%START_NOW%"=="Y" (
    echo.
    echo  프로그램을 시작합니다...
    start "" "%~dp0주식모니터링_시작.bat"
)

echo.
echo  이 창을 닫으셔도 됩니다.
timeout /t 5 > nul
