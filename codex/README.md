# Token Shunt for Codex

大きなファイルを扱うときに、シェルから親の会話に返す本文量を抑えます。長い調査や定型生成を委譲するために、`bulk-reader` と `code-writer` を同梱しています。委譲すると子の入力と出力も発生します。親に返る本文が短くても、合計の使用量は増えることがあります。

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

更新時は以前にコピーした専用 TOML も新しい版と比較して変更を反映してください。`cp -n` は既存ファイルを更新しません。

モデルと推論量は Codex の設定を引き継ぎます。専用モデルを使う場合は対象の TOML のトップレベルに利用可能な `model` と `model_reasoning_effort` を指定してください。親のアクセス権限は引き継がれます。

## 使い方

Codex で対象のファイル、目的と委譲範囲を明示します。例のパスは実際の絶対パスに置き換えてください。

```text
$token-shunt:bulk-reader /abs/src/seaSlug.ts をサブエージェントに調査させ、種類ごとの crawlRadius を出典付きで報告して。

$token-shunt:code-writer /abs/src/example.ts を参照し、サブエージェントで /abs/tests/example.mjs にテストを新規生成して。親は node tests/example.mjs で検証して。
```

委譲の明示がなく、必要な入力が合計16,384バイト以内なら、元ファイルが大きくても親での部分確認を優先します。単一の識別子の調査では、まず `rg` で位置を絞り、`sed -n` は1コマンドにつき1範囲を指定してください。離れた範囲は個別に呼び出します。委譲の可否はユーザーの指示とセッションの設定に従います。フック自体がモデルを起動することはありません。

### 委譲の範囲を指定する仕組み

スキルは起動直前に次の形式でサイズを確認します。末尾のコメントを含め、単独のコマンドとして実行します。reader は入力を1〜3件、writer は参照元と出力先を各1件指定します。

```bash
wc -lc -- '/abs/file' # TOKEN_SHUNT_READER
wc -lc -- '/abs/reference' # TOKEN_SHUNT_WRITER /abs/target
```

CLI 0.179.0 では、起動メッセージがフックから読めない形式になることがあります。観測済みの形式では、このサイズ確認で宣言した絶対パスを同じセッション・ターンの次の該当起動に1回だけ使います。起動前後はツール呼び出し ID で対応付けます。専用エージェントで宣言が取れなければ起動を拒否します。平文では従来どおりメッセージのパスを検査します。組み込みの `explorer` / `worker` で非公開のメッセージを使う場合、スキルは識別用の `task_name` に `token_shunt_reader` / `token_shunt_writer` を指定します。

非公開のメッセージと宣言が同一かは確認できません。reader の報告に含まれるパスを宣言と照合します。子の実際の読み書きはサンドボックスと指示の制約を受けます。新しい CLI で運用するときは `SENDBACK_TRIAL_LOG` の `launch_matched` と `Stop` の `expected_lines` を確認してください。

## 判定と制限

- `PreToolUse` で Bash として渡されるシェル操作を調べます。既定ではファイルが350行または65,536バイトを超えると、`cat` などの全文読み取りを拒否します。明示的な1ファイルの `rg -n -m 10 pattern file` や `sed -n '1,20p' -- '/abs/file'` は位置や既知範囲の確認に使えます。複合コマンドや複雑な sed プログラムは共通の Bash 判定に戻します。
- reader の指示は既存の絶対パスを最大3件、連続する読み取りを最大6回とします。writer は入力と出力を1件ずつ指定します。起動時の検査と記録は `spawn_agent` と、CLI 0.179.0 の multi-agent v2 が通知する `collaborationspawn_agent` の両方に対応します。シェルでは親子を常に区別できないため、読み取り回数・範囲の連続性・writer の変更先は指示に依存します。差分と検証結果を必ず確認してください。
- `PostToolUse` で起動結果の `agent_id` または絶対形式の `task_name` を取得できた場合は、reader への委譲後に同じ入力を単純な `cat` で再取得する操作を制限します。標準の reader は先頭に `TOKEN_SHUNT_READER` を持つ呼び出しだけを対象にします。
- `SubagentStop` で reader の報告を、`Stop` で親の回答への根拠行の転記を確認します。親の検査には起動時と終了時のセッション・エージェントの対応、親のターン ID と報告が必要です。起動結果が `task_name` の場合、`agent_transcript_path` の先頭行（最大256 KiB）の `session_meta` で子 ID・親 ID・`agent_path` を照合します。CLI の記録形式が変わった場合や一時セッションで記録が残らない場合は照合できないことがあります。照合できない場合は親を止めません。各停止時の差し戻しは最大1回です。`TOKEN_SHUNT_SENDBACK=off` で無効にできます。
- `TOKEN_SHUNT_SESSION_BUDGET_BYTES` は既定0で無効です。正の値を設定すると、追跡対象のコマンドに対する出力が予算を超えた後の全文読み取りを制限します。計測は `tool_response` の文字列、`stdout` または `output` に基づきます。付帯情報が含まれたり、識別子や出力形式によって計測できない場合があります。課金上限ではありません。
- サイズ設定は `TOKEN_SHUNT_MIN_LINES` と `TOKEN_SHUNT_MIN_BYTES` です。任意のプログラムや MCP の読み取り、組み立てたパス、全ツールの出力を網羅しません。`TOKEN_SHUNT_HOOK_LOG` と `SENDBACK_TRIAL_LOG` は任意です。コマンド、パスや判定理由を含むため、保存先と閲覧権限を管理してください。ユーザー専用の一時状態には宣言・委譲したパスや、根拠行の照合用ハッシュを保存します。

## コスト予測を記録する（任意）

```bash
log_dir=$(mktemp -d)
export TOKEN_SHUNT_COST_LOG="$log_dir/cost.jsonl"
codex
```

既定は無効です。絶対パスを指定すると `PreToolUse` のうち `wc -lc`、`wc -cl`、`wc -c` で始まるサイズ確認ごとに1行を追記します。writer の宣言と識別できる子のイベントは除きます。`wc` を省略した調査には記録がありません。親子の識別情報がない場合やサイズ確認が複数ある場合は、同じ調査で複数行になることがあります。予測を合算しないでください。記録の有無や値は許可・拒否・委譲を変えません。`unset TOKEN_SHUNT_COST_LOG` で次回の起動から停止できます。

`direct` は親だけ、`delegated` は親子合計の初回費用の［最小、平均、最大］です。`reference=astra-standard-20261220` は GPT-6.3 Astra 標準速度での単一識別子の調査を各2回測った参考値（クレジット換算）です。現在のモデル、料金プラン、ファイルサイズ、質問内容を自動推定しません。既定では全調査に同じ初回予測を出します。実請求や信頼区間として扱わないでください。

同じ本文を後続の要求にも含める想定では、起動前に次の環境変数を設定できます。差分の単価は100万トークンあたり通常200、キャッシュ10クレジットで固定です。

| 環境変数 | 指定する整数 |
|---|---|
| `TOKEN_SHUNT_COST_RETAINED_TOKENS` | 親だけの場合に余分に残る1要求あたりの入力トークン数。0〜10,000,000 |
| `TOKEN_SHUNT_COST_REQUESTS` | 上の差分が再入力される追加要求数。0〜1,000,000 |
| `TOKEN_SHUNT_COST_CACHED_PERCENT` | 差分のキャッシュ割合。0〜100。省略時は両端を計算 |

先頭の2項目はセットで指定します。`direct_minus_delegated` は後続分を加えた「親だけ − 委譲」の範囲です。`prediction` は全域が負なら `direct_lower`、正なら `direct_higher`、ゼロを含む場合や指定不備なら `uncertain` です。設定エラーのときは差額を記録せず `reason` を付けます。

ログには時刻、予測条件と結果、取得できた各 ID のハッシュを記録します。ソース、コマンド、対象パス、ID 原文は保存しません。専用の通常ファイルを使ってください。新規作成の権限は最大 `0600`。既存ファイルの権限は変更しません。

## 確認と解除

リポジトリの `scripts/doctor-codex.py` は一時環境に ZIP を登録し、モデルを呼び出さずにフックとスキルを検出します。`--installed` は実行ディレクトリでの導入状態と信頼状態を検査します。承認操作は行いません。実際の委譲や費用は別途確認が必要です。

```bash
codex plugin remove token-shunt@token-shunt-local
codex plugin marketplace remove token-shunt-local
```

任意の TOML を追加した場合は、自分で追加したプロファイルだけを別途取り除いてください。
