# token-shunt の配布

Claude Code 版は `plugin/` の内容をまとめた `token-shunt.zip`、Codex 版はローカルマーケットプレイス形式の `token-shunt-codex.zip` です。現在はv0.1.1の開発段階で、親コンテキストへの大きな本文の持ち込みを減らすことを目的としています。トークン・料金の削減効果は未確認です。

## Codex 版

```bash
scripts/build-codex.py
scripts/build-codex.py --check
python3 -B evals/test_codex.py
scripts/doctor-codex.py
```

`codex/` のアダプター・スキル・エージェント設定に `plugin/hooks/` の共通判定を組み合わせます。版は Claude Code 側の manifest から取得します。両版で共有するファイルを変更したら両方の ZIP を更新してください。Codex CLI を使う最後のコマンドは一時的な HOME と CODEX_HOME で登録を確認し、モデルを起動しません。常用環境では [Codex の導入手順](../../codex/README.md) に従い、承認後に `scripts/doctor-codex.py --installed` で確認してください。以下の実機比較と出荷判定は Claude Code 用です。

## Claude Code 版のビルド

リポジトリのルートで実行します。

```bash
scripts/build-zip.sh
```

スクリプトは [hooks.json](../../plugin/hooks/hooks.json) に登録されたコマンド（現在は重複を除く14本）を列挙し、実行権限を付けます。`plugin/` の内容を一時ZIPにまとめ、検証成功後に `token-shunt.zip` を置き換えます。作成には `zip` または Python 3、検証には Python 3 または `zipinfo` が必要です。Python がないビルド環境では、リポジトリの形式どおり、各 `"command"` を単独の行に書いてください。

ZIP直下に [README.md](../../plugin/README.md)、`.claude-plugin/plugin.json`、`agents/`、`skills/`、`hooks/` を配置し、フックが読み込む Python モジュールも同梱します。Python と `zipinfo` の両経路で、manifest と同じルートに登録コマンドがすべて揃い、Unix 実行権限を持つことを確認します。重複エントリ、複数の manifest、Python のバイトコードやキャッシュは拒否します。展開後も実行権限が必要です。

リポジトリのルートにある `.claude-plugin/marketplace.json` はZIPに含みません。

## 一時的な読み込み

ZIPを任意の空ディレクトリに展開し、プラグインのルートを指定します。以下はリポジトリのルートで実行する例です（展開には `unzip` が必要です）。

```bash
mkdir -p /tmp/token-shunt-plugin
unzip token-shunt.zip -d /tmp/token-shunt-plugin
claude --plugin-dir /tmp/token-shunt-plugin
```

この `/tmp` の例は一時的な動作確認用です。`--plugin-dir` はセッション限定の読み込みで、同名の導入済みプラグインより優先します。セッション中はフックスクリプトを参照するため、展開先を削除しないでください。このディレクトリを参照するセッションをすべて終了した後なら削除できます。次回も同じコマンドを使う場合は、再展開するかディレクトリを残す必要があります。継続して `--plugin-dir` を使う場合は、ホーム配下などの永続ディレクトリに展開してください。

ソースから直接読み込む場合は次のとおりです。

```bash
claude --plugin-dir ./plugin
```

## 起動時の自動読み込み

リポジトリを永続的な場所に置き、そのルートから一度だけ実行します。

```bash
claude plugin marketplace add .
claude plugin install token-shunt@token-shunt --scope user
```

以後は `claude` を通常起動すると読み込まれます。起動中なら再起動してください。ユーザースコープなので、同じユーザーの全プロジェクトで利用する設定です。[公式のインストール手順](https://code.claude.com/docs/en/discover-plugins)

登録元はリポジトリのルートです。ZIPの展開先には `marketplace.json` がないため、この登録方法には使えません。マニフェストは `name`、`owner.name`、`plugins` を持ち、プラグインの参照先 `plugins[].source` は `./plugin` です。

継続利用の正本は `~/.claude/plugins/cache` にコピーされたプラグインです。リポジトリの `plugin/` を編集しても、このキャッシュは更新されません。更新の合図は `plugin.json` の `version`（現行 0.1.1）です。バンプしたうえで `claude plugin marketplace update` と `claude plugin update token-shunt@token-shunt` を実行するか、再インストールしてください。ローカルマーケットプレイスの自動更新は既定オフです。一時展開先は、それを直接参照するセッションの終了後に削除できます。登録元のリポジトリは更新用に残してください。[配布・キャッシュの仕様](https://code.claude.com/docs/en/plugin-marketplaces)

ClaudeデスクトップのCodeタブで使う場合の確認手順と制限は、[ルートREADMEの導入手順](../../README.md#claudeデスクトップで使う)を参照してください。

## 配布前の確認

```bash
evals/run.sh
python3 -m unittest discover -s evals/compare -p 'test_*.py'
python3 -B evals/compare/judge.py --selftest
SENDBACK=on evals/compare/run.sh --plan
```

上の手順はモデルを呼び出しません。`evals/run.sh` は再ビルドする前に、既存ZIPとソースの全ファイルと実行ビットの一致を確認します。配布前は以下の実機確認も必要です。費用が発生するため計画件数を先に確認してください。

```bash
scripts/doctor.sh --strict &&
  SENDBACK=on evals/compare/run.sh &&
  jq -e '.release_eligible == true' evals/compare/last-run.json
```

`--strict` は登録、モデル、両モデルでのサンプル Read を確認できないと失敗します。比較評価は製品既定で必須77実行すべての合格を確認します。対象を絞った測定や差し戻し無効の測定では出荷判定を通過しません。配布先では、更新後のキャッシュからの起動と旧版への復帰も確認してください。

`scripts/doctor.sh` はソースツリーのプローブです。`--plugin-dir "$ROOT/plugin"` と `--setting-sources ""` で隔離ロードし、ユーザースコープのキャッシュは見ません。`plugin + agent registration: confirmed` はソース側の登録確認であり、導入済みコピーの確認ではありません。ZIPの検証や診断の成功だけではリリース可能とは判断しません。[設計書](../2026-09-12-token-shunt-design.md) §26.5・§26.6に沿って、スイートA・Bの経路・品質・本文の分離と、必須の親トークン計測を確認します。費用比較は内部回帰の記録であり、欠測や費用の悪化だけでは出荷を止めません。削減効果の宣伝には実測が必要です。実機比較評価の集計では `selected_run_valid` と `release_eligible` を区別してください。

利用方法、依存コマンド、フックの制限事項は[ルートREADME](../../README.md)を参照してください。

依存不足でツールが停止した場合の復旧と無効化は、[通常READMEの手順](../../README.md#依存不足からの復旧無効化)を参照してください。jq の導入は Claude の Bash ツールではなく外部ターミナルで行います。
