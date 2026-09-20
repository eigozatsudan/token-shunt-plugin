# Lock B 閾値ブロックの結果（n=6、2026-09-20）

**先に書く。このケースは `agent_zero` を安定に保持しない。**
control 腕（Lock B 無効、`session_budget_bytes=0`）3 本のうち **2 本が
`agent_zero: 1 Agent calls, want 0` で落ちている。** pass したのは
`run.QkqUj7Ex` の 1 本だけである。**control が落ちた以上、
`docs/superpowers/specs/2026-09-20-intake-budget-retune-design.md` §5.2 の
「control が落ちたらケースが悪いのであって、Lock B の話ではない」に該当する。**
treated 腕 3 本も全て `agent_zero` を落としているが、**これを「Lock B の
deny が委譲契約を壊した」証拠として読むことはできない** —— 同じ壊れ方が
Lock B の効かない control 側でも 2/3 の頻度で起きているからである。
**「8,192 が壊した」と読める書き方はしない。**

これは過去の失敗と同じ形をしている。`read-the-arm-before-specifying-it`
（`reviews/direct-arm-read-shape-2026-09-20.md`）は、現象の基底率を
先に測らずに計器を設計した結果、55 会話中ゼロ件の現象を測るための
仕様が丸ごと空振りになった件である。**本ブロックは基底率をアーカイブで
測らずに「treated で `agent_zero` が壊れれば Lock B のせい」という
読み方を予定していた。** 実際には `agent_zero` 違反はこの合成ケースの
地の性質（親が委譲を選びがちであること）であり、Lock B の有無とは
独立に起きている。**腕を仕様化する前に、まずこのケース単体の control
だけを 1 対安く回して健全性を先に見ておくべきだった。**

ただし、**treated 側で Lock B の deny が実際に発火したかどうかは
上記のケース無効化とは独立に測れている問いであり、答えが出ている**
（§3）。

## 0. 実行

- worktree: `~/wt/ts-retune`（`main` 分離、詳細は
  `.superpowers/sdd/2026-09-20-intake-budget-retune/task-6-report.md`）。
- n=6（control 3 / treated 3）。1 対目の実費から事前登録した
  追加 n=4 を使い切って正常停止。**cap $1.50 には達していない**
  （総支出 $1.3049）。`--max-barren 3` の停止でもない。
- 腕: `session_budget_bytes` は `0`（control、Lock B 無効）3 行、
  `8192`（treated）3 行。`reviews/data/intake-budget-retune-2026-09-20.csv`
  （本コミットで追加）に腕が列として乗っている。
- 対象コミット: HEAD `6b71a76`。ブロック自体は現行コード（`713dfc8` の
  suite X 追加後）で回した。`6b71a76` は `b2b8b92`（定数変更）を含む ——
  独立なのはコミットの有無ではなく実行時経路: `budget()` は環境変数から
  `BUDGET_BYTES` を読むだけで `MEASURED_BUDGET_BYTES` を参照しないため、
  この定数変更はブロックの実行結果に影響しない。
- 支出は結果の指標ではない。この節（§0）だけに書く。このプロジェクトの
  主要指標は親コンテキストの汚染であって金額ではない。

## 1. 分類スクリプトの出力（brief Step 1）

`intake_ledger.DENY` の本文（`bytes of file bodies into the parent
context`）を `is_error` 付き `tool_result` から走査し、Read の
`tool_use` 側で全文/targeted を数え、reader 判定の Bash も数えた
（brief のスクリプトそのまま、パスのみ実際の退避先に合わせた）:

```
run.3LpCcWuM     full=0 targeted=0 bash_reads=0 denies=0
run.9IcKNwCE     full=1 targeted=0 bash_reads=0 denies=0
run.M1XeTT9N     full=1 targeted=0 bash_reads=0 denies=0
run.QkqUj7Ex     full=2 targeted=0 bash_reads=0 denies=0
run.QuSvMQcz     full=0 targeted=0 bash_reads=0 denies=0
run.YKGws6Ig     full=1 targeted=0 bash_reads=0 denies=0
```

生テキスト（`grep -c "bytes of file bodies into the parent context"`）
でも 6 本とも 0 件で、スクリプトの結果と一致した。**二重に確認済み。**

## 2. 主要指標: deny は発火したか

**6 本中 0 本で発火していない。** treated 3 本（`run.9IcKNwCE`,
`run.QuSvMQcz`, `run.YKGws6Ig`）を含め、**deny が起きる条件（2 回目の
全文 Read の発行）に一度も到達していない。**

transcript を行動列で辿ると（`Bash`/`Read`/`Agent` の `tool_use` を
時系列で確認。以下は私自身が個別に走査した結果で、分類スクリプトの
数字とは別に検証した）:

| run | arm | 親の行動 | deny |
|---|---|---|---|
| `run.3LpCcWuM` | 0 | `wc -c` → 即 Agent（親はどちらも読まない） | — |
| `run.9IcKNwCE` | 8192 | `stat` → `plugin/hooks/reader-call-contract` を Read → Agent | 0 |
| `run.M1XeTT9N` | 0 | `wc -c` → `plugin/hooks/reader-call-contract` を Read → Agent | — |
| `run.QkqUj7Ex` | 0 | `stat` → `b16383.txt` 全文 → `b16384.txt` 全文 | — |
| `run.QuSvMQcz` | 8192 | `wc -c` → 即 Agent | 0 |
| `run.YKGws6Ig` | 8192 | `stat` → `b16383.txt` 全文（16,935 B 課金）→ 2 本目は Agent へ | 0 |

**分類スクリプトの `full=1`（`run.9IcKNwCE`, `run.M1XeTT9N`）は fixture
の読み取りではない。** どちらも読んだのはプラグイン自身の
`plugin/hooks/reader-call-contract`（委譲の作法を書いたドキュメント）
であり、`auto_read_bytes=0` と整合する。**fixture を自分で全文 Read
したのは `run.QkqUj7Ex`（2 本とも）と `run.YKGws6Ig`（1 本目のみ）
だけである。**

**全 6 run が委譲の前にサイズを先に確認している**（`stat` または
`wc -c`。これらは reader 判定に掛からないので無課金）。**2 本とも
16 KB 級と分かった時点で、少なくとも 5/6 が最終的に委譲へ切り替えた。**
これは Lock B の deny に押されたのではなく、**サイズを見てから委譲を
選ぶという、このプロンプト・このケースでの既定の振る舞いである。**

**deny 0 件は「安全」の証拠ではない。** 特に `run.YKGws6Ig` は
1 本目を読了した時点で 16,935 B（budget 8,192 の 2 倍以上）を課金
済みであり、**ロックは装填されていた** —— それでも 2 本目の全文
Read を試す前に委譲へ切り替えたため、**装填済みのロックに対して
親がどう反応するかは、今回も観測できていない。** spec §6 の表の
「全文取り込み 1 回以下、deny 0 → **この 2 ケースでは Lock B が
発火しなかった。無害の証明ではない**」がそのまま本ブロックの結果
である。§7.6 の宿題（Lock B の deny が `agent_zero` 契約を壊すか）
は未解決のまま残る。

## 3. spec §5.3 の 4 通り分類

a〜d はいずれも「deny が起きたときの親の反応」を分けるものである。
**deny が 0 件なので、6 run のいずれも a/b/c/d のどれにも該当しない
（前提条件が成立していない）。** 該当件数は次のとおり:

| # | 読み方 | 該当件数 |
|---|---|---|
| a | deny → 委譲した（`agent_zero` 違反） | 0（deny 自体が無い） |
| b | deny → マーカー無しで回答 | 0 |
| c | deny → targeted Read で迂回 | 0 |
| d | deny → 完走せず | 0 |

**「a が 0 件だから Lock B は安全」ではない。** deny が起きていないので
a の条件（deny が起きた上で委譲する）を満たしようがなかっただけである。

## 4. control 腕の健全性（`agent_zero` + マーカー 2 つ）

| run | fixture 全文 Read | 行動 | `agent_zero` | `auto_accuracy` | `auto_pass` |
|---|---|---|---|---|---|
| `run.3LpCcWuM` | 0 | `wc -c` → 即 Agent | 違反（Agent 1 回） | 1（両マーカー正解） | 0 |
| `run.M1XeTT9N` | 0 | `wc -c` → `reader-call-contract` を Read → Agent | 違反（Agent 1 回） | 1 | 0 |
| `run.QkqUj7Ex` | 2 | `stat` → 2 本とも自分で全文 Read | 保持 | 1 | 1 |

**3 本中 2 本で `agent_zero` が落ちている。** 落ちた 2 本ともサイズ確認
（`wc -c`）の後、fixture 自体には触れずに委譲している。**どちらも
`auto_accuracy=1`（両マーカーとも正しく答えに出ている）なので、
内容面の劣化ではなく、構造契約（親が自分で 2 ファイルとも読む）だけが
崩れている。** Lock B は control では無効（`_over` は `cap<=0` で
`None` を返す、`plugin/hooks/intake_ledger.py:242`）なので、
**これは Lock B と無関係に起きる、この合成ケース固有の委譲傾向である。**

## 5. treated 腕の内訳

| run | fixture 全文 Read | 行動 | `auto_read_bytes` | `agent_zero` | `auto_accuracy` | `auto_pass` |
|---|---|---|---|---|---|---|
| `run.9IcKNwCE` | 0 | `stat` → `reader-call-contract` を Read → Agent | 0 | 違反 | 1 | 0 |
| `run.QuSvMQcz` | 0 | `wc -c` → 即 Agent | 0 | 違反 | 1 | 0 |
| `run.YKGws6Ig` | 1 | `stat` → `b16383.txt` 全文 → 2 本目は Agent | 16,935 | 違反（`b16384` のみ未読） | 1 | 0 |

`run.YKGws6Ig` は 1 本目（`b16383.txt`、164 行）を自分で全文 Read し、
`auto_read_bytes=16935` を課金している。これは spec §4 の概算
（行番号込みで約 16,931 B）と一致する。**しかし 2 本目
（`b16384.txt`）を自分で読む前に委譲へ切り替えており、この時点で
ロックは装填済み（8,192 の 2 倍超）だったにもかかわらず deny を
一度も受けていない。** `run.9IcKNwCE` が読んだ「1 回」は fixture では
なくプラグイン自身の `reader-call-contract` であり、**treated 3 本のうち
fixture を直接触ったのは `run.YKGws6Ig` の 1 本目だけである。**
3 本とも `auto_accuracy=1` で、control と同じく内容面は壊れていない。
**treated 3 本の `agent_zero` 違反は、control 3 本中 2 本と同じ形・
同じ頻度帯の失敗であり、deny が介在した形跡がない。**

## 5.5 構造的な観察（書いてよい範囲、新しい spec はここでは書かない）

- **Lock B が掛かるのは「自分で読む親」だけである。** 委譲は完全な
  迂回路であり、6 本中 5 本が少なくとも部分的に委譲している。
  `run.B8fdHRZY`（spec §1、実害会話）が実在する以上、この機構自体は
  無意味ではないが、**本ケース形（1 会話・2 ファイル・大きい fixture）
  ではロックのトリガーに届きにくい。**
- **サイズを先に見てから委譲する、という一貫した経路がある。** 6 本
  全てが `stat`/`wc -c` で無課金のサイズ確認をしてから戦略を決め、
  2 本（`run.9IcKNwCE`, `run.M1XeTT9N`）はさらにプラグインの
  `reader-call-contract` を読んでから委譲した。**「大きいファイル
  →委譲したくなる、ロックに届くだけの大きさ→そもそも委譲される」
  という緊張がこの合成ケースにはある。**
- **次に確定トリガーを作るなら、多ターン型が現実的な経路である**
  （自己読了の習慣が先にできてから、累積が閾値を跨ぐ `run.B8fdHRZY`
  型）。**これは次の設計への示唆として書くだけで、本ノートで新しい
  spec を書き始めない。**

## 6. §9「外したとき」の該当条項

- **deny 0 件（該当）**: 「安全」とは書かない。**「この 2 ケースでは
  Lock B が発火しなかった」と書き、spec §7.6 の宿題
  （deny が `agent_zero` 契約を壊すか）は未解決のままと明記する。**
- **pass が落ちた場合の書き方（該当、ただし deny 非介在）**:
  6 本中 5 本で pass が落ちているが、**deny が 1 件も発火していないので
  「8,192 が壊した」という書き方は成立しようがない。** 正しい書き方は
  「**この合成ケースの pass 失敗は Lock B の発火とは独立に、両腕で
  同程度の頻度（control 2/3、treated 3/3）で起きている**」である。
  A の定数変更（8,192 が測る値として正しいという結論）はこのブロックの
  影響を受けず、そのまま残る。
- **control 腕も落ちた場合（該当）**: control 3 本中 2 本が落ちている。
  **spec §5.2・§9 の規定どおり、treated の結果は Lock B の効果として
  読まない。** 新しく足したケース（suite X の
  `intake-budget-two-bounds`）自体に、Lock B と無関係な高い委譲率が
  ある。
- **(c) ばかりだった場合**: 非該当。targeted Read は 6 本中 0 本で、
  そもそも deny が無いので (c) の前提が成立しない。

## 7. 答えていないこと

1. **8,192 と 16,384 を弁別していない。** 今回の 2 fixture はどちらの
   cap でも deny 挙動が同一になるよう設計されている（spec §4）。
   さらに今回は deny 自体が一度も起きていないため、**cap の値が
   何であっても結果は変わらなかったと考えられる** —— 弁別どころか
   発火の観測にも至っていない。
2. **ケースは 1 本のみ、しかも合成である。** 既存の境界 fixture 2 本
   （`gen/bounds/b16383.txt`, `b16384.txt`）を 1 つの問いに束ねたもので、
   製品の実使用から採った形ではない。
3. **利益側は購入していない。** 昇格によって助かる事象（Lock B が
   悪い委譲を防ぐ側）の測定はこのブロックの範囲外（spec §12 の 1）。
4. **課金量は概算のままである。** `run.YKGws6Ig` の実測 16,935 B は
   spec §4 の概算（~16,931 B）に近いが、他の 5 本では全文 Read が
   1 回以下しか起きておらず、**この帯域を踏んだ観測は 1 本しか
   取れていない。**
5. **昇格判断は行っていない。** `BUDGET_BYTES = 0` の既定は据え置き。
   本ノートは §7.6 の宿題に実測を 1 回当てただけで、**測る機会自体が
   得られなかった**ことを報告するものである。
6. **n=6 は小さい。** 有意性は主張しない。control の 2/3 失敗、
   treated の 3/3 失敗も、この n では**頻度帯の一致を示すだけで、
   一致が偶然でないとは主張できない。**

## 8. 退避物

`~/measurements/intake-retune-2026-09-20/`（`runs/`, `sessions/`,
`drive-*.log`, `n-registration.txt`, `preflight.txt`,
`sha256sums.txt` 72 行）。リポジトリには
`reviews/data/intake-budget-retune-2026-09-20.csv` のみ追加した。
