# ComfyUI Danbooru Anima Prompt

[English](README.en.md) · [原版中文說明](README.zh.md)

Animaなどのアニメ画像モデル向けに、Booruのタグから構図やプロンプトを調達するComfyUI拡張です。このforkはプロンプト生成に必要な機能を中心に、サーバー運用時の攻撃面を縮小しています。

## 主なノード

| ノード | 用途 |
| --- | --- |
| Random Prompt | ポーズ、表情、背景、照明、撮影距離などをカテゴリ別に抽選。カテゴリの固定・再抽選が可能 |
| Danbooru Browser | 投稿画像・タグを検索し、画像とカテゴリ別タグを出力 |
| Gelbooru Browser | Gelbooruの画像・タグ検索 |
| Tag Classifier | タグを人物、画師、身体、衣装、ポーズ、表情、背景等に分類 |
| Prompt Combiner | 分類済みタグをモデル向けの順序・書式に整形 |
| Prompt Composer / Text | プロンプト編集・連結・重複除去 |

### Random Prompt

![Random Prompt](docs/ui/random.png)

キャラクターと画風を参照画像で固定している場合、衣装・アクセサリーを無効にし、ポーズ・表情・背景・照明・Visualを有効にすると構図を変えやすくなります。Context Randomは投稿由来のタグの組み合わせを利用します。出力はSTRINGです。

### Danbooru Browser

![Danbooru Browser](docs/ui/db.png)

画像を検索して選択します。General TagsをTag Classifierへ接続し、Pose、Expression、Background、Otherを必要に応じてPromptへ合成します。元画像のキャラクターや衣装を継承する必要はありません。画像の直接出力は必要な場合だけ接続します。

## 導入

ComfyUIのcustom_nodes内でこのforkを取得し、**ComfyUIが使用するPython環境**で requirements.txt の依存関係を導入して再起動します。既存のフォルダ名とノード型は維持しています。既にupstream版がある場合は同一フォルダに切り替え、二重に読み込ませないでください。

## セキュリティ変更

- Output Prompt Viewer、関連画像管理・サムネイルAPIを無効化。
- ZIP復元APIを無効化（バックアップは維持）。
- 外部クラウド翻訳・LLMモデル一覧、クラウド曖昧検索を無効化。ローカル辞書・タグ分類は維持。
- Booru / AnimaDex画像取得のHTTPSドメイン制限、リダイレクト禁止、画像プロキシでラスタ形式の検査を追加。
- Hugging Faceの trust_remote_code を無効化。
- 設定取得APIのキーをマスクし、設定保存を制限された一時ファイルからの置換に変更。
- TLS検証を無効にする診断APIを削除。

これは特定の攻撃面を縮小する修正であり、完全なセキュリティ監査や第三者コードの隔離を保証しません。ComfyUIは信頼された利用者に限定し、認証情報を含むローカル設定をGitやクラウド同期対象に入れないでください。

## ライセンス・出典

GNU GPL v3.0。原著者: [Zove-try](https://github.com/Zove-try/ComfyUI-Danbooru-Anima-Prompt)。元の文書・第三者データの出典およびライセンス上の留保は [README.zh.md](README.zh.md) を参照してください。

## 表示言語

ComfyUIの言語設定が日本語の場合、ノード名・入出力名および主要な検索・抽選・設定UIを日本語で表示します。未翻訳の補助画面は英語または原文のままです。モデル用タグ・プロンプト、既存ワークフローの内部キーや選択値は変更しません。タグ辞書の日本語検索は対象外です。
