#!/bin/bash
# 한국 주식 모니터링 시스템 - Mac 실행 스크립트

# 이 스크립트 파일이 있는 폴더로 이동
cd "$(dirname "$0")"

echo ""
echo "╔══════════════════════════════════════╗"
echo "║   한국 주식 모니터링 시스템 시작 중   ║"
echo "╚══════════════════════════════════════╝"
echo ""

# Python 확인
if ! command -v python3 &> /dev/null; then
    echo "[오류] Python3이 설치되어 있지 않습니다."
    echo "  https://www.python.org 에서 설치해주세요."
    read -p "엔터를 눌러 종료..."
    exit 1
fi

# 라이브러리 설치 확인
echo "[1/2] 라이브러리 확인 중..."
python3 -c "import flask, yfinance, pandas, numpy" 2>/dev/null
if [ $? -ne 0 ]; then
    echo "라이브러리를 설치합니다..."
    pip3 install flask yfinance pandas numpy -q
fi
echo "라이브러리 확인 완료!"

echo ""
echo "[2/2] 서버 시작 중..."
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "접속 주소: http://localhost:5000"
echo "종료: Ctrl+C"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# 3초 후 브라우저 자동 열기
(sleep 3 && open "http://localhost:5000") &

# 서버 실행
python3 app.py
