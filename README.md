# ABO_MSDS

> **출처:** 이 저장소는 4인 팀 프로젝트 [EOCHAEEUN/ABO_MSDS](https://github.com/EOCHAEEUN/ABO_MSDS)의 fork입니다. 팀 과업(라벨 · 학습 · test 평가 · API · 검토 화면)은 팀원 4명이 함께 만들었습니다. 그 뒤 이 fork에서 더한 것은 양세윤 개인 확장입니다. 제조사 그룹 교차검증(`cv/`), 새 test 평가와 확인용 문서 봉인, Rule Engine 개선, 출력 보정(`core/repair.py`), 추출 작업 큐 · Compose 배포, vLLM 서빙, Case A 95건 CV, MCP 서버(`app/mcp_server.py`)가 여기에 속합니다. 경위는 `report/decisions_personal.md`(팀 과업 기간은 `report/decisions.md`)와 `cv/`의 사전 등록 · 보고서에 있습니다.

실제 MSDS(물질안전보건자료) 1~3항에서 핵심 5개 항목(제품명 · 성분 · GHS 분류 · 신호어 · H코드)을 고정 JSON으로 추출합니다. 추출 모델은 Qwen3-4B LoRA입니다. 추출 결과에 Rule Engine이 원문 근거와 검토 상태를 붙이고, 결과를 DB에 적재한 뒤 검토 화면에서 사람이 확정합니다. 모델은 자동 등록이 아니라 검토 보조로 씁니다. 작업 기준은 `docs/plan.md`이고, 작업 규칙은 `CLAUDE.md`입니다.

## 구조

```
PDF ─▶ core/ 텍스트 추출(1~3항 절단 · P문구 제거) ─▶ 프롬프트 v1
     ─▶ 모델 백엔드 app/backends/ (transformers 4bit · vLLM bf16 + Guided Decoding · 가짜 모델)
     ─▶ 출력 보정 core/repair.py ─▶ Rule Engine app/rules/ (스키마 · 원문 근거 · CAS 검증숫자 · H코드 · 일관성 · 함유량 합계)
     ─▶ DB(SQLite 또는 PostgreSQL, 4개 테이블 + 검토 기록) ─▶ 검토 화면 web/ (원문 대조 · 모델 전환 · 확정)
```

- **API · 작업 큐:** FastAPI(`app/main.py`)는 요청을 받아 Redis 큐에 넣고 바로 응답합니다. 추론은 별도 워커(`app/worker.py`)가 합니다. 서버나 워커가 죽어도 작업이 사라지거나 두 번 저장되지 않습니다(`test/compose_check.py`).
- **배포:** `compose.yaml`(화면 · API · 워커 · Redis · PostgreSQL, 기본은 가짜 모델)에 `compose.gpu.yaml`(transformers) 또는 `compose.vllm.yaml`(vLLM 서버 1대 + CPU 워커 여러 개)을 더해 씁니다.
- **스키마 동결:** 출력 JSON 키, 상태값(기재 · 자료없음 · 해당없음), DB 테이블 · 열 이름은 바꾸지 않습니다. 출력 스키마의 단일 기준은 `src/schema.py`입니다.

## 결과 요약

평가셋마다 방식과 런타임이 달라 수치를 섞어 보지 않습니다. 주지표는 `doc_exact_ext`(문서 완전 정답, 확장)입니다. 구간은 제조사 그룹 부트스트랩 95% 구간입니다.

| 평가 | 규모 | 비교 | 주지표 차이 [95% 구간] | 결론 | 근거 |
|---|---|---|---|---|---|
| 팀 test (봉인, 1회) | 31건 · 18그룹 | qlora_final vs base_fs | +0.032 [−0.138, +0.200] | few-shot과의 차이를 확인하지 못함. 입력 토큰 0.43배 | `report/final_table.md` |
| 그룹 CV (공개) | 45건 · 17그룹 | r1 vs base_fs | +0.156 [+0.000, +0.270] | 구간 하한이 0이라 개선을 확인하지 못함(seed 43 재학습은 [−0.042, +0.316]) | `cv/report.md` |
| 새 test (외부) | 50건 · 35그룹 | r1 vs base_fs | −0.004 [−0.105, +0.095] | few-shot과의 차이를 확인하지 못함. 입력 토큰 0.43배 | `cv/newtest/report.md` |
| **Case A CV** | **95건 · 52그룹** | **r4_bf16 vs base_fs** | **+0.053 [−0.049, +0.159]** | **개선을 확인하지 못함.** 악화 불허 필드 하락 없음, 입력 토큰 0.43배 | `cv/cv95/` |
| 체급 비교 (Few-shot) | 95건 · 52그룹 | 8B · 14B · 30B-A3B · 32B vs 4B | 최대 +0.000 [−0.138, +0.159] (32B) | 4종 모두 개선을 확인하지 못함. 체급이 클수록 스키마 준수율 하락 | `cv/scale/` |

- **"확인하지 못함"은 동등하다는 뜻이 아닙니다.** 판정 기준은 결과를 보기 전에 사전 등록했습니다(`cv/prereg_*.md`).
- **Case A(95건, 승 13 · 패 8 · 무 74):** 스키마 준수율이 0.811 → 0.926, 파싱률이 0.979 → 0.989(Guided Decoding을 쓰면 1.000)로 올랐습니다. 반면 구서식 12건에서는 주지표가 0.417 → 0.167로 떨어졌습니다. 외부 50건은 개발자 본인이 라벨링했고, 오류 경향을 본 뒤 설계했으므로 미노출 시험이 아닙니다. 미노출 확인용 holdout 17건(`cv/holdout/`)은 아직 열지 않았습니다.
- **체급 비교(같은 95건, Qwen3 few-shot, 사전 등록 `cv/prereg_scale.md`):** 4B → 8B → 14B → 30B-A3B(FP8) → 32B(FP8)로 키워도 주지표는 0.547 → 0.484~0.547로 4B를 넘지 못했고, 스키마 준수율은 0.800 → 0.589~0.716으로 떨어졌습니다. CAS 없는 성분(`nocas_f1`) · 신호어는 나아졌습니다. 병목이 체급 하나가 아니라고 보고, 추가 학습 없이 4B `r4_bf16_full`로 시연 · MCP 연동을 마무리했습니다(`report/decisions_personal.md` 2026-12-21).

**서빙 측정** (RTX 4090, val 10건, 워커 1개, `report/bench_serving.md`)

| 항목 | 동기 | 큐 · transformers 4bit | 큐 · vLLM bf16 |
|---|---|---|---|
| 접수 응답 중앙값(1건씩) | 37.5초 | 0.68초 | 0.81초 |
| 추론 시간 중앙값 | 34.5초 | 30.9초 | 4.9초 |
| 동시 5건 전체 완료 | 193.7초 | 194.8초 | 39.1초 |
| 서버 강제 종료 시 사라진 문서 | 5 / 5 | 0 / 5 | 0 / 5 |
| 실패한 추출 요청 | 2 | 2 | 0 |

큐 · vLLM 열은 런타임만 바꾼 것이 아닙니다. 모델(95건 전체 학습 `r4_bf16_full`) · 정밀도 · 디코딩도 함께 바뀌어, 속도 차이를 vLLM 하나의 효과로 볼 수 없습니다.

## 원칙

- **test 봉인:** test 문서 · 텍스트 · 정답은 저장소 밖에 둡니다. 개발 세션(사람 · AI 모두)은 열지 않습니다. 저장소에는 건수 · 그룹 수 · 해시 · 집계 수치만 커밋합니다. 외부 문서의 파일명 · 제조사 · 정답 값은 어떤 파일에도 적지 않습니다.
- **분할:** `data/splits.csv`가 유일한 기준입니다. 학습 · few-shot은 train만, 조건 선택은 val만 씁니다.
- **모델은 원문에 적힌 값만 읽습니다.** H코드 · 분류 · CAS를 지식으로 채우지 않습니다. 문서 밖 규칙(문구 → H코드, CAS 검증숫자)은 Rule Engine이 처리합니다.
- **공유 코드:** 전처리 · 프롬프트는 학습 · 평가 · 서빙이 `core/` 하나를 같이 씁니다. 프롬프트(`PROMPTS`)와 보정 규칙(`REPAIRS`)은 결과를 만든 버전을 고치지 않고 새 버전을 더합니다.
- **Git:** main에 직접 push하지 않고 작업 브랜치에서 PR로 병합합니다. `git add .` 대신 경로를 지정합니다. PDF · zip · 가중치 · `.env` · `*.db`는 커밋하지 않습니다.

## 처음 받을 때

```bash
git clone https://github.com/EOCHAEEUN/ABO_MSDS.git && cd ABO_MSDS
python3 -m venv venv && source venv/bin/activate && pip install -r requirements-cpu.txt   # GPU 학습 · 추론은 requirements.txt
git switch -c <prefix>/<작업>

# 검사 · 테스트(CPU)
python3 scripts/validate_labels.py data/labels
python3 scripts/check_splits.py
for f in test/test_*.py; do python3 "$f" || echo "실패: $f"; done   # CI와 같은 방식

# 검토 화면 (예시 모드)
npm --prefix web ci && npm --prefix web run dev

# 전체 스택(가짜 모델) — 자세한 것은 web/README.md
docker compose up -d --build --wait
```

- 한 폴더에서는 한 세션(사람 · AI)만 씁니다. 각자 따로 clone합니다.
- 원본 PDF(`data/raw/`)와 어댑터 가중치는 git에 없습니다. 팀 드라이브로 받습니다.
- 실제 모델 배포(GPU 서버 Compose, 또는 RunPod vLLM + SSH 터널)는 `docs/runpod_cv95_plan.md` 5절을 따릅니다. 로그인이 없으므로 포트를 외부에 직접 열지 않습니다.
- MSDS 질의(RAG, 1~16항 근거 검색)는 `docs/rag_question.md`의 Ollama · 인덱스 준비 후 씁니다.
- MCP 클라이언트(Claude Desktop · Claude Code)에서 추출 · 조회 · 확정을 부르려면 `docs/mcp_server.md`를 따릅니다(stdio, API를 HTTP로 감쌈).

## 파일트리

**데** 강덕우 · **규** 김건하 · **평** 양세윤 · **프** 어채은(PM) — 팀 과업 담당. `cv/` · 큐 · Compose · vLLM은 개인 확장입니다.

```
ABO_MSDS/
├── README.md · CLAUDE.md        # 과업 개요 · 작업 규칙
├── requirements*.txt            # GPU 전체 / CPU(CI) / MCP / RAG / 기타
├── core/                        # [평 · 데] 학습 · 평가 · 서빙 공용: 텍스트 추출 · 프롬프트 · 정규화 · 출력 보정
├── data/                        # [데 · 규] labels/ (train · val 정답), text/, splits.csv, sources.csv
├── pipeline/                    # [데] 증강 · JSONL · 학습(train_qlora.py) · 병합(merge_bf16.py), configs/
├── eval/                        # [평] 추론 · 채점 · 짝 비교 · 봉인 · 그룹 교차검증(cv.py)
├── cv/                          # 교차검증 · 새 test · Case A(cv95/) · 체급 비교(scale/) 결과와 사전 등록, holdout 봉인 목록
├── app/                         # [평] FastAPI · 작업 큐 · 워커 · DB · 모델 백엔드 · MCP 서버, rules/ [규] Rule Engine, rag/
├── web/                         # [프] 검토 화면 (Vite + React)
├── compose*.yaml · Dockerfile   # 배포(가짜 모델 / transformers GPU / vLLM)
├── scripts/                     # 라벨 · 분할 검사, 서빙 측정(bench_extract.py), runpod/ 실행 스크립트
├── src/schema.py                # 출력 스키마 단일 기준
├── test/                        # 회귀 테스트(CPU)
├── docs/                        # plan.md, 라벨링 노트, API 명세, 배포 · RunPod 가이드
├── runs/                        # 학습 기록(config · loss만 커밋)
└── report/                      # decisions(팀) · decisions_personal(개인 확장) · scores · final_table · failures · bench_serving · test_manifest
```

## Git 태그

- `label-rules-frozen`: 라벨 규칙 동결
- `split-frozen`: train · val 분할 확정
- `test-sealed`: test 정답 확정 · 봉인 해시 커밋 직후
