#!/usr/bin/env bash
# What a pull request is checked with, offline and without a GPU. basic, on every pull request: the syntax
# of every script, shellcheck, the runner's self-test, the two backends side by side, and the dry run's and
# unit tests' basic part. Each task group (feature, issue, ci, perf, scan, kernel) adds its own dry-run
# scenarios and unit tests, run when a change reaches its task (tests/groups.json, tests/groups.py).
# CI runs it on every pull request (.github/workflows/tests.yml); run it before you push. Needs Python
# 3.10+ and Node.js 20+; shellcheck is used when installed.
#
#   tests/run_all.sh                      # basic and every task group
#   tests/run_all.sh --changed [<base>]   # basic and the groups your changes since <base> reach (origin/main)
#   tests/run_all.sh --group perf,kernel  # basic and these groups
#   ... --step runner,unit                # of any of those, only these steps
#   ... --step unit --shard 2/3           # and of the unit tests the second of three parts
#
# The steps: syntax, shellcheck, runner, backends, dry-run, unit. CI runs the script on the oldest Python
# and Node.js in parts, side by side, that are together all of it (tests/test_groups.py checks).
set -u
cd "$(dirname "$0")/.." || exit 2

STEPS="syntax shellcheck runner backends dry-run unit"
usage() { sed -n '9,13s/^# *//p' "$0" >&2; echo "the steps: $STEPS" >&2; exit 2; }

python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null \
  || { echo "tests/run_all.sh: needs python3 3.10 or newer" >&2; exit 2; }
node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 20 ? 1 : 0)' 2>/dev/null \
  || { echo "tests/run_all.sh: needs Node.js 20 or newer (bootstrap --runner installs it in a container)" >&2; exit 2; }

pick="" of="" steps="" shard=""
while [ $# -gt 0 ]; do
  case "$1" in
    --changed) [ -z "$pick" ] || usage
               pick=$1 of=origin/main
               case "${2:-}" in ""|--*) ;; *) of=$2; shift ;; esac ;;
    --group) { [ -z "$pick" ] && [ -n "${2:-}" ]; } || usage
             pick=$1 of=$2; shift ;;
    --step) { [ -z "$steps" ] && [ -n "${2:-}" ]; } || usage
            steps=${2//[[:space:]]/,}; shift ;;  # "runner unit" as runner,unit: the one list the names are checked and looked up in
    --shard) { [ -z "$shard" ] && [ -n "${2:-}" ]; } || usage
             shard=$2; shift ;;
    *) usage ;;
  esac
  shift
done
[ -z "$steps" ] || [ -n "${steps//,/}" ] || usage
rest=${steps:+$steps,}
while [ -n "$rest" ]; do  # every name between its commas, as runs looks them up: none is split again, and a * names no file
  s=${rest%%,*} rest=${rest#*,}
  [ -n "$s" ] || continue
  case " $STEPS " in
    *" $s "*) ;;
    *) echo "tests/run_all.sh: no step $s; the steps: $STEPS" >&2; exit 2 ;;
  esac
done
runs() {  # runs <step>: whether it is one of the steps to run, all of them without --step
  case ",${steps:-$1}," in *",$1,"*) return 0 ;; esac
  return 1
}
if [ -n "$shard" ] && { [ -z "$steps" ] || ! runs unit; }; then
  echo "tests/run_all.sh: --shard takes a part of the unit tests; give it with --step unit" >&2
  exit 2
fi

every=$(python3 -B tests/groups.py select --all) || exit 2
case "$pick" in
  "") groups=$every ;;
  --changed) echo "what changed since $of:"
             groups=$(python3 -B tests/groups.py select --changed "$of") || exit 2 ;;
  --group) groups=$(python3 -B tests/groups.py select --group "$of") || exit 2 ;;
esac
echo "task groups: ${groups:-none} (basic always)"

passed=0
failed=()
step() {  # step <name> <command...>: one line for it, and its output when it fails
  local name=$1 out rc start end
  shift
  start=$(date +%s%N)
  out=$("$@" 2>&1)
  rc=$?
  end=$(date +%s%N)
  if [ "$rc" -eq 0 ]; then
    passed=$((passed + 1))
    printf 'ok    %-44s %5.1f s  %s\n' "$name" "$(( (end - start) / 1000000 ))e-3" \
      "$(printf '%s\n' "$out" | grep -E 'checks passed|^Ran ' | tail -1)"
  else
    failed+=("$name")
    printf 'FAIL  %-44s exit %s\n' "$name" "$rc"
    printf '%s\n' "$out" | tail -60 | sed 's/^/      /'
  fi
}

runs syntax && step "syntax: inferpilot.js, runtime, tests" tests/syntax.sh js
runs syntax && step "syntax: shell scripts" tests/syntax.sh sh
runs syntax && step "syntax: Python" tests/syntax.sh py
if ! runs shellcheck; then
  :
elif command -v shellcheck >/dev/null; then
  step "shellcheck: shell scripts" shellcheck -S warning scripts/*.sh templates/harness/*.sh tests/*.sh
else
  echo "skip  shellcheck: not installed (CI's runners have it)"
fi
runs runner && step "runner (tests/runtime_selftest.mjs)" node tests/runtime_selftest.mjs
runs backends && step "both backends (tests/backend_parity.mjs)" node tests/backend_parity.mjs
# shellcheck disable=SC2086
if [ "$groups" = "$every" ]; then
  runs dry-run && step "dry run: all (tests/dry_run.mjs)" node tests/dry_run.mjs
  if [ -n "$shard" ]; then  # groups.py deals the parts: with every group named, of all the unit tests
    step "unit tests: all, part $shard" python3 -B tests/groups.py unittest $groups --shard "$shard"
  else
    runs unit && step "unit tests: all" python3 -B -m unittest discover -s tests
  fi
else
  runs dry-run && step "dry run: basic and those groups" node tests/dry_run.mjs --only "$(python3 -B tests/groups.py dry-run $groups)"
  runs unit && step "unit tests: basic and those groups${shard:+, part $shard}" \
    python3 -B tests/groups.py unittest $groups ${shard:+--shard "$shard"}
fi

if [ ${#failed[@]} -gt 0 ]; then
  echo "${#failed[@]} of $((passed + ${#failed[@]})) steps failed: ${failed[*]}"
  exit 1
fi
case "$passed" in
  0) echo "no step ran"; exit 1 ;;  # --step shellcheck where it is not installed: nothing was checked
  1) echo "the step passed" ;;
  *) echo "all $passed steps passed" ;;
esac
