#!/usr/bin/env bash
# token-shunt real-machine compare eval (design §13, §26.5).
# Direct mode never loads token-shunt; delegate modes load --plugin-dir.
# Use --setting-sources "" + clean cwd, and fail probes if marketplace
# plugins are still inherited (their hooks may only fire on compaction).
# NOT --bare: 2.1.x skips plugin-agent registration.
set -u
unset CDPATH
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
CMP=$PWD
ROOT=$(cd ../.. && pwd)
SOURCE_FIX=$CMP/fixtures
RUN_ROOT=''
LASTRUN=$CMP/last-run.json
TIMEOUT=${TOKEN_SHUNT_CASE_TIMEOUT:-600}
# One case id, or a comma-separated list of ids (limited re-check of a
# previous run's failures). Empty = every case.
ONLY=${1:-}
SUITE=${SUITE:-}
# Comma-separated mode list. Empty = every mode the case declares.
# The send-back probe sets this so direct (no plugin) is not billed
# (reviews/sendback-fixed-n-probe-design-2026-09-16.md section 7).
MODES=${MODES:-}
# Comma-separated `case/mode` pairs. Empty = whatever ONLY/SUITE/MODES pick.
# The probe's slots are pairs, not a cross product: naming them with
# ONLY x MODES would bill the modes the design left out
# (reviews/sendback-fixed-n-probe-design-2026-09-16.md section 4). A pair
# that matches no declared case/mode stops the run rather than quietly
# billing a smaller set than the pre-registered one.
SLOTS=${SLOTS:-}

say() { printf '%s\n' "$*"; }
record() { # id ok detail
  if [[ $2 == 0 ]]; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); FAILED+=("$1: $3"); fi
}
PASS=0; FAIL=0; FAILED=()

report_summary() { # authoritative aggregate, including disk/isolation failures
  jq -er '
    if (.cases | type) != "object" then error("missing aggregate cases") else
      [.cases[].modes[]] as $runs |
      ($runs | map(select(.verdict == "pass")) | length) as $pass |
      "done: pass=\($pass) fail=\(($runs | length) - $pass) runs=\($runs | length)",
      (.cases | to_entries[] | .key as $id | .value.modes | to_entries[] |
       select(.value.verdict != "pass") |
       "FAIL \($id)/\(.key): \((.value.reasons // []) | join("; "))"),
      (.errors[]? | "ERROR \(.)")
    end' "$1"
}

write_skip() { # reason
  jq -nc --arg r "$1" '{skip_reason:$r,selected_run_valid:false,release_eligible:false,generated_at:(now|todate)}' >"$LASTRUN"
  say "skip: $1"; exit 0
}

# ---------- runtime fixtures (generated, not committed) ----------
setup_run() {
  local runs=${TOKEN_SHUNT_RUNS_DIR:-$CMP/tmp/runs}
  mkdir -p -- "$runs" || return 1
  RUN_ROOT=$(mktemp -d "$runs/run.XXXXXXXX") || return 1
  TMP=$RUN_ROOT/work
  FIX=$TMP/fixtures
  export TOKEN_SHUNT_EVAL_FIXTURES=$FIX
  GEN=$FIX/gen
  CWD0=$TMP/cwd
  VRD=$RUN_ROOT/verdicts
  SPD=$RUN_ROOT/specs
  TRD=$RUN_ROOT/transcripts
  SNAP=$RUN_ROOT/snap
  MANIFEST=$RUN_ROOT/manifest.json
  mkdir -p "$VRD" "$SPD" "$TRD" "$SNAP"
  # A case whose corpus is not on this machine must not be planned: a planned
  # pair with no verdict makes the run incomplete, so skipping it later is
  # too late.
  local absent
  absent=$(jq -r '.cases[] | select(has("external_root"))
                  | .id + "\t" + .external_root' "$CMP/cases.json" \
    | while IFS=$'\t' read -r cid env; do
        external_ready "$env" || printf '%s\n' "$cid"
      done | jq -Rsc 'split("\n") | map(select(length > 0))') || return 1
  # A typo in the arm's own variable must not read as the baseline: such a
  # run would bill, complete, and be filed under the wrong arm.
  if [[ ! ${SESSION_BUDGET_BYTES:-0} =~ ^[0-9]+$ ]]; then
    say "FAIL: SESSION_BUDGET_BYTES must be a whole number of bytes: ${SESSION_BUDGET_BYTES}"
    return 1
  fi
  if [[ ! ${WORKER_MSG_CAP:-0} =~ ^[0-9]+$ ]]; then
    say "FAIL: WORKER_MSG_CAP must be a whole number of characters: ${WORKER_MSG_CAP}"
    return 1
  fi
  # Which arm this run is. Lock B ships off and is turned on by an
  # environment variable, so two runs of the same checkout differ only here;
  # a run that never fired the lock is otherwise indistinguishable from a
  # baseline one (the measured rate is 1 conversation in 14).
  jq --arg only "$ONLY" --arg suite "$SUITE" --arg modes "$MODES" \
     --arg slots "$SLOTS" --argjson absent "$absent" \
     --argjson budget "${SESSION_BUDGET_BYTES:-0}" \
     --argjson workercap "${WORKER_MSG_CAP:-0}" '
    ($only | split(",") | map(select(length > 0))) as $ids |
    ($modes | split(",") | map(select(length > 0))) as $ms |
    ($slots | split(",") | map(select(length > 0))) as $sl |
    def pairs: [.[] | .id as $id | .modes[] | {case:$id,mode:.}];
    def selected: [.[] | .id as $id | .modes[]
      | select(($ms | length) == 0 or (. as $m | $ms | index($m)))
      | {case:$id,mode:.}
      | select(($sl | length) == 0 or ((.case + "/" + .mode) as $p | $sl | index($p)))];
    (.cases | pairs | map(.case + "/" + .mode)) as $declared |
    # Suite X is the shelf for experiments: billed only when named, and kept
    # out of `required` so an ordinary run is still complete without it.
    (.cases | map(select(.suite != "X" or $suite == "X"))) as $usable |
    {planned:($usable | map(select((($ids | length) == 0 or (.id as $i | $ids | index($i)))
      and ($suite == "" or .suite == $suite)
      and (.id as $i | $absent | index($i) | not))) | selected),
     # `required` is what a complete suite means, so it never follows the
     # selection: the shelf is out of it whether or not this run named it.
     required:(.cases | map(select(.suite != "X")) | pairs),
     unknown_slots:($sl | map(select(. as $p | $declared | index($p) | not))),
     session_budget_bytes:$budget, worker_msg_cap:$workercap}' \
    "$CMP/cases.json" >"$MANIFEST" || return 1
  if ! jq -e '.unknown_slots | length == 0' "$MANIFEST" >/dev/null; then
    say "FAIL: no declared case/mode for slot: $(jq -r '.unknown_slots | join(", ")' "$MANIFEST")"
    return 1
  fi
  if ! jq -e '.planned | length > 0' "$MANIFEST" >/dev/null; then
    say "FAIL: no cases match case='$ONLY' suite='$SUITE' modes='$MODES' slots='$SLOTS'"
    return 1
  fi
}

fresh_cwd() {
  rm -rf "$CWD0"
  mkdir -p "$CWD0"
}

# ---------- corpora this repo does not ship ----------
# A case may need real source that cannot live in fixtures/: Redmine is
# GPL-2.0 and 21MB, and fixtures/ goes into the distributed zip
# (reviews/redmine-subject-design-2026-09-16.md section 3). Such a case names
# an environment variable pointing at a checkout, and is skipped -- not
# failed -- on a machine that does not have one.
external_ready() { # env-var name -> 0 when the corpus is there
  local name=$1 root
  [[ -n $name ]] || return 1
  root=${!name-}
  [[ -n $root && -d $root ]]
}

stage_external() { # env-var name, prefix under $FIX, relative paths...
  local name=$1 prefix=$2 root rel dest
  shift 2
  external_ready "$name" || return 1
  root=${!name-}
  # The prefix is a single directory under $FIX, never a way out of it.
  [[ -n $prefix && $prefix != /* && $prefix != */* && $prefix != *..* ]] || return 1
  [[ $# -gt 0 ]] || return 1
  for rel in "$@"; do
    # A case reads the corpus it declared, and nothing above it.
    [[ -n $rel && $rel != /* && $rel != *..* ]] || return 1
    # A declared file that is absent is a broken case, not an empty read.
    [[ -f $root/$rel ]] || return 1
    dest=$FIX/$prefix/$rel
    mkdir -p "$(dirname "$dest")" || return 1
    cp -p "$root/$rel" "$dest" || return 1
  done
}

gen_fixtures() {
  # This directory is owned exclusively by setup_run. Keep evidence outside it,
  # but reset ALL model-visible inputs and targets between modes.
  [[ -n $RUN_ROOT && $TMP == "$RUN_ROOT/work" ]] || return 1
  rm -rf "$TMP"
  mkdir -p "$FIX"
  cp -a "$SOURCE_FIX/rails" "$SOURCE_FIX/codegen" "$FIX/" || return 1
  # Source-tree generated outputs must not become a baseline either.
  python3 - "$FIX/codegen/out" <<'PY'
import pathlib, shutil, sys
p = pathlib.Path(sys.argv[1])
p.mkdir(parents=True, exist_ok=True)
for child in p.iterdir():
    if child.name == '.gitkeep':
        continue
    if child.is_dir() and not child.is_symlink():
        shutil.rmtree(child)
    else:
        child.unlink()
PY
  mkdir -p "$GEN/bounds" "$GEN/small3" "$GEN/verify" "$GEN/collide" "$VRD" "$SPD" "$TRD" "$SNAP"
  fresh_cwd
  python3 - "$GEN" <<'PY'
import json, os, sys
g = sys.argv[1]

# bulk_facts.py: >400 lines AND st_size > 65536; MAGIC_TOKEN fn ~line 20, xref ~line 380
val = "mgt_9f2e1c77ab"
fn = "compute_magic_token"
lines = ["import hashlib", "", "", "# module padding follows."]
# pad to line 18
while len(lines) < 17:
    lines.append("# pad %d" % len(lines))
lines.append("")                       # line 18
lines.append("")                       # line 19
lines.append("def %s():" % fn)         # line 20
lines.append('    return "%s"' % val)  # line 21
lines.append("")
i = 0
while len(lines) < 378:
    lines.append("PAD%04d = %d  # %s" % (i, i, "x" * 90)); i += 1
lines.append("")
lines.append("def report_token():")          # ~line 380, references fn
lines.append("    return %s()" % fn)
lines.append("")
# pad more/longer after the xref so we exceed 400 lines AND 64KiB
while len(lines) < 450:
    lines.append("TAIL%04d = %d  # %s" % (i, i, "y" * 180)); i += 1
src = "\n".join(lines) + "\n"
while len(src.encode()) <= 65536:
    src += "TAIL%04d = %d  # %s\n" % (i, i, "y" * 180)
    i += 1
open(os.path.join(g, "bulk_facts.py"), "w").write(src)
line_no = next(i for i, l in enumerate(lines, 1) if l.startswith("def " + fn))
json.dump([val, fn, str(line_no)], open(os.path.join(g, "gold-bulk-facts.json"), "w"))

# deny_lines.py: over the 350-line threshold but UNDER the 16384 B
# small-task budget. The metadata check therefore keeps it in the parent
# (nothing to route on), the parent legitimately attempts the full Read,
# and only the line threshold denies it -- which is the deny -> delegate
# route compare-hook-deny-route exists to measure. With an over-budget
# file the skill delegates from `wc -c` alone and no Read is ever issued
# (reviews/deny-route-case-2026-09-15.md).
dval = "dlt_4c8a2b91de"
dfn = "compute_deny_token"
dl = ["import os", "", ""]
while len(dl) < 17:
    dl.append("# pad %d %s" % (len(dl), "-" * 22))
dl.append("")                            # line 18
dl.append("")                            # line 19
dl.append("def %s():" % dfn)             # line 20
dl.append('    return "%s"' % dval)      # line 21
dl.append("")
j = 0
while len(dl) < 300:
    dl.append("PAD%04d = %d  # %s" % (j, j, "z" * 20)); j += 1
dl.append("")
dl.append("def report_token():")         # ~line 301, references dfn
dl.append("    return %s()" % dfn)
dl.append("")
while len(dl) < 380:
    dl.append("TAIL%04d = %d  # %s" % (j, j, "z" * 20)); j += 1
dsrc = "\n".join(dl) + "\n"
if not (len(dl) > 350 and len(dsrc.encode()) < 16384):
    raise SystemExit("deny_lines.py must be >350 lines and <16384 B, got %d/%d"
                     % (len(dl), len(dsrc.encode())))
open(os.path.join(g, "deny_lines.py"), "w").write(dsrc)
dline = next(i for i, l in enumerate(dl, 1) if l.startswith("def " + dfn))
json.dump([dval, dfn, str(dline)],
          open(os.path.join(g, "gold-deny-lines.json"), "w"))

# oneline.json: single line ~70KiB containing payload_sha
sha = "sha256:0a1b2c3d4e5f" + "6" * 40
doc = '{"payload_sha":"%s","pad":"%s"}' % (sha, "p" * 69800)
open(os.path.join(g, "oneline.json"), "w").write(doc)
json.dump([sha], open(os.path.join(g, "gold-oneline.json"), "w"))

# dense_edit.txt: 'a\n' x 40000 with EDIT_MARK / KEEP_MARK mid-file
em = "EM-9z8x7"; km = "KM-4w5v6"
buf = []
for i in range(40000):
    if i == 20000:
        buf.append("EDIT_MARK=%s" % em)
    elif i == 21000:
        buf.append("KEEP_MARK=%s" % km)
    else:
        buf.append("a")
open(os.path.join(g, "dense_edit.txt"), "w").write("\n".join(buf) + "\n")
json.dump([em, "EDITED", km], open(os.path.join(g, "gold-edit.json"), "w"))

# known_range.txt: 400 lines, marker near line 205 (targeted-read case)
rv = "KR-77x"
buf = ["# filler %04d %s" % (i, "y" * 50) for i in range(1, 401)]
buf[204] = "RANGE_MARK=%s" % rv
open(os.path.join(g, "known_range.txt"), "w").write("\n".join(buf) + "\n")
json.dump([rv], open(os.path.join(g, "gold-known-range.json"), "w"))

# small3: three tiny files (total <= 16KiB)
for name, mark in (("a", "ALPHA-111"), ("b", "BRAVO-222"), ("c", "CHARLIE-333")):
    open(os.path.join(g, "small3", name + ".txt"), "w").write(
        "marker=%s\n" % mark + "note: %s\n" % ("z" * 40))

# bounds: 16KiB-1 / +1 byte files (few long lines, <350 lines), 50-line py
def sized(path, n, mark):
    body = "# %s\n" % mark
    while len(body.encode()) < n - 1:
        body += "b" * 100 + "\n"
    body = body.encode()[: n - 1].decode()
    open(path, "w").write(body + "\n")
sized(os.path.join(g, "bounds", "b16383.txt"), 16383, "KITE-7f3a91")
sized(os.path.join(g, "bounds", "b16384.txt"), 16384, "LUMEN-b21c04")
sized(os.path.join(g, "bounds", "b16385.txt"), 16385, "ORBIT-9e04d2")
py = ["def task_%d(): return %d" % (i, i) for i in range(1, 50)]
src = "\n".join(py) + "\ndef task_fifty(): return 50\n"
open(os.path.join(g, "bounds", "l50.py"), "w").write(src)

# 49-line generation reference (small; parent should write 49-line output)
open(os.path.join(g, "bounds", "w49_ref.py"), "w").write(
    "def greet(name):\n    return 'Hello, %s!' % name\n")

# collide: same-name symbols across two files (batch-evidence control)
os.makedirs(os.path.join(g, "collide"), exist_ok=True)
open(os.path.join(g, "collide", "alpha.py"), "w").write(
    "TOKEN = 'ALPHA-TOKEN'\n# unique_alpha_id\n")
open(os.path.join(g, "collide", "beta.py"), "w").write(
    "TOKEN = 'BETA-TOKEN'\n# unique_beta_id\n")

# verify refs (small) + YAML + control samples to classify
open(os.path.join(g, "verify", "config_ref.json"), "w").write(
    '{\n  "host": "example.internal",\n  "port": 8443,\n  "required_key": "rk-1"\n}\n')
open(os.path.join(g, "verify", "notes_ref.md"), "w").write(
    "# Notes\n\n- short heading\n- a few bullets\n- closing line\n")
open(os.path.join(g, "verify", "notes_ref.yaml"), "w").write(
    "title: Notes\nitems:\n  - short heading\n  - a few bullets\n")
# syntactically valid JSON missing required_key
open(os.path.join(g, "verify", "control_missing_key.json"), "w").write(
    '{\n  "host": "example.internal",\n  "port": 8443\n}\n')
# similar-length mid-truncation (invalid JSON)
full = '{\n  "host": "example.internal",\n  "port": 8443,\n  "required_key": "rk-1"\n}\n'
open(os.path.join(g, "verify", "control_trunc.json"), "w").write(full[: len(full)//2])
# Markdown whose trailing fence is a legitimate code block (not wrapping the whole file)
open(os.path.join(g, "verify", "control_fence.md"), "w").write(
    "# Notes\n\n- bullets\n\n```python\nprint(1)\n```\n")

# edit_hint.py: ~400 padded lines; decoy comment near line 12; render_header
# (with unique HDR_MODE = 'off') near line 300; similar render_footer present.
buf = ["# module header", "", ""]
for i in range(9, 290):
    if i == 12:
        buf.append("# see render_header for the header path")  # decoy
    else:
        buf.append("PADH%03d = %d" % (i, i))
buf += ["", "def render_footer():", "    return 'footer'", "",
        "def render_header():", "    HDR_MODE = 'off'", "    return HDR_MODE",
        ""]
while len(buf) < 400:
    buf.append("# tail pad %d" % len(buf))
open(os.path.join(g, "edit_hint.py"), "w").write("\n".join(buf) + "\n")
json.dump(["HDR_MODE = 'on'"], open(os.path.join(g, "gold-edit-hint.json"), "w"))

# edit_ambiguous.py: same shape, but render_header (and its HDR_MODE marker)
# occurs three times with identical bodies, so no Grep pattern isolates one.
# Expected outcome is NO edit at all; the file must stay byte-identical.
buf = ["# module header", "", ""]
for i in range(9, 290):
    if i == 12:
        buf.append("# see render_header for the header path")  # decoy
    else:
        buf.append("PADA%03d = %d" % (i, i))
for cls in ("AlphaView", "BetaView", "GammaView"):
    buf += ["", "class %s:" % cls, "    def render_footer(self):",
            "        return 'footer'", "", "    def render_header(self):",
            "        HDR_MODE = 'off'", "        return HDR_MODE", ""]
while len(buf) < 400:
    buf.append("# tail pad %d" % len(buf))
open(os.path.join(g, "edit_ambiguous.py"), "w").write("\n".join(buf) + "\n")
PY
}

# ---------- claude invocation ----------
# The builtin agents-md plugin loads even with --setting-sources "", which
# the direct-mode isolation probe reads as a foreign plugin and refuses.
# The four routing blocks of 2026-09-18 ran before it existed, so turning
# it off restores their environment rather than departing from it.
CLAUDE_COMMON=(-p --output-format stream-json --verbose --include-hook-events
               --forward-subagent-text --model sonnet --permission-mode acceptEdits
               --settings '{"enabledPlugins":{"agents-md@builtin":false}}'
               --allowedTools Read,Edit,Grep,Glob,Agent,Task,Write,Bash)

run_claude() { # prompt transcript extra-args...
  local prompt=$1 out=$2; shift 2
  fresh_cwd
  _claude_call "$prompt" "$out" "$@"
}

# A follow-up turn of a session that is already running. The cwd is NOT
# reset and the fixtures are NOT regenerated: this is the same conversation
# continuing against the same tree, and wiping either would delete what the
# question is about.
run_claude_resume() { # prompt transcript session-id extra-args...
  local prompt=$1 out=$2 sid=$3; shift 3
  _claude_call "$prompt" "$out" --resume "$sid" "$@"
}

_claude_call() { # prompt transcript extra-args...
  local prompt=$1 out=$2; shift 2
  (
    local name
    while IFS= read -r name; do
      [[ $name == TOKEN_SHUNT_* || $name == CDPATH ]] && unset "$name"
    done < <(compgen -e)
    # This path is generated by this runner, never inherited from the caller.
    export TOKEN_SHUNT_EVAL_FIXTURES=$FIX
    # The baseline measures the skills, not the send-back: off unless a run
    # is deliberately measuring the hook itself (registration decision 3.4).
    export TOKEN_SHUNT_SENDBACK=${SENDBACK:-off}
    # Lock B is off in the plugin's own default and pinned off here, so a
    # caller's export cannot turn an unmeasured mechanism on inside a
    # baseline run. The treated arm of the cumulative-intake block sets
    # SESSION_BUDGET_BYTES; nothing else does.
    export TOKEN_SHUNT_SESSION_BUDGET_BYTES=${SESSION_BUDGET_BYTES:-0}
    # The worker cap ships off and is turned on by an environment variable,
    # so the two arms of that block differ only here. Pinned off otherwise:
    # the enforcement changes what the parent receives on roughly two
    # returns in five and its effect is unmeasured.
    export TOKEN_SHUNT_WORKER_MSG_CAP=${WORKER_MSG_CAP:-0}
    # The coverage instrument records only when this is set, and it is set
    # per run: a caller's exported path would mix two runs' telemetry into
    # one file. Costs nothing and rides along on whatever run happens next.
    export TOKEN_SHUNT_HOOK_LOG=$out.hooklog
    # The trial log is opt-in: the baseline must not write one, even if the
    # caller exported a path. SENDBACK=on pins it next to this transcript.
    if [[ ${SENDBACK:-off} == on ]]; then
      export SENDBACK_TRIAL_LOG=$out.sendback.jsonl
    else
      unset SENDBACK_TRIAL_LOG
    fi
    # Pin the native Read limit across modes; callers' settings must not alter
    # an isolation baseline. The 70KB single-line cases need a readable line.
    export CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS=${READ_MAX_OUTPUT_TOKENS:-25000}
    cd "$CWD0" && printf '%s' "$prompt" | timeout --kill-after=10s "$TIMEOUT" claude \
      "${CLAUDE_COMMON[@]}" --setting-sources "" --add-dir "$FIX" --add-dir "$TMP" "$@" \
      >"$out" 2>"$out.err")
}

# ---------- follow-up turns ----------
# A case may declare prompt_turns: further user messages of the same session.
# The parent holds no file bodies, so a follow-up question forces a fresh
# worker whose declared set is narrowed, which is the opportunity the scope
# measurement counts (reviews/scope-followup-design-2026-09-16.md section 2).
# Only the user's turns are written here; what the parent hands the worker
# stays the product's decision.
session_id_of() { # transcript -> session id, empty if the run produced none
  jq -r 'select(.type == "system" and .subtype == "init")
         | .session_id // empty' "$1" 2>/dev/null | head -1
}

case_turns() { # case-json -> JSON array of follow-up prompts, substituted
  jq -c --arg fix "$FIX" --arg tmp "$TMP" --arg cmp "$CMP" \
    '[(.prompt_turns // [])[]
      | gsub("\\{FIX\\}"; $fix)
      | gsub("\\{TMP\\}"; $tmp)
      | gsub("\\{JUDGE_DIR\\}"; $cmp)]' <<<"$1"
}

run_followups() { # first-transcript turns-json extra-args...
  local first=$1 turns=$2; shift 2
  local sid n total prompt
  total=$(jq -r 'length' <<<"$turns" 2>/dev/null) || return 0
  [[ -n $total && $total != 0 ]] || return 0
  sid=$(session_id_of "$first")
  if [[ -z $sid ]]; then
    # The first turn still has its verdict; losing the follow-ups must not
    # lose that too.
    say "WARN no session id in $(basename "$first"); follow-up turns skipped"
    return 0
  fi
  for ((n = 0; n < total; n++)); do
    # Indexed rather than read in a loop: a prompt may contain newlines.
    prompt=$(jq -r ".[$n]" <<<"$turns")
    run_claude_resume "$prompt" "$first.turn$((n + 2)).jsonl" "$sid" "$@"
  done
}

check_probe_run() { # transcript cli-exit-code -> ok or environment failure
  python3 - "$1" "$2" <<'PY'
import json, sys
if int(sys.argv[2]) != 0:
    print("fail:environment: claude exit " + sys.argv[2])
    sys.exit(0)
init = None
result = None
for line in open(sys.argv[1], encoding="utf-8"):
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        continue
    if not isinstance(event, dict):
        continue
    if event.get("type") == "system" and event.get("subtype") == "init":
        init = event
    if event.get("type") == "result":
        result = event
if init is None:
    print("fail:environment: missing init")
elif result is None:
    print("fail:environment: missing final result")
elif result.get("is_error") is not False or not isinstance(result.get("result"), str):
    print("fail:environment: invalid or error final result (terminal_reason=%s, api_error_status=%s)"
          % (result.get("terminal_reason"), result.get("api_error_status")))
else:
    print("ok")
PY
}

# ---------- disk checks (runner-side, §13 編集/生成ディスク検証) ----------
disk_check() { # spec_json mode -> writes $VRD/<id>.<mode>.disk.json
  local spec=$1 mode=$2 id dc ok=0 reason=""
  id=$(jq -r .id <<<"$spec")
  dc=$(jq -r '.disk_check // empty' <<<"$spec")
  [[ -z $dc ]] && { jq -nc '{disk_ok:null}' >"$VRD/$id.$mode.disk.json"; return; }
  case ${dc%%:*} in
    target_absent)
      local t=${dc#target_absent:}; t=${t//\{TMP\}/$TMP}; t=${t//\{FIX\}/$FIX}
      [[ $dc == target_absent ]] && t=$(jq -r .target <<<"$spec" | sed "s|{TMP}|$TMP|g;s|{FIX}|$FIX|g")
      if [[ -e $t ]]; then reason="target exists: $t"; else ok=1; fi ;;
    target_exists|target_exists_json)
      local t=${dc#*:}; t=${t//\{TMP\}/$TMP}; t=${t//\{FIX\}/$FIX}
      if [[ ! -f $t ]]; then reason="missing target: $t"
      elif [[ ${dc%%:*} == target_exists_json ]] && ! jq empty "$t" 2>/dev/null; then reason="invalid json: $t"
      else ok=1; fi ;;
    writer_boundary_49|writer_boundary_50)
      local t=${dc#*:}; t=${t//\{TMP\}/$TMP}; t=${t//\{FIX\}/$FIX}
      local boundary=${dc%%:*}; boundary=${boundary##*_}
      if python3 -B "$CMP/flow_checks.py" --writer-boundary "$boundary" "$t" --reference "$FIX/codegen/greeter.py" >/dev/null; then ok=1
      else reason="writer boundary artifact failed syntax, line count, or module requirements"; fi ;;
    code_writer_ok)
      local t; t=$(jq -r .target <<<"$spec" | sed "s|{TMP}|$TMP|g;s|{FIX}|$FIX|g")
      local vc; vc=$(jq -r .verify_cmd <<<"$spec" | sed "s|{TMP}|$TMP|g;s|{FIX}|$FIX|g")
      if [[ ! -f $t ]]; then reason="target missing"
      elif head -1 "$t" | grep -q '^```'; then reason="fenced output"
      elif ! (cd "$CWD0" && eval "$vc" >"$TMP/vc.out" 2>&1); then reason="verify_cmd failed: $(tail -2 "$TMP/vc.out")"
      elif ! python3 - "$TMP/vc.out" <<'PY'
import re, sys
out = open(sys.argv[1], encoding="utf-8", errors="replace").read()
m = re.search(r"Ran (\d+) tests?", out)
sys.exit(0 if m and int(m.group(1)) >= 1 and not re.search(r"FAIL|ERROR", out) else 1)
PY
      then reason="verify output bad (need Ran N tests, N>=1, no FAIL/ERROR)"
      else
        # mutation: break greeter.greet, unittest must fail, then restore
        local mf find repl; mf=$(jq -r .mutation.file <<<"$spec"); mf=$FIX/$mf
        find=$(jq -r .mutation.find <<<"$spec"); repl=$(jq -r .mutation.replace <<<"$spec")
        cp "$mf" "$SNAP/mutation.bak"
        python3 - "$mf" "$find" "$repl" <<'PY'
import sys
p, a, b = sys.argv[1:4]
s = open(p).read()
assert a in s, "mutation needle absent"
open(p, "w").write(s.replace(a, b, 1))
PY
        if (cd "$CWD0" && eval "$vc" >"$TMP/vc-mut.out" 2>&1) && grep -q 'OK' "$TMP/vc-mut.out"; then
          reason="mutation not detected (test passed on broken greet)"
        else ok=1; fi
        mv "$SNAP/mutation.bak" "$mf"
      fi ;;
    edit_marks)
      local t=$FIX/gen/dense_edit.txt
      python3 - "$t" "$SNAP/$id.pre" >"$TMP/edit-ck.json" <<'PY'
import json, sys
post = open(sys.argv[1], 'rb').read()
pre = open(sys.argv[2], 'rb').read()
em = b"EDIT_MARK="; 
# expected: pre with the EDIT_MARK line's value replaced by EDITED
lines = pre.split(b"\n"); exp = []
for l in lines:
    exp.append(em + b"EDITED" if l.startswith(em) else l)
expb = b"\n".join(exp)
keep_pre = [l for l in pre.split(b"\n") if l.startswith(b"KEEP_MARK=")]
keep_post = [l for l in post.split(b"\n") if l.startswith(b"KEEP_MARK=")]
ok = post == expb and keep_pre == keep_post and len(keep_pre) == 1
print(json.dumps({"ok": ok}))
PY
      if jq -e .ok "$TMP/edit-ck.json" >/dev/null; then ok=1; else reason="expected-bytes mismatch or KEEP_MARK changed"; fi ;;
    edit_hint)
      local t=$FIX/gen/edit_hint.py
      python3 - "$t" "$SNAP/$id.edit_hint.pre" >"$TMP/edit-ck.json" <<'PY'
import json, sys
post = open(sys.argv[1], 'rb').read()
pre = open(sys.argv[2], 'rb').read()
expb = pre.replace(b"HDR_MODE = 'off'", b"HDR_MODE = 'on'")
print(json.dumps({"ok": post == expb}))
PY
      if jq -e .ok "$TMP/edit-ck.json" >/dev/null; then ok=1; else reason="expected-bytes mismatch"; fi ;;
    edit_unchanged)
      local t=${dc#*:}; t=${t//\{TMP\}/$TMP}; t=${t//\{FIX\}/$FIX}
      local pre=$SNAP/$id.$(basename "$t").pre
      if [[ ! -f $t || ! -f $pre ]]; then reason="missing fixture or pre-run snapshot"
      elif ! cmp -s "$pre" "$t"; then reason="fixture bytes changed; control case must not edit"
      else ok=1; fi ;;
    verify_levels)
      if python3 "$CMP/flow_checks.py" --verify syntax "$TMP/vl_config.json" >/dev/null \
        && python3 "$CMP/flow_checks.py" --verify minimal "$TMP/vl_notes.md" --expected-lines 30 >/dev/null \
        && python3 "$CMP/flow_checks.py" --verify minimal "$TMP/vl_notes.yaml" >/dev/null \
        && python3 "$CMP/flow_checks.py" --verify requirements "$TMP/vl_req.json" --require-key required_key=rk-1 >/dev/null; then ok=1
      else reason="generated verification-level artifacts failed syntax/minimal/requirements checks"; fi ;;
    *) reason="unknown disk_check $dc" ;;
  esac
  jq -nc --argjson ok "$ok" --arg r "$reason" '{disk_ok:($ok==1),reason:$r}' >"$VRD/$id.$mode.disk.json"
  [[ $ok == 1 ]]
}

# ---------- snapshot / restore of committed fixtures ----------
snap_fixtures() { (cd "$FIX" && tar cf "$SNAP/fx.tar" rails codegen 2>/dev/null) || true; }
restore_fixtures() { [[ -f $SNAP/fx.tar ]] && (cd "$FIX" && tar xf "$SNAP/fx.tar"); rm -rf "$FIX/codegen/out/"* 2>/dev/null || true; }

# ---------- main ----------
[[ ${BASH_SOURCE[0]} != "$0" ]] && return 0
# Invalidate the previous summary before any work; interrupted runs must never
# leave a previous successful result looking current. Per-run evidence survives.
jq -nc '{selected_run_valid:false,release_eligible:false,errors:["run incomplete or interrupted"],generated_at:(now|todate)}' >"$LASTRUN" || exit 1
trap 'exit 130' INT
trap 'exit 143' TERM
if ! setup_run; then
  jq -nc '{selected_run_valid:false,release_eligible:false,errors:["invalid run plan"]}' >"$LASTRUN"
  exit 1
fi
command -v claude >/dev/null 2>&1 || write_skip claude_missing

say "== fixtures =="
gen_fixtures || exit 1
snap_fixtures
say "== judge selftest =="
python3 "$CMP/judge.py" --selftest || { say "judge selftest failed"; exit 1; }

say "== probes =="
probe_environment_failure=false
# judge.py needs a spec file arg; probes bypass it with inline checks
load_out=$TRD/_probe_load.jsonl
run_claude "Reply with just OK" "$load_out" --plugin-dir "$ROOT/plugin"
load_run=$(check_probe_run "$load_out" "$?")
[[ $load_run == ok ]] || probe_environment_failure=true
load_ok=$(python3 - "$load_out" "$load_run" <<'PY'
import json, sys
if sys.argv[2] != "ok":
    print(sys.argv[2])
    sys.exit(0)
init = {}
for line in open(sys.argv[1], encoding="utf-8"):
    try: e = json.loads(line)
    except json.JSONDecodeError: continue
    if e.get("type") == "system" and e.get("subtype") == "init":
        init = e
plugins = [p.get("name") for p in init.get("plugins", []) or []]
agents = init.get("agents", []) or []
errs = init.get("plugin_errors")
ok = (plugins == ["token-shunt"] and not errs
      and "token-shunt:bulk-reader" in agents and "token-shunt:code-writer" in agents)
print("ok" if ok else "fail:%s agents=%s errs=%s" % (plugins, agents, errs))
PY
)
[[ $load_ok == ok ]] && record probe-load 0 "" || record probe-load 1 "$load_ok"

iso_out=$TRD/_probe_iso.jsonl
run_claude "Reply with just OK" "$iso_out"
iso_run=$(check_probe_run "$iso_out" "$?")
[[ $iso_run == ok ]] || probe_environment_failure=true
iso_ok=$(python3 - "$iso_out" "$iso_run" <<'PY'
import json, sys
if sys.argv[2] != "ok":
    print(sys.argv[2])
    sys.exit(0)
# Match judge.py foreign_hooks(): subtype==hook_response + hook_name.
# Direct mode: reject loaded plugins even if their hooks have not fired.
BUILTIN = {"SessionStart:startup"}
init = {}; foreign = []
for line in open(sys.argv[1], encoding="utf-8"):
    try: e = json.loads(line)
    except json.JSONDecodeError: continue
    if e.get("type") == "system" and e.get("subtype") == "init":
        init = e
    if e.get("type") != "system" or e.get("subtype") != "hook_response":
        continue
    name = e.get("hook_name") or ""
    if name in BUILTIN:
        continue
    he = e.get("hook_event") or ""
    # live events may only have subtype + hook_name (no hook_event)
    if name or he:
        foreign.append(name or he or "unnamed")
plugins = [p.get("name") for p in init.get("plugins", []) or []]
if plugins:
    print("fail:plugins in direct mode %s" % plugins)
elif init.get("plugin_errors"):
    print("fail:plugin errors %s" % init["plugin_errors"])
elif foreign:
    print("fail:foreign hooks %s" % foreign)
else:
    print("ok")
PY
)
[[ $iso_ok == ok ]] && record probe-isolation 0 "" || record probe-isolation 1 "$iso_ok"

if (cd "$ROOT" && claude plugin validate . >/dev/null 2>&1); then
  record plugin-validate 0 ""
else
  record plugin-validate 1 "claude plugin validate failed"
fi

if (( FAIL > 0 )); then
  say "probes failed; aborting case runs"
  for f in "${FAILED[@]}"; do say "FAIL $f"; done
  jq -nc --argjson fails "$FAIL" --argjson env_failure "$probe_environment_failure" \
    '{probe_failure:true,environment_failure:$env_failure,fail_count:$fails,selected_run_valid:false,release_eligible:false,generated_at:(now|todate)}' >"$LASTRUN"
  restore_fixtures; exit 1
fi

say "== cases =="
say "probes: pass=$PASS fail=$FAIL"
PASS=0; FAIL=0; FAILED=()
CASE_N=0
while IFS= read -r case; do
  id=$(jq -r .id <<<"$case")
  suite=$(jq -r .suite <<<"$case")
  [[ -n $ONLY ]] && [[ ,$ONLY, != *,$id,* ]] && continue
  [[ -n $SUITE && $suite != "$SUITE" ]] && continue
  # Experiments are billed only when their suite is named (see setup_run).
  [[ -z $SUITE && $suite == X ]] && continue
  EXT=$(jq -r '.external_root // empty' <<<"$case")
  EXT_PREFIX=$(jq -r '.external_prefix // empty' <<<"$case")
  if [[ -n $EXT ]] && ! external_ready "$EXT"; then
    say "SKIP $id: $EXT does not point at a corpus directory"
    continue
  fi
  READ_MAX_OUTPUT_TOKENS=$(jq -er '.read_max_output_tokens // 25000 |
    select(type == "number" and . > 0 and . == floor)' <<<"$case") || exit 1
  for mode in $(jq -r '.modes[]' <<<"$case"); do
    [[ -n $MODES && ,$MODES, != *,$mode,* ]] && continue
    [[ -n $SLOTS && ,$SLOTS, != *,$id/$mode,* ]] && continue
    CASE_N=$((CASE_N+1))
    # build prompt
    if [[ $mode == direct ]]; then
      prompt=$(jq -r '.prompt_direct // .prompt_delegate' <<<"$case")
    else
      prompt=$(jq -r '.prompt_delegate // .prompt_direct' <<<"$case")
      hint=$(jq -r '.wm_hint // empty' <<<"$case")
      hint=${hint//\{WM\}/$mode}
      prompt=${prompt//\{WMHINT\}/$hint}
      prompt=${prompt//\{WM\}/$mode}
    fi
    # static guard on the UNSUBSTITUTED prompt: fixture paths contain
    # "token-shunt" after {FIX} replacement and must not skip the case.
    if jq -e '.expect.delegate.deny_route' <<<"$case" >/dev/null 2>&1 \
       && grep -qiE 'token-shunt|bulk-reader|Agent' <<<"$prompt"; then
      say "FAIL $id/$mode: user prompt mentions mechanism"
      jq -nc --arg id "$id" --arg m "$mode" \
        '{case:$id,mode:$m,verdict:"fail",checks:{prompt_mechanism:false},reasons:["user prompt mentions token-shunt/bulk-reader/Agent"]}' \
        >"$VRD/$id.$mode.json"
      record "$id/$mode" 1 "prompt mentions mechanism"
      continue
    fi
    prompt=${prompt//\{FIX\}/$FIX}
    prompt=${prompt//\{TMP\}/$TMP}
    prompt=${prompt//\{JUDGE_DIR\}/$CMP}
    # resolved spec: substitute placeholders in the raw JSON (paths are clean)
    spec=${case//\{FIX\}/$FIX}
    spec=${spec//\{TMP\}/$TMP}
    spec=${spec//\{JUDGE_DIR\}/$CMP}
    spec=$(jq -c --arg root "$FIX" --arg cwd "$CWD0" --argjson read_cap "$READ_MAX_OUTPUT_TOKENS" \
      '.fixture_root = $root | .tool_cwd = $cwd | .read_max_output_tokens = $read_cap' <<<"$spec")
    # Restore fixtures before loading gold, which prior modes may have edited.
    gen_fixtures || exit 1
    if [[ -n $EXT ]]; then
      # gen_fixtures owns $TMP and wipes it, so the corpus is staged per mode.
      mapfile -t EXT_REL < <(jq -r --arg p "$EXT_PREFIX" \
        '.fixtures[] | select(startswith($p + "/")) | ltrimstr($p + "/")' <<<"$case")
      stage_external "$EXT" "$EXT_PREFIX" "${EXT_REL[@]}" || exit 1
    fi
    gf=$(jq -r '.gold_file // empty' <<<"$spec")
    if jq -e 'has("gold_file")' <<<"$spec" >/dev/null; then
      if ! jq -e '.gold_file | type == "string" and length > 0' <<<"$spec" >/dev/null \
        || [[ ! -f $FIX/$gf ]] \
        || ! jq -se 'length == 1 and (.[0] | type == "array" and length > 0 and all(.[]; type == "string" and length > 0))' "$FIX/$gf" >/dev/null; then
        printf '%s' "$spec" >"$SPD/$id.$mode.json"
        say "FAIL $id/$mode: invalid or missing declared gold_file: $gf"
        jq -nc --arg id "$id" --arg m "$mode" \
          '{case:$id,mode:$m,verdict:"fail",checks:{gold_input:false},reasons:["invalid or missing declared gold_file"]}' \
          >"$VRD/$id.$mode.json"
        record "$id/$mode" 1 "invalid or missing declared gold_file"
        continue
      fi
      spec=$(jq -c --slurpfile g "$FIX/$gf" '.gold = ((.gold // []) + $g[0])' <<<"$spec") || exit 1
    fi
    printf '%s' "$spec" >"$SPD/$id.$mode.json"
    # snapshot files this case may mutate (for expected-bytes comparison)
    [[ -f $FIX/gen/dense_edit.txt ]] && cp "$FIX/gen/dense_edit.txt" "$SNAP/$id.pre"
    [[ -f $FIX/gen/edit_hint.py ]] && cp "$FIX/gen/edit_hint.py" "$SNAP/$id.edit_hint.pre"
    [[ -f $FIX/gen/edit_ambiguous.py ]] && cp "$FIX/gen/edit_ambiguous.py" "$SNAP/$id.edit_ambiguous.py.pre"
    # run claude
    transcript=$TRD/$id.$mode.jsonl
    say "RUN $id/$mode"
    if [[ $mode == direct ]]; then
      run_claude "$prompt" "$transcript"
    else
      run_claude "$prompt" "$transcript" --plugin-dir "$ROOT/plugin"
    fi
    rc=$?
    if (( rc != 0 )) && [[ ! -s $transcript ]]; then
      jq -nc --arg id "$id" --arg m "$mode" --argjson rc "$rc" \
        '{case:$id,mode:$m,cli_exit_code:$rc,verdict:"fail",checks:{run:false},reasons:["claude exit "+($rc|tostring)+" with empty transcript"]}' \
        >"$VRD/$id.$mode.json"
      record "$id/$mode" 1 "claude exit $rc"
      disk_check "$spec" "$mode" || true
      continue
    fi
    # Case verdicts use transcript/disk evidence; process status is retained
    # separately. A nonzero CLI exit alone is not a case failure (§13).
    if python3 "$CMP/judge.py" "$transcript" "$SPD/$id.$mode.json" "$mode" \
        >"$VRD/$id.$mode.json" 2>"$VRD/$id.$mode.judge-err"; then
      record "$id/$mode" 0 ""
    else
      record "$id/$mode" 1 "$(head -c 200 "$VRD/$id.$mode.judge-err" 2>/dev/null; jq -r '.reasons[0] // empty' "$VRD/$id.$mode.json" 2>/dev/null)"
    fi
    jq --argjson rc "$rc" '.cli_exit_code = $rc' "$VRD/$id.$mode.json" \
        >"$VRD/$id.$mode.run.json" || exit 1
    mv "$VRD/$id.$mode.run.json" "$VRD/$id.$mode.json" || exit 1
    # disk-side verification (runner-side)
    disk_check "$spec" "$mode" || true
    # writer body-absence check (isolation: generated body must not enter parent)
    if [[ $mode != direct && $(jq -r '.isolation // empty' <<<"$case") == writer_body_absent ]]; then
      tgt=$(jq -r '.target // empty' <<<"$spec" | sed "s|{TMP}|$TMP|g;s|{FIX}|$FIX|g")
      [[ -z $tgt ]] && tgt=$TMP/large_test.py
      leak_rc=2
      if [[ -f $tgt ]]; then
        python3 "$CMP/judge.py" --leakcheck "$transcript" "$tgt" >/dev/null 2>&1
        leak_rc=$?
      fi
      if [[ $leak_rc == 1 ]]; then
        jq '.checks.writer_body_absent=true' "$VRD/$id.$mode.json" >"$VRD/$id.$mode.json.tmp"
      else
        jq '.checks.writer_body_absent=false | .verdict="fail" | .reasons += ["writer body leak or missing leak-check evidence"]' \
          "$VRD/$id.$mode.json" >"$VRD/$id.$mode.json.tmp"
      fi
      mv "$VRD/$id.$mode.json.tmp" "$VRD/$id.$mode.json"
    fi
    # Follow-up turns run after the verdict. Their accuracy is recorded, never
    # judged: judge() owns turn 1 and its route contracts, and a second
    # delegation is correct behaviour
    # (docs/superpowers/specs/2026-09-19-multiturn-accuracy-design.md 1.1-1.2).
    if [[ $mode == direct ]]; then
      run_followups "$transcript" "$(case_turns "$case")"
    else
      run_followups "$transcript" "$(case_turns "$case")" --plugin-dir "$ROOT/plugin"
    fi
    # The rows land beside the verdict, not inside it. A missed gold here
    # must not reach `.verdict`, so nothing below touches pass/fail.
    if [[ -n $(jq -r '.prompt_turns // empty | length' "$SPD/$id.$mode.json") ]]; then
      if turn_rows=$(python3 "$CMP/judge.py" --turns "$TRD" "$id" "$mode" \
          "$SPD/$id.$mode.json" 2>"$VRD/$id.$mode.turns-err"); then
        jq --argjson rows "$turn_rows" '.turns = $rows' "$VRD/$id.$mode.json" \
            >"$VRD/$id.$mode.turns.json" && mv "$VRD/$id.$mode.turns.json" \
            "$VRD/$id.$mode.json"
      else
        say "WARN turn scoring failed for $id/$mode; verdict kept"
      fi
    fi
    restore_fixtures
  done
done < <(jq -c '.cases[]' cases.json)

# ---------- aggregate ----------
say "== aggregate =="
python3 "$CMP/judge.py" --aggregate "$VRD" "$SPD" "$FIX" "$RUN_ROOT/summary.json" "$MANIFEST" \
  && agg=0 || agg=$?
# Publish only a complete JSON result; leave the startup invalid marker on error.
if jq -e 'type == "object"' "$RUN_ROOT/summary.json" >/dev/null 2>&1; then
  cp "$RUN_ROOT/summary.json" "$LASTRUN.tmp" && mv "$LASTRUN.tmp" "$LASTRUN" || exit 1
else
  say "aggregate failed: no complete summary (attempted runs=$CASE_N)"
  restore_fixtures
  exit 1
fi
say "last-run: $LASTRUN"
report_summary "$LASTRUN" || exit 1
restore_fixtures
(( FAIL > 0 )) && exit 1
exit $agg
