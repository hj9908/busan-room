@echo off
chcp 65001 > nul
cd /d "%~dp0"
title 부산 자취방 동네 추천

rem ---- 0) 압축을 풀지 않고 실행했는지 확인 ----
if not exist "app.py" (
  echo [안내] 압축파일 안에서 바로 실행하셨어요.
  echo        압축파일을 마우스 오른쪽 클릭 - "모두 압축 풀기" 로 먼저 풀고,
  echo        풀린 busan-room 폴더 안의 run.bat 을 실행해 주세요.
  pause
  exit /b 1
)

rem ---- 1) 파이썬 찾기 (py 런처 우선, 없으면 python) ----
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY (
  where python >nul 2>nul && set PY=python
)
if not defined PY (
  echo [오류] 파이썬이 설치되어 있지 않아요.
  echo https://www.python.org/downloads/ 에서 Python 3.10 이상을 설치하고
  echo 설치 화면에서 "Add python.exe to PATH" 를 꼭 체크한 뒤 다시 실행해 주세요.
  pause
  exit /b 1
)

rem ---- 2) 처음 한 번: 가상환경 만들기 ----
if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 처음 실행이라 가상환경을 만들어요...
  %PY% -m venv .venv || (echo [오류] 가상환경 생성 실패 & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
)

rem ---- 3) 패키지 설치 (처음이거나 requirements.txt가 바뀌었을 때만) ----
fc /b requirements.txt ".venv\installed_requirements.txt" >nul 2>nul
if errorlevel 1 (
  echo [2/3] 필요한 패키지를 설치해요. 1~3분 정도 걸려요...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo [오류] 패키지 설치 실패. 인터넷 연결을 확인해 주세요. & pause & exit /b 1)
  copy /y requirements.txt ".venv\installed_requirements.txt" >nul
)

rem ---- 4) 앱 실행 + 몇 초 뒤 브라우저 열기 ----
echo [3/3] 앱을 실행해요. 잠시 후 브라우저가 열려요.
echo        (이 창을 닫으면 앱이 꺼져요)
start "" cmd /c "timeout /t 5 >nul & start http://localhost:8501"
".venv\Scripts\python.exe" -m streamlit run app.py
pause
