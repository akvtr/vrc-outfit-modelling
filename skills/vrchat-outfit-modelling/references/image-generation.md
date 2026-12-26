# 画像生成モデルへの依頼

絵柄、生地の塗り、プリント原画、MatCapは、画像が得意なモデルに任せる。Claudeは型紙との位置合わせ、縫い線、マップ作り、Unityでの確認を受け持つ。

## 頼む相手を選ぶ
上から順に、使えるものを選ぶ。CLIがあっても画像生成が使えるとは限らないので、最初に確かめる。

| CLI | 確かめ方 | 動作確認(2026-12-26、Windows) |
|---|---|---|
| `agy`(Antigravity) | `agy --version`。画像は内蔵の `image-generator` サブエージェントが作る | 1.6.4で、画像2枚を渡した編集と新規生成に成功。出力は1024×1024のJPG |
| `codex` | 「内蔵の `image_gen` を今呼べるか」とYES/NOで聞く。`codex features list` が `true` でも、モデルに渡っていないことがある | 0.180.0では、応答した3モデルともツールなし。画像の生成は未確認 |

どちらも使えなければ、その旨をユーザーに伝え、`paint_garment.py` だけの塗りで進めるか相談する。黙って質を落とさない。

## 守ること
- 送るのは自作の衣装の画像だけにする。アバターの素体、テクスチャ、それらが写ったレンダー画像は送らない。
- 確認を省くフラグは、使う前にユーザーの許可を取る。`agy` の非対話実行(`-p`)は、画像生成に `--dangerously-skip-permissions` が要る。`--mode auto` や許可リストの指定では通らなかった。許可を得たら `--sandbox` を併用し、専用の作業フォルダで動かし、指示文に「画像の生成だけを行い、コマンドを実行せず、ほかのファイルを変更しない」と書く。
- 許可は、その作業の間だけのものとして扱う。
- 実在のブランド、ロゴ、既存キャラクターに似せる指示をしない。
- 配布する衣装に使うときは、各サービスの利用規約と、配布先のAI生成物の表示ルールをユーザーに確認してもらう。

## 手順
1. **資料を作る。** `paint_garment.py --guide` で、`X_EditTarget.png`(編集元)と `X_Guide.png`(部品を色分けした展開図)を出す。
2. **方向の違う3案を並列で頼む。** 配色と柄を大きく変える。似た案を並べても選べない。
3. **ずれを見る。** `paint_garment.py --check-art 案.jpg` で展開図の輪郭を重ねる。輪郭からはみ出した案は使わない。
4. **ユーザーに選んでもらう。** 任されているときは、アバターの髪や服の色と合うものを選び、理由を伝える。
5. **部品に分けて描き直させる。** 1回に1枚ずつ、並列で頼む。
   - 無地の生地: 選んだ案から柄を消し、シワを描き直す。`base_image` に使う。
   - プリント原画: 前と背中を別々に、平らな緑(#00FF00)の背景で描かせる。`decals` の `key` で抜く。1枚の展開図のまま拡大すると、柄がぼやける。
   - MatCap: 金属など。画像の四辺に接する球を1つ、背景は黒。
6. **組み立てる。** 縫い線、ステッチ、リブは生成画像に任せず、`paint_garment.py` で原寸に描く。色と `--maps` を出し、Unityで見る。

## 呼び出し方
`agy` は、編集元と案内図を置いたフォルダで動かす。1枚に1〜2分かかるので、並列にして制限時間を付ける。

```sh
timeout 170 agy -p "$(cat prompt.txt)" --sandbox --dangerously-skip-permissions --add-dir "$PWD" --output-format json </dev/null > result.json
```

画像は `~/.gemini/antigravity-cli/brain/<conversation_id>/` に入る。`result.json` の `conversation_id` で探し、最新のものを作業フォルダへコピーする。

`codex` は画像を `-i` で渡し、指示文は標準入力から渡す。既定のモデルが使えないときは、設定を変えずに `-m` で指定する。

```sh
codex exec -s workspace-write --skip-git-repo-check -i X_EditTarget.png -i X_Guide.png - < prompt.txt
```

## 指示文のひな形
英語で書く。固定の条件と絵柄の指示を分け、固定の条件は全案で同じにする。

```text
Use the image-generator subagent once to EDIT an image, then stop. Only generate the image:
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
