#!/usr/bin/env bash
# Launch sglang on one MI355X for the EAGLE-4 feature skill: the source's MI355X recipe, with or without
# the eagle-harness plugin.
#
#   MODEL=<target dir> DRAFT=<draft dir> EAGLE_HARNESS=<plugin checkout> serve_eagle4.sh <mode> [gpu] [port] [extra sglang args...]
#
#   mode: nospec  - no speculative decoding (the baseline arm)
#         serve   - EAGLE-4, a cost model sizes the draft tree of every round
#         static  - EAGLE-4, the fixed tree of the flags
#         chain   - EAGLE-4, a fixed top-k 1 chain of 8 verify tokens
#   gpu:  HIP device number (default 0); rocm-smi may number the cards differently
#   port: default 30000
#
# Environment:
#   MODEL, DRAFT        local directories (the plugin reads both config.json files to pick its cost profile)
#   EAGLE_HARNESS       the plugin's checkout, with eagle_harness.egg-info/entry_points.txt (SKILL.md, Launch
#                       configuration); not needed for nospec
#   SGLANG_TREE         an sglang checkout to run instead of the installed one (its python/ goes on PYTHONPATH)
#   LOG_DIR             where server.log and cmd.txt go (default ./eagle4_<mode>_gpu<gpu>)
#   EAGLE4_ATTN         target attention backend: aiter (default) or triton
#   EAGLE4_MAX_BS       running requests and captured decode batch sizes 1..N (default 8)
#   EAGLE4_PADDING=1    graph padding with the runner's default buckets up to EAGLE4_MAX_BS
#   EAGLE4_RADIX=1      keep the radix cache (add --mamba-radix-cache-strategy extra_buffer as an extra argument)
#   EAGLE4_OVERLAP=1    keep the overlap scheduler
#   EAGLE4_COST_CACHE   serve mode's cost cache (default LOG_DIR/costs: a new one explores first)
#   DRY_RUN=1           print the command and exit
set -euo pipefail

MODE=${1:?usage: serve_eagle4.sh <nospec|serve|static|chain> [gpu] [port] [extra args]}
GPU=${2:-0}
PORT=${3:-30000}
shift $(( $# < 3 ? $# : 3 ))

: "${MODEL:?set MODEL to the local target directory}"
ATTN=${EAGLE4_ATTN:-aiter}
MAX_BS=${EAGLE4_MAX_BS:-8}
LOG_DIR=${LOG_DIR:-$PWD/eagle4_${MODE}_gpu${GPU}}

if [[ -n ${SGLANG_TREE:-} ]]; then
  export PYTHONPATH="$SGLANG_TREE/python${PYTHONPATH:+:$PYTHONPATH}"
fi
if [[ $MODE != nospec ]]; then
  : "${DRAFT:?set DRAFT to the local draft directory}"
  : "${EAGLE_HARNESS:?set EAGLE_HARNESS to the plugin checkout}"
  export PYTHONPATH="$EAGLE_HARNESS${PYTHONPATH:+:$PYTHONPATH}"
fi

export CUDA_VISIBLE_DEVICES=$GPU HIP_VISIBLE_DEVICES=$GPU
# The environment of the source's MI355X recipe, as every number of the skill was measured with it. The
# PR's test passes with SGLANG_USE_AITER alone.
export OMP_NUM_THREADS=4 AITER_USE_SYSTEM_TRITON=1 HIP_FORCE_DEV_KERNARG=1 HSA_NO_SCRATCH_RECLAIM=1
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export SGLANG_ALLOW_OVERWRITE_LONGER_CONTEXT_LEN=1 SGLANG_DISABLE_CUDNN_CHECK=1 SGLANG_SET_CPU_AFFINITY=1
export SGLANG_INT4_WEIGHT=0 SGLANG_USE_ROCM700A=1 SGLANG_ROCM_DISABLE_LINEARQUANT=0 SGLANG_USE_AITER=1
export SGLANG_MOE_PADDING=1 SGLANG_ROCM_FUSED_DECODE_MLA=1
# For token comparisons add SGLANG_ROCM_GDN_ONLINE_MXFP4=0 to the caller's environment (known_issues.md).

RADIX=${EAGLE4_RADIX:-0}
MAMBA_CACHE=$(( RADIX == 1 ? MAX_BS * 4 : MAX_BS ))  # with the radix cache the Mamba cache holds cached prefixes too
if [[ ${EAGLE4_PADDING:-0} == 1 ]]; then
  GRAPH_BS=(--cuda-graph-max-bs-decode "$MAX_BS")
else
  # shellcheck disable=SC2046
  GRAPH_BS=(--disable-cuda-graph-padding --cuda-graph-bs-decode $(seq 1 "$MAX_BS"))
fi
ARGS=(
  --model-path "$MODEL" --tp-size 1 --dtype bfloat16 --host 127.0.0.1 --port "$PORT" --trust-remote-code
  --attention-backend "$ATTN" --page-size 1 --disable-prefill-cuda-graph
  --cuda-graph-backend-decode full "${GRAPH_BS[@]}"
  --max-running-requests "$MAX_BS" --max-mamba-cache-size "$MAMBA_CACHE" --mem-fraction-static 0.90
  --context-length 32768 --chunked-prefill-size 8192 --max-total-tokens 65536
  --mamba-ssm-dtype bfloat16 --reasoning-parser qwen3 --random-seed 721
  --skip-server-warmup
)
[[ $RADIX == 1 ]] || ARGS+=(--disable-radix-cache)
[[ ${EAGLE4_OVERLAP:-0} == 1 ]] || ARGS+=(--disable-overlap-schedule)
SPEC=(
  --speculative-algorithm EAGLE_HARNESS --speculative-draft-model-path "${DRAFT:-}"
  --speculative-draft-model-quantization unquant --speculative-draft-attention-backend triton
  --speculative-attention-mode prefill
)
TREE=(--speculative-num-steps 12 --speculative-eagle-topk 4 --speculative-num-draft-tokens 32)
case $MODE in
  nospec) ;;
  static) ARGS+=("${SPEC[@]}" "${TREE[@]}" --speculative-algorithm-config '{"mode":"static"}') ;;
  serve)  ARGS+=("${SPEC[@]}" "${TREE[@]}"
                 --speculative-algorithm-config "{\"mode\":\"serve\",\"cost_cache\":\"${EAGLE4_COST_CACHE:-$LOG_DIR/costs}\"}") ;;
  chain)  ARGS+=("${SPEC[@]}" --speculative-num-steps 7 --speculative-eagle-topk 1 --speculative-num-draft-tokens 8
                 --speculative-algorithm-config '{"mode":"static"}') ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac

if [[ ${DRY_RUN:-0} == 1 ]]; then
  printf 'python -m sglang.launch_server'
  printf ' %q' "${ARGS[@]}" "$@"
  printf '\n'
  exit 0
fi

mkdir -p "$LOG_DIR"
{
  echo "# $(date -u '+%F %TZ')  mode=$MODE gpu=$GPU port=$PORT attn=$ATTN"
  echo "# sglang: $(python -c 'import sglang, os; print(os.path.dirname(sglang.__file__))' 2> /dev/null | tail -1)"
  echo "# args: ${ARGS[*]} $*"
} | tee "$LOG_DIR/cmd.txt"

# Runs in the foreground; start it detached and poll /health (knowledge/env_hygiene.md, Servers).
exec python -m sglang.launch_server "${ARGS[@]}" "$@" > "$LOG_DIR/server.log" 2>&1
