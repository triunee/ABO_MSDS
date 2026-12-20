# RunPod 실행 가이드 — Qwen3 체급별 Few-shot 비교 + 시연 · MCP 실모델 마무리

> **사전 등록:** [cv/prereg_scale.md](../cv/prereg_scale.md)
> **목적:** RunPod Pod **1회(약 2.5~3시간)** 안에서 ① `Qwen3` 체급별 Few-shot 95건 비교(선택지 A)를 끝내고, ② 같은 Pod를 그대로 이어 써서 `r4_bf16_full` 실제 모델 시연 녹화 · MCP 실모델 연동(고도화 5단계)까지 마무리한다.

---

## 1. 예상 시간 · 비용 · 권장 사양

- **권장 GPU:** `NVIDIA L40S 48GB × 1` (Ada cc 8.9 — `bfloat16` 및 `FP8` 네이티브 지원)
  - 대안: `A40 48GB × 1` (Ampere cc 8.6 — 시간당 단가가 저렴하지만 FP8 네이티브 미지원. 스크립트가 자동으로 `4B · 8B · 14B` 3종만 실행)
- **CUDA / 이미지:** CUDA 13.0 이상, Ubuntu 24.04 PyTorch 템플릿
- **볼륨 (`/workspace`):** 최소 **60GB** 이상 권장 (`CLEAN_HF_CACHE=1` 기본값으로 추론 끝난 모델의 HF 캐시를 자동 정리, 4B만 시연용으로 유지)

| 단계 | 내용 | 예상 시간 (L40S) |
|---|---|---:|
| 1. 세팅 | venv · `torch` · `vllm` · 95건 분할 준비(JSONL 생략) | ~15분 |
| 2. 체급 비교 5종 | `4B` · `8B` · `14B` · `30B-A3B-FP8` · `32B-FP8` 각 95건 추론 + 집계 | ~1시간 40분 ~ 2시간 |
| 3. 시연 · MCP 확인 | `r4_bf16_full` vLLM 기동 + Mac SSH 터널 → 웹 시연 녹화 · Claude MCP 확인 | ~30분 |
| **합계** | **1회 Pod로 전체 완료** | **약 2.5 ~ 3시간** |

- **예상 비용:**
  - `L40S 48GB` (Community ~\$0.79/hr · Secure ~\$1.09/hr): **약 \$2.0 ~ \$3.3** *(약 2,900 ~ 4,800원)*
  - `A40 48GB` (`4B · 8B · 14B` 3종, Community ~\$0.35/hr · Secure ~\$0.59/hr): **약 \$0.7 ~ \$1.5** *(약 1,000 ~ 2,200원)*

---

## 2. 로컬(Mac) 준비물 확인

기존 `cv95` 실행 때 만든 파일이 이미 로컬에 남아 있으면 그대로 재사용한다.

- `~/cv95_input.tar.gz` — `abo_newtest/` + `val_pdfs/` 포함 ([docs/runpod_cv95_plan.md](runpod_cv95_plan.md) 2-2절)
- `~/cv95_results/r4_bf16_full_adapter.tar.gz` — 95건 전체 학습 최종 어댑터 (2단계 시연용)

없을 때만 `abo_newtest` 묶음을 다시 만든다(`cv/holdout/` 17건과 `data/raw/` 전체는 넣지 않는다).

```bash
ls -lh ~/cv95_input.tar.gz ~/cv95_results/r4_bf16_full_adapter.tar.gz
```

---

## 3. 1단계 — 체급별 Few-shot 95건 비교 실행 (Pod 내부)

### 3-1. 업로드 및 원샷 실행
`~/cv95_input.tar.gz`(와 2단계용 `~/cv95_results/r4_bf16_full_adapter.tar.gz`)를 Pod의 `/workspace/`로 `scp` 또는 `runpodctl` 전송한 뒤 실행한다.

```bash
export WS=/workspace
cd "$WS"

git clone -b feat/scale-runpod-prep https://github.com/triunee/ABO_MSDS.git
tar xzf cv95_input.tar.gz -C "$WS"

cd "$WS/ABO_MSDS"
nohup bash scripts/runpod/scale_fewshot.sh > "$WS/scale_fewshot.out" 2>&1 &
```

### 3-2. 모니터링 · 재개 · 옵션
- 진행 확인: `tail -f /workspace/scale_fewshot.out` / `nvidia-smi`
- 중간에 끊겼을 때: **같은 명령을 다시 실행**하면 이미 95건 끝난 조건은 vLLM을 띄우지 않고 건너뛰며, 미완료 조건은 남은 문서만 이어서 추론한다.
- 특정 모델만 돌릴 때 예:
  ```bash
  SCALE_MODELS="qwen3_4b_fs qwen3_8b_fs qwen3_14b_fs" \
    nohup bash scripts/runpod/scale_fewshot.sh > "$WS/scale_fewshot.out" 2>&1 &
  ```

### 3-3. 결과 확인 및 회수
완료되면 Pod에 `/workspace/scale_report_<시각>.tar.gz`가 생성된다. 로컬 Mac으로 내려받아 `raw/report.md`와 `repair_v2/report.md`를 바로 확인한다.

```bash
# 로컬 Mac에서 실행
mkdir -p ~/scale_results
scp -P <PORT> root@<HOST>:/workspace/scale_report_*.tar.gz ~/scale_results/
```

---

## 4. 2단계 — 같은 Pod에서 고도화 5번 마무리 (시연 녹화 · MCP 실모델 확인)

1단계에서 `Qwen/Qwen3-4B` 캐시를 남겨 두었으므로, 별도 병합 없이 `r4_bf16_full` 어댑터를 바로 올려 시연한다. *(1단계에서 14B·30B 등 더 나은 모델이 나와 그 모델로 시연해 보고 싶다면 해당 모델 ID로 `vllm serve`만 바꿔 띄우면 된다.)*

### 4-1. Pod에서 vLLM 서버 기동 (`r4_bf16_full` LoRA)
```bash
export WS=/workspace
mkdir -p "$WS/r4_full"
tar xzf "$WS/r4_bf16_full_adapter.tar.gz" -C "$WS/r4_full"

source "$WS/venv/bin/activate"
vllm serve Qwen/Qwen3-4B \
  --revision 1cfa9a7208912126459214e8b04321603b3df60c \
  --dtype bfloat16 \
  --max-model-len 8192 \
  --enable-lora \
  --lora-modules qlora="$WS/r4_full/adapter" \
  --port 18001
```
- 확인(Pod 새 셸): `curl -fsS http://127.0.0.1:18001/v1/models`에 `qlora`가 보이면 준비 완료.

### 4-2. 로컬 Mac에서 SSH 포트 포워딩 + 스택 실행
1. **Mac 터미널 1 (SSH 터널):**
   ```bash
   ssh -N -L 8001:127.0.0.1:18001 -p <PORT> root@<HOST>
   ```
   확인: `curl -fsS http://127.0.0.1:8001/v1/models`

2. **Mac 터미널 2~4 (로컬 Redis · API · 워커 · 화면):** API와 워커는 **같은 환경 변수**로 켠다(저장 폴더가 다르면 작업 결과가 화면에 안 보인다).
   ```bash
   docker run -d --rm --name msds-redis-demo -p 127.0.0.1:6379:6379 redis:7-alpine
   ```
   ```bash
   cd /Users/yangseyun/dev/ABO_MSDS && source .venv-mac/bin/activate
   export MSDS_DATA_DIR=data/db/demo_vllm MSDS_BACKEND=vllm \
     MSDS_VLLM_URL=http://127.0.0.1:8001/v1 MSDS_VLLM_QLORA_MODEL=qlora \
     MSDS_VLLM_BASE_MODEL=Qwen/Qwen3-4B MSDS_VLLM_GUIDED=1 \
     MSDS_QLORA_LABEL="QLoRA r4_bf16_full"   # 화면 · MCP 표시 이름(비우면 "QLoRA r1")
   python3 -m app.worker                      # 터미널 3에서는 같은 export 뒤 uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   ```bash
   npm --prefix web ci && npm --prefix web run dev   # http://127.0.0.1:5173/workspace.html?mode=api
   ```
   - venv에 pip이 없으면(uv로 만든 venv) MCP 의존성은 `uv pip install --python .venv-mac/bin/python3 -r requirements-mcp.txt`로 넣는다. `pip`가 다른 Python(예: anaconda)을 가리키면 그쪽에 설치되니 주의한다.

### 4-3. MCP 실모델 확인 체크리스트
- [ ] `app/mcp_server.py`를 `MSDS_API_URL=http://127.0.0.1:8000`(또는 Compose `8080`) · `MSDS_MCP_ROOTS=/Users/yangseyun/dev/ABO_MSDS/data/raw`로 연결
- [ ] `extract_pdf` → `get_job`으로 실제 모델(`qlora`, vLLM) 추출이 **60초 대기 안에 완료**되는지 확인
- [ ] Claude Desktop 또는 Claude Code에 MCP 등록 후 도구 선택 및 쓰기 도구(`confirm_fields`) 승인 창 동작 캡처

---

## 5. Pod 삭제 및 저장소 반영

> **결과 회수와 시연 녹화가 끝나면 즉시 RunPod Pod를 삭제(Terminate)한다.** (Stop 상태에서도 볼륨 스토리지 요금이 부과된다.)

### 커밋 대상 (`chore/scale-results` 브랜치 → PR)
- `cv/scale/raw/{report.md,scores.csv,paired.csv}`
- `cv/scale/repair_v2/{report.md,scores.csv,paired.csv}`
- `cv/scale/meta/{data_manifest.json,models_meta.json}`
- `report/decisions_personal.md` (체급 비교 결론 · 분기 판정 기록)
- `README.md` (최종 결론 반영)

### 절대 커밋 금지
- `abo_newtest/` · `val_pdfs/` · `_pooled/` (외부 문서 원문 · ID 포함)
- `*.safetensors` · 어댑터 · 모델 가중치
- `cv/holdout/` 개봉 결과 (이번 실험 범위 아님)
