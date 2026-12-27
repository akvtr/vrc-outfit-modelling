# vrc-outfit-modelling

VRChatアバター用の衣装をBlenderで作り、Unityで着用確認するまでを進めるClaude Code Skillです。形の承認、貫通の測定、書き出しの照合など、段階ごとに次へ進む条件を決めています。

## できること

| 段階 | 内容 |
|---|---|
| 0. デザイン | 参考資料を検索して原則3案の画像を提示し、ユーザーの選択か再生成を待つ |
| 1. 準備 | アバターを実測し、作業用の`.blend`を作る |
| 2. シルエット | 大まかな形を作り、4方向の画像で承認を取る |
| 3. 造形 | 厚み、ディテール、UV。人の作る衣装にならって面を割り、トポロジーとポリゴン数を判定する |
| 4. シワと質感 | シワを設計し、形と描き影に反映する。絵柄は画像生成モデルに描かせ、lilToonのMaterialを組む |
| 5. ウェイト | 素体からウェイトと体型用Shape Keysを写し、揺れる部分は衣装専用ボーンに配分する |
| 6. 変形確認 | 7種のポーズと体型変更で貫通を測る。垂れる袖などは分けて集計する |
| 7. 書き出し | FBXを書き出し、再importして照合する。ポリゴン数を必ず報告する |
| 8. Unity | Modular Avatarのビルド後に独自ボーンを照合し、揺れものは設定済みPrefabをPlay Modeで撮影する |

フリルや肩・脇のウェイトは手直しが前提です。揺れる衣装では[ボーンとPhysBoneの設定手順](skills/vrchat-outfit-modelling/references/dynamics.md)を参照してください。ボーンの作成とPhysBoneの設定は衣装ごとに行います。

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
- [uv](https://docs.astral.sh/uv/)(テクスチャを描くスクリプトが、必要なPythonライブラリを自動で用意します)
- 新規デザインと原画の画像生成にはCodexを優先し、代替にAntigravityの `agy` を使えます。[生成例と画像を用意できない場合の進め方](skills/vrchat-outfit-modelling/references/image-generation.md)を参照してください。
- 対象アバターのデータ(このリポジトリには含みません)

Blender MCPは必須ではありません。スクリプトはバックグラウンドのBlenderで動きます(テクスチャを描く`paint_garment.py`だけは`uv run`)。アバター検査・上限基準とBlender安全作業ガイドは`skills/vrchat-outfit-modelling/`内に同梱しているため、外部Skillの追加インストールは不要です。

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
├── SKILL.md                 # 制作手順
├── THIRD_PARTY_NOTICES.md   # 同梱ファイルのライセンス表記
├── references/              # 面の割り方、画像生成、揺れもの、アバター制作・上限、Blender安全作業
├── avatars/                 # アバターごとの実測値とひな形
└── scripts/                 # 計測、全体検査、シワ、テクスチャ、ウェイト転送、確認、書き出し
```

## 利用規約について

`.blend`と`.fbx`は、購入したアバターの素体を含むことがあるためGitの対象外です。衣装を配布するときは、アバターの規約を必ず原文で確認してください。

## ライセンス

[MIT License](LICENSE)です。対象はこのリポジトリの内容だけで、アバターのモデルデータには及びません。

同梱している `references/vrchat-avatar-blender-guide.md`、`references/limits.md`、`references/blender-mcp-workflow-safety.md`、`scripts/inspect_avatar.py` は、[YabusameR/vrchat-skills](https://github.com/YabusameR/vrchat-skills)(MIT License)の `vrchat-avatar-blender-guide` と `blender-mcp-workflow-safety` を組み込んだものです。著作権表示とライセンス全文は[THIRD_PARTY_NOTICES.md](skills/vrchat-outfit-modelling/THIRD_PARTY_NOTICES.md)に記載しています。
