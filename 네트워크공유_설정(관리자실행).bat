@echo off
chcp 65001 > nul
title 네트워크 공유 설정 (관리자)

:: 관리자 권한 확인
net session > nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo  ╔══════════════════════════════════════════════╗
    echo  ║  이 파일을 마우스 오른쪽 클릭 후               ║
    echo  ║  "관리자 권한으로 실행" 을 선택해주세요.        ║
    echo  ╚══════════════════════════════════════════════╝
    echo.
    pause
    exit /b
)

echo.
echo  ╔══════════════════════════════════════════════╗
echo  ║     주식모니터링 네트워크 공유 설정            ║
echo  ╚══════════════════════════════════════════════╝
echo.

:: 기존 규칙 제거 후 재추가
echo  [1/2] Windows 방화벽 포트 5000 허용 설정 중...
netsh advfirewall firewall delete rule name="StockMonitor_5000" > nul 2>&1
netsh advfirewall firewall add rule name="StockMonitor_5000" dir=in action=allow protocol=TCP localport=5000
if %errorlevel% equ 0 (
    echo  [OK] 방화벽 규칙 추가 완료!
) else (
    echo  [오류] 방화벽 설정 실패
)

:: 이 PC의 IP 주소 표시
echo.
echo  [2/2] 이 PC의 네트워크 주소:
echo  ──────────────────────────────────────────────
ipconfig | findstr /i "IPv4"
echo  ──────────────────────────────────────────────
echo.
echo  위 주소 중 192.168.x.x 또는 10.x.x.x 형태의 주소를
echo  다른 PC 브라우저에서 아래와 같이 입력하세요:
echo.
echo    예시: http://192.168.1.100:5000
echo.
echo  ★ 설정 완료! 이제 "주식모니터링_시작.bat" 를 실행하세요.
echo.
pause
