@echo off
chcp 65001 > nul
title 한국 주식 모니터링 시스템

echo.
echo  ╔══════════════════════════════════════════════╗
echo  ║       한국 주식 모니터링 시스템 시작 중        ║
echo  ╚══════════════════════════════════════════════╝
echo.

:: 이 배치 파일이 있는 폴더로 이동
cd /d "%~dp0"

:: Python 설치 확인
python --version > nul 2>&1
if %errorlevel% neq 0 (
    echo [오류] Python이 설치되어 있지 않습니다.
    echo  https://www.python.org 에서 Python을 설치해주세요.
    pause
    exit /b
)

:: 라이브러리 설치 확인 및 자동 설치
echo  [1/3] 필요 라이브러리 확인 중...
python -c "import flask, yfinance, pandas, numpy" > nul 2>&1
if %errorlevel% neq 0 (
    echo  라이브러리를 설치합니다. 잠시 기다려주세요...
    pip install flask yfinance pandas numpy FinanceDataReader -q
    if %errorlevel% neq 0 (
        echo [오류] 라이브러리 설치 실패. 인터넷 연결을 확인해주세요.
        pause
        exit /b
    )
    echo  설치 완료!
) else (
    echo  라이브러리 확인 완료!
)

:: 내 PC의 로컬 IP 주소 찾기
echo  [2/3] 네트워크 주소 확인 중...
for /f "tokens=2 delims=:" %%A in ('ipconfig ^| findstr /i "IPv4" ^| findstr /v "127\." ^| findstr /v "169\.254"') do (
    set RAW_IP=%%A
    goto :ip_found
)
:ip_found
set LOCAL_IP=%RAW_IP: =%

:: Windows 방화벽에 포트 5000 허용 (이미 있으면 스킵)
netsh advfirewall firewall show rule name="StockMonitor_5000" > nul 2>&1
if %errorlevel% neq 0 (
    echo  [방화벽] 포트 5000 허용 규칙을 추가합니다...
    netsh advfirewall firewall add rule name="StockMonitor_5000" dir=in action=allow protocol=TCP localport=5000 > nul 2>&1
    if %errorlevel% equ 0 (
        echo  방화벽 규칙 추가 완료!
    ) else (
        echo  [안내] 방화벽 규칙 추가 실패 - 관리자 권한이 필요할 수 있습니다.
        echo        다른 PC에서 접속이 안 되면 "네트워크공유_설정(관리자).bat" 을 실행하세요.
    )
) else (
    echo  방화벽 규칙 확인 완료!
)

:: 브라우저 자동 열기 (3초 후)
echo  [3/3] 서버 시작 중...
echo.
echo  ══════════════════════════════════════════════════
echo   ★ 이 PC에서 접속:   http://localhost:5000
if defined LOCAL_IP (
    echo   ★ 다른 PC에서 접속: http://%LOCAL_IP%:5000
) else (
    echo   ★ 다른 PC에서 접속: ipconfig 명령으로 IP 확인 후
    echo                        http://[이PC의IP]:5000 접속
)
echo.
echo   ※ 다른 PC도 같은 Wi-Fi / 사내망에 연결되어 있어야 합니다.
echo   종료하려면 이 창을 닫으세요.
echo  ══════════════════════════════════════════════════
echo.

:: 3초 후 브라우저 열기 (백그라운드)
start /b cmd /c "timeout /t 3 > nul && start http://localhost:5000"

:: Flask 서버 실행
python app.py

pause
