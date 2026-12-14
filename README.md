# 한러 양방향 실시간 자막 통역

마이크 또는 MP3·WAV 음성을 입력하여 한국어와 러시아어 사이의 번역 자막을 표시합니다. Gemini 3.5 Live Translate의 초안을 왼쪽에 먼저 보여 주고, Gemini 3.8 Flash가 문장 단위로 보정한 자막을 오른쪽에 갱신합니다.

## Windows에서 실행

Python 3.14와 인터넷 연결, 위 모델을 호출할 수 있는 Gemini API 키가 필요합니다. 이 폴더에서 PowerShell을 열고 실행하세요.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_interpreter.py
```

브라우저에서 **API 키 입력 / 변경**을 눌러 키를 설정하고 통역 방향과 입력 방식을 선택하세요. 파일을 고르거나 마이크 권한을 허용하고 **통역 시작**을 누르면 됩니다. 브라우저가 열리지 않으면 터미널의 `Open:` 주소를 여세요.

음성은 Gemini API로 전송됩니다. 세션에서 생기는 음성·자막 기록은 기본적으로 `browser_sessions_bidirectional/`에 저장됩니다.

## 코드 위치

- `run_interpreter.py` — 실행과 방향 선택
- `browser_ui.py`, `web_app/web/` — 브라우저 화면, 마이크와 파일 입력
- `web_app/russian_to_korean.py`, `web_app/korean_to_russian.py` — 방향별 통역·후보정
- `web_app/prompts.py` — Flash에 전달하는 양방향 보정 지침
- `web_app/server.py`, `web_app/live_translate.py` — 로컬 서버와 Live Translate 설정
