# MSDS Lab 프런트엔드

랜딩페이지와 **문서 검토·문서 목록·MSDS 질의·데이터·실험 비교 화면을 모두 React JSX + CSS**로 구현합니다. 랜딩 화면은 `src/LandingPage.jsx`, 작업공간은 `src/workspace/`의 화면별 JSX에서 수정합니다. 각 화면은 CSS를 직접 import하며, 검토 상태·모달·검색·그래프를 React 상태와 이벤트로 처리합니다. `index.html`과 `workspace.html`에는 React를 연결하는 루트와 메타데이터만 둡니다.

## 실행

Node.js 20.19+ 또는 22.12+가 필요합니다. 저장소 루트에서 실행합니다.

```bash
npm --prefix web ci
npm --prefix web run dev
```

http://localhost:5173 에서 확인합니다. JSX·CSS 수정 사항은 개발 서버에 바로 반영됩니다. 소스 폴더를 `python -m http.server`로 직접 제공하거나 HTML 파일을 더블클릭하면 JSX가 변환되지 않습니다.

## 배포 빌드

```bash
npm --prefix web run build
npm --prefix web run preview
```

http://localhost:4173 에서 빌드 결과를 확인합니다. 산출물은 `web/dist/`에 생성됩니다. `index.html`과 `workspace.html`을 모두 빌드하므로 작업공간 링크도 유지됩니다.

FastAPI에서 제공할 때도 먼저 빌드합니다.

```bash
npm --prefix web run build
source venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

FastAPI는 `web/dist/`만 공개합니다. 다른 정적 서버를 사용한다면 해당 디렉터리를 웹 루트로 지정하세요.

- `/`: 작업공간과 같은 파스텔 배경·로고·카피바라, 반투명 내비게이션과 카드, 문서·추출 결과 비주얼, 프로젝트 소개, 실험 결과를 담은 랜딩페이지
- `/workspace.html#review`: 원문 미리보기, 추출 텍스트, 필드별 검토, 원문 근거, JSON
- `/workspace.html#documents`: 검색·필터, 선택 문서 미리보기, 검토 진행, CSV 다운로드, PDF 업로드
- `/workspace.html#question`: MSDS 1~16항 근거 기반 질의응답, 실행 경로, 검색 근거
- `/workspace.html#compare`: 실험 비교표, 지표 카드, 막대그래프·추이, 실험 선택

## 예시 모드와 저장

검토 작업공간의 기본은 **예시 모드**입니다. `src/workspace/data.js`의 문서 8건과 비교 수치는 사용자 제공 화면 기반의 UI 전용 예시이며 실제 추론·평가 결과가 아닙니다. 브라우저에서 train/val 라벨, 봉인된 test, 학습 결과를 읽지 않습니다. 랜딩페이지의 실험 표·차트는 재시작 뒤 평가 전이라 비워 두었습니다(파일럿 수치는 쓰지 않음). val 채점 뒤 `report/scores.csv` 값으로 채우며, 지표는 GHS F1·문서 정답률·스키마 준수율입니다. 점수 갱신 시 `src/LandingPage.jsx`의 표·차트·접근성 레이블을 함께 갱신해야 합니다. 일부 문서는 목록 정보만 제공하므로 나머지 필드는 자료없음으로 표시합니다. P문구는 추출 JSON에 포함하지 않습니다.

첫 문서에서 원문에 없는 `H335`를 삭제하거나 근거를 입력하고, 핵심 5필드 확정 후 **검토 완료 · 저장**을 누르면 해당 문서의 검토값이 브라우저 `localStorage`에 저장됩니다. 모델 원본 `extraction`과 담당자 수정값 `reviews`를 분리합니다. JSON 다운로드는 수정 반영값을, JSON 탭의 모델 원본 다운로드는 최초 모델 값을 내보냅니다. 참고 필드와 동결 스키마 키를 유지합니다.

원문 재현은 첨부 화면의 1쪽에 한정하며 나머지 페이지는 미제공으로 표시합니다. PDF 업로드는 최대 30MB, 한 번에 1개입니다. 업로드 창에서 PDF를 선택하면 바로 `업로드하고 추출`을 누르거나 먼저 로컬 PDF를 미리 볼 수 있습니다. 추출 시 `/extract` API로 전송하고 API 모드의 문서 목록으로 이동합니다. 진행 상태는 문서 목록 위 "추출 작업"에 보이고, 끝나면 문서가 목록에 추가됩니다. 추출 서버가 실행 중이어야 하며(아래 "추출 서버") 모델 추론·DB 저장은 워커가 합니다.

## 저장된 val 실험 결과 모드 (기본)

예시 모드(`?mode=api`가 아닐 때)는 `web/public/results/`의 결과 파일이 있으면 가상 예시 대신 **저장된 val 실험 결과**를 보여 줍니다. 파일이 없으면 예시 데이터로 돌아갑니다.

- `documents.json`: val 문서 × 조건(qlora_r1 · base_fs · base_zs)별 모델 출력, Rule Engine 검토 상태(핵심 5필드), 원문 근거. 파싱에 실패한 출력은 목록에서 빼고 `skipped`에 사유를 남기며, 화면을 열 때 알림으로 표시합니다.
- `compare.json`: `report/scores.csv`의 val 집계. 명세의 7개 값에 GHS F1(`ghs`) · 문서 완전 정답(`exact`)을 더했습니다.
- 다시 만들기(val 추론 · 채점 뒤, 저장소 루트): `python3 -m app.web_results`
- 문서 목록의 "모델" 열과 Split 필터(`val · QLoRA r1` 등)로 조건을 구분합니다. 원본 PDF가 연결되지 않은 결과는 "추출 텍스트" 탭을 자동으로 표시합니다. 저장된 `source_text` 전체와 선택한 필드의 근거를 함께 보여 주며, 쪽 번호가 없으면 항 위치를 표시합니다. `pdf_url`이 제공되면 원본 PDF를 볼 수 있습니다.
- 필드 상태는 네 가지로 표시합니다(`src/workspace/model.js`의 `fieldState`). Rule Engine 판정값은 바꾸지 않으며, `OK`를 정답으로 표시하지 않습니다.
  - **확인 필요**: Rule Engine이 `OK`가 아니거나, 원문 상태가 `기재`인데 추출된 목록이 비어 있음. 사유를 카드에 바로 보여 줍니다.
  - **원문에서 찾음**: `OK`이고 값의 근거가 있음. 이 항목만 한 번에 확정할 수 있습니다.
  - **직접 확인**: 자동으로 찾은 값의 근거가 없음
  - **확정됨**: 담당자가 확정함
- 문서를 열면 확인 필요 → 직접 확인 → 원문에서 찾음 순으로 먼저 볼 필드를 고르고, PDF를 그 근거 쪽으로 엽니다.
- 문서 목록의 상태는 `확인 필요 N`(남은 확인 필요 필드 수) · `검토 전` · `검토 중` · `검토 완료` · `추출 대기`이며, 상태 필터와 CSV도 같은 이름을 씁니다.
- **원본 PDF 보기:** 개발 · 미리보기 서버(`npm run dev` · `npm run preview`)가 `/pdfs/{doc_id}.pdf` 요청을 이 컴퓨터의 `data/raw/`에서 찾아 보냅니다(`web/vite.config.js`). PDF는 저작권 때문에 저장소에 넣지 않고 복사도 하지 않으므로, `data/raw/`에 PDF가 있어야 보입니다(팀 드라이브에서 받기). 결과 파일(`documents.json`)에 있는 문서만 보내며, 목록 밖 요청(test 문서 등)은 404입니다. `npm run build` 결과물(`web/dist/`)에는 PDF가 들어가지 않으므로, FastAPI로 서빙할 때는 같은 경로를 서버에 구현해야 합니다.
- 검토 · 확정값은 브라우저 `localStorage`에만 저장합니다(결과 파일이 바뀌면 초기화). DB 저장은 API 모드에서 합니다.
- val은 조건 선택용 결과이며 최종 보고 수치(test)가 아닙니다.

## 추출 서버

추출에는 Redis, 워커, API 세 가지가 필요합니다. 저장소 루트에서 터미널마다 하나씩 켭니다. 워커와 API는 **같은 컴퓨터에서 같은 환경 변수**로 켜야 합니다(`.env.example`의 `MSDS_` 항목).

```bash
docker run -d --name msds-redis -p 127.0.0.1:6379:6379 redis:8.2.13-alpine
```

```bash
python3 -m app.worker
```

```bash
python3 -m app.main serve
```

- GPU가 없으면 워커와 API 앞에 모두 `MSDS_BACKEND=fake MSDS_DATA_DIR=data/db/fake`를 붙입니다. 저장된 출력이나 빈 출력을 돌려주는 시험용이며 실제 추출이 아닙니다.
- 워커는 모델을 한 번 올리고 작업을 하나씩 처리합니다. GPU 1대에는 워커를 1개만 켭니다.
- 워커나 Redis가 꺼져 있어도 접수는 됩니다. 켜지면 접수한 순서대로 처리합니다.
- 처리 중에 워커가 죽으면 기본 60초 뒤 다른 워커(또는 다시 켠 워커)가 이어받습니다. 죽은 워커를 자동으로 다시 켜지는 않습니다.
- DB는 기본이 SQLite(`data/db/msds.sqlite`)입니다. PostgreSQL을 쓰려면 워커와 API에 모두 `MSDS_DATABASE_URL=postgresql://사용자@주소:포트/DB이름`과 `PGPASSWORD`를 줍니다. 표는 처음 연결할 때 만듭니다. 연결하지 못하면 503을 돌려주고 SQLite로 바꾸지 않습니다.
- 업로드한 PDF와 근거 파일은 어느 DB를 쓰든 저장 폴더(`MSDS_DATA_DIR`)에 있습니다. 근거 파일 이름이 문서 번호이므로 DB를 바꾸거나 비울 때는 저장 폴더도 새로 지정합니다.
- 가짜 모델은 PostgreSQL의 DB 이름이 `fake`로 끝날 때만(예: `msds_fake`) 시작합니다.

### Docker로 한 번에 켜기

화면 · API · 워커 · Redis · PostgreSQL을 함께 켭니다. 먼저 `.env.example`을 `.env`로 복사하고 `POSTGRES_PASSWORD`를 정합니다.

```bash
docker compose up -d --build --wait
```

`http://localhost:8080/workspace.html?mode=api`로 엽니다. 이 컴퓨터에서만 접속할 수 있습니다. 로그인이 없으므로 다른 컴퓨터에 열지 마세요.

- **기본은 가짜 모델입니다.** 추출 결과는 시험용이며 성능이 아닙니다.
- **실제 모델(NVIDIA GPU, amd64):** `runs/0928_r1/adapter`에 어댑터를 두고 `.env`에 `COMPOSE_FILE=compose.yaml:compose.gpu.yaml`을 적은 뒤 같은 명령을 씁니다. 기반 모델은 처음 켤 때 내려받습니다. 데이터는 가짜 모델 쪽과 따로 저장됩니다. **GPU 컨테이너는 아직 실제로 켜 보지 않았습니다.**
- 워커가 죽으면 자동으로 다시 켜집니다. 모델을 올리지 못하면 켜지고 꺼지기를 되풀이하므로 `docker compose logs worker`로 원인을 봅니다. 대기 중인 작업은 남아 있습니다.
- `docker compose stop`과 `down`은 하던 작업이 끝날 때까지 최대 6분 30초 기다립니다. `MSDS_JOB_TIMEOUT`을 늘리면 `compose.yaml`의 `stop_grace_period`도 늘립니다.
- **`docker compose down -v`는 DB와 업로드한 파일을 모두 지웁니다.** `-v`가 없으면 남습니다.
- 질의응답(`/ask`)과 val 재생 결과의 원본 PDF 보기는 컨테이너에 없습니다.

백업은 켜진 상태에서 하고, 복원은 비어 있는 서버에만 됩니다. DB와 파일을 함께 다룹니다.

```bash
scripts/compose_backup.sh save data/db/backup/2026-12-19
```

```bash
scripts/compose_backup.sh restore data/db/backup/2026-12-19
```

구성을 고치면 아래로 확인합니다. 따로 켰다가 지우므로 쓰고 있는 데이터는 건드리지 않습니다(CI도 같은 것을 돌립니다).

```bash
python3 test/compose_check.py
```

## 실제 API 연결 계약

`http://localhost:8000/workspace.html?mode=api#documents`로 API 모드를 선택합니다. `app/main.py`가 문서 조회·PDF 추출·확정 저장 API와 빌드된 프런트엔드를 제공합니다. Vite 개발 서버에서는 `web/vite.config.js`가 API 요청을 로컬 FastAPI 서버로 전달합니다. 서버가 없거나 요청이 실패하면 오류를 표시하며 예시 데이터로 대체하지 않습니다.

| 호출 | 요청 | 응답 |
|---|---|---|
| `GET /documents` | 없음 | `{ "documents": [Document, ...] }` |
| `GET /documents/{id}` | 없음 | `{ "document": Document 또는 null, "document_id", "file_name", "model_name", "reason" }` (화면은 쓰지 않음. MCP 서버용) |
| `POST /extract` | `multipart/form-data`: `file` PDF, `model` (`base`/`qlora`) | `{ "job": Job, "created": bool, "worker": 상태 }` |
| `GET /jobs` | 없음 | `{ "jobs": [Job, ...], "worker": 상태 }` (진행 중 · 최근 실패) |
| `GET /jobs/{id}` | 없음 | `{ "job": Job, "document": Document 또는 null }` |
| `POST /confirm` | `{ "document_id": id, "reviews": {...}, "confirmed_fields": [...] }` | 성공 시 JSON 또는 204 |
| `POST /owner` | `{ "document_id": id, "owner": "어채은" }` (팀원 4명 또는 `"미지정"`) | `{ "document_id": id, "owner": "..." }` |
| `POST /compare` | `{ "document_id": id, "split": "val", "subset": "all" }` | 아래 비교 응답 |
| `POST /ask` | `{ "question": "..." }` | `{ "answer": "...", "path": [...], "evidence": [...] }` |

모든 경로는 같은 origin의 루트입니다. 백엔드 라우터는 `app/main.py`의 정적 파일 mount **앞에** 등록하세요. 기존 서버의 응답 구조가 다르면 `src/workspace/api.js`에서 변환합니다. 백엔드는 `src/schema.py`로 검증하며 프런트 입력 검사는 사용 편의용입니다.

`Document`는 다음 구조입니다. `src/workspace/data.js`의 `demoDocuments()`가 완전한 예시입니다.

```js
{
  id: "document-1",
  file_name: "sample.pdf",
  language: "한국어",
  page_count: 16,
  submission_number: "...",
  revision_date: "2025.08.12",
  extracted_at: "2025.08.12 10:24",
  updated_at: "2025.08.12 14:37",
  owner: "검토 담당자",
  split: "val",
  model_name: "qlora",
  generation_seconds: 7.2,
  output_tokens: 412,
  extraction: { /* src/schema.py의 MSDSLabel JSON, 모델 원본 */ },
  source: null, // 예시 HTML 재현용. 실 문서는 pdf_url과 rule_results 사용
  pdf_url: "/files/document-1.pdf",
  confirmed_fields: ["product_name", "ingredients"],
  reviews: {
    product_name: {
      confirmed_value: { value: "제품명", source_status: "기재" },
      confirmed_at: "2026-09-26T00:00:00.000Z"
    }
    // 리스트 필드 수정에는 list_status: "기재" 등도 포함
    // 근거를 지정하여 유지한 경우 evidence: { page, source_text } 포함
  },
  rule_results: {
    product_name: {
      review_status: "OK", // OK | REVIEW_REQUIRED | SOURCE_CHECK_REQUIRED
      reason_code: null,
      page: 1,
      section: "1항 가.",
      source_text: "제품명"
    }
    // 나머지 4개 필드도 동일 구조
  }
}
```

브라우저 PDF 뷰어는 페이지·확대 및 선택을 자체 제공하며 텍스트 위치 자동 강조는 지원하지 않습니다. 화면 재현용 HTML과 추출 텍스트 모드에서 필드별 강조를 제공합니다. 실제 PDF 좌표 강조가 필요하면 별도 PDF 렌더러를 연동하세요.

비교 응답에는 `experiments`, `executed_at`, `split`, `subset`을 포함합니다. 각 experiment에는 `id`, `name`, `short`, `condition`, `parsing`, `schema`, `cas`, `pair`, `hcode`, `seconds`, `tokens`가 필요합니다. 비율/F1은 0~100 단위, 시간은 초입니다. 카드 증감은 첫 실험 기준 퍼센트포인트, 생성 시간 증감은 상대 변화율입니다. 서로 다른 평가셋의 수치를 합산하지 않습니다. UI는 봉인된 Test 평가를 요청하지 않습니다.

## 파일 구성

- `src/LandingPage.jsx` · `src/landing-page.css`: 랜딩페이지
- `src/main.jsx`: 랜딩페이지 React 진입점
- `src/workspace-main.jsx`: 작업공간 React 진입점
- `src/workspace/Workspace.jsx`: 작업공간 화면 분기·공통 레이아웃
- `src/workspace/ReviewPage.jsx`: 필드 검토, 원문 근거, JSON, 확정·저장
- `src/workspace/DocumentsPage.jsx`: 문서 목록·검색·필터·미리보기·요약
- `src/workspace/QuestionPage.jsx` · `question-page.css`: 근거 기반 질의응답·실행 경로·검색 근거
- `src/workspace/ComparePage.jsx`: 실험 표·카드·막대그래프·추이
- `src/workspace/PreviewPanel.jsx`: 원문 재현·PDF·추출 텍스트
- `src/workspace/WorkspaceDialogs.jsx`: 필드 편집·근거 지정·업로드·비교 설정 모달
- `src/workspace/ui.jsx` · `icons.jsx`: 공통 JSX 컴포넌트와 SVG 아이콘
- `src/workspace/WorkspaceContext.jsx` · `useWorkspaceController.js`: React 상태와 화면 동작
- `src/workspace/model.js`: 검토값 합성·입력 검증·다운로드 유틸리티
- `src/workspace/api.js`: API 호출, 예시 저장, PDF 로컬 미리보기
- `src/workspace/data.js`: UI 전용 예시 데이터, 필드·지표 정의
- `src/workspace/workspace.css`: 작업공간 공통 스타일·반응형 레이아웃
- `src/workspace/review-refresh.css`: 첨부 화면 기반 사이드바·검토 화면 스타일
- `src/workspace/review-guide.css`: 상태 배지·검토 요약·필드 카드·목록 편집 표 스타일
- `index.html` · `workspace.html`: 메타데이터와 React 루트만 포함하는 실행 진입점
- `vite.config.js`: React 플러그인과 두 진입점 빌드 설정
- `package.json` · `package-lock.json`: 실행 명령과 고정 의존성
- `dist/`: 배포용 빌드 결과, Git 제외

랜딩페이지 상단 메뉴는 소개·검토 예시·실험 결과 섹션으로 이동합니다. 검토 버튼과 미리보기는 검토 작업공간에, 실험 비교 링크는 비교 작업공간에 연결됩니다. 작업공간에는 문서 검토·문서 목록·MSDS 질의·데이터·실험 비교를 오가는 좌측 사이드바가 있으며, 로고를 누르면 랜딩페이지로 돌아갑니다. 문서 검토 화면은 맨 위 요약과 필드 카드로 구성하고, 성분 · 분류 · 문구는 표에서 행 단위로 수정합니다(저장 형식은 출력 스키마 그대로). 일괄 확정은 Rule Engine이 `OK`로 판정하고 근거가 있는 미확정 필드에만 적용됩니다. 키보드 포커스, 표 헤더, 입력 레이블, 모달, 상태 알림, 모바일 레이아웃을 제공합니다. CSV는 UTF-8 BOM을 포함해 Excel에서 열 수 있으며 수식으로 해석될 수 있는 셀은 이스케이프합니다.
