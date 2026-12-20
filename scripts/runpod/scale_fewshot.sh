#!/usr/bin/env bash
# Qwen3 체급별 Few-shot 95건 비교 (사전 등록: cv/prereg_scale.md) RunPod 원샷 스크립트.
# 권장 GPU: L40S 48GB × 1 (Ada cc 8.9, FP8 네이티브 지원).
#
# 사전 준비(Mac에서 ~/cv95_input.tar.gz를 pod의 $WS/로 전송해 압축 해제):
#   $WS/abo_newtest/{text,labels,subset.csv,groups.csv,seal/hmac_key.txt}
#
# 실행 예:
#   nohup bash scripts/runpod/scale_fewshot.sh > /workspace/scale_fewshot.out 2>&1 &
#
# 주요 환경 변수:
#   SCALE_MODELS      실행할 조건 공백 구분 목록 (기본 5종: 4b 8b 14b 30b_a3b 32b)
#   CLEAN_HF_CACHE    1이면 추론 완료 모델의 HF 캐시 삭제(4B는 시연 재사용 위해 유지, 기본 1)
#   AUTO_SKIP_FP8     1이면 cc < 8.9 GPU(예: A40)에서 FP8 모델 자동 건너뜀 (기본 1)
#   INFER_WORKERS     eval/infer_vllm.py 동시 요청 수 (기본 4)
#   INFER_TIMEOUT     문서당 요청 타임아웃 초 (기본 300)
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/../.."
REPO=$PWD

EXTRA_DIR=${EXTRA_DIR:-$WS/abo_newtest}
EXTRA_KEY=${EXTRA_KEY:-$EXTRA_DIR/seal/hmac_key.txt}
DATA_ROOT=${DATA_ROOT:-$WS/scale_data}
OUT_ROOT=${OUT_ROOT:-$WS/scale_outputs}
REPORT_ROOT=${REPORT_ROOT:-$WS/scale_report_$(date +%m%d_%H%M)}
VLLM_PORT=${VLLM_PORT:-18001}     # RunPod 템플릿 nginx가 8001을 점유한다
VLLM_WAIT_S=${VLLM_WAIT_S:-900}
VLLM_URL="http://127.0.0.1:$VLLM_PORT/v1"
CLEAN_HF_CACHE=${CLEAN_HF_CACHE:-1}
AUTO_SKIP_FP8=${AUTO_SKIP_FP8:-1}
INFER_WORKERS=${INFER_WORKERS:-4}
INFER_TIMEOUT=${INFER_TIMEOUT:-300}
GPU_MEM_UTIL=${GPU_MEM_UTIL:-0.90}

BASE4B_MODEL=$(python3 -c 'import yaml; print(yaml.safe_load(open("pipeline/configs/r1.yaml"))["model"])')
BASE4B_REV=$(python3 -c 'import yaml; print(yaml.safe_load(open("pipeline/configs/r1.yaml"))["model_revision"])')

SCALE_MODELS=${SCALE_MODELS:-"qwen3_4b_fs qwen3_8b_fs qwen3_14b_fs qwen3_30b_a3b_fs qwen3_32b_fs"}

vllm_pid=""
stop_vllm() {
  if [ -n "$vllm_pid" ] && kill -0 "$vllm_pid" 2>/dev/null; then
    kill "$vllm_pid" 2>/dev/null || true
    wait "$vllm_pid" 2>/dev/null || true
  fi
  vllm_pid=""
}
trap stop_vllm EXIT

wait_vllm() {
  for _ in $(seq $((VLLM_WAIT_S / 2))); do
    curl -fsS "http://127.0.0.1:$VLLM_PORT/v1/models" >/dev/null 2>&1 && return 0
    kill -0 "$vllm_pid" 2>/dev/null || { echo "[오류] vLLM 프로세스 종료됨"; exit 1; }
    sleep 2
  done
  echo "[오류] vLLM 준비 시간 초과(${VLLM_WAIT_S}초)"; exit 1
}

model_spec() {
  # 출력: "<hf_repo>|<revision_or_empty>|<dtype>|<is_fp8>"
  case "$1" in
    qwen3_4b_fs)      echo "${BASE4B_MODEL}|${BASE4B_REV}|bfloat16|0" ;;
    qwen3_8b_fs)      echo "Qwen/Qwen3-8B||bfloat16|0" ;;
    qwen3_14b_fs)     echo "Qwen/Qwen3-14B||bfloat16|0" ;;
    qwen3_30b_a3b_fs) echo "Qwen/Qwen3-30B-A3B-FP8||auto|1" ;;
    qwen3_32b_fs)     echo "Qwen/Qwen3-32B-FP8||auto|1" ;;
    *) echo "[오류] 알 수 없는 조건명: $1" >&2; exit 1 ;;
  esac
}

prune_hf_blobs() {
  # huggingface_hub 2.x는 가중치를 모델 폴더가 아닌 공용 $HF_HOME/hub/blobs/에 둔다.
  # models--* 폴더만 지우면 파일이 남아 볼륨이 찬다(2026-12-21 30B 내려받기 중 용량 초과).
  # 남은 어떤 snapshot 링크도 가리키지 않는 blob(과 .refs · .lock)을 지운다. 1.x 폴더별 blobs는 rm -rf로 이미 지워진다.
  python - "$HF_HOME/hub" <<'PY'
import os, sys
from pathlib import Path
hub = Path(sys.argv[1])
shared = hub / "blobs"
if not shared.is_dir():
    sys.exit(0)
keep = {os.path.realpath(p) for snap in hub.glob("models--*/snapshots") for p in snap.rglob("*") if p.is_symlink()}
freed = 0
for blob in shared.rglob("*"):
    if not blob.is_file() or blob.name.startswith(".") or blob.suffix in (".refs", ".lock") or os.path.realpath(blob) in keep:
        continue
    freed += blob.stat().st_size
    for path in (blob, blob.with_name(blob.name + ".refs"), blob.with_name(blob.name + ".lock")):
        path.unlink(missing_ok=True)
for d in sorted((p for p in shared.rglob("*") if p.is_dir()), reverse=True):
    if not any(d.iterdir()):
        d.rmdir()
print(f"[캐시] 참조 없는 blob {freed / 1e9:.1f}GB 삭제")
PY
}

cond_done() {
  local cond=$1
  python - "$DATA_ROOT/folds.csv" "$OUT_ROOT/$cond" <<'PY'
import csv, sys
from pathlib import Path
folds_csv, cond_dir = Path(sys.argv[1]), Path(sys.argv[2])
with open(folds_csv, encoding="utf-8-sig", newline="") as f:
    rows = list(csv.DictReader(f))
missing = sum(1 for r in rows if not (cond_dir / f"fold{r['fold']}" / f"{r['doc_id']}.json").is_file())
sys.exit(0 if missing == 0 else 1)
PY
}

log "1/5 준비물 · GPU 확인"
[ -d "$EXTRA_DIR/labels" ] || { echo "[거부] 외부 newtest 폴더 없음: $EXTRA_DIR"; exit 1; }
nvidia-smi --query-gpu=name,memory.total,compute_cap,driver_version --format=csv
gpu_idle_or_die

GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader | head -n1 | xargs)
GPU_MEM=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader | head -n1 | xargs)
GPU_CC=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -n1 | xargs)
FP8_OK=$(python3 -c "print(1 if float('$GPU_CC') >= 8.9 else 0)")
log "감지된 GPU: $GPU_NAME ($GPU_MEM, cc $GPU_CC, FP8 네이티브=$FP8_OK)"

log "2/5 venv 활성화 및 vLLM 설치 확인"
if [ ! -x "$VENV/bin/python" ]; then
  if command -v python3.12 >/dev/null; then
    python3.12 -m venv "$VENV"
  else
    python3 -m pip install -q uv
    python3 -m uv venv --seed --python 3.12 "$VENV"
  fi
  "$VENV/bin/pip" install -q torch==2.14.0 --index-url https://download.pytorch.org/whl/cu130
  "$VENV/bin/pip" install -q -r requirements.txt
fi
source "$VENV/bin/activate"
python -c "import vllm" 2>/dev/null || pip install -q vllm
VLLM_VER=$(python -c "import vllm; print(vllm.__version__)")
log "vLLM 버전: $VLLM_VER"

log "3/5 Case A 95건 5-fold 데이터 준비 (JSONL 생략 — 추론 전용)"
KEY_ARGS=()
[ -f "$EXTRA_KEY" ] && KEY_ARGS=(--extra-key-file "$EXTRA_KEY")
if [ ! -f "$DATA_ROOT/manifest.json" ]; then
  python scripts/prepare_case_a_data.py \
    --extra-dir "$EXTRA_DIR" "${KEY_ARGS[@]}" \
    --out-dir "$DATA_ROOT" --overwrite
else
  log "기존 데이터 폴더 재사용: $DATA_ROOT"
fi

mkdir -p "$REPORT_ROOT/meta"
META_JSONL="$REPORT_ROOT/meta/_models_meta.jsonl"
: > "$META_JSONL"
COMPLETED_CONDS=()

log "4/5 체급별 Few-shot 95건 추론 시작"
for cond in $SCALE_MODELS; do
  IFS='|' read -r repo rev dtype is_fp8 <<< "$(model_spec "$cond")"

  if [ "$is_fp8" = "1" ] && [ "$FP8_OK" = "0" ] && [ "$AUTO_SKIP_FP8" = "1" ]; then
    log "[건너뜀] $cond ($repo): GPU cc $GPU_CC < 8.9 (FP8 네이티브 미지원, 강제 실행은 AUTO_SKIP_FP8=0)"
    continue
  fi

  if cond_done "$cond"; then
    log "[재개] $cond 이미 95건 완료 — 추론 건너뜀"
    COMPLETED_CONDS+=("$cond")
    continue
  fi

  t0=$(date +%s)
  log "[$cond] 모델 스냅샷 확인/다운로드: $repo ${rev:+@ $rev}"
  snap_path=$(python - "$repo" "$rev" <<'PY'
import sys
from huggingface_hub import snapshot_download
repo, rev = sys.argv[1], sys.argv[2] or None
print(snapshot_download(repo_id=repo, revision=rev))
PY
)
  resolved_rev=$(basename "$snap_path")
  log "[$cond] 스냅샷 준비 완료 (rev=$resolved_rev) → vLLM 기동"

  vllm serve "$snap_path" \
    --served-model-name "$cond" \
    --dtype "$dtype" \
    --max-model-len 8192 \
    --gpu-memory-utilization "$GPU_MEM_UTIL" \
    --port "$VLLM_PORT" > "$WS/vllm_${cond}.log" 2>&1 &
  vllm_pid=$!
  wait_vllm

  for k in 0 1 2 3 4; do
    python eval/infer_vllm.py \
      --vllm-url "$VLLM_URL" --model "$cond" \
      --splits "$DATA_ROOT/fold$k/splits.csv" --split val \
      --text-dir "$DATA_ROOT/all/text" --label-dir "$DATA_ROOT/all/labels" \
      --fewshot-json "$DATA_ROOT/fold$k/fewshot.json" \
      --out-dir "$OUT_ROOT/$cond/fold$k" \
      --workers "$INFER_WORKERS" --timeout "$INFER_TIMEOUT"
  done
  stop_vllm

  t1=$(date +%s)
  elapsed=$((t1 - t0))
  log "[$cond] 95건 추론 완료 (${elapsed}초)"
  COMPLETED_CONDS+=("$cond")

  python - "$META_JSONL" "$cond" "$repo" "$resolved_rev" "$dtype" "$elapsed" "$GPU_NAME" "$GPU_MEM" "$GPU_CC" "$VLLM_VER" <<'PY'
import json, sys
from datetime import datetime, timezone
out, cond, repo, rev, dtype, elapsed, gpu, mem, cc, vllm_ver = sys.argv[1:]
row = {
    "condition": cond, "hf_repo": repo, "revision": rev, "dtype": dtype,
    "elapsed_sec": int(elapsed), "gpu": gpu, "vram": mem, "compute_cap": cc,
    "vllm_version": vllm_ver, "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
}
with open(out, "a", encoding="utf-8") as f:
    f.write(json.dumps(row, ensure_ascii=False) + "\n")
PY

  # 디스크 절약: 4B는 시연(r4_bf16_full LoRA) 재사용을 위해 남기고 나머지 HF 캐시 정리
  if [ "$CLEAN_HF_CACHE" = "1" ] && [ "$cond" != "qwen3_4b_fs" ]; then
    cache_dir="$HF_HOME/hub/models--${repo//\//--}"
    if [ -d "$cache_dir" ]; then
      log "[$cond] 디스크 확보를 위해 HF 캐시 삭제: $cache_dir"
      rm -rf "$cache_dir"
    fi
    prune_hf_blobs
  fi
done

[ "${#COMPLETED_CONDS[@]}" -ge 2 ] || { echo "[오류] 비교할 완료 조건이 2개 미만입니다."; exit 1; }
CONDS_CSV=$(IFS=,; echo "${COMPLETED_CONDS[*]}")
BASELINE_COND="${COMPLETED_CONDS[0]}"

log "5/5 95건 집계(원본 + repair v2) 및 결과 묶음 생성: $CONDS_CSV (baseline=$BASELINE_COND)"
python eval/cv95_report.py \
  --data-root "$DATA_ROOT" --outputs-root "$OUT_ROOT" \
  --out-dir "$REPORT_ROOT/raw" \
  --conditions "$CONDS_CSV" --baseline "$BASELINE_COND" \
  --title "Qwen3 체급별 Few-shot 95건 비교 결과"

python eval/cv95_report.py \
  --data-root "$DATA_ROOT" --outputs-root "$OUT_ROOT" \
  --out-dir "$REPORT_ROOT/repair_v2" \
  --conditions "$CONDS_CSV" --baseline "$BASELINE_COND" \
  --repair v2 \
  --title "Qwen3 체급별 Few-shot 95건 비교 결과"

cp "$DATA_ROOT/manifest.json" "$REPORT_ROOT/meta/data_manifest.json"
python - "$META_JSONL" "$REPORT_ROOT/meta/models_meta.json" <<'PY'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
rows = [json.loads(line) for line in open(src, encoding="utf-8") if line.strip()]
with open(dst, "w", encoding="utf-8") as f:
    json.dump({"models": rows}, f, ensure_ascii=False, indent=2)
    f.write("\n")
PY
rm -f "$META_JSONL"

tar czf "$REPORT_ROOT.tar.gz" -C "$(dirname "$REPORT_ROOT")" --exclude='_pooled' "$(basename "$REPORT_ROOT")"
log "끝 → 집계 묶음: $REPORT_ROOT.tar.gz"
log "다음: 같은 Pod에서 시연 · MCP 실모델 확인을 마친 뒤 반드시 Pod를 삭제(Terminate)하세요."
