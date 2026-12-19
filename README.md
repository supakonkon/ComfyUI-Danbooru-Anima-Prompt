# ComfyUI Danbooru Anima Prompt

[![CI](https://github.com/supakonkon/ComfyUI-Danbooru-Anima-Prompt/actions/workflows/history-ci.yml/badge.svg?branch=feature%2Fintegrated-modal-runtime)](https://github.com/supakonkon/ComfyUI-Danbooru-Anima-Prompt/actions/workflows/history-ci.yml?query=branch%3Afeature%2Fintegrated-modal-runtime)


[English](README.en.md) · [中国語原文](README.zh.md)

Animaなどのアニメ画像モデル向けに、Booruのタグから構図やプロンプトを組み立てるComfyUI拡張です。このforkはプロンプト生成に必要な機能を中心に、サーバー運用時の攻撃面を縮小しています。

## 主なノード

| ノード | 用途 |
| --- | --- |
| Random Prompt | ポーズ、表情、背景、照明、撮影距離などをカテゴリ別にランダム生成。各カテゴリだけの再生成や結果の固定が可能 |
| Danbooru Browser | 投稿画像・タグを検索し、画像とカテゴリ別タグを出力 |
| Gelbooru Browser | Gelbooruの画像・タグ検索 |
| Tag Classifier | タグを人物、絵師、身体、衣装、ポーズ、表情、背景等に分類 |
| Prompt Combiner | 分類済みタグをモデル向けの順序・書式に整形 |
| Prompt Composer / Text | プロンプト編集・連結・重複除去 |

### Random Prompt

![Random Prompt](docs/ui/random.png)

キャラクターと画風を参照画像で固定している場合、衣装・アクセサリーを無効にし、ポーズ・表情・背景・ライティング・構図（Visual）を有効にすると構図を変えやすくなります。「Gelbooruベース」では投稿に含まれるタグの組み合わせを利用します。出力はSTRINGです。

### Danbooru Browser

![Danbooru Browser](docs/ui/db.png)

画像を検索して選択します。タグは投稿APIの全タグ・カテゴリ別タグを照合し、分類にはAPIのカテゴリ情報を優先します。保存された選択情報や画像キャッシュをタグの正本にせず、取得不能時は保存済みHistoryを明示的に再利用するかエラーにします。既存の出力ブラックリスト・融合カテゴリ条件は維持します。General TagsをTag Classifierへ接続し、Pose、Expression、Background、Otherを必要に応じてPromptへ合成します。元画像のキャラクターや衣装を継承する必要はありません。画像の直接出力は必要な場合だけ接続します。

## 参照プリセット

Chara／Style Preset Switchは新規ノードでは番号付き入力1枠から開始します。最後の番号付き入力を接続すると次の空き入力が1枠自動追加されます（追加ボタン・固定枠数なし）。保存済みWorkflowでは接続済み・選択中の入力名と接続・選択値を維持し、不要な未接続枠を整理して、保持した最大番号の後ろに空き入力を1つ残します（旧64枠の増殖も復旧対象）。初期枠数への切り戻しや接続の再番号付けは行いません。接続したReference Setのタイトルが選択肢に反映され、Node定義の再読込後も選択肢は実際の入力に従います。既存のWild／Danbooru Direct／指定なし、Style2、選択中の参照のみを評価するLazy動作は維持します。Chara SnapRefsのA/B切替は明示的な2girls（2 girls／2_girls）タグのみで行い、ほかの人数タグではAの2枚を使います。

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

ComfyUIを日本語に設定すると、操作画面・設定・説明を日本語で表示します。Danbooru BrowserやRandom Promptなど、英語のまま認識しやすい名前は維持し、タグ分類・プロンプト結合・テキスト連結など、日本語の方が機能を直感的に理解できる名称は日本語にしています。Artist Pickerは「Artist選択」、説明では「絵師」と表記します。レーティングのExplicitは「NSFW (Explicit)」と表示し、検索上の区分は変更しません。

生成用タグ、プロンプト、内部キー、保存される選択値は変更しません。補助画面には未翻訳箇所があります。タグ辞書自体の日本語検索は対象外です。

## SPC 1.0.1+spc.1

- 衣装の状態・動作：既存分類を補正（94件）。ユーザー定義の分類・パターンを優先します。
- Danbooruの出力タグから `censored` を除外します。既存のブラックリストも維持します。
- 出力プロンプトビューアーの残存ボタンとHTMLを無効化しました。
- 日本語タグ表示：Danbooru由来の公開辞書をローカル収録（114,820件）。[出典・ライセンス](docs/tag-labels-ja-NOTICE.md)。日本語辞書にないタグは英語のまま表示します。生成用タグは変更しません。

### Default tag mapping data sync

The canonical `py/default_tag_mappings.json` on the fork's `main` branch is checked on demand, at most once per minute, with conditional HTTP requests. Changes apply when tags are next classified, independently of code updates or Modal deployment. The last valid remote dictionary remains active on a fetch/schema failure; the installed file is the fallback after a fresh start. No tracked file is overwritten. Set `ANIMA_DEFAULT_TAG_MAPPINGS_SYNC=0` to use the installed local dictionary only. GitHub edits still require a commit.

The running ComfyUI's `/danbooru_anima/default_mapping_status` reports the effective source, GitHub blob SHA, entry count, sync errors, and the number of dictionary entries overridden by local mappings/patterns. The source may be the last valid remote dictionary while a refresh has failed.
