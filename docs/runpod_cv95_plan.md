# RunPod 실험 및 배포 실행 가이드 (Case A 95건 5-fold CV + vLLM)

> **상태:** 로컬 코드(M1: PR-A~D) 및 사전 등록([cv/prereg_cv95.md](../cv/prereg_cv95.md)) 완료, **RunPod RTX 4090 실행 및 배포 대기**.
> 다른 프로젝트와 함께 RunPod GPU를 대여할 때 바로 꺼내 실행할 수 있도록 절차·예산·배포 명령을 정리한 실행서다.

---

## 1. 작업 요약 및 예상 시간 · 비용

- **대상 브랜치:** `feat/cv95-runpod-prep` (또는 병합 완료된 `main`)
- **포함된 변경(스택):**
  1. `feat/bf16-lora-case-a`: `bf16 LoRA (all-linear)` 학습·병합 + 95건 5-fold 외부 데이터 빌더
  2. `feat/vllm-backend`: `MSDS_BACKEND=vllm` (+ JSON Schema Guided Decoding) + `compose.vllm.yaml`
  3. `feat/repair-v2-preprocess`: 출력 보정 `v2` + 4항 절단 fallback
  4. `feat/cv95-runpod-prep`: `GET /health` + `eval/infer_vllm.py` + `eval/cv95_report.py` + `scripts/runpod/cv95_all.sh` + `cv/prereg_cv95.md`
- **봉인 원칙:** `cv/holdout/` 17건은 이번 실험에서 **열지 않고 미개봉 보존**한다. 외부 50건(`<NEWTEST_ROOT>`)의 파일명 · 제조사명 · 원문 · 정답은 저장소에 절대 커밋하지 않는다.

| 단계 | 내용 | 예상 시간 |
|---|---|---|
| 1. 세팅 | venv · `torch 2.14+cu130` · `vllm` · `Qwen3-4B` 스냅샷 | ~20분 |
| 2. 현행 서버 벤치 (`bench.sh`) | `f363dbb`(동기) vs `HEAD`(Redis 큐 + `transformers` 워커 1개), `RUNS=2` | ~45분 |
| 3. Case A 95건 5-fold CV | `r4_bf16` 5-fold 학습(`--renderers 3 --secret 1`) · 병합 · vLLM 추론(`base_fs` · `r4_bf16` · `r4_bf16_guided`) · 집계(원본 + `repair v2`) | ~2시간 5분 |
| 4. 최종 단일 모델 + vLLM 벤치 | 95건 전체 `r4_bf16_full` 학습(`allow_no_val: true`) · 병합 + `vLLM` 서빙 벤치(`val 10건`, `RUNS=2`) | ~45분 |
| **합계 (RTX 4090 24GB)** | **원샷 실행 (`scripts/runpod/cv95_all.sh`)** | **약 4 ~ 4.5시간** |

- **예상 비용 (RTX 4090 24GB):**
  - Community Cloud (\$0.34/h): **약 \$1.35 ~ \$1.55** *(약 2,000~2,250원)*
  - Secure Cloud (\$0.59~\$0.89/h): **약 \$2.35 ~ \$4.00**

---

## 2. 실행 전 로컬(Mac) 준비

### 2-1. 외부 자료 무결성 확인 (선택)
```bash
cd /Users/yangseyun/dev/ABO_MSDS
source .venv-mac/bin/activate

# newtest 50건: label · subset · group(평문 sha256) + text(HMAC)
python3 eval/seal.py --verify --manifest cv/newtest/test_manifest.csv --kinds label,subset,group \
  --label-dir "<NEWTEST_ROOT>/labels" --text-dir "<NEWTEST_ROOT>/text" \
  --subset-csv "<NEWTEST_ROOT>/subset.csv" --groups-csv "<NEWTEST_ROOT>/groups.csv"

python3 eval/seal.py --verify --manifest cv/newtest/test_manifest.csv --kinds text \
  --label-dir "<NEWTEST_ROOT>/labels" --text-dir "<NEWTEST_ROOT>/text" \
  --subset-csv "<NEWTEST_ROOT>/subset.csv" --groups-csv "<NEWTEST_ROOT>/groups.csv" \
  --key-file "<NEWTEST_ROOT>/seal/hmac_key.txt"
```

### 2-2. RunPod 전송용 입력 묶음 생성
**주의:** `data/raw/` 전체가 아니라 `splits.csv`의 `val` 10건만 묶는다(test 자료 유입 방지).
```bash
mkdir -p /tmp/cv95_upload/val_pdfs
awk -F, '$2=="val"{print $1}' data/splits.csv | while read -r d; do
  cp "data/raw/$d.pdf" /tmp/cv95_upload/val_pdfs/
done

# <NEWTEST_PARENT>는 <NEWTEST_ROOT>의 상위 폴더, <NEWTEST_DIRNAME>은 폴더 이름(예: abo_newtest)
COPYFILE_DISABLE=1 tar --no-mac-metadata -czf ~/cv95_input.tar.gz \
  -C /tmp/cv95_upload val_pdfs \
  -C "<NEWTEST_PARENT>" "<NEWTEST_DIRNAME>" \
  -C "$PWD" runs/0928_r1/adapter
```

---

## 3. RunPod Pod 생성 및 원샷 실행

### 3-1. Pod 권장 사양
- **GPU:** `NVIDIA RTX 4090 24GB × 1`
- **CUDA:** `13.0 이상` (`torch==2.14.0+cu130` 호환)
- **이미지:** Ubuntu 24.04 계열 PyTorch 템플릿
- **볼륨:** `/workspace` 최소 **60GB** 이상 (다른 프로젝트와 공유 시 100GB+ 권장)

> **다른 프로젝트와 같은 Pod를 공유할 때:**
> `export WS=/workspace/abo`를 지정하면 `venv` · `hf` · 데이터 · 결과가 모두 `/workspace/abo` 아래에 격리된다. 단, `gpu_idle_or_die`가 GPU 점유를 검사하므로 다른 프로젝트의 GPU 작업이 끝난 뒤 순차 실행한다.

### 3-2. 업로드 · 실행 명령 (Pod 내부)
`~/cv95_input.tar.gz`를 `runpodctl send/receive` 또는 `scp`로 Pod의 `$WS/`에 전송한 뒤 실행한다.

```bash
export WS=/workspace/abo   # 단독 Pod면 /workspace 그대로 써도 됨
mkdir -p "$WS" && cd "$WS"

git clone -b feat/cv95-runpod-prep https://github.com/triunee/ABO_MSDS.git
tar xzf cv95_input.tar.gz -C "$WS"
mkdir -p "$WS/ABO_MSDS/runs/0928_r1"
mv "$WS/runs/0928_r1/adapter" "$WS/ABO_MSDS/runs/0928_r1/"

cd "$WS/ABO_MSDS"
# 필요 시 외부 폴더 이름이 abo_newtest가 아니면 EXTRA_DIR="$WS/<폴더명>" 지정
nohup bash scripts/runpod/cv95_all.sh > "$WS/cv95_all.out" 2>&1 &
```

### 3-3. 모니터링 · 재개 옵션
- 로그 확인: `tail -f "$WS/cv95_all.out"` / `nvidia-smi`
- 중간에 끊겼을 때: **같은 명령을 다시 실행**하면 완료된 fold의 학습·병합·추론은 건너뛰고 이어서 진행한다.
- vLLM 포트는 기본 `18001`(`VLLM_PORT`)이다. RunPod 템플릿의 nginx가 `8001`을 쓰고 있어 `/health`는 200, 추론 POST는 405가 된다. `/workspace`(FUSE)에서 모델을 올리는 데 4분 넘게 걸리므로 준비 대기는 기본 900초(`VLLM_WAIT_S`)다.
- 이미 `bench.sh`를 끝냈다면 `SKIP_BENCH=1 nohup bash scripts/runpod/cv95_all.sh > "$WS/cv95_all.out" 2>&1 &`로 건너뛸 수 있다.

---

## 4. 결과 회수 · Pod 삭제 · 저장소 반영

### 4-1. 로컬로 내려받을 파일 3종
1. `$WS/cv95_report_<시각>.tar.gz` — 95건 5-fold CV 집계(`raw/` · `repair_v2/` · `bench_vllm/` · `meta/`, 문서 ID·제조사명 없음)
2. `$WS/bench_<시각>.tar.gz` — 동기 vs Redis 큐(`transformers`) 실측 비교표
3. `$WS/r4_bf16_full_adapter.tar.gz` — 95건 전체 최종 `r4_bf16_full` 어댑터(가중치, **git 커밋 금지**, 로컬 백업 전용)

> **내려받기 완료 즉시 Pod를 삭제(Terminate)한다.** 중지(Stop) 상태에서도 볼륨 스토리지 요금이 계속 과금된다.

### 4-2. 저장소에 커밋할 것 vs 절대 커밋 금지
- **커밋 대상 (새 브랜치 `chore/cv95-results`):**
  - `cv/cv95/` 아래 `raw/{report.md,scores.csv,paired.csv}`, `repair_v2/{report.md,scores.csv,paired.csv}`, `meta/`
  - `report/bench_serving.md` (동기 vs 큐 `transformers` vs `vLLM` 3자 비교표)
  - `report/decisions_personal.md` (실험 결과 · 결론 · 한계 기록)
  - `README.md` 전면 현행화 (팀 과업 + 개인 확장 전체 아키텍처 · 성과표)
- **절대 커밋 금지:**
  - `*.safetensors` · 어댑터 가중치 · 병합 모델
  - `abo_newtest/` · `val_pdfs/` · `_pooled/` (외부 문서 원문 · ID 포함)

---

## 5. Deploy (배포 · 시연 구성)

최종 `r4_bf16_full` 어댑터(또는 병합본)가 확보된 뒤 배포는 두 가지 방식 중 선택한다.

### 방식 A: GPU 서버(24GB+) Docker Compose 일괄 배포
```bash
# 1) .env에 POSTGRES_PASSWORD 설정 후
# 2) 병합본 또는 어댑터 경로를 지정해 전체 스택 기동(Web + API + Worker 4개 + vLLM + Redis + PostgreSQL)
MSDS_VLLM_MODEL_DIR=/path/to/r4_bf16_full/adapter \
MSDS_VLLM_GUIDED=1 \
MSDS_WORKERS=4 \
COMPOSE_FILE=compose.yaml:compose.vllm.yaml \
  docker compose up -d --build --wait
```
- 확인: `curl http://127.0.0.1:8080/health` → `{"status":"ok","db":"ok","worker":"ready"}`
- 접속: `http://localhost:8080/workspace.html?mode=api`
- 주의: 현재 로그인이 없으므로 외부 인터넷에 포트를 직접 열지 말고 리버스 프록시(인증) 뒤 또는 내부망/SSH 터널로만 노출한다.

### 방식 B: 상시 비용 없이 시연할 때 (로컬 Mac + RunPod vLLM SSH 터널)
```bash
# 1) RunPod에서 vllm serve 실행 (포트 18001 — RunPod 템플릿 nginx가 8001을 점유함)
vllm serve /workspace/case_a_merged/full --served-model-name r4_bf16 --dtype bfloat16 --max-model-len 8192 --port 18001

# 2) Mac 터미널 1: SSH 포트 포워딩
ssh -N -L 8001:127.0.0.1:18001 <runpod-ssh>

# 3) Mac 터미널 2: 로컬 Redis · API · 워커가 원격 vLLM을 호출
MSDS_BACKEND=vllm \
MSDS_VLLM_URL=http://127.0.0.1:8001/v1 \
MSDS_VLLM_QLORA_MODEL=r4_bf16 \
MSDS_VLLM_GUIDED=1 \
  python3 -m app.worker
```
시연이 끝나면 RunPod Pod만 삭제하면 상시 GPU 비용 없이 동일한 실제 모델 추출을 시연할 수 있다.
