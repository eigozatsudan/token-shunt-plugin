# Token Shunt

Token Shunt delegates large file reads and repetitive code generation to Claude Code subagents. It aims to keep file bodies out of the main conversation. Review generated files and verify the results before use. Delegation can increase total token usage and cost.

## セッション限定で試す

Bash 4 以降、`jq`、Python 3.7 以降（`fcntl` が必要）を利用できる Unix 環境と、Haiku または Sonnet を利用できる Claude Code が必要です。Spotify の `shunt@portal` と併用しないでください。

展開時に `hooks/` 内の実行権限を保持してください。作業対象のディレクトリで次を実行します。パスはこの README があるディレクトリに置き換えます。

```bash
claude --plugin-dir /absolute/path/to/token-shunt
```

起動したセッション内で、調べたいファイルの絶対パスと質問を指定します。

```text
/token-shunt:bulk-reader --worker-model auto /abs/a.rb /abs/b.rb --question "設定値と定義元を確認"
```

`status: partial` の場合は未確認の範囲と `stop_reason` を確認してください。`code-writer` はファイルを変更できます。書き込み先をフックで強制していないため、検証用のコピーで実行し、差分とテスト結果を確認してください。

この方法での読み込みはセッション終了時に解除されます。終了するまでは展開したディレクトリを移動・削除しないでください。
