# sheet-transposer

리드시트(악보 이미지·PDF)를 올리면 **음표와 코드를 원하는 키로 옮겨** 다시 그려 주는 macOS용 도구입니다.
가사와 제목은 원본 이미지를 그대로 잘라 새 악보의 음표 위치에 맞춰 붙이므로 글자 인식 오류가 없습니다.

## 동작 방식

| 단계 | 사용 기술 |
|---|---|
| 음표·마디·조표 인식 | [Audiveris](https://github.com/Audiveris/audiveris) (OMR) — 원본 좌표 정보(.omr)도 함께 사용 |
| 코드 기호 인식 | macOS Vision 문자 인식 (오선 위 영역만, 음표는 지우고 인식) |
| 가사·제목 | 원본 이미지에서 잘라 음표 위치(박자) 기준으로 배치 |
| 조옮김 | music21 — 원래 키 → 목표 키 으뜸음 사이의 음정을 철자까지 계산 (예: A→F = 장3도 아래, `C#/E#` → `A/C#`) |
| 렌더링 | verovio (MusicXML → SVG) |

박자 합이 맞지 않는 마디는 인식 오류 가능성이 있어 화면에 표시할 수 있고,
MusicXML로 저장해 MuseScore 등에서 수정할 수 있습니다.

## 요구 사항

- macOS (Apple Silicon 권장), Python 3.12, Node.js
- Audiveris 5.x: [릴리스 페이지](https://github.com/Audiveris/audiveris/releases)에서 `macosx-arm64.dmg`를 받아 `/Applications`에 설치
  (다른 경로라면 `AUDIVERIS_BIN` 환경변수로 지정). OCR 언어 데이터는 필요 없습니다.

## Backend (FastAPI)

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
.venv/bin/uvicorn main:app --reload --port 8000
```

API
- `POST /api/analyze` — 파일 업로드 → 분석 (페이지당 약 15~40초)
- `GET /api/jobs/{id}/render?target=A&direction=auto|up|down[&source=G&mode=major][&highlight=1]` — 페이지별 SVG
- `GET /api/jobs/{id}/musicxml?target=A` — MusicXML 다운로드

분석 결과는 `~/Library/Caches/SheetTransposer/jobs`에 저장되고 7일 뒤 정리됩니다.

## Frontend (Vite + React)

```bash
cd frontend
npm install
npm run dev      # 개발 서버 (백엔드: http://localhost:8000, VITE_API_URL로 변경 가능)
npm run build
```

## macOS 앱

```bash
macos/build_app.sh            # /Applications/Sheet Transposer.app 빌드·설치
```

앱을 실행하면 백엔드가 `http://127.0.0.1:8723`에서 시작되고 브라우저가 열립니다. 앱을 종료하면 서버도 종료됩니다.
앱은 이 저장소의 `backend/.venv`를 사용하므로 저장소를 옮기면 다시 빌드하세요.
