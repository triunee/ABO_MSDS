#!/usr/bin/env bash
# Case A(95건 5-fold CV + 최종 단일 모델) + 큐 벤치(RUNS=2) + vLLM 서빙 벤치를 RunPod RTX 4090 1회에서 일괄 실행한다.
#
# 사전 준비(Mac에서 묶어 pod의 /workspace/로 전송):
#   $WS/val_pdfs/{doc_id}.pdf         val 원본 PDF 10건만 (bench.sh용)
#   $WS/abo_newtest/{text,labels,subset.csv,groups.csv,seal/hmac_key.txt}
#   $REPO_DIR/runs/0928_r1/adapter    기존 r1 어댑터 (bench.sh용)
#
# 실행 예:
#   nohup bash scripts/runpod/cv95_all.sh > /workspace/cv95_all.out 2>&1 &
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/../.."
REPO=$PWD

EXTRA_DIR=${EXTRA_DIR:-$WS/abo_newtest}
EXTRA_KEY=${EXTRA_KEY:-$EXTRA_DIR/seal/hmac_key.txt}
DATA_ROOT=${DATA_ROOT:-$WS/case_a_data}
RUNS_ROOT=${RUNS_ROOT:-$WS/case_a_runs}
MERGED_ROOT=${MERGED_ROOT:-$WS/case_a_merged}
OUT_ROOT=${OUT_ROOT:-$WS/case_a_outputs}
REPORT_ROOT=${REPORT_ROOT:-$WS/cv95_report_$(date +%m%d_%H%M)}
VLLM_PORT=${VLLM_PORT:-18001}   # RunPod 템플릿 nginx가 8001을 점유한다(health는 200, POST는 405)
VLLM_WAIT_S=${VLLM_WAIT_S:-900}   # /workspace(FUSE)에서 가중치 로드 · 컴파일에 4분 넘게 걸림
VLLM_URL="http://127.0.0.1:$VLLM_PORT/v1"
BASE_MODEL=$(python3 -c 'import yaml; print(yaml.safe_load(open("pipeline/configs/r1.yaml"))["model"])')
BASE_REV=$(python3 -c 'import yaml; print(yaml.safe_load(open("pipeline/configs/r1.yaml"))["model_revision"])')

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

log "1/7 준비물 · GPU 확인"
[ -d "$EXTRA_DIR/labels" ] || { echo "[거부] 외부 newtest 폴더 없음: $EXTRA_DIR"; exit 1; }
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
gpu_idle_or_die

log "2/7 현행 서버 큐 벤치마크 (RUNS=2, SKIP_BENCH=1로 건너뛰기 가능)"
if [ -z "${SKIP_BENCH:-}" ]; then
  RUNS=2 bash scripts/runpod/bench.sh
fi

log "3/7 venv 활성화 및 vLLM 설치 확인"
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

log "4/7 Case A 95건 5-fold + full 학습셋 생성"
KEY_ARGS=()
[ -f "$EXTRA_KEY" ] && KEY_ARGS=(--extra-key-file "$EXTRA_KEY")
python scripts/prepare_case_a_data.py \
  --extra-dir "$EXTRA_DIR" "${KEY_ARGS[@]}" \
  --out-dir "$DATA_ROOT" \
  --build-jsonl --renderers 3 --secret 1 --overwrite

log "5/7 95건 5-fold bf16 LoRA 학습 · 병합 · vLLM 추론"
# 5-1) base_fs (bf16, vLLM 1회 기동으로 fold0~4 일괄 추론)
vllm serve "$BASE_MODEL" --revision "$BASE_REV" --dtype bfloat16 --max-model-len 8192 --port "$VLLM_PORT" > "$WS/vllm_base.log" 2>&1 &
vllm_pid=$!
wait_vllm
for k in 0 1 2 3 4; do
  python eval/infer_vllm.py \
    --vllm-url "$VLLM_URL" --model "$BASE_MODEL" \
    --splits "$DATA_ROOT/fold$k/splits.csv" --split val \
    --text-dir "$DATA_ROOT/all/text" --label-dir "$DATA_ROOT/all/labels" \
    --fewshot-json "$DATA_ROOT/fold$k/fewshot.json" \
    --out-dir "$OUT_ROOT/base_fs/fold$k" --workers 4
done
stop_vllm

# 5-2) fold0~4 r4_bf16 학습 → 병합 → vLLM(raw · guided) 추론
for k in 0 1 2 3 4; do
  cfg="$DATA_ROOT/fold$k/r4_bf16.yaml"
  cat > "$cfg" <<EOF
quantization: none
target_modules: [q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj]
learning_rate: 1.0e-4
weight_decay: 0.01
num_epochs: 2
splits: $DATA_ROOT/fold$k/splits.csv
train_jsonl: $DATA_ROOT/fold$k/train.jsonl
val_jsonl: $DATA_ROOT/fold$k/val.jsonl
build_report: $DATA_ROOT/fold$k/build_report.json
EOF
  [ -d "$RUNS_ROOT/fold$k/adapter" ] || python pipeline/train_qlora.py --config "$cfg" --name "r4_bf16_f$k" --run-dir "$RUNS_ROOT/fold$k"
  [ -f "$MERGED_ROOT/fold$k/merge_meta.json" ] || python pipeline/merge_bf16.py --adapter "$RUNS_ROOT/fold$k/adapter" --out "$MERGED_ROOT/fold$k" --device cuda --overwrite
  vllm serve "$MERGED_ROOT/fold$k" --served-model-name r4_bf16 --dtype bfloat16 --max-model-len 8192 --port "$VLLM_PORT" > "$WS/vllm_f$k.log" 2>&1 &
  vllm_pid=$!
  wait_vllm
  python eval/infer_vllm.py \
    --vllm-url "$VLLM_URL" --model r4_bf16 \
    --splits "$DATA_ROOT/fold$k/splits.csv" --split val \
    --text-dir "$DATA_ROOT/all/text" \
    --out-dir "$OUT_ROOT/r4_bf16/fold$k" --workers 4
  python eval/infer_vllm.py \
    --vllm-url "$VLLM_URL" --model r4_bf16 --guided \
    --splits "$DATA_ROOT/fold$k/splits.csv" --split val \
    --text-dir "$DATA_ROOT/all/text" \
    --out-dir "$OUT_ROOT/r4_bf16_guided/fold$k" --workers 4
  stop_vllm
  rm -rf "$MERGED_ROOT/fold$k"   # 디스크 절약(어댑터는 RUNS_ROOT에 보존)
done

log "6/7 95건 CV 집계(원본 + repair v2) · 최종 95건 단일 모델 학습"
python eval/cv95_report.py --data-root "$DATA_ROOT" --outputs-root "$OUT_ROOT" --out-dir "$REPORT_ROOT/raw"
python eval/cv95_report.py --data-root "$DATA_ROOT" --outputs-root "$OUT_ROOT" --out-dir "$REPORT_ROOT/repair_v2" --repair v2

full_cfg="$DATA_ROOT/full/r4_bf16_full.yaml"
cat > "$full_cfg" <<EOF
quantization: none
allow_no_val: true
target_modules: [q_proj, k_proj, v_proj, o_proj, gate_proj, up_proj, down_proj]
learning_rate: 1.0e-4
weight_decay: 0.01
num_epochs: 2
splits: $DATA_ROOT/full/splits.csv
train_jsonl: $DATA_ROOT/full/train.jsonl
val_jsonl: $DATA_ROOT/full/val.jsonl
build_report: $DATA_ROOT/full/build_report.json
EOF
[ -d "$RUNS_ROOT/full/adapter" ] || python pipeline/train_qlora.py --config "$full_cfg" --name "r4_bf16_full" --run-dir "$RUNS_ROOT/full"
[ -f "$MERGED_ROOT/full/merge_meta.json" ] || python pipeline/merge_bf16.py --adapter "$RUNS_ROOT/full/adapter" --out "$MERGED_ROOT/full" --device cuda --overwrite

if [ -d "$WS/val_pdfs" ]; then
  log "6-2/7 vLLM 서빙 벤치마크 (val 10건, RUNS=2)"
  command -v redis-server >/dev/null || { apt-get update -qq && apt-get install -y -qq redis-server >/dev/null; }
  redis-server --bind 127.0.0.1 --port 6391 --save "" --dir "$WS" > "$WS/redis_vllm.log" 2>&1 &
  REDIS_VLLM_PID=$!
  vllm serve "$MERGED_ROOT/full" --served-model-name r4_bf16 --dtype bfloat16 --max-model-len 8192 --port "$VLLM_PORT" > "$WS/vllm_full.log" 2>&1 &
  vllm_pid=$!
  wait_vllm
  MSDS_REDIS_URL=redis://127.0.0.1:6391/0 \
  MSDS_BACKEND=vllm \
  MSDS_VLLM_URL="$VLLM_URL" \
  MSDS_VLLM_QLORA_MODEL=r4_bf16 \
  MSDS_VLLM_GUIDED=1 \
    python scripts/bench_extract.py run --repo "$REPO" --label vllm_guided --pdfs "$WS/val_pdfs" --out "$REPORT_ROOT/bench_vllm" --runs 2
  stop_vllm
  kill "$REDIS_VLLM_PID" 2>/dev/null || true
fi

log "7/7 결과 묶음 생성 (문서 이름 없는 집계만 포함)"
mkdir -p "$REPORT_ROOT/meta"
cp "$DATA_ROOT/manifest.json" "$REPORT_ROOT/meta/data_manifest.json"
cp "$MERGED_ROOT/full/merge_meta.json" "$REPORT_ROOT/meta/full_merge_meta.json"
for k in 0 1 2 3 4; do
  cp "$RUNS_ROOT/fold$k/loss.csv" "$REPORT_ROOT/meta/fold${k}_loss.csv"
done
cp "$RUNS_ROOT/full/loss.csv" "$REPORT_ROOT/meta/full_loss.csv"

tar czf "$REPORT_ROOT.tar.gz" -C "$(dirname "$REPORT_ROOT")" --exclude='_pooled' "$(basename "$REPORT_ROOT")"
tar czf "$WS/r4_bf16_full_adapter.tar.gz" -C "$RUNS_ROOT/full" adapter config.json loss.csv
log "끝 → 집계: $REPORT_ROOT.tar.gz / 최종 어댑터: $WS/r4_bf16_full_adapter.tar.gz (받은 뒤 pod를 삭제하세요)"
