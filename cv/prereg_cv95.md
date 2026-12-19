# Case A (95건 · 52개 제조사 그룹) 5-fold CV 및 vLLM 서빙 사전 등록

- 작성일: 2026-12-19. **RunPod Case A 학습을 시작하기 전에 커밋**해 조건·평가·판정 기준을 고정한다.
- 대상: 공개 `train + val` 45건(17그룹) + 평가가 완료된 외부 `newtest` 50건(35그룹) = **총 95건 · 52개 제조사 그룹**.
- `cv/holdout/` 17건(15그룹)은 이번 실험에서 **열지 않고 계속 미개봉 보존**한다. 팀 test(`report/test_manifest.csv`)도 사용하지 않으며 해시 대조로 유입을 차단한다.
- 공개 저장소이므로 외부 50건의 파일명 · 제조사명 · 원문 값 · 정답 값은 어떤 커밋에도 적지 않는다. 저장소에는 건수 · 그룹 수 · 해시 · 집계 수치만 커밋한다.

## 1. 목적과 질문

1. **학습 모델 개선:** 제조사 다양성을 5.8배(9→52그룹, fold당 학습 ~76건)로 넓히고 4bit NF4 대신 **순수 `bf16 LoRA (all-linear)` + 과적합 완화 정규화**(`pipeline/configs/r4_bf16.yaml`)를 적용하면, 같은 베이스 모델의 `base_fs` 대비 정확도 우위를 52개 제조사 그룹에서 통계적으로 확인할 수 있는가.
2. **서빙 · 시스템 개선:** `r4_bf16` 병합본을 `vLLM`(+ Guided Decoding) + `repair v2`로 서빙할 때, 기존 동기/`transformers` 워커 대비 지연시간 · 동시 처리량 · 스키마 준수율이 얼마나 개선되는가.

## 2. 데이터 · 분할 · 학습 조건 (고정)

- **분할:** `scripts/prepare_case_a_data.py`가 `eval/cv.py`의 `assign_folds(k=5, seed=42)`로 `split_group` 단위 5-fold 분할을 생성한다. 공개 45건과 외부 50건 사이에 `doc_id` · `split_group` 겹침 0건, 팀 test 해시 겹침 0건을 강제한다.
- **학습 JSONL:** `pipeline/build_jsonl.py --seed 42 --renderers 3 --secret 1 --prompt v1` (기존 8배 증강 × 2 epoch 과적합을 줄이기 위해 렌더러 3종으로 고정).
- **모델 설정:** `pipeline/configs/r4_bf16.yaml` (`Qwen/Qwen3-4B @ 1cfa9a72…`, `quantization: none`, `target_modules: [q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj]`, `lora_r: 16`, `lora_alpha: 32`, `lora_dropout: 0.05`, `learning_rate: 1.0e-4`, `weight_decay: 0.01`, `num_epochs: 2`, `max_length: 4096`).
- **병합:** `pipeline/merge_bf16.py`로 각 fold 어댑터를 `bf16` 베이스에 병합한 뒤 `vLLM`으로 추론한다.
- **few-shot:** `base_fs` 예시는 각 fold에서 평가 fold에 속하지 않는 **공개 문서 2건**만 사용한다(외부 문서를 few-shot에 넣지 않는다).

## 3. 비교군 (동일 입력 · 프롬프트 v1 · greedy · `max_new_tokens=2048`)

| 조건 | 설명 |
|---|---|
| `base_fs` | Qwen3-4B (bf16, vLLM) + 공개 train few-shot 2건 |
| `r4_bf16` | 95건 5-fold `bf16 LoRA` 병합본 (vLLM, raw) |
| `r4_bf16_guided` | `r4_bf16` + vLLM JSON Schema Guided Decoding (`src/schema.py`) |

- 위 3개 조건을 **원본 그대로** 채점한 결과와 **`--repair v2`** 적용 결과를 나란히 보고한다(순수 모델 개선분과 후처리 개선분 분리).
- 참고로 `source:extra`(기존 `newtest` 50건) 부분집합의 수치도 함께 기록해 기존 `r1`(36건 NF4 학습) 결과와 대조할 수 있게 한다(런타임 차이 명시).

## 4. 판정 기준 (결과 보기 전 고정)

- **주지표:** `doc_exact_ext`, 52개 제조사 그룹 부트스트랩 10,000회(seed 42) 95% 신뢰구간.
- **악화 불허 필드:** `parse_rate` · `schema_rate` · `product_name_acc` · `cas_f1` · `pair_f1`.
- **판정:**
  - `r4_bf16 vs base_fs`의 95% 구간 하한 > 0이고 악화 불허 필드 하락이 없을 때만 **"개선 확인"**.
  - 그 밖에는 **"개선을 확인하지 못했다"** + 사유와 입력 토큰 비율을 함께 적는다.

## 5. 서빙 벤치마크 (동일 RunPod RTX 4090)

1. `RUNS=2 bash scripts/runpod/bench.sh` (`f363dbb` 동기 vs `HEAD` Redis 큐 + `transformers` 워커 1개, val 10건)
2. 95건 전체 `r4_bf16_full` 단일 학습(`allow_no_val: true`) · 병합 → `vLLM` + 워커 4개(`RUNS=2`, val 10건) 속도 · 동시 5건 처리량 · 강제종료 복구 측정.

## 6. 한계 (보고서에 그대로 밝힌다)

- 외부 50건은 개발자 본인이 라벨링한 `newtest` 자료이며 2차 검수자가 없다.
- `newtest` 50건의 집계 결과(오류 경향)를 본 뒤 `r4_bf16`과 `repair v2`를 설계했으므로 완전 미노출 시험이 아니다. 진정한 미노출 확인이 필요할 경우를 위해 `cv/holdout/` 17건은 이번 실험에서 열지 않고 보존한다.
