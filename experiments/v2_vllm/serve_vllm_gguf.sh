#!/usr/bin/env bash
set -euo pipefail
set +x
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

mode="${1:-serve}"
case "$mode" in
  serve|verify) ;;
  -h|--help)
    printf '用法：bash experiments/v2_vllm/serve_vllm_gguf.sh [serve|verify]\n默认只使用 nvidia-smi 编号 1 的 GPU。\n'
    exit 0
    ;;
  *) echo "未知模式 $mode，请使用 serve 或 verify。" >&2; exit 2 ;;
esac

weight="$HOME/model_weight/Qwen/Qwen2.5-Coder-7B-Instruct-Q4_K_M-LOT.gguf"
vllm_env="$HOME/.venvs/sqlmate-vllm"
gpu_index=1
tokenizer_revision=c03e6d358207e414f1eca0bb1891e29f1db0e242
local_api="http://127.0.0.1:8014/v1"
test -r "$weight" || { echo "无法读取权重 $weight" >&2; exit 1; }
test -x "$vllm_env/bin/vllm" || { echo "未找到 $vllm_env/bin/vllm" >&2; exit 1; }

gpu_uuid="$(nvidia-smi -i "$gpu_index" --query-gpu=uuid --format=csv,noheader)"
if [[ ! "$gpu_uuid" =~ ^GPU-[[:xdigit:]-]+$ ]]; then
  echo "无法解析 NVIDIA GPU $gpu_index 的 UUID。" >&2
  exit 1
fi
pci_order_uuid="$(
  nvidia-smi --query-gpu=pci.bus_id,uuid --format=csv,noheader |
    LC_ALL=C sort -t, -k1,1 |
    awk -F, -v ordinal="$gpu_index" 'NR == ordinal + 1 {gsub(/[[:space:]]/, "", $2); print $2}'
)"
if [[ "$pci_order_uuid" != "$gpu_uuid" ]]; then
  echo "CUDA 的 PCI 顺序与 nvidia-smi 编号 $gpu_index 不一致，已停止启动。" >&2
  exit 1
fi
printf '使用宿主机 NVIDIA GPU %s（%s），进程内编号 cuda:0。\n' "$gpu_index" "$gpu_uuid"

launch=(
  env -u LLM_API_KEY VLLM_USE_FLASHINFER_SAMPLER=0
  CUDA_DEVICE_ORDER=PCI_BUS_ID "CUDA_VISIBLE_DEVICES=$gpu_index"
  "$vllm_env/bin/vllm" serve "$weight"
  --tokenizer Qwen/Qwen2.5-Coder-7B-Instruct --tokenizer-revision "$tokenizer_revision"
  --served-model-name Qwen2.5-Coder-7B-Instruct-Q4_K_M-LOT
  --host 127.0.0.1 --port 8014 --tensor-parallel-size 1
  --dtype half --max-model-len 2048 --gpu-memory-utilization 0.85
  --attention-backend TRITON_ATTN
  --generation-config vllm --seed 42
)
if [[ "$mode" == serve ]]; then
  exec "${launch[@]}"
fi

command -v uv >/dev/null
command -v curl >/dev/null
mkdir -p artifacts/runs
run_dir="$(mktemp -d "artifacts/runs/v2-vllm-probe-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")"
printf '验收目录 %s\n' "$run_dir"
nvidia-smi --query-gpu=index,uuid,pci.bus_id,name,memory.total,driver_version,compute_cap --format=csv > "$run_dir/gpu.csv"
uv pip freeze --python "$vllm_env/bin/python" > "$run_dir/vllm-packages.txt"
sha256sum "$weight" > "$run_dir/weight.sha256"
printf '%s\n' "$tokenizer_revision" > "$run_dir/tokenizer-revision.txt"
printf '%s,%s\n' "$gpu_index" "$gpu_uuid" > "$run_dir/selected-gpu.csv"
{
  printf '%q ' "${launch[@]}"
  printf '\n'
} > "$run_dir/launch-command.txt"

server_pid=""
stop_local() {
  if [[ -n "$server_pid" ]]; then
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" || true
    server_pid=""
  fi
}
trap stop_local EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

start_local() {
  local phase="$1"
  local deadline=$((SECONDS + 600))
  "$vllm_env/bin/python" - <<'PY'
import socket

with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 8014))
PY
  nohup "${launch[@]}" > "$run_dir/$phase.log" 2>&1 </dev/null &
  server_pid=$!
  printf '%s\n' "$server_pid" > "$run_dir/$phase.pid"

  while kill -0 "$server_pid" 2>/dev/null && (( SECONDS < deadline )); do
    if curl -fsS --max-time 2 "$local_api/models" -o "$run_dir/$phase-models.json" 2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  printf 'vLLM 未就绪，完整日志见 %s/%s.log\n' "$run_dir" "$phase" >&2
  awk '/fatal error:|Value error,|OutOfMemoryError/ { print; if (++matches == 3) exit }' "$run_dir/$phase.log" >&2
  tail -n 25 "$run_dir/$phase.log" >&2
  return 1
}

export SQLMATE_SKIP_DOTENV=1
probe_failed=0
start_local local-first
uv run python -m experiments.v2_vllm.probe_model_stream local > "$run_dir/local-first.json" || probe_failed=1
stop_local
start_local local-restart
uv run python -m experiments.v2_vllm.probe_model_stream local > "$run_dir/local-restart.json" || probe_failed=1
stop_local

if [[ -z "${LLM_BASE_URL:-}" ]]; then
  read -r -p '网关 Base URL [http://aigw.dlut.edu.cn/v1]：' LLM_BASE_URL </dev/tty
  LLM_BASE_URL="${LLM_BASE_URL:-http://aigw.dlut.edu.cn/v1}"
fi
if [[ -z "${LLM_API_KEY:-}" ]]; then
  read -r -s -p '学校网关 API key：' LLM_API_KEY </dev/tty
  printf '\n'
fi
: "${LLM_API_KEY:?学校网关 API key 不能为空}"
export LLM_BASE_URL LLM_API_KEY

uv run python - > "$run_dir/gateway-models.json" <<'PY'
import json
import os

from openai import OpenAI

with OpenAI(
    base_url=os.environ["LLM_BASE_URL"],
    api_key=os.environ["LLM_API_KEY"],
    timeout=20,
    max_retries=0,
) as client:
    print(json.dumps(sorted(model.id for model in client.models.list()), ensure_ascii=False, indent=2))
PY
cat "$run_dir/gateway-models.json"
gateway_model="${GATEWAY_MODEL_ID:-}"
if [[ -z "$gateway_model" ]]; then
  read -r -p '输入要验证的完整网关模型 ID：' gateway_model </dev/tty
fi
uv run python - "$run_dir/gateway-models.json" "$gateway_model" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as catalog:
    if sys.argv[2] not in json.load(catalog):
        raise SystemExit("模型 ID 不在网关返回的列表中。")
PY
uv run python -m experiments.v2_vllm.probe_model_stream gateway --gateway-model "$gateway_model" > "$run_dir/gateway.json" || probe_failed=1

printf '验收目录 %s\n' "$run_dir"
if (( probe_failed )); then
  echo "至少一次探针未通过，请查看对应 JSON。" >&2
fi
exit "$probe_failed"
