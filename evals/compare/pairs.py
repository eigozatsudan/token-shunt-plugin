#!/usr/bin/env python3
"""One row per case and run, small enough to keep in the repository.

A review records what a measurement concluded. It does not record the
numbers a later question would need. On 2026-09-17 the worktrees holding
88 pairs of Redmine transcripts were deleted after their analysis, and no
pair can be re-examined now (reviews/redmine-dose-2026-09-17.md,
reviews/redmine-effect2-2026-09-17.md). The transcripts were 94 MB; these
rows are a few kilobytes. Run this before the run directories go, and
commit the CSV beside the review:

    python3 evals/compare/pairs.py -o reviews/data/<name>.csv \\
        /path/to/evals/compare/tmp/runs

The columns are what every measurement so far has needed: the parent's
own corpus intake in each arm, each arm's cost, whether the answer was
right, and whether the verdict passed. Anything case-specific belongs in
the review, not here.

A block that ran one arm gets rows too. `MODES=auto` is the right setting
for any question about what the worker reported -- direct has no worker --
and three such measurements in a row each needed a throwaway scorer
because this tool used to drop every single-armed case
(reviews/fence-bait-2026-09-17.md, section 8). The arm that did not run is
blank in every column, never zero: zero bytes is what a correct auto arm
reads, so a zero standing for "not run" would read as a finding.

`--min-rows` is the stop half of keeping them. Zero rows also exits 0 --
a header and nothing else -- so a driver writing `pairs.py -o rows.csv runs
&& rm -rf runs` reads the loss as success. Pass the number of rows the
measurement was expecting and it exits 3 when it has fewer, with the file
still written so you can see how far it got:

    python3 evals/compare/pairs.py -o reviews/data/<name>.csv \\
        --min-rows 80 /path/to/evals/compare/tmp/runs

`--root-base` scores run directories that were moved after the run. The
transcripts hold absolute paths from where the run happened, so matching
against the new location returns zero bytes for every arm -- which is
also what a correct auto arm returns, so the mistake reads as a finding
(that review, section 9).

Not part of the release gate.
"""
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from parent_bytes import parent_read_bytes
from spend import transcript_cost

USAGE = 2
TOO_FEW = 3
USAGE_TEXT = ('usage: pairs.py [--root-base DIR] [-o FILE] '
              '[--min-rows N] <runs-dir> [...]')
MODES = ('direct', 'auto')
COLUMNS = ['run', 'case', 'session_budget_bytes', 'worker_msg_cap',
           'direct_read_bytes', 'auto_read_bytes',
           'direct_cost_usd', 'auto_cost_usd',
           'direct_accuracy', 'auto_accuracy',
           'direct_pass', 'auto_pass', 'auto_reasons']


def flag(value):
    """'1' / '0' for a check, '' when the run recorded no opinion.

    An absent check and a failed one are different facts. Writing the
    first as a zero would make it indistinguishable from the second in a
    file whose whole purpose is to be read later.
    """
    return '' if value is None else ('1' if value else '0')


def arm_row(run, case, mode, verdict, root):
    """One arm's columns, or None when its transcript is not there."""
    transcript = os.path.join(run, 'transcripts', '%s.%s.jsonl' % (case, mode))
    if not os.path.isfile(transcript):
        return None
    checks = verdict.get('checks') or {}
    reasons = verdict.get('reasons') or []
    row = {
        '%s_read_bytes' % mode: parent_read_bytes(transcript, root),
        '%s_cost_usd' % mode: '%.4f' % (transcript_cost(transcript) or 0.0),
        '%s_accuracy' % mode: flag(accuracy(checks)),
        '%s_pass' % mode: flag(not reasons),
    }
    if mode == 'auto':
        row['auto_reasons'] = '; '.join(str(r) for r in reasons)
    return row


def accuracy(checks):
    """`accuracy_any` if the case declares it, else `accuracy`, else nothing.

    Cases declare one, the other, or neither. Reading only `accuracy_any`
    drops a result the run did record, and that has already been reported
    as a row of zeroes once
    (reviews/fence-prevalence-design-2026-09-17.md, section 11.2). The
    column is named for the fact -- whether the answer was right -- not for
    the check that established it; which check a case declares is in
    cases.json.
    """
    if 'accuracy_any' in checks:
        return checks['accuracy_any']
    return checks.get('accuracy')


def least(raw):
    """A positive whole number, or None with the reason already printed.

    Zero asserts nothing, so accepting it would leave a caller believing a
    guard was on when it was not.
    """
    try:
        value = int(raw)
    except ValueError:
        print('min-rows must be a whole number: %s' % raw, file=sys.stderr)
        return None
    if value < 1:
        print('min-rows must be positive: %s' % raw, file=sys.stderr)
        return None
    return value


def pair_rows(runs_root, root_base=None, warn=None):
    """Every case in `runs_root` that ran at least one arm, as CSV-ready dicts.

    A measurement that ran one arm still has rows worth keeping: `MODES=auto`
    is the right setting for any question about what the worker reported,
    since direct has no worker to report. The columns of the arm that did not
    run stay blank, never zero -- zero bytes is what a correct auto arm reads,
    so a zero standing for "not run" would read as a finding.
    """
    rows = []
    for name in sorted(os.listdir(runs_root)):
        run = os.path.join(runs_root, name)
        summary_path = os.path.join(run, 'summary.json')
        if not os.path.isfile(summary_path):
            continue
        try:
            with open(summary_path, encoding='utf-8') as source:
                summary = json.load(source)
        except (OSError, ValueError) as exc:
            if warn:
                warn('%s: unreadable summary.json (%s)' % (name, exc))
            continue
        cap = summary.get('worker_msg_cap')
        if cap is None:
            try:
                with open(os.path.join(run, 'manifest.json'),
                          encoding='utf-8') as source:
                    cap = json.load(source).get('worker_msg_cap')
            except (OSError, ValueError):
                cap = None
        # Where the corpus was when the run happened, which is what the
        # transcripts name.
        root = os.path.join(root_base or runs_root, name, 'work', 'fixtures')
        for case, body in sorted((summary.get('cases') or {}).items()):
            modes = body.get('modes') or {}
            row = dict.fromkeys(COLUMNS, '')
            row.update(run=name, case=case)
            # The arm, and only here: the run directories go after the
            # block and `summary.json` goes with them. Zero means Lock B
            # was off, which is a fact; a summary without the key says
            # nothing, so it stays blank rather than becoming a zero.
            arm = summary.get('session_budget_bytes')
            if arm is not None:
                row['session_budget_bytes'] = str(arm)
            # The worker-cap arm, with the manifest as the fallback: the
            # 2026-09-20 block ran from a checkout whose judge did not copy
            # this key into the summary, and the manifest goes when the run
            # directory goes. The summary wins where it has the key, since
            # that is the value the judge actually scored against.
            if cap is not None:
                row['worker_msg_cap'] = str(cap)
            ran = 0
            for mode in MODES:
                if mode not in modes:
                    continue
                arm = arm_row(run, case, mode, modes[mode], root)
                if arm is None:
                    if warn:
                        warn('%s/%s: no %s transcript' % (name, case, mode))
                    continue
                row.update(arm)
                ran += 1
            if ran:
                rows.append(row)
    return rows


def write(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    minimum = None
    root_base, out = None, None
    while argv and argv[0] in ('--root-base', '-o', '--min-rows'):
        if len(argv) < 2:
            print(USAGE_TEXT, file=sys.stderr)
            return USAGE
        if argv[0] == '--root-base':
            root_base = argv[1]
        elif argv[0] == '--min-rows':
            minimum = least(argv[1])
            if minimum is None:
                return USAGE
        else:
            out = argv[1]
        argv = argv[2:]
    if not argv:
        print(USAGE_TEXT, file=sys.stderr)
        return USAGE
    for root in argv:
        if not os.path.isdir(root):
            print('not a directory: %s' % root, file=sys.stderr)
            return USAGE
    warn = lambda text: print('skipped %s' % text, file=sys.stderr)
    rows = []
    for root in argv:
        rows.extend(pair_rows(root, root_base, warn))
    if out:
        with open(out, 'w', encoding='utf-8', newline='') as stream:
            write(rows, stream)
        print('%d pairs -> %s' % (len(rows), out), file=sys.stderr)
    else:
        write(rows, sys.stdout)
    if minimum is not None and len(rows) < minimum:
        print('stop: %d rows, fewer than the %d expected; the run '
              'directories still hold what is missing'
              % (len(rows), minimum), file=sys.stderr)
        return TOO_FEW
    return 0


if __name__ == '__main__':
    sys.exit(main())
