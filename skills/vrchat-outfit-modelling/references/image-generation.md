# 画像生成モデルへの依頼

段階0では衣装全体のデザイン画を作る。段階4では決まったデザインをもとに生地、プリント原画、MatCapを作る。デザイン画をそのままUVに貼ると、遠近や光まで焼き込まれる。

## 頼む相手を選ぶ
両段階ともCodexを先に試す。最初の1案を動作確認に使い、画像が実際に保存され、開けることを確かめる。CLIの有無やツールの自己申告だけで判断しない。

| CLI | 確かめ方 | 動作確認(2026-12-26、Windows) |
|---|---|---|
| `codex` | `codex --version` の後、下の例で1枚生成 | `gpt-6.1-sol` で柄の原画4枚を生成。新規生成の実績で、UVの位置を保つ編集は未確認 |
| `agy`(Antigravity) | `agy --version`。画像は内蔵の `image-generator` サブエージェントが作る | 1.6.4で、画像2枚を渡した編集と新規生成に成功。出力は1024×1024のJPG |

Codexで失敗したらモデルの利用可否、認証、利用上限、出力先を確認する。別のサービスへ送る前に切り替えの希望と必要な許可を確認する。どちらも使えなければ、段階0では候補画像の提供か生成の再試行を相談して選択を待つ。段階4では手持ち原画や `paint_garment.py` のみで進めるか相談する。

## 守ること
- 送るのは自作の衣装の画像だけにする。アバターの素体、テクスチャ、それらが写ったレンダー画像は送らない。
- 確認を省くフラグは、使う前にユーザーの許可を取る。`agy` の非対話実行(`-p`)は、画像生成に `--dangerously-skip-permissions` が要る。`--mode auto` や許可リストの指定では通らなかった。許可を得たら `--sandbox` を併用し、専用の作業フォルダで動かし、指示文に「画像の生成だけを行い、コマンドを実行せず、ほかのファイルを変更しない」と書く。
- 許可は、その作業の間だけのものとして扱う。
- 実在のブランド、ロゴ、既存キャラクターに似せる指示をしない。
- 配布する衣装に使うときは、各サービスの利用規約と、配布先のAI生成物の表示ルールをユーザーに確認してもらう。

## 段階0でデザインを比較する

展開図はまだ作らない。1案につき1枚、全案で同じ縮尺、視点、背景、照明にする。正面と背面で留め具や重なりがつながり、袖や裾が切れていないか見る。不整合は提示前に描き直す。案ごとに別フォルダへ画像と指示文を保存する。

```text
Generate one original garment concept sheet using image generation only. Do not run commands or read other files.
Show the same complete outfit from the front and back, side by side, on invisible forms.
Neutral background, consistent scale, arms slightly out, clear seams, no text or logos.
Shared constraints: <garment, occasion, style, palette, decoration level>.
This variant: <silhouette, layering, fabric, fastenings, placement of focal details>.
```

## 段階4でテクスチャを作る
1. **資料を作る。** `paint_garment.py --guide` で、`X_EditTarget.png`(編集元)と `X_Guide.png`(部品を色分けした展開図)を出す。
2. **選択した案を展開図に合わせる。** 未確定の柄に限り、配置や密度を変えた候補を作る。
3. **ずれを見る。** `paint_garment.py --check-art 案.jpg` で展開図の輪郭を重ねる。輪郭からはみ出した案は使わない。
4. **未確定の柄を選ぶ。** 選択済みの配色やモチーフを変更したい場合は、差分を示してユーザーの確認を取る。
5. **部品に分けて描き直させる。** 1回に1枚ずつ、並列で頼む。
   - 無地の生地: 選んだ案から柄を消し、シワを描き直す。`base_image` に使う。
   - プリント原画: 前と背中を別々に、平らな緑(#00FF00)の背景で描かせる。`decals` の `key` で抜く。1枚の展開図のまま拡大すると、柄がぼやける。
   - MatCap: 金属など。画像の四辺に接する球を1つ、背景は黒。
6. **組み立てる。** 縫い線、ステッチ、リブは生成画像に任せず、`paint_garment.py` で原寸に描く。色と `--maps` を出し、Unityで見る。

## 呼び出し方
### Codex（優先）

専用フォルダで実行する。以下はBashの例。モデル名は検証時の例で、利用できる画像生成対応モデルを指定する。新規生成とUV編集のどちらかを実行する。

```sh
# New concept or motif
codex exec -m gpt-6.1-sol -s workspace-write --skip-git-repo-check --json - < prompt.txt > result.jsonl
# UV editing only
codex exec -m gpt-6.1-sol -s workspace-write --skip-git-repo-check --json -i X_EditTarget.png -i X_Guide.png - < prompt.txt > result.jsonl
```

応答の保存先を確認する。検証時は `result.jsonl` の `thread.started` の `thread_id` に対応する `~/.codex/generated_images/<thread_id>/` に保存された。並列実行では他の案の画像を拾わないよう、各実行のIDで照合する。

### Antigravity（代替）

`agy` は、編集元と案内図を置いたフォルダで動かす。1枚に1〜2分かかるので、並列にして制限時間を付ける。

```sh
timeout 170 agy -p "$(cat prompt.txt)" --sandbox --dangerously-skip-permissions --add-dir "$PWD" --output-format json </dev/null > result.json
```

画像は `~/.gemini/antigravity-cli/brain/<conversation_id>/` に入る。`result.json` の `conversation_id` で探し、最新のものを作業フォルダへコピーする。

## UV編集用の指示文のひな形
英語で書く。固定の条件と絵柄の指示を分け、固定の条件は全案で同じにする。

```text
Use the image generation tool once to EDIT an image, then stop. Only generate the image:
do not run commands, do not modify or read any other files.
Input image 1 (edit target): X_EditTarget.png - UV texture of an anime-style VRChat <garment> (lilToon).
Input image 2 (layout guide): X_Guide.png - <color> = FRONT, <color> = BACK, <color> = collar, dark gray = unused.
Largest square output available, 1:1.
HARD RULES: keep every UV island at exactly the same position, size, outline and orientation as image 1;
flat 2D layout; dark gray background; no perspective, mannequin, labels, real logos or readable text.
PAINT QUALITY: hand painted by a professional anime 3D texture artist; crisp cel shadows with one soft edge;
hue-shifted shadows; tapering folds; subtle fabric grain; bold and dense, never flat or washed out.
ART DIRECTION: <base color, gradient, large front motif, back motif, trim colors>
Reply with the absolute path of the saved image.
```

- 「かわいく」のような曖昧な言葉でなく、地の色、主役の柄、差し色、柄の大きさを書く。
- プリントは「枠の90%を占める」と大きさを指定する。小さい柄は、着せると見えない。
- 緑を抜く原画には「絵の中に緑を使わない、影や光彩を付けない」と書く。
