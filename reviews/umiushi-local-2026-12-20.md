# umiushi でのローカル運用試験（2026-12-20）

その後の[実モデル試験と修正後の再生結果](umiushi-pilot-2026-12-20.md)も参照してください。

## Codex 版追加後の再試験

Codex CLI 0.179.0 の一時 `CODEX_HOME` に `token-shunt-codex.zip` のローカルマーケットプレイスから登録した。`skills/list` でスキル2件、`hooks/list` で5イベントを確認。未承認のため、`doctor-codex.py --installed` は意図どおり非0で終了した。フックを自動承認せず、同じコミットのコピーで登録先の実行ファイルに合成入力を直接渡した。

- `cat` の55判定は、下記の5件を拒否し50件を通した。単純な `sed -n '1,20p' src/seaSlug.ts` が通るようになった。上限なしの `rg` は引き続き拒否し、`-m 3` を付けた検索は通した。
- `seaSlug.ts` の1・201・401・601行目から200行ずつ取得し、結合結果が全605行の原本とバイト単位で一致した。合成した起動・終了イベントで reader の形式違反と親の根拠漏れを差し戻し、修正後の報告を通した。
- 常用設定・umiushi の作業ツリーは変更していない。実際のモデルによる委譲、フックの自動起動と費用は未検証。

## Codex 版追加前の試験

対象は umiushi のコミット `6dd4449` と token-shunt 0.1.1 の配布 ZIP。追跡ファイルを一時ディレクトリに展開し、依存パッケージもコピーした。元のプロジェクトや Codex の設定は変更していない。

## 試験範囲

配布 ZIP 内のフックを子プロセスとして直接実行し、ツールの入力と応答を模した JSON を渡した。Codex CLI 0.179.0 のフック機能は有効。Codex へのインストール、自動起動、モデルの実呼び出し、ブラウザでの動作は対象外。委譲や報告経路は Claude Code 形式で再現した。

| 確認項目 | 結果 |
|---|---|
| 全文 Read と Bash の cat | 各55ファイル、計110判定でしきい値と一致。各5件拒否、50件通過 |
| 開発用 Bash コマンド | 想定した8件のうち6件通過。下記の2件を拒否 |
| 範囲指定、委譲、分割読み取り、報告、累積予算 | 合成イベント27件が想定と一致 |
| umiushi 自体の検証 | Node.js 26.14.0 で npm run test:unit は8件成功。npm run build も成功 |

対象は src の TypeScript・CSS、tests 配下の mjs、index.html の計449,149バイト。既定の350行を超えたのは src/seaSlug.ts、src/feeding.ts、src/specimenManager.ts、src/substrate.ts、tests/feeding.mjs。最大の seaSlug.ts は605行で、reader の1・301・601行目からの連続読み取りは通過した。

## Codex から Bash を使う場合の注意

[Codex の PreToolUse 仕様](https://developers.openai.com/codex/hooks/) に沿って Bash イベントを別途入力した。下の出力量は隔離コピーで各コマンドを直接実行して確認した。

| 拒否されたコマンド | 同じ出力を得られたコマンド | 今回の出力量 |
|---|---|---|
| `rg -n "export function" src/seaSlug.ts` | `rg -m 3 -n "export function" src/seaSlug.ts` | 1行、74バイト |
| `sed -n '1,20p' src/seaSlug.ts` | `head -n 20 src/seaSlug.ts` | 20行、1,061バイト |

検索上限のない rg と sed は入力ファイルの大きさで保守的に拒否される。上限付き検索は他のファイルでは結果を切り詰める場合がある。Codex で試すなら Bash の判定だけを対象に、まず記録のみで誤拒否を測る。現行の拒否文面は Claude Code の委譲先を指し、モデル検査も Haiku と Sonnet のみを許す。Codex 用の案内と委譲経路が必要。
