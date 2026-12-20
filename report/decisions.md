# 결정 기록  [어채은]

> 팀 과업 기간의 결정 기록이다. fork 뒤 양세윤 개인 확장(2026-11-27~)의 결정은 `report/decisions_personal.md`에 따로 둔다.

## 착수 회의

### 2026-09-28 · 재시작 분할과 test 구성 (PM 결정)

**분할 (train 35 · val 10)**
- 정답 43건(`data/gold_set/`)을 제조사 그룹 단위로 train 35건(9개 그룹) · val 8건(7개 그룹)으로 나누고, ITW 2건을 val에 더해 val 10건(8개 그룹)으로 한다.
- val 서식: 현행 5 · 수입품 국문판 5. plan 3.2의 "val에 구서식을 섞음"은 지키지 못한다. 구서식 6건이 모두 노루 계열이라 val에 넣으면 train에 구서식이 남지 않기 때문이다.
- val이 작으므로(10건 · 8개 그룹) r1 · r2 비교는 짝 비교 신뢰구간과 함께 보고, 1~2건 차이로 조건을 고르지 않는다.
- ITW 2건은 정답을 새로 만든 뒤 `check_splits.py --labels data/labels --final`을 통과시키고 `split-frozen` 태그를 단다. 그 전에 Base를 포함한 어떤 모델도 val에 돌리지 않는다(결과를 보고 분할을 바꾸지 않기 위해).
- 지금 `data/train.jsonl`(345건)은 val 8건이 들어간 43건 전부로 만든 것이라 r1 학습 전에 다시 만든다.

**test (18건, 파일럿 노출 문서)**
- 새 문서 수집이 불가하다. 파일럿에서 본 문서 중 재시작 train · val과 제조사가 겹치지 않는 국문 18건을 test로 쓴다.
- 파일럿에서 조건 선택용 val로 쓴 ITW 2건은 test에서 빼 val로 옮겼다(20건 → 18건).
- 재시작의 학습 데이터 · 라벨에는 쓰지 않은 문서다. 다만 파일럿에서 test · test2로 쓰여 정답을 열었고, 재시작에 가져온 코드(`core/normalize.py` 등)는 그 과정에서 만들어졌다. 이 노출 이력을 결론에 밝힌다.
- 결론 문구(plan 10절): "재시작 학습에 쓰지 않은 제조사 18건에서 학습의 이점이 확인됐다(파일럿 노출 이력 있음)".
- 보관: 저장소 밖(PM 로컬). 문서 목록 · 제조사 · 파일명은 평가가 끝날 때까지 저장소와 개발 세션에 넣지 않는다. 보고용으로 문서별 파일럿 노출 구분(파일럿 test / test2 / 그 밖)을 저장소 밖 목록에 둔다.
- 정답은 파일럿 정답을 열지 않고 원문에서 새로 만든다. 라벨링 · 2차 검수 담당은 따로 정한다.

### 2026-09-28 · 분할 확정 · few-shot · 정답 폴더 정리 · 학습셋 재생성

- **`split-frozen`**(`70dfc80`): train 35 · val 10 확정. `check_splits.py --final`은 당시 정답 위치인 `data/gold_set` 기준으로 통과했다.
- **few-shot** `KR-HANIL-002` · `KR-KUMHO-002`(파일럿과 같은 문서, 정답은 재시작 라벨)는 태그 직후 PR #17로 고정했다. Base 결과를 보기 전이다. 태그 메시지의 few-shot 표기는 이 PR을 가리킨다.
- **ITW 2건 정답 출처:** 09-23 라벨과 내용이 같다. 원문 PDF 1~3항과 항목별 대조로 값은 모두 맞음을 확인했다. 인정 여부: (PM 기입 — gold_set 43건 중 옛 라벨과 같은 문서 문제와 함께)
- **정답 폴더 정리:**
  - `data/gold_set/` → `data/labels/`(45건, 내용 변경 없음)
  - 09-23 옛 라벨 → `archive/labels_0923/` · `archive/val_en_0923/`
  - 옛 test 정답 `eval/test/`(20건)는 지금 test 문서의 옛 정답이 들어 있어 저장소에서 지웠다(보관하지 않음). 이제 스크립트 기본 경로(`data/labels`)가 재시작 정답을 가리키므로 `--label-dir`이 필요 없다.
- **학습셋 재생성:**
  - `pipeline/build_jsonl.py --seed 42 --secret 1 --renderers 6`(이전 생성과 같은 옵션)
  - train 35건 → 282예시(원본 포함 8.06배), val 10건 → 65예시
  - train 안의 val 문서 0건. 입력+정답 최대 3,149토큰(train) · 3,951토큰(val), 4096 초과 0건
  - r1(2 epoch, batch 1 · accum 8) 기준 약 70 step
- **`label-rules-frozen`**(`48d60ac`): `feat/train`의 규칙 수정(흡입 노출매체 부기, KR-NOROO-002 · 005 두 건 — 라벨 변경 없이 규칙을 라벨에 맞춤, PR #24)을 병합한 뒤 달았다. 분할 확정보다 늦게 단 이유: 규칙 파일(`data/labeling_rules.md`)이 라벨 작성 뒤에 정리되어, 라벨과 규칙 문장이 맞는지 확인하는 데 시간이 걸렸다.
- **#23 되돌리기는 실수다.** PR #22(이 정리 · 재생성)를 병합한 직후 GitHub 화면의 "Revert" 버튼을 잘못 눌러 #23으로 되돌렸다(17:21). 그 사이 main의 `train.jsonl`은 val 문서 8건이 섞인 옛 345예시로 돌아가 있었다. 이 PR로 #22 상태(`cb785c4`)를 복구한다. 학습셋은 #22와 같은 파일이다(sha256 `eb0cb2a8…`). 그 사이 학습은 돌리지 않았다.

## 2차 조건 결정

### 2026-09-29 · r2 = epoch 1, 추가 r3 = 프롬프트 v2_1 (PM 결정)

- **r2:** r1에서 `num_epochs` 2 → 1만 바꾼다(`pipeline/configs/r2.yaml`). 데이터 · 프롬프트(v1) · 나머지 설정은 r1과 같다. step은 70 → 35로 줄고, 학습률 일정도 35 step에 맞춰 줄어든다.
  - 근거: r1 train loss가 step 40 무렵부터 0.001~0.003이고, val loss가 1 epoch 끝 0.0271 → 2 epoch 끝 0.0293으로 올랐다(`runs/0928_r1/loss.csv`). val loss 점이 2개뿐이고 차이가 작아 근거는 약하다.
  - r1과 같은 기기(RTX 5070 Laptop)에서 돌린다.
- **r3 (추가 학습 1회, 상한 2회 초과):** r1에서 프롬프트만 v1 → v2_1로 바꾼다. epoch은 2(r1과 같음).
  - 사유: 규칙 10~14를 붙인 v2_1이 Base few-shot에서 GHS를 v1 수준으로 유지하고, train 35건 정답과 충돌하는 규칙이 없음을 확인했다(v2는 규칙 12가 KR-OCI-001과 충돌해 쓰지 않는다).
  - 학습 데이터는 v2_1 문구로 train · val JSONL과 증강 보고서를 따로 만든다. 증강 결과는 v1과 같고 system 메시지만 다르다.
  - `max_length`는 4096을 유지한다. v2_1 train 최장은 4096 안이라 학습 예시에는 영향이 없다. val은 NEOGEN-001 · 002의 14예시가 넘어서 r3의 val loss는 51예시 기준이고, r1 · r2(65예시)와 직접 비교하지 않는다. 필드 채점(추론)에는 영향이 없다.
  - 다른 기기에서 돌린다. 생성 시간은 기기가 다른 조건끼리 비교하지 않는다.
- **val 편향:** v2 · v2_1 문구는 val 오류를 보고 고쳤다. r3와 r1의 val 비교는 r3에 유리하게 기울 수 있다. 프롬프트는 v2_1에서 더 고치지 않는다.
- **채택 기준(결과 보기 전에 고정):** r2 · r3 각각 val에서 파싱률 · 핵심 필드가 모두 r1 이상일 때만 후보가 된다. 둘 다 후보면 문서 완전 정답(확장) · 짝 비교로 고르고, 문서 1~2건 차이면 "근거 약함"으로 적는다. 보고서에 "val에서 후보 3개(r1 · r2 · r3)를 비교해 골랐다"고 밝힌다.
- **test 대조군 프롬프트:** base_zs · base_fs는 v1, qlora_final은 학습에 쓴 버전으로 돌린다. val base_fs에서 v1이 악화 불허 필드(파싱률 · 스키마 · 제품명 · CAS F1 · pair F1) 기준으로 v2 · v2_1과 같거나 나아, 대조군을 약하게 만든 프롬프트로 비교하지 않기 위해서다. 비교군 프롬프트를 하나로 맞추려던 이전 방침을 바꾼다.
- **따로 처리:** 원문 "기존화학물질 번호: 2010-3-4223"에 원문에 없는 "KE-"를 붙이는 오류(v1부터, 프롬프트로 안 고쳐짐)는 Rule Engine 원문 근거 검사에서 잡는다.

### 2026-09-29 · r2(epoch 1) 결과: 후보에서 제외

- 학습: 35 step, 1,494초(42.7초/step), 최대 메모리 reserved 8.83 GiB(r1과 같음). val loss 0.0230(r1은 1 epoch 끝 0.0271, 2 epoch 끝 0.0293).
- val 채점(r1 → r2): 파싱률 1.00 → 1.00, 스키마 0.80 → 0.70, GHS F1 0.976 → 0.905, CAS · pair F1 0.970 → 0.970, nocas F1 0.750 → 0.800, 제품명 · 신호어 · H코드 같음, 문서 완전 정답 0.6 → 0.5(확장 0.5 → 0.5).
- 채택 기준(핵심 필드 모두 r1 이상)을 GHS에서 못 넘어 후보에서 뺀다.
- 차이는 문서 3건에서만 났다.
  - KR-ITW-002: 2항 소제목(물리적 위험성 · 건강 유해성 · 환경 유해성)을 분류명으로 넣어 GHS 3쌍이 틀렸다. GHS 하락은 모두 이 문서에서 나왔다.
  - KR-3DSYS-001: GHS `list_status`를 기재로 두고 목록을 비워 스키마 오류가 새로 생겼다.
  - KR-NEOGEN-001: CAS 없는 성분 오답이 3건 → 2건으로 줄었다.
- 문서 1~2건 차이라 epoch 1이 나쁘다는 근거로는 약하다. val loss가 낮아도 필드 채점이 나아지지 않았으므로 val loss로 조건을 고르지 않는다.

### 2026-09-29 · r3 val 결과 — 채택하지 않음

- **학습:** `runs/0929_r3/`(RTX 4060 Laptop, r1 · r2는 RTX 5070 Laptop), 70 step · 4,657초(66.5초/step), 최대 메모리 allocated 6.27 · reserved 8.76 GiB. 마지막 val loss 0.0259(51예시, r1과 직접 비교 안 함).
- **커밋 전 코드로 학습했다.** 학습 직전 작업 트리를 로컬 스냅샷(`git diff HEAD` · 학습셋 · `core/prompt.py` · 설정 · `train_qlora.py`의 sha256, 커밋 안 함)으로 남겼고, 이 커밋 직전에 sha256이 모두 같음을 확인했다. `config.json`의 git 상태는 `aeb24e6` + dirty다.
- **구현:** 프롬프트 버전별로 학습셋 · 출력 · 점수를 나눈다 — 학습셋 `data/prompt_v2_1/`(`build_jsonl.py --seed 42 --secret 1 --renderers 6 --prompt v2_1`, train 282 · val 65, sha256 `d38c9b5c…` · `7c9e1cd1…`), 설정 `pipeline/configs/r3.yaml`, 출력 `outputs/prompt_v2_1/qlora_r3/val/`, 점수 `report/scores_prompt_v2_1.csv`. 학습 · 추론은 JSONL · 어댑터의 프롬프트 버전과 문구 해시가 다르면 거부한다. v2_1 문구는 해시로 고정했다(`test/test_prompt.py`). v2 · v2_1의 val Base 결과는 `outputs/prompt_v2*/`, `report/scores_prompt_v2*.csv`에 있다.
- **입력:** r1 · r2 · r3의 val 입력 해시가 같다(`inputs_sha256` `6536e4c4…`). `268e4e4`의 `data/text` 수정 전 텍스트다.
- **val 결과 (r1은 v1, r3는 v2_1, 10건 · 8개 그룹):**

| 지표 | qlora_r1 | qlora_r3 | base_fs(v2_1) |
|---|---|---|---|
| 파싱률 | 1.00 | 0.90 | 1.00 |
| 스키마 준수율 | 0.80 | 0.60 | 0.80 |
| 제품명 | 0.90 | 0.80 | 0.80 |
| 신호어 | 0.90 | 0.80 | 0.90 |
| GHS F1 | 0.976 | 0.633 | 0.857 |
| H코드 F1 | 1.000 | 0.845 | 1.000 |
| CAS F1 · pair F1 | 0.970 | 0.833 | 0.828 |
| nocas F1 | 0.750 | 0.750 | 0.522 |
| 문서 완전 정답 | 0.60 | 0.30 | 0.40 |
| 무근거 생성 문서 | 0 | 1 | 0 |
| 입력 토큰 평균 | 1,942 | 2,388 | 4,729 |
| 생성 시간 평균(초)* | 28.9 | 49.1 | 27.2 |
| max_new_tokens 도달 | 0 | 1 | 0 |

\* r1은 RTX 5070, r3는 RTX 4060에서 돌아 생성 시간은 비교하지 않는다.

- **판정:** 채택하지 않는다. 채택 기준(plan 9절 단계 6: val에서 파싱률 · 핵심 필드가 모두 r1과 같거나 나을 때만)에서 nocas F1 외 모든 항목이 r1보다 낮다. 같은 v2_1 프롬프트의 base_fs보다도 파싱률 · GHS F1 · H코드 F1이 낮다.
- **r1과 달라진 문서 (r1 대비 r3가 새로 틀린 것):**
  - KR-NEOGEN-002: 성분 이명 목록(citrosodina / citrosodine / …)을 반복하다 `max_new_tokens` 2048에 닿아 JSON이 잘림 → 파싱 실패. 이 한 건이 제품명 · 신호어 · GHS · H코드 · CAS를 모두 떨어뜨렸다. r1은 이 문서의 핵심 필드를 모두 맞혔다.
  - KR-ITW-001 · 002: 분류명 앞에 "건강 유해성" · "환경 유해성" 묶음 제목을 붙여 GHS 쌍이 어긋남(r1은 둘 다 문서 완전 정답).
  - KR-SOTL-001: GHS가 해당없음인 문서에서 성분명을 분류명으로 넣어 GHS를 "기재"로 냄 → 무근거 생성 1건(r1은 문서 완전 정답).
  - KR-KCC-001: 원문 "67-63-0 / KE-29363"에서 KE 번호를 `cas_number`에 넣음(스키마 오류 · CAS 오답 1건). r1은 KE를 `ke_number`에 넣었다. 제품명 오답은 r1 · r3 공통(base_fs v2_1은 맞힘).
  - KR-3DSYS-001: 영업비밀 성분에 `cas_number`를 채워 스키마 오류.
- **해석의 한계:** 원인이 프롬프트 v2_1인지 학습 편차(기기 차이 포함)인지 이 결과로 가를 수 없다. val 편향(위 결정 항목: v2_1은 val 오류를 보고 고친 문구)이 r3에 유리하게 작용할 수 있었는데도 r3가 낮았다. 같은 설정 · seed로 다시 학습해도 val 몇 건이 달라진 파일럿 경험(plan 12절)이 있다. 다만 r1과의 차이가 1~2건 수준이 아니라 5건이므로 채택하지 않는 판단은 바뀌지 않는다.
- **이후:** r2(epoch 1) · r3(프롬프트 v2_1) 모두 후보에서 빠졌으므로 qlora_final 후보는 r1(프롬프트 v1)이다. 모델 고정(plan 9절 단계 7)은 PM이 정한다.

## 모델 고정 + Test 정답 확정

### 2026-09-29 · 단계 7: qlora_final = r1, eval/experiment.json 커밋 (PM 결정)

- **모델:** r2(epoch 1) · r3(프롬프트 v2_1) 모두 채택 기준 미달로 후보에서 제외됨(위 결정 항목). **qlora_final = r1(runs/0928_r1/adapter, 프롬프트 v1)**로 고정한다.
- **max_new_tokens = 2048(임시값 유지, 근거 기록):**
  - r1 토크나이저로 train · val 정답을 다시 재니 최장 969토큰, plan 6절 규칙(×1.3)으로는 1,260토큰.
  - 그런데 val에서 Base few-shot 실제 출력이 KR-NEOGEN-002에서 1,372토큰까지 나왔다(`outputs/base_fs/val/_log.jsonl`). 1,260으로 낮추면 비교군 출력이 test에서 잘릴 위험이 있어, 계획대로 규칙값을 쓰지 않고 임시값 2,048을 그대로 예외로 유지한다.
- **`eval/experiment.json` 커밋:** `max_new_tokens: 2048`, `adapter_sha256: a9a323416bc2548f44852458bd0afc2882be7b214b7c39205529a7a08c937547`(runs/0928_r1/adapter와 일치 확인), `prompt_version: "v1"`.
- 이걸로 test 추론(`eval/infer.py --split test`)이 코드적으로 가능해진다. 아직 test 담당의 텍스트 인계 · 별칭표 보강 · 서식 목록 확정은 남아 있다.

### 2026-09-30 · test 구성 확정 · 2차 검수 · 봉인 (test 담당)

- **구성: 31건 · 제조사 그룹 18개**(현행 15 · 영문 13 · 수입품 국문판 2 · 구서식 1). 1차 정답 34건(영문 14 · 국문 20)에서 원본 PDF가 없는 영문 1건과 val 제조사와 겹치는 국문 2건을 뺐다.
  - plan 3.3절의 "국문 18건"에 영문 13건을 더한 구성이다. test 담당이 plan의 국문 한정을 초기 내용으로 보고 영문을 포함했다. 영문은 plan 1절상 선택 과제(보고만)이므로 수치를 국문과 분리해 보고한다.
  - 국문 18건은 plan의 18건과 같은 범위(국문 20건 − val 겹침 2건)다.
- **2차 검수:** 31건 전수 원문 대조, 표가 복잡한 성분표는 페이지 이미지로 재확인. 정답 수정 2건(참고 필드: 긴급전화 1 · 권고 용도 1), 핵심 필드 수정 0건. 기록은 저장소 밖.
- **텍스트 추출:** 성공 26 · 실패 5(현행 2 · 영문 1 · 수입품 국문판 1 · 구서식 1). 사유 유형 — 3항 제목 형식 불일치 1 · 4항 제목 깨짐/번호 어긋남 3 · 2항 제목 앞 표시 문자 1. 입력에 P문구가 남은 문서 2건(영문). test 결과를 보고 전처리를 바꾸지 않도록 **그대로 봉인**했다. 추출 실패율 16.1%로 plan 10절 목표(10% 이하) 미달.
- **봉인:** `eval/seal.py --write` → `report/test_manifest.csv`, PR #54 머지(`f15f4ee`), tag `test-sealed`.

### 2026-09-30 · test 평가 1회 (base_zs · base_fs · qlora_final)

- RTX 4060 Laptop에서 비교군마다 1회 생성, 세 비교군 입력 해시 동일(`567459f9…`), 같은 채점기 · 별칭표로 최초 채점. max_new_tokens 도달 0건.
- **결론(plan 10절):** qlora_final 대 base_fs 주지표(doc_exact_ext) +0.032 [−0.138, 0.200] → **"few-shot과의 정확도 차이를 확인하지 못했다"**. 현행 서식 CAS F1 · pair F1이 base_fs보다 낮다(악화 불허 필드). 입력 토큰 비율 0.43.
- qlora_final 대 base_zs(참고): +0.323 [0.100, 0.539], 악화 필드 없음.
- 별칭표 밖 분류명은 보강하지 않고 최초 채점으로 보고한다.
- 결과: `report/final_table.md` · `report/test_analysis.md` · `report/scores.csv` · `report/paired.csv`.
- **PM 승인(2026-09-30):** 평가 종료. plan 3.1 · 3.2 · 3.3 · 9절, CLAUDE.md, data/README.md의 test 건수 표기를 31건(국문 18 · 영문 13)으로 고쳤다. plan 10절 결론 문구 표의 "18건" 문구는 결과 보기 전에 고정한 틀이라 그대로 두었다(해당 행은 이번 결론이 아님).
- **남은 확인:** 저장소 `data/sources.csv` · `docs/labeling_review_notes.md`에 test 문서 목록 · 서식 정보가 들어 있다(CLAUDE.md 공개 저장소 규칙과 충돌 가능). 평가가 끝났으므로 정리 여부는 PM이 정한다.

### 2026-09-30 · test 결과 문서가 개발 AI 세션에 첨부됨 (평가 종료 전, CLAUDE.md test 봉인 위반)

- **무엇:** qlora_final test 결과 정리 문서(서식별 점수 · 문서별 ID · 오류 내용 포함)가 개발 작업을 하던 AI 세션(Claude Code — 채점기 `--scores-csv` 옵션, 외부 API 비교군, 검토 화면 작업)에 첨부됐다. base_zs · base_fs의 test 실행 전이라 평가가 끝나지 않은 상태다.
- **즉시 조치:** 세션은 결과 정리 작업을 멈추고 PM에게 알렸다. 이 세션은 test 문서 ID · 제조사 · 값을 저장소 파일에 적지 않는다.
- **남은 비교군 보호:** base_zs · base_fs는 첨부 전에 고정된 설정(`eval/experiment.json` · `eval/fewshot.json` · 프롬프트 v1 · 채점기 · 별칭표)으로 돈다. 첨부 이후 이 설정을 바꾸지 않는다. 바꾸면 모든 비교군을 다시 돌리고 여기에 적는다.
- **채점기 해시 주의:** `feat/api-baseline`의 `eval/score.py` 수정(`--scores-csv`, 점수 파일 경로만 바꾸는 옵션)은 qlora_final test 채점 뒤의 변경이다. 남은 비교군 채점 전에 main에 병합되면 `_score_first.jsonl`의 `scorer_sha256`이 비교군 사이에 달라진다. test 평가가 끝난 뒤 병합한다.
- **보고:** 결론에 파일럿 노출 이력과 함께 이 노출을 밝힌다.
- **평가 종료 뒤 확인(2026-09-30):** 봉인(`f15f4ee`) 이후 main에서 바뀐 평가 관련 파일은 `eval/score.py`(`--scores-csv`, PR #55) 하나뿐이다. `experiment.json` · `fewshot.json` · 프롬프트 · 별칭표 · `core/` 전처리 · 정규화 · 스키마는 바뀌지 않았다. PR #55가 test 결과(PR #56)보다 먼저 병합됐지만 세 비교군 모두 병합 전 채점기(`fa4390dd…`, `f15f4ee` 기준으로 다시 계산해 일치 확인)로 채점됐다(`report/test_analysis.md`). 첨부로 인한 설정 변경은 없었다.

## 배포 경량화 (본 비교 밖)

### 2026-09-29 · 배포 경량화 트랙 조건부 추가 (PM 결정)

- r1(qlora_final, `adapter_sha256` `a9a32341…`)을 `nf4dq`로 병합한 뒤 AMD Quark 0.11 AWQ int4(`uint4_wo_128` = UINT4 · group 128 · 비대칭, 제외 층 없음, `bfloat16`, v → o 스케일링 제외)로 양자화해 val 10건에서 품질 유지 여부를 본다. 계획: `docs/deploy_quant_plan.md`(v2 + 점검 반영)
- plan 1절 제외 목록("Ollama · GGUF 변환")과 겹치는 범위 추가다. **G1~G3**(Ryzen AI hybrid 지원 · 컨텍스트 한도 · Qwen3-4B 지원) 중 하나라도 막히면 코드 작업 없이 종료하고 여기에 한 줄 남긴다.
- 병합 · 양자화 · val 확인은 RTX 5070 기기, 후처리 · OGA 추론은 NPU 노트북(AMD Ryzen AI 9 365)에서 한다. 기준선은 D0(5070에서 r1 재현) 결과로 정한다.
- 결과 보기 전에 고정한 것: 보정 데이터는 train만, 최대 3,200토큰(자르지 않음) · 128개(메모리 부족 시 64개). 잡음 바닥 k = D0과 r1 기록 사이에 문서 완전 정답 판정이 바뀐 문서 수. D4r(양자화 전 병합본 생성)은 필수. 판정 기준은 계획 5절.
- 본 비교표(`report/scores.csv` · `report/final_table.md`) · test 평가에 넣지 않는다. 결과는 `report/deploy/`에 "배포 경량화 결과"로 따로 적는다.
- 본 과제 필수 작업(test 평가 등) 뒤에 진행하고, 일정이 겹치면 이 트랙이 밀린다.

### 2026-09-29 · 배포 경량화 G1~G4 통과

- 근거: Ryzen AI 1.8.0 문서(LLM Overview · Pre-optimized Models · Preparing OGA Models · OGA Flow · 설치 안내)와 Hugging Face `amd/ryzen-ai-180-hybrid` 모음.
- **G1:** NPU 노트북 AMD Ryzen AI 9 365 = Ryzen AI 300 (STX/KRK), hybrid 지원. NPU 드라이버 요구 32.0.203.280 이상, 현재 32.0.203.329.
- **G2:** 입력 + 출력 ≤ 모델 `genai_config.json`의 `context_length`, hybrid는 설정으로 16K. val 최장 4,064토큰이라 4,096이어도 넘는 문서 없음.
- **G3:** `amd/Qwen3-4B_rai_1.8.0_hybrid` 있음(AWQ · group 128 · 비대칭 · UINT4). 지원 모델의 파인튜닝 버전은 공식 준비 절차 대상.
- **G4 → 계획 3.3절 수정(결과 보기 전):** Quark 0.11 · `transformers==4.57.6`, `uint4_wo_128`, `--data_type bfloat16`, 제외 층 lm_head → 없음(`--exclude_layers []`, AMD 안내 명령). Quark 0.11은 `qwen3` AWQ 설정이 비어 있어(None) 3쌍 매핑을 `--quant_algo_config_file`로 반드시 넘긴다. 스모크 모델은 hybrid 목록의 가장 작은 Qwen3인 1.7B로 바꾼다.
- 다음: 5070 기기 점검(어댑터 해시 · 패키지 · 입력 복원 · 메모리) → G5 스모크.

### 2026-09-30 · r1 병합본을 4bit(NF4)로 올려 서빙 속도 확인 (PM 승인, 기준은 결과 보기 전 고정)

- **이유:** 어댑터를 얹어 돌리면 같은 입력의 Base zero-shot보다 출력 토큰당 약 1.43배 느리다(val 10건 모두 1.33~1.48배, `outputs/*/val/_log.jsonl`). 병합하면 속도가 돌아오는지, 품질이 유지되는지 본다.
- **대상:** `runs/deploy_r1/merged_nf4dq`(r1 어댑터 `a9a32341…`를 NF4 복원 가중치에 병합, bf16 8.04GB). 8GB GPU에 bf16이 올라가지 않아 불러올 때 학습 · 추론과 같은 NF4 설정(double quant, compute bf16)으로 다시 양자화한다. 이때 LoRA 변화분 일부가 반올림으로 사라질 수 있다.
- **같게 둔 것:** val 10건, 입력 텍스트(r1 val 기록과 같은 `runs/deploy/text_r1`, `inputs_sha256` `6536e4c4…` — 지금 `data/text`는 `268e4e4`로 바뀌어 r1 입력과 다르다), 프롬프트 v1, greedy, max_new_tokens 2048, 베이스 토크나이저(리비전 `1cfa9a72…`), 같은 기기(RTX 5070 Laptop).
- **기록 위치:** 출력 `outputs/deploy/deploy_r1_merged_nf4/val/`, 점수 `report/deploy/scores_deploy.csv`. `report/scores.csv`에는 넣지 않는다.
- **채택 기준:** 서빙에 병합본을 쓰려면 val에서 파싱률 · 스키마 준수율 · 제품명 · 신호어 · GHS F1 · H코드 F1 · CAS F1 · pair F1이 모두 r1 이상이어야 한다. 하나라도 낮으면 어댑터를 얹는 현재 방식을 유지한다. 속도(출력 토큰당 시간)와 최대 GPU 메모리는 채택 조건이 아니라 보고 항목이다.
- **범위:** 공식 최종 모델(`qlora_final` = r1 어댑터)과 test 결과는 바뀌지 않는다. 병합본은 test에서 평가하지 않고 서빙 · 배포 변형으로 따로 보고한다.
- **결과(2026-09-30): 기준 미달 → 채택하지 않음.** 속도는 출력 토큰당 50.8 → 33.7 ms(Base zero-shot 수준), GPU 메모리 적재 2.49 · 최대 3.17 GiB. 그러나 스키마 0.80 → 0.50, GHS F1 0.976 → 0.373, CAS · pair F1 0.970 → 0.921로 떨어졌다(Base zero-shot과 같은 오류 모양). bf16 병합본 1건은 r1과 같았으므로 원인은 병합 뒤 NF4 재양자화로 본다. 서빙은 어댑터를 얹는 방식을 유지한다. 상세: `report/deploy/merged_nf4_val.md`

## 외부 API 비교군 (본 비교 밖)

### 2026-09-30 · gpt-5-mini val 비교 — 입력 불일치로 재실행

- **무엇이 틀렸나:** PR #55의 GPT 결과는 지금 `data/text`(`inputs_sha256` `4566ab6a…`)로 돌았고, 비교 대상(base_zs · base_fs · qlora_r1)은 `268e4e4` 이전 텍스트(`6536e4c4…`)로 돌았다. val 3건(KR-3DSYS-001 · KR-NEOGEN-001 · KR-SOTL-001)에서 GPT가 PDF 추출 오류를 손으로 고친 입력을 받았다.
- **조치:** `runs/deploy/text_r1`(r1 입력과 해시 일치)로 zero-shot · few-shot을 다시 돌려 `outputs/api/` · `report/api/`를 바꿨다. `eval/compare_api.py`는 입력 해시가 기준 조건과 다르면 거부하고, `eval/infer_openai.py`에 `--text-dir`을 넣었다.
- **실행 간 흔들림:** gpt-5 계열은 temperature를 고정할 수 없다. 입력이 같은 7건에서도 이전 실행과 비교해 문서 완전 정답(확장) 판정이 zero-shot 1건 · few-shot 2건 바뀌었고, 출력 문자열이 같은 문서는 7건 중 3건이었다. 1회 실행 수치는 문서 1~2건(0.1~0.2) 정도 흔들린다고 보고 읽는다.
- **재실행 결과(val 10건):** 문서 완전 정답(확장) r1 0.5 · gpt-5-mini few-shot 0.4 · zero-shot 0.2, GHS F1 0.976 · 0.907 · 0.731, CAS F1 0.970 · 1.0 · 1.0. r1 대비 짝 비교 구간은 모두 0을 포함한다. 상세: `report/api/openai_val.md`
