#!/bin/bash
# macOS / Linux 실행 스크립트 (macOS는 더블클릭, Linux는 bash run_mac.command)
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "[오류] python3가 없어요. https://www.python.org/downloads/ 에서 설치해 주세요."; read -r; exit 1
fi
if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 처음 실행이라 가상환경을 만들어요..."
  python3 -m venv .venv && .venv/bin/python -m pip install --upgrade pip -q || { echo "[오류] 가상환경 생성 실패"; read -r; exit 1; }
fi
# 처음이거나 requirements.txt가 바뀌었을 때만 패키지 설치
if ! cmp -s requirements.txt .venv/installed_requirements.txt; then
  echo "[2/3] 필요한 패키지를 설치해요..."
  .venv/bin/python -m pip install -r requirements.txt && cp requirements.txt .venv/installed_requirements.txt \
    || { echo "[오류] 설치 실패. 인터넷 연결을 확인해 주세요."; read -r; exit 1; }
fi
echo "[3/3] 앱 실행 중... (이 창을 닫으면 앱이 꺼져요)"
( sleep 5; (open http://localhost:8501 2>/dev/null || xdg-open http://localhost:8501) ) &
.venv/bin/python -m streamlit run app.py
