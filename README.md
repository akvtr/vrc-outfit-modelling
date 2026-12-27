# vrc-outfit-modelling

VRChatアバター用の衣装をBlenderで作り、Unityで着用確認するまでを進めるClaude Code Skillです。形の承認、貫通の測定、書き出しの照合など、段階ごとに次へ進む条件を決めています。

## できること

| 段階 | 内容 |
|---|---|
| 0. デザイン | 参考資料を検索して原則3案の画像を提示し、ユーザーの選択か再生成を待つ |
| 1. 準備 | アバターを実測し、作業用の`.blend`を作る |
| 2. シルエット | 採寸してゆとりを決め、構図を固定した4方向の画像で承認を取る |
| 3-A. 見本 | 型紙、Cloth、スカルプトを使い分け、粘土色と腕下げの画像で造形の承認を取る |
| 3-B. 面の張り直し | 見本との表面距離と輪郭を比べ、トポロジー、UV、全パーツの三角形数を確認する |
| 4. 質感 | 見本からBakeした法線と縫い目などの凹凸を合成し、色画像とlilToon用マップを作る |
| 5. ウェイト | 素体からウェイトと体型用Shape Keysを写し、揺れる部分は衣装専用ボーンに配分する |
| 6. 変形確認 | 通常体型と各体型キーで7姿勢を測り、素体や指定した重ね着パーツとの交差候補を調べる |
| 7. 書き出し | FBXを書き出し、再importして照合する。ポリゴン数を必ず報告する |
| 8. Unity | Modular Avatarのビルド後に独自ボーンを照合し、揺れものは設定済みPrefabをPlay Modeで撮影する |

[採寸と布の造形](skills/vrchat-outfit-modelling/references/garment-form.md)、[UVとBake](skills/vrchat-outfit-modelling/references/finish.md)、[揺れる衣装の設定](skills/vrchat-outfit-modelling/references/dynamics.md)を工程ごとに参照します。型紙作成、Cloth、リトポロジー、Bake、独自ボーンの設定は衣装ごとに行います。表面距離と交差の検査は近似を含むため、画像も確認します。

## 対応アバター

| アバター | 対応ファイル | 試作 |
|---|---|---|
| プラム -Plum- | [plum.md](skills/vrchat-outfit-modelling/avatars/plum.md) | Tシャツで段階1〜8、振袖で揺れものの確認を試行。振袖は深いしゃがみと尻尾に貫通が残る |

ほかのアバターは、[_template.md](skills/vrchat-outfit-modelling/avatars/_template.md)を写して実測値を埋めると追加できます。

## 必要なもの

動作を確認した環境です。

- Windows 11
- Blender 5.3.1
- Unity 2022.3.22f1、VRChat SDK Avatars 3.10.5
- Modular Avatar 1.18.7、lilToon 2.3.4
- [YabusameR/vrchat-skills](https://github.com/YabusameR/vrchat-skills)の`vrchat-avatar-blender-guide`と`blender-mcp-workflow-safety`(Skillから参照します)
- [uv](https://docs.astral.sh/uv/)(テクスチャを描くスクリプトが、必要なPythonライブラリを自動で用意します)
- 新規デザインと原画の画像生成にはCodexを優先し、代替にAntigravityの `agy` を使えます。[生成例と画像を用意できない場合の進め方](skills/vrchat-outfit-modelling/references/image-generation.md)を参照してください。
- 対象アバターのデータ(このリポジトリには含みません)

Blender MCPは必須ではありません。スクリプトはバックグラウンドのBlenderで動きます(テクスチャを描く`paint_garment.py`だけは`uv run`)。

## インストール

PowerShellで、このリポジトリのルートから実行します。更新するときも同じです。

```powershell
Copy-Item -Recurse -Force skills\vrchat-outfit-modelling "$HOME\.claude\skills\"
```

## 使い方

Claude Codeに、アバターと作りたい服を伝えます。

> PlumにタイトなTシャツを作って

スクリプトは単体でも使えます。引数は各ファイルの先頭に書いてあります。

```powershell
blender -b shirt.blend --factory-startup --python-exit-code 1 --python skills\vrchat-outfit-modelling\scripts\check_mesh.py -- --garment Shirt
```

## 構成

```
skills/vrchat-outfit-modelling/
├── SKILL.md      # 制作手順
├── references/   # 面の割り方、画像生成、揺れものの設定と検証
├── avatars/      # アバターごとの実測値とひな形
└── scripts/      # 計測、シワ、テクスチャ、ウェイト転送、確認、書き出し
```

## 利用規約について

`.blend`と`.fbx`は、購入したアバターの素体を含むことがあるためGitの対象外です。衣装を配布するときは、アバターの規約を必ず原文で確認してください。

## ライセンス

[MIT License](LICENSE)です。対象はこのリポジトリの内容だけで、アバターのモデルデータには及びません。
