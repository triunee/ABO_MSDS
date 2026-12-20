# MCP 서버 실행 가이드 (개인 확장)

Claude Desktop · Claude Code 같은 MCP 클라이언트에서 MSDS 추출을 요청하고, 결과와 검토 상태를 보고, 사람이 정한 값을 확정합니다. 결정 경위는 `report/decisions_personal.md`(2026-12-20 · MCP 서버)에 있습니다.

```
MCP 클라이언트 ─stdio─▶ app/mcp_server.py ─HTTP─▶ API(app/main.py) ─Redis─▶ 워커(app/worker.py) ─▶ DB
   (맥)                    (맥)                     (맥 또는 GPU 서버. 원격이면 SSH 터널)
```

- MCP 서버는 기존 API를 HTTP로 감쌉니다. 모델 · DB · 큐는 MCP 서버 쪽에 없습니다. API 주소만 바꾸면 맥의 가짜 모델에도, 클라우드 GPU 서버에도 붙습니다.
- 전송은 **stdio만** 씁니다. MCP 서버는 포트를 열지 않습니다. API에도 로그인이 없으므로 API 포트를 외부에 열지 않습니다(원격이면 SSH 터널).

## 도구

| 도구 | 하는 일 | API | 쓰기 |
|---|---|---|---|
| `extract_pdf(path, model="qlora")` | 로컬 PDF 1건 추출 접수 → 작업 번호. `model`: `qlora` · `base` | `POST /extract` | 작업 접수 |
| `get_job(job_id, wait_seconds=0)` | 작업 상태. 끝날 때까지 최대 60초 기다릴 수 있음. 성공하면 문서 요약 | `GET /jobs/{id}` | |
| `list_jobs()` | 진행 중 · 최근 실패한 작업과 워커 상태 | `GET /jobs` | |
| `list_documents(limit=20)` | 적재된 결과 목록(제품명 · 모델 · 필드별 검토 상태 · 확정한 필드) | `GET /documents` | |
| `get_document(document_id, include_source_text=false)` | 핵심 5필드 값, 필드별 `review_status` · `reason_code` · 근거 원문, 참고 필드, 확정 기록 | `GET /documents/{id}` | |
| `confirm_fields(document_id, fields, list_status=None)` | 사람이 정한 값을 검토 기록(`msds_reviews`)에 저장 | `POST /confirm` | 확정 저장 |

**지키는 것**
- `extract_pdf`는 허용 폴더(`MSDS_MCP_ROOTS`, 기본 저장소 `data/raw` = train · val 원본) 안의 `.pdf`만 읽습니다.
  - 링크는 실제 위치로 판단합니다.
  - 올리기 전에 맥에서 봉인 해시(`report/test_manifest.csv`)를 대조합니다. 봉인된 test 문서는 API로 보내지도 않습니다. 해시 목록이 없으면 아무것도 올리지 않습니다.
- `confirm_fields`는 사용자가 대화에서 확정하라고 분명히 말한 필드만 넣도록 설명에 적었습니다. 클라이언트는 쓰기 도구이므로 호출마다 승인을 묻습니다.
  - 저장하기 전에, 확정값을 넣은 전체 JSON이 동결 스키마(`src/schema.py`)를 지키는지 검사합니다.
  - 모델 원본(`raw_json`)은 바뀌지 않습니다.
- `review_status`는 Rule Engine 판정입니다. 모델 출력은 검토 보조입니다.

## 맥에서 가짜 모델로 켜기

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-cpu.txt -r requirements-mcp.txt
```

**방법 1: Compose(화면까지 함께)**

```bash
docker compose up -d --build --wait     # 화면 · API: http://127.0.0.1:8080 (가짜 모델)
```

MCP 서버의 `MSDS_API_URL`은 `http://127.0.0.1:8080`입니다. 화면의 nginx가 API 경로를 넘겨 줍니다. MCP로 확정한 값은 화면(`workspace.html?mode=api`)에서 새로고침하면 보입니다.

**방법 2: 프로세스로 따로 켜기** (각각 다른 터미널, 저장소 루트에서)

```bash
docker run -d --rm --name msds-redis -p 127.0.0.1:6379:6379 redis:8.2.13-alpine
```

```bash
MSDS_DATA_DIR=data/db/fake python3 -m app.main serve
```

```bash
MSDS_BACKEND=fake MSDS_DATA_DIR=data/db/fake MSDS_FAKE_SECONDS=3 python3 -m app.worker
```

MCP 서버의 `MSDS_API_URL`은 `http://127.0.0.1:8000`(기본값)입니다.

- 가짜 모델은 텍스트가 val 문서와 같으면 저장된 val 출력을, 아니면 빈 JSON을 돌려줍니다. 시간 · 토큰은 성능 수치가 아닙니다.
- `data/raw`의 val PDF를 올리면 실제 모양의 결과(성분 · 분류 · H코드 · 검토 상태)를 볼 수 있습니다.

## 클라이언트에 등록

아래 `<저장소>`는 이 저장소의 절대 경로입니다. MCP 서버는 venv의 파이썬으로 파일 경로를 직접 실행합니다. 작업 폴더와 상관없이 돕니다.

**Claude Code**

```bash
claude mcp add msds -e MSDS_API_URL=http://127.0.0.1:8080 -e MSDS_MCP_ROOTS=<저장소>/data/raw -- <저장소>/venv/bin/python <저장소>/app/mcp_server.py
```

`claude mcp list`로 연결을 확인하고, 세션에서 `/mcp`로 도구 6개가 보이는지 봅니다.

**Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`, 저장 후 앱 재시작)

```json
{
  "mcpServers": {
    "msds": {
      "command": "<저장소>/venv/bin/python",
      "args": ["<저장소>/app/mcp_server.py"],
      "env": {
        "MSDS_API_URL": "http://127.0.0.1:8080",
        "MSDS_MCP_ROOTS": "<저장소>/data/raw"
      }
    }
  }
}
```

**시연 대화 예시**
1. "`<저장소>/data/raw/…pdf`를 qlora로 추출해 줘" → `extract_pdf` → `get_job(wait_seconds=30)`
2. "검토 필요한 필드와 근거를 보여 줘" → `get_document`
3. "제품명은 이 값으로 확정해 줘" → `confirm_fields`(승인 창) → 화면에서 새로고침해 확정 표시 확인

## 클라우드 GPU 서버에 붙이기 (작업 순서 5번)

GPU 서버에서는 API · 워커 · DB를 켭니다(`docs/runpod_cv95_plan.md` 5절). 맥에서는 SSH 터널로 API 포트만 가져옵니다. MCP 서버는 맥에서 돌리고 `MSDS_API_URL`만 터널 주소로 바꿉니다.

```bash
ssh -N -L 8080:127.0.0.1:8080 <GPU 서버 SSH>    # 서버 쪽 포트는 실제 구성에 맞춘다(Compose는 8080, app.main serve는 8000)
```

- 업로드되는 PDF는 허용 폴더(train · val 원본)의 것뿐이고, 봉인 문서는 맥에서 막힙니다.
- 시연이 끝나면 터널을 닫고 서버를 삭제합니다.

## 시험

```bash
python3 test/test_mcp_server.py      # Redis 없이: 허용 폴더 · 봉인 · 입력 검사 · API 꺼짐
```

```bash
docker run -d --rm --name msds-redis-test -p 127.0.0.1:6390:6379 redis:8.2.13-alpine
```

```bash
MSDS_TEST_REDIS_URL=redis://127.0.0.1:6390/0 python3 test/test_mcp_server.py
```

두 번째 시험은 MCP 클라이언트가 stdio로 MCP 서버를 켜고, API(uvicorn) · 워커(가짜 모델)를 별도 프로세스로 띄웁니다. 그 위에서 추출 → 대기 → 목록 → 조회 → 확정 → DB 행까지 확인합니다. CI는 SQLite와 PostgreSQL에서 한 번씩 돌립니다.

## 범위 밖

- HTTP · SSE 원격 MCP 전송, 인증. 원격 MCP는 로그인이 생긴 뒤에 다룹니다.
- `/ask`(RAG) · `/compare` · `/owner` · `/data` 도구, MCP 리소스 · 프롬프트.
- MCP 서버의 Compose 편입. 클라이언트가 stdio로 직접 켜므로 필요 없습니다.
- 실제 모델 측정. 이 서버는 추론하지 않습니다.
