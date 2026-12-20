# Token Shunt for Codex

大きなファイルを扱うときに、シェルから親の会話に返す本文量を抑えます。長い調査や定型生成を委譲するために、`bulk-reader` と `code-writer` を同梱しています。料金やトークンの削減は未確認です。

## 導入

ローカルの Codex CLI、Unix、Bash 4 以降、jq、Python 3.7 以降（fcntl が必要）、unzip を使います。CLI 0.179.0 で登録を確認しました。配布物には [Codex のローカルマーケットプレイス](https://developers.openai.com/codex/plugins/build/) が入っています。Claude Code 用 ZIP とは別です。

ダウンロード先またはリポジトリのルートから実行します。展開先は空の永続ディレクトリにしてください。登録はユーザー単位です。対象を限定したい場合は専用の `CODEX_HOME` を使ってください。

```bash
market="$HOME/.local/share/token-shunt-codex"
mkdir -p "$market"
unzip -n token-shunt-codex.zip -d "$market"
codex plugin marketplace add "$market"
codex plugin add token-shunt@token-shunt-local
```

Codex を再起動し、`/hooks` で token-shunt の5件を確認して信頼するものだけを承認します。更新時も再確認してください。未承認の状態ではフックによる遮断を前提にできません。新しい版へ入れ替えるときは下記の解除手順を実行してから別の空ディレクトリへ展開してください。

専用の[カスタムエージェント](https://developers.openai.com/codex/subagents/)を使いたい場合のみ、対象のプロジェクトのルートで次も実行します。既存の同名ファイルは変更しません。設定がない場合は組み込みの `explorer` と `worker` を利用する手順をスキルに記載しています。

```bash
mkdir -p .codex/agents
cp -n "$market"/agents/token_shunt_*.toml .codex/agents/
```

モデルと推論量は Codex の設定を引き継ぎます。専用モデルを使う場合は対象の TOML のトップレベルに利用可能な `model` と `model_reasoning_effort` を指定してください。親のアクセス権限は引き継がれます。

## 使い方

Codex で対象のファイル、目的と委譲範囲を明示します。例のパスは実際の絶対パスに置き換えてください。

```text
$token-shunt:bulk-reader /abs/src/seaSlug.ts をサブエージェントに調査させ、種類ごとの crawlRadius を出典付きで報告して。

$token-shunt:code-writer /abs/src/example.ts を参照し、サブエージェントで /abs/tests/example.mjs にテストを新規生成して。親は node tests/example.mjs で検証して。
```

スキルは必要な入力が合計16,384バイト以内なら親での部分確認を優先します。委譲の可否はユーザーの指示とセッションの設定に従います。フック自体がモデルを起動することはありません。

## 判定と制限

- `PreToolUse` で Bash として渡されるシェル操作を調べます。既定ではファイルが350行または65,536バイトを超えると、`cat` などの全文読み取りを拒否します。明示的な1ファイルの `rg -n -m 10 pattern file` や `sed -n '1,20p' -- '/abs/file'` は位置や既知範囲の確認に使えます。複合コマンドや複雑な sed プログラムは共通の Bash 判定に戻します。
- reader の指示は既存の絶対パスを最大3件、連続する読み取りを最大6回とします。writer は入力と出力を1件ずつ指定します。指定形式は対象の `spawn_agent` で検査します。シェルでは親子を常に区別できないため、読み取り回数・範囲の連続性・writer の変更先は指示に依存します。差分と検証結果を必ず確認してください。
- `PostToolUse` で起動結果の `agent_id` または絶対形式の `task_name` を取得できた場合は、reader への委譲後に同じ入力を単純な `cat` で再取得する操作を制限します。標準の reader は先頭に `TOKEN_SHUNT_READER` を持つ呼び出しだけを対象にします。
- `SubagentStop` で reader の報告を、`Stop` で親の回答への根拠行の転記を確認します。親の検査には起動時と終了時のセッション・エージェントの対応、親のターン ID と報告が必要です。起動結果が `task_name` の場合、`agent_transcript_path` の先頭行（最大256 KiB）の `session_meta` で子 ID・親 ID・`agent_path` を照合します。CLI の記録形式が変わった場合や一時セッションで記録が残らない場合は照合できないことがあります。照合できない場合は親を止めません。各停止時の差し戻しは最大1回です。`TOKEN_SHUNT_SENDBACK=off` で無効にできます。
- `TOKEN_SHUNT_SESSION_BUDGET_BYTES` は既定0で無効です。正の値を設定すると、追跡対象のコマンドに対する出力が予算を超えた後の全文読み取りを制限します。計測は `tool_response` の文字列、`stdout` または `output` に基づきます。付帯情報が含まれたり、識別子や出力形式によって計測できない場合があります。課金上限ではありません。
- サイズ設定は `TOKEN_SHUNT_MIN_LINES` と `TOKEN_SHUNT_MIN_BYTES` です。任意のプログラムや MCP の読み取り、組み立てたパス、全ツールの出力を網羅しません。`TOKEN_SHUNT_HOOK_LOG` と `SENDBACK_TRIAL_LOG` は任意です。コマンド、パスや判定理由を含むため、保存先と閲覧権限を管理してください。セッションごとの一時状態にはパスや根拠行の照合用ハッシュを保存します。

## 確認と解除

リポジトリの `scripts/doctor-codex.py` は一時環境に ZIP を登録し、モデルを呼び出さずにフックとスキルを検出します。`--installed` は実行ディレクトリでの導入状態と信頼状態を検査します。承認操作は行いません。実際の委譲や費用は別途確認が必要です。

```bash
codex plugin remove token-shunt@token-shunt-local
codex plugin marketplace remove token-shunt-local
```

任意の TOML を追加した場合は、自分で追加したプロファイルだけを別途取り除いてください。
