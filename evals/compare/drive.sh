#!/usr/bin/env bash
# The loop that spends, and the four things that stop it.
#
# Every guard here exists because a loop ran past one. A $30 cap reached
# $36.55 with no checkpoint (reviews/scope-interleaved-2026-09-17.md
# section 6). An hour of CLI downtime left 450 run directories with no
# summary (reviews/django-dose-2026-09-17.md section 7.2). And a block is
# pre-registered only if the wording it ran under is the wording that was
# registered, which a driver has to check rather than assume
# (reviews/parent-no-read-rate-2026-09-17.md section 0).
#
#   SUITE=X SLOTS=django-plan-trace-bare/auto,django-plan-trace-plan/auto \
#   bash evals/compare/drive.sh --pairs 40 \
#       --cases django-plan-trace-bare,django-plan-trace-plan \
#       --cap 21 --reserve 0.80 --max-barren 10
#
# The bound that matters most is --max-runs, which is on whether or not the
# others fire: the two guards below only notice failures of their own kind,
# and a runner that fails in some third way -- a summary written with the
# wrong cases, a run that bills nothing and completes nothing -- would
# otherwise loop forever. It defaults to twice the target.
#
# Exit codes: 0 when the target is reached, 3 when a guard stopped it first,
# 2 for a usage error. Stopping is its own code so a mistyped argument
# cannot be read as "the block is done".
set -uo pipefail

CMP=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
STOPPED=3
USAGE=2
USAGE_TEXT="usage: drive.sh --pairs N [--runs DIR] [--cases a,b] \
[--cases-file FILE] [--cap USD] [--reserve USD] [--max-barren N] \
[--max-runs N]"

pairs=''
runs=$CMP/tmp/runs
cases=''
cases_file=$CMP/cases.json
cap=''
reserve=''
max_barren=''
max_runs=''

die() { printf '%s\n' "$1" >&2; exit "$2"; }

whole() { # name value -> echoes it, or exits usage
  [[ $2 =~ ^[0-9]+$ && $2 -ge 1 ]] \
    || die "$1 must be a positive whole number: $2" "$USAGE"
  printf '%s' "$2"
}

while (($#)); do
  case $1 in
    --pairs|--runs|--cases|--cases-file|--cap|--reserve|--max-barren|--max-runs)
      (($# >= 2)) || die "$USAGE_TEXT" "$USAGE"
      case $1 in
        --pairs) pairs=$(whole pairs "$2") || exit "$USAGE" ;;
        --runs) runs=$2 ;;
        --cases) cases=$2; [[ -n $cases ]] || die "empty --cases" "$USAGE" ;;
        --cases-file) cases_file=$2 ;;
        --cap) cap=$2; [[ -n $cap ]] || die "empty --cap" "$USAGE" ;;
        --reserve) reserve=$2; [[ -n $reserve ]] || die "empty --reserve" "$USAGE" ;;
        --max-barren) max_barren=$(whole max-barren "$2") || exit "$USAGE" ;;
        --max-runs) max_runs=$(whole max-runs "$2") || exit "$USAGE" ;;
      esac
      shift 2 ;;
    *) die "$USAGE_TEXT" "$USAGE" ;;
  esac
done

[[ -n $pairs ]] || die "$USAGE_TEXT" "$USAGE"
# A reserve decides nothing without a cap, and spend.py refuses the pair.
# Accepting it here would leave the caller believing a stop rule was on.
[[ -z $reserve || -n $cap ]] || die '--reserve needs --cap' "$USAGE"
[[ -n $max_runs ]] || max_runs=$((pairs * 2))
mkdir -p "$runs" || die "cannot create $runs" "$USAGE"
runs=$(CDPATH= cd -- "$runs" && pwd -P) || die "cannot resolve $runs" "$USAGE"

# Share the exact selection with run.sh, including each experimental arm.
# A custom catalogue is only meaningful with a matching custom runner.
if [[ -z ${TS_RUNNER:-} ]] && ! cmp -s "$cases_file" "$CMP/cases.json"; then
  die '--cases-file requires a matching TS_RUNNER' "$USAGE"
fi
plan_run() {
  python3 "$CMP/run_plan.py" "$cases_file" "$cases" "${SUITE:-}" "${MODES:-}" "${SLOTS:-}"
}

# A guard says one of three things, and they are not interchangeable: under
# its limit (0), at it (3), or "you typed that wrong" (2). Reading the last
# as a stop would end the block believing it was finished.
guard() {
  local rc=0
  "$@" >/dev/null || rc=$?
  ((rc == 0)) && return 0
  ((rc == STOPPED)) && exit "$STOPPED"
  printf 'stop: %s refused its arguments (exit %d)\n' "$2" "$rc" >&2
  exit "$USAGE"
}

# The runner is a command, not a string to be re-split: a path with a space
# in it must not become two arguments.
if [[ -n ${TS_RUNNER:-} ]]; then
  RUNNER=("$TS_RUNNER")
else
  RUNNER=(bash "$CMP/run.sh")
fi

baseline=$(plan_run) || exit "$USAGE"
jq -r '"planned per run: \(.case_runs) case/mode pairs, \(.probe_calls) probes, \(.followup_calls) follow-ups"' <<<"$baseline" >&2
attempts=0

while :; do
  done_now=$(python3 "$CMP/run_plan.py" --count "$runs" <<<"$baseline") || exit "$USAGE"
  if ((done_now >= pairs)); then
    printf 'done: %d completed runs\n' "$done_now" >&2
    exit 0
  fi
  if ((attempts >= max_runs)); then
    printf 'stop: %d attempts reached the bound of %d with %d completed\n' \
      "$attempts" "$max_runs" "$done_now" >&2
    exit "$STOPPED"
  fi
  if ! current=$(plan_run) || [[ $current != "$baseline" ]]; then
    printf 'stop: the plan or a case prompt changed during the block; %d completed\n' \
      "$done_now" >&2
    exit "$STOPPED"
  fi
  if [[ -n $max_barren ]]; then
    guard python3 "$CMP/progress.py" --max-barren "$max_barren" "$runs"
  fi
  if [[ -n $cap ]]; then
    guard python3 "$CMP/spend.py" --cap "$cap" \
      ${reserve:+--reserve "$reserve"} "$runs"
  fi
  attempts=$((attempts + 1))
  rc=0
  TOKEN_SHUNT_RUNS_DIR="$runs" TS_EXPECTED_PLAN="$baseline" TS_SPEND_CAP="$cap" \
    "${RUNNER[@]}" "$cases" || rc=$?
  (( rc == STOPPED )) && exit "$STOPPED"
done
