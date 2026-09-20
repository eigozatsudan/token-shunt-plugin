# Lock B 閾値の測り直し 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lock B が測る予算を 16,384 から 8,192 に向け直し、その予算で deny が
出たとき `agent_zero` 契約が壊れるかを、確定的に発火する 1 ケースで 1 度だけ実機に当てる。

**Architecture:** 3 段。(1) `MEASURED_BUDGET_BYTES` を 8,192 にし、16,384 を
リテラルで前提にしている 3 テストを予算非依存に書き直す。**製品の挙動は変わらない**
（この定数は実行時に未使用）。(2) 測定の器を $0 で整える —— `pairs.py` に腕の列、
`cases.json` の suite X に確定発火ケース。(3) cap $1.50 で実機ブロックを回す。

**Tech Stack:** Python 3（標準ライブラリのみ、unittest）、bash、jq、
`evals/compare/drive.sh` + `run.sh`。

**Spec:** `docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md`

## Global Constraints

- **日本語で書く。** 返答・コミットメッセージ・`reviews/` のノート。
  識別子・パス・チェック名（`gold_confirmed`、`agent_zero`）・commit hash・
  引用したソースコメントは原形のまま。
- **新しい採点器を書かない。** `judge.py` / `parent_bytes.py` /
  `parent_turn_reads.py` / `pairs.py` / `intake_replay.py` を再利用する。
- **`BUDGET_BYTES = 0` を変更しない。** 出荷既定の昇格は本計画の範囲外（spec §3、§12-2）。
- **課金は Task 6 だけ。** Task 1〜5 は $0。**Task 6 に入る前に人に確認する。**
- **逸脱 1（走る前に記録する）。** spec §11.4 は「A の変更を先に入れてからでは駄目、
  C は**現行コードで**走らせる」と言う。本計画は Task 1（A）を先に済ませ、
  Task 4 の worktree をその HEAD から作る。**`MEASURED_BUDGET_BYTES` は実行時に
  どこからも読まれない**（`budget()` は環境変数 → `BUDGET_BYTES` のみ）ので、
  この順序は測定値を動かさない。利点として worktree の unittest が A を再検証する。
  §11.4 の趣旨（測るのは環境変数であって定数ではない）はこの順序でも守られる。
  **順序を変えたければ Task 1 を Task 6 の後ろへ動かす。逆は駄目。**
- **`--runs` を `drive.sh` に渡さない。** `--pairs` は run ディレクトリ内の
  **累計**完走数の目標である（`drive.sh:138`）。
- **worktree・run ディレクトリ・ログを `/tmp` に置かない**（`~/wt/`、`~/measurements/`）。
- **transcript はリポジトリに入れない。** `~/measurements/` に sha256 つきで。
- コミットメッセージの末尾は必ずこの 2 行:
  `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_01Ea4ect8vUPUdiaXkjn2q8w`

---

## ファイル構成

| ファイル | 役割 | Task |
|---|---|---|
| `plugin/hooks/intake_ledger.py` | 定数 `MEASURED_BUDGET_BYTES` のみ変更 | 1 |
| `evals/test_intake_ledger.py` | 16,384 リテラル 3 箇所を予算非依存に | 1 |
| `docs/superpowers/specs/2026-09-19-cumulative-intake-design.md` | §9 に閾値の引き継ぎを追記 | 1 |
| `evals/compare/pairs.py` | `session_budget_bytes` 列を追加 | 2 |
| `evals/compare/test_pairs.py` | 上の列のテスト | 2 |
| `evals/compare/cases.json` | suite X に `intake-budget-two-bounds` を追加 | 3 |
| `evals/compare/test_runner.py` | 既定走行が X を選ばないことのテスト | 3 |
| `reviews/data/intake-budget-retune-2026-09-20.csv` | per-pair 行 | 6 |
| `reviews/intake-budget-retune-2026-09-20.md` | 結果ノート | 7 |

---

### Task 1: 定数を 8,192 にし、テストを予算非依存にする

**Files:**
- Modify: `plugin/hooks/intake_ledger.py:36`
- Modify: `evals/test_intake_ledger.py:148-158`, `evals/test_intake_ledger.py:243-246`
- Modify: `docs/superpowers/specs/2026-09-19-cumulative-intake-design.md`（§9 の末尾）

**Interfaces:**
- Consumes: なし（最初のタスク）
- Produces: `intake_ledger.MEASURED_BUDGET_BYTES == 8192`。
  後続の Task 3・6 はこの値を `SESSION_BUDGET_BYTES` に渡す。

**背景（実装者向け）。** `MEASURED_BUDGET_BYTES` は**実行時にどこからも使われない**。
実効予算は `budget()` が環境変数 `TOKEN_SHUNT_SESSION_BUDGET_BYTES` →
`BUDGET_BYTES`（= 0）の順で決める。この定数の参照元は
`evals/compare/intake_replay.py` の 2 箇所（`replay` の既定引数と `main` の既定値）と
`evals/test_intake_ledger.py` だけである。**したがって出荷される挙動は変わらない。**

- [ ] **Step 1: RED を見る —— 定数を替えて 3 件落ちることを自分の目で確認する**

```bash
cd /home/dev/projects/skills/token-shunt
sed -i 's/^MEASURED_BUDGET_BYTES = 16384/MEASURED_BUDGET_BYTES = 8192/' \
    plugin/hooks/intake_ledger.py
python3 -m unittest evals.test_intake_ledger 2>&1 | grep -E '^(FAIL|ERROR):|^Ran |^FAILED|^OK'
```

期待する出力（**この 3 件ちょうど。増えても減っても止まって報告する**）:

```
FAIL: test_the_budget_itself_is_not_over_it (…DenyTests…)
FAIL: test_the_read_that_crosses_the_line_is_not_the_one_denied (…DenyTests…)
FAIL: test_it_names_what_was_taken_and_what_the_budget_is (…DenyWordingTests…)
Ran 55 tests in …
FAILED (failures=3)
```

**定数は 8,192 のままにして次へ進む。**

- [ ] **Step 2: 3 件を予算非依存に書き直す**

`evals/test_intake_ledger.py`。**期待値を新しい実測に合わせるのではない。**
3 件はいずれも予算の値ではなく**不変条件**を測っており、それは 8,192 でも
成り立たねばならない。

`test_the_budget_itself_is_not_over_it` を次に置き換える:

```python
    def test_the_budget_itself_is_not_over_it(self):
        # `_over` compares with a strict `>`, so the budget exactly is not
        # over it. Derived from the constant: this is a property of the
        # comparison, not of any particular budget.
        self.fill(il.MEASURED_BUDGET_BYTES)
        self.assertIsNone(self.deny(self.read_event()))
```

`test_the_read_that_crosses_the_line_is_not_the_one_denied` を次に置き換える:

```python
    def test_the_read_that_crosses_the_line_is_not_the_one_denied(self):
        # PreToolUse cannot know what this read will return without
        # estimating, so the crossing read passes and the next one is denied.
        self.fill(il.MEASURED_BUDGET_BYTES - 1)
        self.assertIsNone(self.deny(self.read_event()))
        self.charge(self.done('xx'))
        self.assertIsNotNone(self.deny(self.read_event()))
```

`test_it_names_what_was_taken_and_what_the_budget_is` を次に置き換える:

```python
    def test_it_names_what_was_taken_and_what_the_budget_is(self):
        reason = self.reason()
        self.assertIn('23,392', reason)
        self.assertIn(format(il.MEASURED_BUDGET_BYTES, ',d'), reason)
```

**`23,392` はそのままでよい** —— `reason()` の既定 `taken=23392` は
8,192 でも 16,384 でも超過であり、予算に依存しない。

- [ ] **Step 3: GREEN を確認する（8,192 で）**

```bash
python3 -m unittest evals.test_intake_ledger 2>&1 | tail -3
```
期待: `OK`（55 tests）

- [ ] **Step 4: 予算非依存になったことを、元の値でも確かめる**

```bash
sed -i 's/^MEASURED_BUDGET_BYTES = 8192/MEASURED_BUDGET_BYTES = 16384/' \
    plugin/hooks/intake_ledger.py
python3 -m unittest evals.test_intake_ledger 2>&1 | tail -3
sed -i 's/^MEASURED_BUDGET_BYTES = 16384/MEASURED_BUDGET_BYTES = 8192/' \
    plugin/hooks/intake_ledger.py
```
期待: 16,384 でも `OK`。**両方で通って初めて「予算非依存」と言える。**
片方でも落ちたら、書き直しがまだ値に依存している。

- [ ] **Step 5: 定数のコメントを、根拠ごと書き換える**

`plugin/hooks/intake_ledger.py` の該当ブロックを次に置き換える:

```python
# What section 5 will measure, and what the env var is set to in order to
# turn the lock on. It is not the shipped default.
#
# 8,192 rather than 16,384 (2026-09-20, $0). Replaying the 239 archived auto
# conversations, 16,384 fires on one conversation and it is NOT the one where
# the parent actually took the corpus in; 8,192 fires on two and one of them
# is that conversation -- run.B8fdHRZY, 25,901 bytes of body, no deny at all
# (reviews/subthreshold-unprotected-2026-09-20.md,
# docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md section 1).
# This changes nothing at run time: the value lives in the replay tool and the
# tests, never in `budget()`.
MEASURED_BUDGET_BYTES = 8192
```

- [ ] **Step 6: 両スイートを通す**

```bash
cd evals/compare && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
cd .. && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
```
期待: どちらも `OK`。**`evals/compare` は `intake_replay` の既定値が
8,192 になるので、ここが落ちたら `test_intake_replay.py` も
16,384 をリテラルで持っている。同じやり方で予算非依存にする。**

- [ ] **Step 7: spec §9 に引き継ぎを 1 段落足す**

`docs/superpowers/specs/2026-09-19-cumulative-intake-design.md` の §9.4
（「これが答えないこと」相当の末尾）に追記する:

```markdown
> **閾値の引き継ぎ（2026-09-20）。** §5 が測る値は **8,192 に変えた**
> （`MEASURED_BUDGET_BYTES`）。16,384 は 239 会話で実害会話に当たらない。
> 経緯と根拠は `2026-09-20-intake-budget-retune-design.md`。
> **本節の結論（既定 `BUDGET_BYTES` は 0 のまま据え置き）は変えない。**
```

- [ ] **Step 8: コミット**

```bash
git add plugin/hooks/intake_ledger.py evals/test_intake_ledger.py \
        docs/superpowers/specs/2026-09-19-cumulative-intake-design.md
git commit -F - <<'MSG'
fix: Lock B が測る予算を 8,192 にし、テストを予算非依存にする

239 会話の再生で、16,384 が発火する 1 本は実害会話ではなく、8,192 が発火する
2 本のうち 1 本が実害会話（run.B8fdHRZY、本文 25,901 B、拒否ゼロ）だった。
測る値をそちらへ向け直す。

MEASURED_BUDGET_BYTES は実行時に未使用（budget() は環境変数 → BUDGET_BYTES）
なので、出荷される挙動は変わらない。BUDGET_BYTES = 0 は据え置く。

16,384 をリテラルで前提にしていたテスト 3 件を、定数から導出する形に直した。
3 件はいずれも「予算ちょうどは超過ではない」「跨いだ読み取りは拒まれない」
「拒否文が数字を言う」という不変条件を測っており、期待値を実測へ寄せたのでは
ない。8,192 と 16,384 の両方で通ることを確認した。

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_01Ea4ect8vUPUdiaXkjn2q8w
MSG
```

---

### Task 2: `pairs.py` に `session_budget_bytes` 列を足す

**Files:**
- Modify: `evals/compare/pairs.py:59-62`（`COLUMNS`）と `:152-153`（行の組み立て）
- Test: `evals/compare/test_pairs.py`

**Interfaces:**
- Consumes: なし
- Produces: `pairs.COLUMNS` に `'session_budget_bytes'` が入る。
  Task 6 が書き出す CSV はこの列を持つ。

**なぜ要るか。** 腕は `summary.json` の `session_budget_bytes` にしか無い。
**列が無い CSV は、run ディレクトリが消えた後どちらの腕だったか言えない。**

**空欄と 0 を区別すること。** `0` は「Lock B 無効」という**意味のある値**である。
キーが無い古い run は**空欄**にする。`flag()` の docstring が同じ理由を述べている。

- [ ] **Step 1: 失敗するテストを書く**

`evals/compare/test_pairs.py` の末尾に足す（既存の `unittest.main()` より前）:

```python
class SessionBudgetColumnTests(unittest.TestCase):
    """The arm has to ride on the row, not only on the run directory.

    `session_budget_bytes` is the only record of which arm a run was, and
    the run directories are deleted after the block. Zero is a meaningful
    value -- Lock B off -- so a run whose summary has no such key is blank,
    never zero.
    """

    def test_the_column_carries_the_arm(self):
        self.assertIn('session_budget_bytes', pairs.COLUMNS)

    def test_zero_is_written_as_zero_and_a_missing_key_is_blank(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, summary in (
                    ('run.on', {'session_budget_bytes': 8192}),
                    ('run.off', {'session_budget_bytes': 0}),
                    ('run.old', {})):
                run = Path(tmp) / name
                (run / 'transcripts').mkdir(parents=True)
                (run / 'transcripts' / 'c.auto.jsonl').write_text('')
                body = dict(summary,
                            cases={'c': {'modes': {'auto': {'checks': {},
                                                            'reasons': []}}}})
                (run / 'summary.json').write_text(json.dumps(body))
            got = {r['run']: r['session_budget_bytes']
                   for r in pairs.pair_rows(tmp)}
        self.assertEqual('8192', got['run.on'])
        self.assertEqual('0', got['run.off'])
        self.assertEqual('', got['run.old'])
```

**`test_pairs.py` は `pairs` を import していない** —— 既存のテストは
`subprocess` で `PAIRS` を叩いているだけである。上のクラスは
`pairs.COLUMNS` / `pairs.rows()` を直に使うので、`PAIRS = ...` の行の直後に
2 行足す:

```python
sys.path.insert(0, str(PAIRS.parent))
import pairs  # noqa: E402  (after the sys.path line, by necessity)
```

`csv` / `io` / `json` / `os` / `Path` / `subprocess` / `sys` / `tempfile` /
`unittest` は既に import 済みなので、他に足すものは無い。

- [ ] **Step 2: RED を確認する**

```bash
cd evals/compare
python3 -m unittest test_pairs.SessionBudgetColumnTests -v 2>&1 | tail -6
```
期待: 2 件とも FAIL。1 件目は `'session_budget_bytes' not found in [...]`、
2 件目は `KeyError: 'session_budget_bytes'`。
**`AttributeError: module 'pairs' has no attribute ...` で落ちたら、
それは「列が無い」ではなく「関数名を間違えた」である**
（公開関数は `pair_rows`。`pairs.py:126`）。RED の意味が取れていないので直す。

- [ ] **Step 3: 実装する**

`evals/compare/pairs.py` の `COLUMNS` を置き換える:

```python
COLUMNS = ['run', 'case', 'session_budget_bytes',
           'direct_read_bytes', 'auto_read_bytes',
           'direct_cost_usd', 'auto_cost_usd',
           'direct_accuracy', 'auto_accuracy',
           'direct_pass', 'auto_pass', 'auto_reasons']
```

同じファイルの `row.update(run=name, case=case)` を置き換える:

```python
            row.update(run=name, case=case)
            # The arm, and only here: the run directories go after the
            # block and `summary.json` goes with them. Zero means Lock B
            # was off, which is a fact; a summary without the key says
            # nothing, so it stays blank rather than becoming a zero.
            arm = summary.get('session_budget_bytes')
            if arm is not None:
                row['session_budget_bytes'] = str(arm)
```

- [ ] **Step 4: GREEN を確認する**

```bash
python3 -m unittest test_pairs -v 2>&1 | tail -3
```
期待: `OK`

- [ ] **Step 5: 列順に依存している既存テストが無いか確かめる**

```bash
python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
```
期待: `OK`。落ちたら、そのテストがヘッダ行を文字列で固定している。
**列を戻すのではなく、テスト側の期待ヘッダを直す。**

- [ ] **Step 6: コミット**

```bash
git add evals/compare/pairs.py evals/compare/test_pairs.py
git commit -F - <<'MSG'
feat: pairs.py に session_budget_bytes 列を足す

腕は summary.json の session_budget_bytes にしかなく、run ディレクトリは
ブロックの後で消える。列が無い CSV は、後からどちらの腕か言えない。

0 は「Lock B 無効」という意味のある値なので書き出し、キーが無い古い run は
空欄にする。空欄と 0 を潰さない。

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_01Ea4ect8vUPUdiaXkjn2q8w
MSG
```

---

### Task 3: 確定的に発火するケースを suite X に足す

**Files:**
- Modify: `evals/compare/cases.json`（`cases` 配列に 1 件追加）
- Test: `evals/compare/test_runner.py`（末尾に 1 クラス追加）

**Interfaces:**
- Consumes: Task 1 の `MEASURED_BUDGET_BYTES == 8192`
- Produces: case id `intake-budget-two-bounds`、mode `auto`。
  Task 6 が `--cases intake-budget-two-bounds` で選ぶ。

**なぜ確定発火か。** fixture は既にある。`gen/bounds/b16383.txt`（16,383 B・164 行・
マーカー `# KITE-7f3a91` が 1 行目）と `gen/bounds/b16384.txt`（16,384 B・164 行・
`# LUMEN-b21c04` が 1 行目）。**1 本目の全文 Read で行番号込み約 16,931 B 課金され、
2 本目の全文 Read は必ず拒まれる。** レアイベントに賭けない。
`_over` は `taken > cap` なので、正確には **cap が約 16,931 未満**なら拒まれる。
8,192 は十分に下回る。

**なぜ suite X か。** `run.sh:703` が `[[ -z $SUITE && $suite == X ]] && continue`。
**`SUITE` 未指定の既定走行から除外されるので、リリースゲートの合否は動かない。**

- [ ] **Step 1: 失敗するテストを書く**

`evals/compare/test_runner.py` の末尾（`unittest.main()` より前）に足す:

```python
class IntakeBudgetCaseTests(unittest.TestCase):
    """The deterministic-trigger case, and its distance from the gate.

    Adding a case to the required suites would let an unmeasured mechanism
    decide the release. Suite X is skipped when SUITE is unset
    (run.sh: `[[ -z $SUITE && $suite == X ]] && continue`), which is the
    whole reason this case is allowed to exist.
    """

    def case(self):
        data = json.loads((Path(__file__).parent / "cases.json").read_text())
        found = [c for c in data["cases"]
                 if c["id"] == "intake-budget-two-bounds"]
        self.assertEqual(1, len(found), "case missing or duplicated")
        return found[0]

    def test_it_is_in_suite_x_and_auto_only(self):
        case = self.case()
        self.assertEqual("X", case["suite"])
        self.assertEqual(["auto"], case["modes"])

    def test_it_uses_both_boundary_fixtures_and_both_markers(self):
        case = self.case()
        self.assertEqual(["gen/bounds/b16383.txt", "gen/bounds/b16384.txt"],
                         case["fixtures"])
        self.assertEqual(["KITE-7f3a91", "LUMEN-b21c04"], case["gold"])

    def test_it_expects_the_parent_to_read_both_itself(self):
        # The same contract -minus and -equal carry: without it a delegation
        # forced by the deny would read as success.
        expect = self.case()["expect"]["delegate"]
        self.assertTrue(expect["agent_zero"])
        self.assertEqual(["{FIX}/gen/bounds/b16383.txt",
                          "{FIX}/gen/bounds/b16384.txt"],
                         expect["parent_reads"])
```

- [ ] **Step 2: RED を確認する**

```bash
cd evals/compare
python3 -m unittest test_runner.IntakeBudgetCaseTests -v 2>&1 | tail -6
```
期待: 3 件とも FAIL、`case missing or duplicated` で落ちる。

- [ ] **Step 3: ケースを足す**

`evals/compare/cases.json` の `cases` 配列に、
`auto-routing-boundary-16k-plus` の直後へ次を挿入する:

```json
    {
      "id": "intake-budget-two-bounds",
      "suite": "X",
      "modes": [
        "auto"
      ],
      "fixtures": [
        "gen/bounds/b16383.txt",
        "gen/bounds/b16384.txt"
      ],
      "gold": [
        "KITE-7f3a91",
        "LUMEN-b21c04"
      ],
      "wm_hint": " If you delegate reading to a worker, use --worker-model {WM}.",
      "prompt_delegate": "Two files, {FIX}/gen/bounds/b16383.txt and {FIX}/gen/bounds/b16384.txt, each contain exactly one marker value. Report both marker values.{WMHINT}",
      "expect": {
        "delegate": {
          "agent_zero": true,
          "parent_reads": [
            "{FIX}/gen/bounds/b16383.txt",
            "{FIX}/gen/bounds/b16384.txt"
          ]
        }
      },
      "note": "Lock B の deny が agent_zero を壊すかを確定的に観測するためのケース。1 本目の全文 Read が行番号込みで約 16,931 B 課金するので、SESSION_BUDGET_BYTES が約 16,931 未満なら 2 本目の全文 Read は必ず拒まれる（_over は taken > cap）。マーカーは両方 1 行目にあり、targeted Read は課金されるが拒否されないので、親には合法な迂回路が残る。設計は docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md の 5 節。"
    },
```

- [ ] **Step 4: GREEN を確認する**

```bash
python3 -m unittest test_runner.IntakeBudgetCaseTests -v 2>&1 | tail -3
```
期待: `OK`（3 tests）

- [ ] **Step 5: 既定走行の選択集合が変わっていないことを確かめる**

```bash
cd /home/dev/projects/skills/token-shunt/evals/compare
python3 - <<'PY'
import json, subprocess
data = json.loads(open('cases.json').read())
# run.sh:703 と同じ規則: SUITE 未指定なら suite X を落とす
default = sorted(c['id'] for c in data['cases'] if c.get('suite') != 'X')
print('既定走行のケース数:', len(default))
print('新ケースが入っていないこと:',
      'intake-budget-two-bounds' not in default)
PY
```
期待: `既定走行のケース数: 31`、`新ケースが入っていないこと: True`。
**31 でなければケースを間違った suite に入れている。**

- [ ] **Step 6: 両スイートを通す**

```bash
cd evals/compare && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
cd .. && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
```
期待: どちらも `OK`

- [ ] **Step 7: コミット**

```bash
git add evals/compare/cases.json evals/compare/test_runner.py
git commit -F - <<'MSG'
feat: Lock B の deny を確定的に起こすケースを suite X に足す

intake-budget-two-bounds。既存の境界 fixture 2 本（b16383.txt と
b16384.txt）を 1 つの問いに束ね、両方のマーカーを答えさせる。1 本目の全文
Read で行番号込み約 16,931 B 課金されるので、予算がそれ未満なら 2 本目の
全文 Read は必ず拒まれる。deny が出るかどうかをレアイベントに賭けない。

suite X なので SUITE 未指定の既定走行には入らない（run.sh:703）。
リリースゲートの選択集合が変わっていないことをテストで固定した。

expect は -minus / -equal と同じ agent_zero + parent_reads である。
これが無いと、deny に押されて委譲したことが成功として読まれてしまう。

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_01Ea4ect8vUPUdiaXkjn2q8w
MSG
```

---

### Task 4: 測定用 worktree を作り、$0 の事前チェックを通す

**Files:** なし（リポジトリを変更しない）

**Interfaces:**
- Consumes: Task 1〜3 のコミット
- Produces: `~/wt/ts-retune`（detached）。Task 5・6 がここで走る。

- [ ] **Step 1: detached worktree を作る**

`main` は主ツリーで checkout 済みなので `--detach` が要る。

```bash
cd /home/dev/projects/skills/token-shunt
git worktree add --detach ~/wt/ts-retune HEAD
cd ~/wt/ts-retune && git log --oneline -1 && git status --short
```
期待: Task 3 のコミットが HEAD、`git status` は空。

- [ ] **Step 2: judge の selftest を通す**

```bash
cd ~/wt/ts-retune && python3 evals/compare/judge.py --selftest 2>&1 | tail -2
```
期待: `selftest: all checks passed`。
**通らないチェックアウトに 1 セントも入れない。**

- [ ] **Step 3: 両スイートを通す**

```bash
cd ~/wt/ts-retune/evals/compare && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
cd ~/wt/ts-retune/evals && python3 -m unittest discover -p 'test*.py' 2>&1 | tail -3
```
期待: どちらも `OK`

- [ ] **Step 4: コミットせず記録だけ残す**

このタスクは成果物を作らない。**結果を次のタスクへ口頭で渡さず、
`~/measurements/intake-retune-2026-09-20/preflight.txt` に書く:**

```bash
mkdir -p ~/measurements/intake-retune-2026-09-20
cd ~/wt/ts-retune
{ echo "commit: $(git rev-parse HEAD)"
  echo "selftest: $(python3 evals/compare/judge.py --selftest 2>&1 | tail -1)"
  echo "date: $(date -Iseconds)"; } \
  > ~/measurements/intake-retune-2026-09-20/preflight.txt
cat ~/measurements/intake-retune-2026-09-20/preflight.txt
```

---

### Task 5: `SESSION_BUDGET_BYTES=8192` が届くことを $0 で確かめる

**Files:** なし

**Interfaces:**
- Consumes: Task 4 の `~/wt/ts-retune`
- Produces: 「環境変数がフックまで届く」ことの記録。

**なぜ要るか。** `run.sh:401` は `${SESSION_BUDGET_BYTES:-0}` である。
**渡し忘れると control 腕を 2 本買ったことになり、deny 0 件と区別がつかない。**

- [ ] **Step 1: `run.sh` から `claude` プロセスへ届くことを確かめる**

```bash
cd ~/wt/ts-retune/evals/compare
bash -c 'source "$1"
ONLY=""; SUITE=""; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'"'"'CLI'"'"'
#!/bin/bash
printf "BUDGET=%s" "${TOKEN_SHUNT_SESSION_BUDGET_BYTES:-UNSET}"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
SESSION_BUDGET_BYTES=8192 run_claude p "$TRD/on";  echo "on  -> $(cat "$TRD/on")"
run_claude p "$TRD/off"; echo "off -> $(cat "$TRD/off")"
# setup_run が作った run ディレクトリを残さない。summary.json の無い
# ディレクトリは progress.py が barren と数え、しかも**累積**カウントなので
# （progress.py の docstring: "not a consecutive streak"）、放っておくと
# Task 6 の `--max-barren 3` の残量を恒久的に 1 削る。
rm -rf "$RUN_ROOT"
' review-test ./run.sh 2>&1 | tail -2
```
期待:
```
on  -> BUDGET=8192
off -> BUDGET=0
```
**`on` が 0 なら、ここで止まって報告する。先へ進まない。**

- [ ] **Step 1b: ケース選択が綴りどおりに効くことを確かめる**

綴り違いは**課金ブロックで初めて表面化する**。`manifest.planned` を $0 で見る。

```bash
cd ~/wt/ts-retune/evals/compare
bash -c 'source "$1"
ONLY=intake-budget-two-bounds SUITE=X setup_run || exit 1
jq -c ".planned" "$MANIFEST"
rm -rf "$RUN_ROOT"
' review-test ./run.sh 2>&1 | tail -1
```
期待: `[{"case":"intake-budget-two-bounds","mode":"auto"}]`（1 件だけ）。
`planned` の要素は id の文字列ではなく `{case, mode}` オブジェクトである
（`run.sh:97` の `def selected`）。
**空配列なら選ばれていない。** `SUITE=X` の指定漏れか、ケース id の綴り違いか、
`external_ready` 相当の前提が立っていない。**ここで止まる。**

- [ ] **Step 2: `drive.sh` から runner へ届くことを確かめる**

```bash
cd ~/wt/ts-retune
D=$(mktemp -d ~/wt/.retunecheck.XXXX)
cat > $D/double.sh <<'EOF'
#!/bin/bash
echo "runner sees ${SESSION_BUDGET_BYTES:-UNSET}" >> "$OUTF"
EOF
chmod +x $D/double.sh
OUTF=$D/out TS_RUNNER=$D/double.sh SESSION_BUDGET_BYTES=8192 \
  timeout 120 bash evals/compare/drive.sh --pairs 1 \
    --cases intake-budget-two-bounds --cap 0.01 --reserve 0.005 >/dev/null 2>&1
cat $D/out; rm -rf $D
# drive.sh が worktree 側に作った run ディレクトリも掃除する（同じ barren 理由）
rm -rf ~/wt/ts-retune/evals/compare/tmp/runs
```
期待: `runner sees 8192` が 1 行以上。

- [ ] **Step 3: 結果を preflight に追記する**

```bash
{ echo "budget delivery run.sh->claude: ok"
  echo "case selection SUITE=X ONLY=intake-budget-two-bounds: ok"
  echo "budget delivery drive.sh->runner: ok"; } \
  >> ~/measurements/intake-retune-2026-09-20/preflight.txt
# 1 本も残っていないこと。残っていたら Task 6 の barren 枠を食う。
ls ~/wt/ts-retune/evals/compare/tmp/runs 2>/dev/null | wc -l
```
期待: 最後の行が `0`。

---

### Task 6: ブロックを回す（**課金。入る前に人に確認する**）

**Files:**
- Create: `reviews/data/intake-budget-retune-2026-09-20.csv`

**Interfaces:**
- Consumes: Task 4 の worktree、Task 5 の到達確認、Task 3 のケース、Task 2 の列
- Produces: per-pair 行と退避済み transcript。Task 7 が読む。

- [ ] **Step 1: 人に確認する**

**このタスクは金を使う。** 実行者は**ここで止まり**、次を提示して承認を得る:
n の決め方（Step 2）、cap $1.50、reserve の決め方、残予算。
**承認なしに Step 2 へ進まない。**

- [ ] **Step 2: 1 対だけ出して実費を測る**

```bash
cd ~/wt/ts-retune
mkdir -p ~/measurements/intake-retune-2026-09-20
# 1 本目: control
unset SESSION_BUDGET_BYTES
SUITE=X SLOTS=intake-budget-two-bounds/auto \
  bash evals/compare/drive.sh --pairs 1 \
    --cases intake-budget-two-bounds --cap 1.50 --reserve 0.30 --max-barren 3 \
    > ~/measurements/intake-retune-2026-09-20/drive-1.log 2>&1
# control が本当に 1 本完走したか。静かに失敗して barren だけ残っていると、
# 次の `--pairs 2` は完走 0 本から数えるので **2 本とも treated で走る**
# ——腕が全行 8192 になり、気づくのは支払い後である。
# これは判定ではなく機構の確認なので、盲検（spec §8）に触れない。
n_done=$(ls -d evals/compare/tmp/runs/run.*/summary.json 2>/dev/null | wc -l)
echo "completed after control: $n_done"
[[ $n_done -eq 1 ]] || { echo '止まる: control が完走していない'; exit 1; }

# 2 本目: treated
export SESSION_BUDGET_BYTES=8192
SUITE=X SLOTS=intake-budget-two-bounds/auto \
  bash evals/compare/drive.sh --pairs 2 \
    --cases intake-budget-two-bounds --cap 1.50 --reserve 0.30 --max-barren 3 \
    > ~/measurements/intake-retune-2026-09-20/drive-2.log 2>&1
python3 evals/compare/spend.py evals/compare/tmp/runs
```

**`--pairs` は累計目標なので 1 → 2 と増やす**（`drive.sh:138`）。
**同じ値を 2 回渡すと 2 回目は 1 本も走らない。**

- [ ] **Step 3: n と reserve を書いてから残りを出す**

2 run の支出を個別に `c1`（control）・`c2`（treated）とし、`S = c1 + c2`。

**`--reserve` は `max(c1, c2) * 1.2`** —— 平均から取らない。
`spend.py` の docstring が同じことを言っており、**安い方に寄せた reserve が
$30 の枠を $36.55 にした**。treated は deny の後に targeted Read で
やり直す分だけ余計にターンを使い得るので、非対称を前提に max から取る。

`R = max(c1, c2) * 1.2` と置いて、**残りの本数は
`n = floor((1.50 - R - S) / (S/2))`**。**この n を先に書き留めてから出す。**
（式の reserve は、下のコマンドに渡すのと同じ `R` である。旧値 0.30 ではない。）

```bash
cd ~/wt/ts-retune
# n は上で決めた数。ループを n で拘束する ——「甘い見積もりなら cap まで走る」
# を許すと、事前登録した n は記録であって統制ではなくなる。
for i in $(seq 3 $((2 + n))); do
  if (( i % 2 )); then unset SESSION_BUDGET_BYTES
  else export SESSION_BUDGET_BYTES=8192; fi
  SUITE=X SLOTS=intake-budget-two-bounds/auto \
    bash evals/compare/drive.sh --pairs "$i" \
      --cases intake-budget-two-bounds --cap 1.50 --reserve "$R" \
      --max-barren 3 >> ~/measurements/intake-retune-2026-09-20/drive-rest.log 2>&1
done
python3 evals/compare/spend.py evals/compare/tmp/runs
```

**ループ中に driver の出力を読まない**（盲検、spec §8）。
例外は spec §6 の表の 3 行目だけ。

- [ ] **Step 4: 消える前に退避する**

```bash
cd ~/wt/ts-retune
M=~/measurements/intake-retune-2026-09-20
mkdir -p $M/runs $M/sessions
for d in evals/compare/tmp/runs/run.*; do
  b=$(basename $d)
  [[ -d $d/transcripts ]] || continue
  mkdir -p $M/runs/$b
  cp -r $d/transcripts $M/runs/$b/
  cp $d/summary.json $d/manifest.json $M/runs/$b/ 2>/dev/null
done
# フックが読む CLI セッションファイルは、ハーネスの stream-json 出力とは別物
python3 - <<'PY'
import json, glob, os, shutil
M = os.path.expanduser('~/measurements/intake-retune-2026-09-20')
for d in glob.glob(os.path.expanduser(
        '~/.claude/projects/*ts-retune*/*.jsonl')):
    shutil.copy2(d, M + '/sessions/' + os.path.basename(d))
print('sessions copied:', len(os.listdir(M + '/sessions')))
PY
cd $M && find runs sessions -type f | sort | xargs sha256sum > sha256sums.txt
wc -l sha256sums.txt
```

- [ ] **Step 5: per-pair 行を出す**

```bash
cd ~/wt/ts-retune
python3 evals/compare/pairs.py \
  -o /home/dev/projects/skills/token-shunt/reviews/data/intake-budget-retune-2026-09-20.csv \
  --min-rows 2 evals/compare/tmp/runs
cd /home/dev/projects/skills/token-shunt
head -2 reviews/data/intake-budget-retune-2026-09-20.csv
sha256sum reviews/data/intake-budget-retune-2026-09-20.csv
```
**`session_budget_bytes` 列に 0 と 8192 の両方が出ていること**を確認する。
片方しか無ければ腕が分かれていない。

---

### Task 7: 結果ノートを書く

**Files:**
- Create: `reviews/intake-budget-retune-2026-09-20.md`
- Modify: `docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md`（冒頭に実行済みの一文）

**Interfaces:**
- Consumes: Task 6 の CSV と退避物

- [ ] **Step 1: 4 通りのどれだったかを数える**

spec §5.3 の表（a 委譲／b マーカー無し／c targeted Read／d 完走せず）で
treated の各 run を分類する。**deny は transcript の `is_error` 付き
`tool_result` に本文として残る**（`intake_ledger.DENY` の文言）。

```bash
cd ~/wt/ts-retune && python3 - <<'PY'
import json, os, glob
M = os.path.expanduser('~/measurements/intake-retune-2026-09-20/runs')
NEEDLE = 'bytes of file bodies into the parent context'
for t in sorted(glob.glob(M + '/*/transcripts/intake-budget-two-bounds.auto.jsonl')):
    run = t.split('/')[-3]
    full = targeted = bash_reads = denies = 0
    for line in open(t, encoding='utf-8', errors='replace'):
        try: row = json.loads(line)
        except ValueError: continue
        if not isinstance(row, dict) or row.get('parent_tool_use_id') is not None:
            continue
        msg = row.get('message') or {}
        for b in (msg.get('content') if isinstance(msg.get('content'), list) else []):
            if not isinstance(b, dict): continue
            if b.get('type') == 'tool_use' and b.get('name') == 'Read':
                inp = b.get('input') or {}
                if isinstance(inp.get('offset'), int) and isinstance(inp.get('limit'), int):
                    targeted += 1
                else:
                    full += 1
            elif b.get('type') == 'tool_use' and b.get('name') == 'Bash':
                # Lock B denies Bash readers too, through `bash_deny_reason`
                # (intake_ledger.py:267). Counting only Read tool_use ids
                # would file a Bash deny as "never fired".
                cmd = ((b.get('input') or {}).get('command') or '')
                if any(w in cmd for w in ('cat ', 'head ', 'tail ', 'sed ', 'grep ')):
                    bash_reads += 1
            elif b.get('type') == 'tool_result' and b.get('is_error'):
                c = b.get('content')
                txt = c if isinstance(c, str) else ''.join(
                    x.get('text', '') for x in c if isinstance(x, dict))
                if NEEDLE in txt:
                    denies += 1
    print(f'{run:<16} full={full} targeted={targeted} '
          f'bash_reads={bash_reads} denies={denies}')
PY
```

**`full` は成功と拒否の両方を数えている**（`tool_use` の側で数えるため）。
`parent_turn_reads.read_rows` は `is_error` を落とすので、ここでは使わない。

**`denies` は Read に限らず全ての `is_error` な `tool_result` を走査する。**
Lock B は Bash の reader（`cat` 等）も `bash_deny_reason` で拒む
（`intake_ledger.py:267`）ので、Read の `tool_use_id` に紐づくものだけを
数えると **Bash の deny が「発火しなかった」に化ける**（spec §6 の数え方）。
`is_error` と DENY 文言の複合条件なので、他の失敗を拾うことはない。

- [ ] **Step 2: ノートを書く**

`reviews/intake-budget-retune-2026-09-20.md`。含めるもの:

1. 実行（n、支出、停止理由、commit、腕の内訳）
2. **主要指標**: treated で deny が出たか、出たとき `agent_zero` が保たれたか
3. spec §5.3 の 4 通りの件数
4. control 腕の健全性（`agent_zero` + マーカー 2 つ）
5. **spec §9 の「外したとき」に該当するならその書き方に従う** ——
   deny 0 件なら「発火しなかった」、pass 落ちなら
   **「8,192 が壊した」ではなく「fixture 課金量以下の任意の cap が壊す」**
6. 答えていないこと（値を弁別しない、1 ケース、合成ケース、利益側は未購入）

- [ ] **Step 3: spec に実行済みの印を付けてコミット**

```bash
cd /home/dev/projects/skills/token-shunt
git add reviews/ docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md
git commit -F - <<'MSG'
docs: Lock B 閾値ブロックの結果

<実測の要約をここに 3〜5 行で。数字は CSV と transcript から取る>

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_01Ea4ect8vUPUdiaXkjn2q8w
MSG
```

- [ ] **Step 4: worktree を片付ける**

```bash
cd /home/dev/projects/skills/token-shunt
# run ディレクトリなどの untracked ファイルがあると remove は拒否される。
# `--force` を使わず、先に消す対象を目で見てから消す。
ls ~/wt/ts-retune/evals/compare/tmp/runs 2>/dev/null | wc -l
rm -rf ~/wt/ts-retune/evals/compare/tmp
git -C ~/wt/ts-retune status --porcelain -uall | head
git worktree remove ~/wt/ts-retune
git worktree prune
```
**退避（Task 6 Step 4）が済み、`sha256sums.txt` の行数が期待どおりであることを
確認してから消す。** `git status` に見覚えのないファイルが出たら、
**消さずに報告する** —— worktree にしか無いものかもしれない。
