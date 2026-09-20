# 上限超過 33 件は何で膨らんだか（2026-09-20、$0）

`reviews/cap-overflow-2026-09-19.md` が残した「契約文だけでは直らなかった」の**中身**を、
保管済み転記物だけで調べた。**課金なし。** 対象は
`~/measurements/token-shunt/cap-overflow-2026-09-19-transcripts.tar.gz`（234 本）と
`reviews/data/cap-overflow-2026-09-19.csv`（78 run）。
本文の取り出しは `evals/compare/judge.py` の `Transcript` /
`child_model_text` / `plain_report` をそのまま呼んでいる。**新しいスコアラは書いていない。**
`child_msg_cap` が落ちた 33 件（control 19 + treated 14）の `chars` は
CSV の `longest_chars` と全件一致した。

## 1. block された worker は本当に直せるか

**この腕には block が 1 件も無い。** 送り返しの文面
（`token-shunt: every confirmed item must cite` /
`token-shunt: your report carried no confirmed item`）は
234 本中 **0 ヒット**、`~/measurements/sendback-2026-09-20`（63 本）でも **0**。
**cap-overflow からは「直せるか」を直接は答えられない。**

答えは既に別の記録にある。`reviews/sendback-fixed-n-probe-2026-09-16.md`:
**P2「worker の修復」= 2/2**、P1「親の修復」= 12/12、
S1（誤 block）= 0、S4（再 block 上限）= 0。**worker が block 後に直した実例は 2 件ある。**

レビューが最大のリスクと呼んだ `maxTurns: 7` との衝突は、
**この腕で測れる。** 超過した 35 worker が実際に使ったターン数：

| 使用ターン | 2 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|
| worker 数 | 11 | 23 | 1 | 0 | **0** |

**7 を使い切った worker は 0/35。中央 4、最大 5。Read は 34/35 が 3 回。**
**どの超過 run にも修復ターンが 2 つ以上余っている。**
「6 回 Read に使い切った worker」は、この腕には存在しない。

**限界：** この fixture は読む対象が 3 ファイルで固定されている。
**より多くのファイルを配れば使用ターンは増える。**
この表は「7 に当たらない」ではなく
**「3 ファイル規模では 7 に当たらない」**としか読めない。

## 2. 33 件の内訳 — 前置き散文か、列挙の溢れか

**どちらでもなく、主因は 3 つ目だった。**

| 指標 | 中央 | 最大 |
|---|---|---|
| 超過幅 | 1,409 | 10,599 |
| 前置き（最初の `confirmed:`/`inferred:` 行より前） | **222** | 6,136 |
| 項目数 | 14 | 58 |
| 1 項目あたりの長さ | **292** | — |
| 絶対パス接頭辞の合計 | **966** | 4,002 |

**前置きが 1,000 字を超えるのは 33 件中 8 件だけ。** 中央は 222 字で、
**前置き散文は主因ではない。**（ただし 8 件は前置きを削るだけで全件が 4,000 以下に入る。）

列挙は箇条書きではなく `confirmed:` 行の反復で、**各行が評価器の run ディレクトリの
絶対パスを丸ごと抱えている**：

```
confirmed: /home/dev/wt/ts-cap-control/evals/compare/tmp/runs/run.FEGDAQzE/work/
fixtures/django/django/core/management/commands/showmigrations.py:10 defines ...
```

接頭辞 `/home/dev/wt/<wt>/evals/compare/tmp/runs/run.XXXXXXXX/work/` は 1 行あたり
**69 字**、報告の読み手には**一切不要**である。合計は本文の**中央 18.9%** を占める。

削ると 4,000 以下に収まる件数：

| 削るもの | 33 件中 |
|---|---|
| 前置き（1,000 字超の 8 件） | 8 |
| パス接頭辞 | **12** |
| 両方 | **20** |

**残る 13 件は、接頭辞も前置きも消して なお 4,000 を超える。**
項目数 14・1 項目 292 字の積が素で上限を超えている型で、
**これは「書きすぎ」ではなく「4,000 字では足りない仕事を配っている」型である。**
実際、**項目 10 個以下で超過している run が 10 件**ある。

## 3. ループ防止の意味論

**これは未決の設計事項ではなく、既に決まっていてテストで固定されている。**

`plugin/hooks/sendback_stop.py:260` の `stop_hook_active` 抑制により、
**同一チェーンでの再 block は起こりえない。** 2 度目の超過は
**素通りして judge に渡る。** 固定しているテスト：

- `evals/test_cli_contract.py:213` `test_worker_stop_with_stop_hook_active_is_suppressed`
- `evals/compare/test_sendback_hook.py:103` `test_stop_hook_active_records_suppression_not_a_cap`
- `evals/compare/test_sendback_probe.py:62` `test_a_block_while_stop_hook_active_is_the_cap`

**「1 チェーンにつき block は 1 回」が現行の意味論。**
最悪ケースは「超過返答が 1 度だけ通る」であって、
**レビューが警戒した「返答なし」ではない。** S4（再 block 上限）= 0 の観測とも整合する。
**変更する理由は見当たらない。維持を推す。**

## 4. ここから言えること

4,000 字チェックを `decide_worker`（:277-279 の第 4 条件）に差し込む前に、
**もっと安い手が 2 つ先にある。**

1. **報告のパスを相対で書かせる。** 本文の中央 18.9% が評価器の作業ディレクトリ名である。
   これは worker の冗長さではなく**契約文がフルパスを要求していること**の帰結で、
   12/33 はこれだけで上限に収まる。
2. **前置きを禁じる。** 8/33 に効く。1 と合わせて 20/33。

**残る 13 件には、どちらも効かない。** そこは仕事量と上限の不整合なので、
**block を足しても「直せない返答」を 13 回作るだけになる可能性がある。**
4,000 字チェックを入れるなら、**1 と 2 を先に入れて、残りを測り直してからにすべきである。**

（以上すべて既存の保管物の再読で、**支出 $0**。検証予算 $100 は手つかず。）
