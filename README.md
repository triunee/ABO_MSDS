# ABO_MSDS — MSDS 1~3항 구조화 추출

실제 MSDS(물질안전보건자료) PDF에서 1~3항의 핵심 5개 항목(제품명 · 성분 · GHS 분류 · 신호어 · H코드)을 고정 JSON으로 뽑습니다. 추출 모델은 Qwen3-4B LoRA입니다. Rule Engine이 결과에 원문 근거와 검토 상태를 붙이고, 결과를 DB에 쌓은 뒤 사람이 검토 화면에서 확정합니다. 모델은 자동 등록용이 아니라 **검토 보조**입니다.

> **출처와 기여 범위:** 이 저장소는 4인 팀 프로젝트 [EOCHAEEUN/ABO_MSDS](https://github.com/EOCHAEEUN/ABO_MSDS)의 fork입니다.
> - **팀 과업(2026-09-22~09-30):** 라벨 · 학습 · test 평가 · API · 검토 화면은 팀원 4명이 나눠 만들었습니다. 저(양세윤)는 **평가 · 서빙 담당**이었습니다.
> - **개인 확장(2026-10-30~12-21):** 팀 과업이 끝난 뒤 이 fork에서 혼자 이어 갔습니다. 경위는 `report/decisions_personal.md`에 있습니다.
> - 팀 과업 기간의 결정은 `report/decisions.md`에 있습니다.

## 한눈에 보기

- **질문:** 작은 모델(4B)에 LoRA를 학습하면, 같은 모델에 예시 2개를 주는 few-shot보다 MSDS를 더 정확히 읽는가?
- **답:** 다섯 가지 평가 모두에서 **"few-shot보다 낫다는 것을 확인하지 못했다"**입니다. 대신 LoRA는 입력 토큰이 few-shot의 0.43배이고, 스키마 준수율이 더 높았습니다. 모델을 32B까지 키워도 4B를 넘지 못했습니다.
- **이 결론을 믿을 수 있게 한 장치:**
  - 판정 기준을 결과를 보기 전에 커밋했습니다(사전 등록).
  - test 자료는 저장소 밖에 두고 해시로 봉인했습니다.
  - 차이는 문서가 아니라 제조사 그룹 단위로 부트스트랩해 구간으로 보고했습니다.
  - 규칙을 어긴 사건(test 자료가 개발 세션에 들어옴)도 지우지 않고 기록했습니다.
- **만든 것:** PDF 업로드 → 추출 → Rule Engine 검토 → DB 적재 → 사람 확정으로 이어지는 서비스입니다. 여기에 Redis 작업 큐 · 워커 · Docker Compose · vLLM 서빙 · MCP 서버를 붙였습니다.

## 내가 한 일

### 팀 과업 — 평가 · 서빙 담당 (2026-09-28~09-30)

| 한 일 | 무엇을 · 왜 | 근거 |
|---|---|---|
| 추론 · 채점기 | 조건별 추론과 채점을 만들었습니다. 채점은 필드별 F1에 더해 CAS 없는 성분(`nocas`), 다른 칸 오입력(EC 번호를 KE 칸에 넣는 등), 무근거 생성, 문서 완전 정답을 셉니다. 채점기를 고칠 때마다 회귀 테스트를 같이 고쳤습니다 | `eval/infer.py` · `eval/score.py` · `test/test_score.py` |
| test 봉인 · 짝 비교 | test 정답 · 텍스트 · 서식 · 그룹 목록을 **파일 이름 없이 내용 해시만** 커밋하고, 추론 · 채점이 봉인과 다른 자료를 받으면 돌지 않게 했습니다. test 출력은 저장소 밖에만 생기게 강제했습니다. 두 조건의 차이는 제조사 그룹 부트스트랩 95% 구간으로 냅니다 | `eval/seal.py` · `eval/paired.py` · `report/test_manifest.csv` |
| 조건 실험 | 프롬프트 버전(v2 · v2_1)을 v1을 덮어쓰지 않고 따로 쌓는 구조를 만들었습니다. PM이 정한 r2(epoch 1) · r3(프롬프트 v2_1)의 학습 설정을 만들고 val 결과를 판정했습니다. 둘 다 r1보다 낫지 않아 채택하지 않았습니다 | `core/prompt.py` · `pipeline/configs/` · `report/decisions.md` |
| test 평가 1회 | 모델 고정 뒤 비교군 3개(base_zs · base_fs · qlora_final)를 각 1회만 돌리고, 서식별로 나눠 보고했습니다 | `report/final_table.md` |

### 개인 확장 (2026-10-30~12-21)

팀 test는 31건 · 18그룹이라 구간이 넓었습니다(+0.032 [−0.138, +0.200]). 목표는 두 가지였습니다. "차이를 확인하지 못했다"를 더 단단한 근거 위에서 다시 확인하는 것, 그리고 실제로 쓸 수 있는 서비스로 만드는 것입니다.

**1. 평가를 더 넓고 엄격하게**

| 한 일 | 무엇을 · 왜 | 결과 | 근거 |
|---|---|---|---|
| 제조사 그룹 교차검증 | test를 다시 쓸 수 없으니 train · val 45건으로 제조사 그룹 5-fold CV를 돌렸습니다. 문서마다 그 제조사를 학습에서 뺀 모델로 채점합니다 | r1 − base_fs +0.156 [+0.000, +0.270]. 하한이 0이라 개선을 확인하지 못함. **seed만 바꿔도 45건 중 8건이 뒤집혀** 학습 잡음을 따로 쟀습니다 | `eval/cv.py` · `cv/report.md` |
| 보지 않은 서식 변형 | 학습 증강에 없는 변형 3종(레이아웃 · 값 표기 · 글자)으로 문서의 모양만 바꿔 다시 추론했습니다 | 하락이 모두 구간 안(예: 레이아웃 변형에서 r1 +0.022 [−0.061, +0.093]) | `eval/cv_perturb.py` · `cv/perturb/report.md` |
| Rule Engine 탐지율 | 모델이 틀린 문서 중 Rule Engine이 "검토 필요"로 표시한 비율을 쟀습니다 | r1 47.6%(10/21). 틀렸는데 OK로 통과하는 문서가 절반이라는 것을 수치로 확인했고, 그 뒤 원문 대조 검사를 더했습니다 | `eval/cv_rules.py` · `cv/rules.md` |
| 새 test 50건 | 새 문서 50건(35그룹)을 모아 직접 라벨링했습니다. **문서를 열기 전에** 판정 기준과 봉인을 커밋하고 평가했습니다 | r1 − base_fs −0.004 [−0.105, +0.095]. 차이를 확인하지 못함 | `cv/prereg_newtest.md` · `cv/newtest/report.md` |
| 확인용 문서 봉인 | 남은 17건(15그룹)은 열기 전에 비밀 키 해시로 봉인했습니다. 아직 열지 않았습니다 | — | `eval/seal_docs.py` · `cv/holdout/` |
| Case A 95건 CV | 45건과 새 test 50건을 합친 95건 · 52그룹으로 bf16 LoRA(`r4_bf16`) 5-fold CV를 다시 돌렸습니다 | +0.053 [−0.049, +0.159]. 개선을 확인하지 못함. 스키마 준수율은 0.811 → 0.926 | `cv/prereg_cv95.md` · `cv/cv95/` |
| 체급 비교 | 같은 95건에서 Qwen3 few-shot을 4B → 8B → 14B → 30B-A3B → 32B로 키웠습니다 | 4종 모두 4B를 넘지 못함. 체급이 클수록 스키마 준수율이 떨어짐 → **4B로 마무리** | `cv/prereg_scale.md` · `cv/scale/` |

**2. 모델 출력을 믿을 수 있게**

| 한 일 | 무엇을 · 왜 | 근거 |
|---|---|---|
| 원문 대조 검사 | 모델이 낸 CAS · H코드가 원문에 실제로 있는지 Rule Engine이 확인합니다. 원문에 없는 값을 만들어 내면 검토 필요로 표시합니다 | `app/rules/checks/source_codes.py` |
| 출력 보정 | 원문 값과 출력 규칙만으로 형식 실수(빈 분류명, CAS/KE 섞임 등)를 고칩니다. 지식으로 값을 채우지 않습니다. 결과를 만든 버전(v1)은 고치지 않고 새 버전(v2)을 더했고, 채점 · CV · 서빙이 같은 코드를 씁니다 | `core/repair.py` |
| 2항 분류 검증 | 3항 성분 함유량으로 혼합물 분류(피부 자극 · 눈 자극 · 피부 과민성)를 계산해 2항과 비교하고, 참고 정보로 보여 줍니다. 분류가 맞는지 판정하지는 않습니다 | `app/rules/mixture/` · `report/mixture_check.md` |

**3. 실제로 돌아가는 서비스로**

| 한 일 | 무엇을 · 왜 | 근거 |
|---|---|---|
| 작업 큐 · 워커 | 요청 안에서 30초 넘게 추론하던 구조를 Redis 큐 + 별도 워커로 나눴습니다. 결과 저장과 작업 완료를 한 트랜잭션으로 묶어, **서버를 강제 종료해도 문서가 사라지거나 두 번 저장되지 않습니다** | `app/worker.py` · `app/jobs.py` · `test/compose_check.py` |
| 배포 · CI | Docker Compose(화면 · API · 워커 · Redis · PostgreSQL)로 묶었습니다. SQLite도 그대로 지원합니다. GPU 없이 도는 CI를 붙였습니다 | `compose*.yaml` · `app/db.py` · `.github/workflows/` |
| vLLM 서빙 | 추론 백엔드 인터페이스(transformers · vLLM · 가짜 모델)를 만들고, vLLM에 JSON Schema Guided Decoding을 붙였습니다 | `app/backends/` |
| 서빙 측정 | 동기 · 큐(transformers) · 큐(vLLM)를 같은 방법으로 쟀습니다(아래 표) | `scripts/bench_extract.py` · `report/bench_serving.md` |
| MCP 서버 | Claude Desktop · Claude Code에서 추출 · 조회 · 확정을 부를 수 있도록 기존 API를 감싼 stdio MCP 서버를 만들고, 실모델로 연동을 확인했습니다 | `app/mcp_server.py` · `docs/mcp_server.md` |
| 클라우드 GPU 실행 | 학습 · 추론 · 측정을 RunPod 원샷 스크립트로 묶어 재현할 수 있게 했습니다 | `scripts/runpod/` · `docs/runpod_*_plan.md` |

## 결과

평가셋마다 방식과 런타임이 달라 수치를 섞어 보지 않습니다. 주지표는 `doc_exact_ext`(문서 완전 정답, 확장)입니다. 구간은 제조사 그룹 부트스트랩 95% 구간입니다.

| 평가 | 규모 | 비교 | 주지표 차이 [95% 구간] | 결론 | 근거 |
|---|---|---|---|---|---|
| 팀 test (봉인, 1회) | 31건 · 18그룹 | qlora_final vs base_fs | +0.032 [−0.138, +0.200] | few-shot과의 차이를 확인하지 못함. 입력 토큰 0.43배 | `report/final_table.md` |
| 그룹 CV (공개) | 45건 · 17그룹 | r1 vs base_fs | +0.156 [+0.000, +0.270] | 구간 하한이 0이라 개선을 확인하지 못함(seed 43 재학습은 [−0.042, +0.316]) | `cv/report.md` |
| 새 test (외부) | 50건 · 35그룹 | r1 vs base_fs | −0.004 [−0.105, +0.095] | few-shot과의 차이를 확인하지 못함. 입력 토큰 0.43배 | `cv/newtest/report.md` |
| Case A CV | 95건 · 52그룹 | r4_bf16 vs base_fs | +0.053 [−0.049, +0.159] | 개선을 확인하지 못함. 악화 불허 필드 하락 없음, 입력 토큰 0.43배 | `cv/cv95/` |
| 체급 비교 (Few-shot) | 95건 · 52그룹 | 8B · 14B · 30B-A3B · 32B vs 4B | 최대 +0.000 [−0.138, +0.159] (32B) | 4종 모두 개선을 확인하지 못함. 체급이 클수록 스키마 준수율 하락 | `cv/scale/` |

- **"확인하지 못함"은 동등하다는 뜻이 아닙니다.** 판정 기준은 결과를 보기 전에 사전 등록했습니다(`cv/prereg_*.md`).
- **Case A(95건, 승 13 · 패 8 · 무 74):** 스키마 준수율이 0.811 → 0.926, 파싱률이 0.979 → 0.989(Guided Decoding을 쓰면 1.000)로 올랐습니다. 반면 구서식 12건에서는 주지표가 0.417 → 0.167로 떨어졌습니다. 외부 50건은 제가 라벨링했고 오류 경향을 본 뒤 설계에 반영했으므로 미노출 시험이 아닙니다.
- **체급 비교:** 주지표는 4B 0.547, 나머지 0.484~0.547이었고, 스키마 준수율은 0.800 → 0.589~0.716으로 떨어졌습니다. CAS 없는 성분(`nocas_f1`) · 신호어는 나아졌습니다. 병목이 체급 하나가 아니라고 보고, 추가 학습 없이 4B `r4_bf16_full`로 시연 · MCP 연동을 마무리했습니다.

**서빙 측정** (RTX 4090, val 10건, 워커 1개, `report/bench_serving.md`)

| 항목 | 동기 | 큐 · transformers 4bit | 큐 · vLLM bf16 |
|---|---|---|---|
| 접수 응답 중앙값(1건씩) | 37.5초 | 0.68초 | 0.81초 |
| 추론 시간 중앙값 | 34.5초 | 30.9초 | 4.9초 |
| 동시 5건 전체 완료 | 193.7초 | 194.8초 | 39.1초 |
| 서버 강제 종료 시 사라진 문서 | 5 / 5 | 0 / 5 | 0 / 5 |
| 실패한 추출 요청 | 2 | 2 | 0 |

큐 · vLLM 열은 런타임만 바꾼 것이 아닙니다. 모델(95건 전체 학습 `r4_bf16_full`) · 정밀도 · 디코딩도 함께 바뀌어, 속도 차이를 vLLM 하나의 효과로 볼 수 없습니다.

## 배운 것

- **작은 평가셋에서는 "좋아졌다"고 말하기 어렵습니다.** seed만 바꿔도 45건 중 8건이 뒤집혔습니다. 그래서 판정마다 그룹 구간 · 승패무 · 악화 불허 필드를 함께 보고, 기준은 결과 전에 고정했습니다.
- **LoRA의 실익은 정확도보다 형식 안정성과 비용이었습니다.** 정확도 우위는 어느 평가에서도 확인하지 못했습니다. 반면 입력 토큰 0.43배와 높은 스키마 준수율은 반복해서 나왔습니다.
- **모델을 키우는 것보다 검토 흐름이 중요했습니다.** 32B도 4B를 넘지 못했고, 틀린 문서 중 Rule Engine이 잡는 비율은 절반 정도였습니다. 그래서 원문 대조 검사 · 출력 보정 · 사람 확정 흐름에 힘을 실었습니다.
- **봉인은 규칙만으로 지켜지지 않았습니다.** 봉인 대조 · 저장소 밖 출력 강제처럼 코드로 막는 장치를 두었는데도, test 자료가 개발 세션에 들어온 일이 두 번 있었습니다. 두 번 모두 숨기지 않고 경위와 조치를 기록했습니다(`report/decisions.md` 2026-09-30 · `report/decisions_personal.md` 2026-12-20).

## 구조

```
PDF ─▶ core/ 텍스트 추출(1~3항 절단 · P문구 제거) ─▶ 프롬프트 v1
     ─▶ 모델 백엔드 app/backends/ (transformers 4bit · vLLM bf16 + Guided Decoding · 가짜 모델)
     ─▶ 출력 보정 core/repair.py ─▶ Rule Engine app/rules/ (스키마 · 원문 근거 · CAS 검증숫자 · H코드 · 일관성 · 함유량 합계 · 2항 분류 검증)
     ─▶ DB(SQLite 또는 PostgreSQL) ─▶ 검토 화면 web/ (원문 대조 · 모델 전환 · 확정) · MCP 서버
```

- **API · 작업 큐:** FastAPI(`app/main.py`)는 요청을 받아 Redis 큐에 넣고 바로 응답합니다. 추론은 별도 워커(`app/worker.py`)가 합니다.
- **배포:** `compose.yaml`(화면 · API · 워커 · Redis · PostgreSQL, 기본은 가짜 모델)에 `compose.gpu.yaml`(transformers) 또는 `compose.vllm.yaml`(vLLM 서버 1대 + CPU 워커 여러 개)을 더해 씁니다.
- **스키마 동결:** 출력 JSON 키, 상태값(기재 · 자료없음 · 해당없음), DB 테이블 · 열 이름은 바꾸지 않습니다. 출력 스키마의 단일 기준은 `src/schema.py`입니다.

## 실행

```bash
git clone https://github.com/triunee/ABO_MSDS.git && cd ABO_MSDS
python3 -m venv venv && source venv/bin/activate && pip install -r requirements-cpu.txt   # GPU 학습 · 추론은 requirements.txt

# 검사 · 테스트(CPU, CI와 같은 방식)
python3 scripts/validate_labels.py data/labels
python3 scripts/check_splits.py
for f in test/test_*.py; do python3 "$f" || echo "실패: $f"; done

# 검토 화면(예시 모드)
npm --prefix web ci && npm --prefix web run dev

# 전체 스택(가짜 모델) — 자세한 것은 web/README.md
docker compose up -d --build --wait
```

- 원본 PDF(`data/raw/`)와 어댑터 가중치는 git에 없습니다.
- 실제 모델 배포(GPU 서버 Compose, 또는 RunPod vLLM + SSH 터널)는 `docs/runpod_cv95_plan.md` 5절을 따릅니다. 로그인이 없으므로 포트를 외부에 직접 열지 않습니다.
- MCP 클라이언트(Claude Desktop · Claude Code)에서 쓰려면 `docs/mcp_server.md`를 따릅니다.
- MSDS 질의(RAG, 1~16항 근거 검색)는 `docs/rag_question.md`를 따릅니다.

## 원칙

- **test 봉인:** test 문서 · 텍스트 · 정답은 저장소 밖에 둡니다. 개발 세션(사람 · AI 모두)은 열지 않습니다. 저장소에는 건수 · 그룹 수 · 해시 · 집계 수치만 커밋합니다. 외부 문서의 파일명 · 제조사 · 정답 값은 어떤 파일에도 적지 않습니다.
- **분할:** `data/splits.csv`가 유일한 기준입니다. 학습 · few-shot은 train만, 조건 선택은 val만 씁니다.
- **모델은 원문에 적힌 값만 읽습니다.** H코드 · 분류 · CAS를 지식으로 채우지 않습니다. 문서 밖 규칙(문구 → H코드, CAS 검증숫자)은 Rule Engine이 처리합니다.
- **공유 코드:** 전처리 · 프롬프트는 학습 · 평가 · 서빙이 `core/` 하나를 같이 씁니다. 프롬프트(`PROMPTS`)와 보정 규칙(`REPAIRS`)은 결과를 만든 버전을 고치지 않고 새 버전을 더합니다.
- **Git:** main에 직접 push하지 않고 작업 브랜치에서 PR로 병합합니다. PDF · zip · 가중치 · `.env` · `*.db`는 커밋하지 않습니다.

## 파일트리

팀 과업 담당은 **데** 강덕우 · **규** 김건하 · **평** 양세윤 · **프** 어채은(PM)입니다. **개인**은 fork 뒤 양세윤 개인 확장입니다.

```
ABO_MSDS/
├── core/          # [평 · 데] 텍스트 추출 · 프롬프트 · 정규화, [개인] 출력 보정(repair.py)
├── data/          # [데 · 규] labels/(train · val 정답), text/, splits.csv
├── pipeline/      # [데] 증강 · JSONL · 학습, [개인] bf16 학습 · 병합(merge_bf16.py)
├── eval/          # [평] 추론 · 채점 · 짝 비교 · 봉인, [개인] 그룹 CV(cv.py) · 변형 시험 · 새 test · vLLM 추론
├── cv/            # [개인] 교차검증 · 새 test · Case A(cv95/) · 체급 비교(scale/) 결과와 사전 등록, holdout 봉인
├── app/           # [평 · 프] FastAPI · DB, [규] rules/ Rule Engine, [개인] 작업 큐 · 워커 · 백엔드 · MCP 서버 · 원문 대조 · 2항 분류 검증
├── web/           # [프] 검토 화면 (Vite + React)
├── compose*.yaml  # [개인] 배포(가짜 모델 / transformers GPU / vLLM)
├── scripts/       # 라벨 · 분할 검사, [개인] 서빙 측정 · runpod/ 실행 스크립트
├── src/schema.py  # 출력 스키마 단일 기준
├── test/          # 회귀 테스트(CPU)
├── docs/          # plan.md, 라벨링 노트, API 명세, 배포 · RunPod · MCP 가이드
├── runs/          # 학습 기록(config · loss만 커밋)
└── report/        # decisions(팀) · decisions_personal(개인) · scores · final_table · bench_serving · test_manifest
```

## Git 태그

- `label-rules-frozen`: 라벨 규칙 동결
- `split-frozen`: train · val 분할 확정
- `test-sealed`: test 정답 확정 · 봉인 해시 커밋 직후
