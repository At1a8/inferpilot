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
#   gpu:  HIP device number; rocm-smi may number the cards differently. Default: the device the caller's
#         HIP_VISIBLE_DEVICES pins (knowledge/env_hygiene.md, Servers), and 0 where it pins none
#   port: default 30000
#
# The server runs in the foreground and writes to stdout, after three lines that record the launch (the time,
# the sglang it imports, the command). Start it detached with a log of its own, one per launch, and poll
# /health (knowledge/env_hygiene.md, Servers).
#
# Environment:
#   MODEL, DRAFT        local directories (the plugin reads both config.json files to pick its cost profile).
#                       The recipe passes --trust-remote-code: give it directories whose code you have read
#   EAGLE_HARNESS       the plugin's checkout, with eagle_harness.egg-info/entry_points.txt (SKILL.md, Launch
#                       configuration); not needed for nospec
#   SGLANG_TREE         an sglang checkout to run instead of the installed one (its python/ goes on PYTHONPATH)
#   PYTHON              the interpreter (default python3)
#   EAGLE4_ATTN         target attention backend: aiter (default) or triton
#   EAGLE4_MAX_BS       running requests and captured decode batch sizes 1..N (default 8)
#   EAGLE4_PADDING=1    graph padding with the runner's default buckets up to EAGLE4_MAX_BS
#   EAGLE4_RADIX=1      keep the radix cache (add --mamba-radix-cache-strategy extra_buffer as an extra argument)
#   EAGLE4_OVERLAP=1    keep the overlap scheduler
#   EAGLE4_COST_CACHE   serve mode's cost cache. Default: a new directory ./eagle4_costs_gpu<gpu>.XXXXXX for
#                       this launch, so that it starts from no earlier launch's decisions: it explores first
#                       (warm each concurrency before measuring). Name one to keep its decisions
#   DRY_RUN=1           print the command and exit
#
# The command is printed, in a dry run and at the head of the log, without the value of an argument whose
# name ends in key, token, secret or password (--api-key and the like): <redacted> stands for it.
set -euo pipefail

USAGE='usage: serve_eagle4.sh <nospec|serve|static|chain> [gpu] [port] [extra sglang args...]'
MODE=${1:?$USAGE}
case $MODE in
  nospec | serve | static | chain) ;;
  *) echo "unknown mode $MODE; $USAGE" >&2; exit 2 ;;
esac
GPU=${2:-${HIP_VISIBLE_DEVICES:-0}}  # the caller's pin where no gpu is given: Setup reserved that device
PORT=${3:-30000}
shift $(( $# < 3 ? $# : 3 ))
if ! [[ $GPU =~ ^[0-9]+$ && $PORT =~ ^[0-9]+$ ]]; then
  echo "the gpu is one device number and the port a number, not '$GPU' and '$PORT'; $USAGE" >&2
  exit 2
fi

: "${MODEL:?set MODEL to the local target directory}"
PYTHON=${PYTHON:-python3}
ATTN=${EAGLE4_ATTN:-aiter}
MAX_BS=${EAGLE4_MAX_BS:-8}
if ! [[ $MAX_BS =~ ^[1-9][0-9]*$ ]]; then
  echo "EAGLE4_MAX_BS must be a positive integer, not '$MAX_BS'" >&2
  exit 2
fi

if [[ -n ${SGLANG_TREE:-} ]]; then
  export PYTHONPATH="$SGLANG_TREE/python${PYTHONPATH:+:$PYTHONPATH}"
fi
if [[ $MODE != nospec ]]; then
  : "${DRAFT:?set DRAFT to the local draft directory}"
  : "${EAGLE_HARNESS:?set EAGLE_HARNESS to the plugin checkout}"
  if [[ ! -f $EAGLE_HARNESS/eagle_harness.egg-info/entry_points.txt ]]; then
    # Without it sglang's plugin loader does not see the checkout, and the algorithm is unknown at startup.
    echo "warning: no $EAGLE_HARNESS/eagle_harness.egg-info/entry_points.txt (SKILL.md, Launch configuration)" >&2
  fi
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
# SGLANG_ROCM_GDN_ONLINE_MXFP4 is left to the caller. Set it to 0 for every server whose tokens or logprobs
# are compared (the plugin's parity tools, parity_trials.py, the probes, request_smoke.py's two logprob
# cases): at sglang's default the GDN projections are quantized online (knowledge/known_issues.md KI-008).

RADIX=${EAGLE4_RADIX:-0}
MAMBA_CACHE=$MAX_BS
if [[ $RADIX == 1 ]]; then
  MAMBA_CACHE=$(( MAX_BS * 4 ))  # with the radix cache the Mamba cache holds cached prefixes too
fi
if [[ ${EAGLE4_PADDING:-0} == 1 ]]; then
  GRAPH_BS=(--cuda-graph-max-bs-decode "$MAX_BS")
else
  GRAPH_BS=(--disable-cuda-graph-padding --cuda-graph-bs-decode)
  for (( bs = 1; bs <= MAX_BS; bs++ )); do GRAPH_BS+=("$bs"); done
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
  serve)
    COST_CACHE=${EAGLE4_COST_CACHE:-}
    if [[ -z $COST_CACHE && ${DRY_RUN:-0} == 1 ]]; then
      COST_CACHE=$(mktemp -d -u "$PWD/eagle4_costs_gpu$GPU.XXXXXX")  # a dry run names one and makes none
    elif [[ -z $COST_CACHE ]]; then
      COST_CACHE=$(mktemp -d "$PWD/eagle4_costs_gpu$GPU.XXXXXX")  # a cache of this launch's own
    fi
    # The cost cache is a path inside a JSON string: let Python quote it.
    CONFIG=$("$PYTHON" -c 'import json, sys; print(json.dumps({"mode": "serve", "cost_cache": sys.argv[1]}, separators=(",", ":")))' \
      "$COST_CACHE")
    ARGS+=("${SPEC[@]}" "${TREE[@]}" --speculative-algorithm-config "$CONFIG") ;;
  chain)  ARGS+=("${SPEC[@]}" --speculative-num-steps 7 --speculative-eagle-topk 1 --speculative-num-draft-tokens 8
                 --speculative-algorithm-config '{"mode":"static"}') ;;
esac

command_line() {  # the launch, quoted so that a shell reads it back; a secret's value is not written
  local arg secret=0
  printf '%q -m sglang.launch_server' "$PYTHON"
  for arg in "${ARGS[@]}" "$@"; do
    if (( secret )); then  # the value of the argument before it
      printf ' %s' '<redacted>'
      secret=0
      continue
    fi
    shopt -s nocasematch
    case $arg in
      --*key=* | --*token=* | --*secret=* | --*password=*) printf ' %q=%s' "${arg%%=*}" '<redacted>' ;;
      --*key | --*token | --*secret | --*password) printf ' %q' "$arg"; secret=1 ;;
      *) printf ' %q' "$arg" ;;
    esac
    shopt -u nocasematch
  done
  printf '\n'
}

if [[ ${DRY_RUN:-0} == 1 ]]; then
  command_line "$@"
  exit 0
fi

# The record of the launch, at the head of the launch's own log.
echo "# $(date -u '+%F %TZ')  mode=$MODE gpu=$GPU port=$PORT attn=$ATTN"
echo "# sglang: $("$PYTHON" -c 'import sglang, os; print(os.path.dirname(sglang.__file__))' 2> /dev/null | tail -1)"
command_line "$@"

exec "$PYTHON" -m sglang.launch_server "${ARGS[@]}" "$@"
