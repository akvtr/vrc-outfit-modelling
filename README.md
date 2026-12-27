# vrc-outfit-modelling

VRChatアバター用の衣装をBlenderで作り、Unityで着用確認するまでを進めるClaude Code Skillです。形の承認、貫通の測定、書き出しの照合など、段階ごとに次へ進む条件を決めています。

## できること

| 段階 | 内容 |
|---|---|
| 0. デザイン | デザインが未確定なら資料を調べて候補を提示する。確定済みなら資料を記録して段階1へ進む |
| 1. 準備 | アバターを実測し、作業用の`.blend`を作る |
| 2. シルエット | 大まかな形を作り、4方向の画像で承認を取る |
| 3. 造形 | [縫い合わせと面の流れ](skills/vrchat-outfit-modelling/references/topology.md)を設計し、境界と変形面を色分けして検査する。UVと三角形数も確認する |
| 4. シワと質感 | [素材設計](skills/vrchat-outfit-modelling/references/materials.md)に合わせてシワ・布目・光沢を作り、[lilToonの質感](skills/vrchat-outfit-modelling/references/liltoon.md)を距離や照明を変えて比較する |
| 5. ウェイト | 素体からウェイトと体型用Shape Keysを写し、揺れる部分は衣装専用ボーンに配分する |
| 6. 変形確認 | 基本7姿勢と衣装に応じた追加姿勢、体型変更で貫通を測る。素体全体や隣接層との面交差も調べる。垂れる袖などは分けて集計する |
| 7. 書き出し | FBXを書き出し、再importして照合する。ポリゴン数を必ず報告する |
| 8. Unity | 必要な依頼で、保存済みPrefabの体型追従・着脱・質感と対象環境別のSDK検証結果を確認する |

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
- [YabusameR/vrchat-skills](https://github.com/YabusameR/vrchat-skills)の`vrchat-avatar-blender-guide`と`blender-mcp-workflow-safety`（ガイドと検査ツールを同梱。[ライセンス表記](skills/vrchat-outfit-modelling/THIRD_PARTY_NOTICES.md)を参照）
- [uv](https://docs.astral.sh/uv/)(テクスチャを描くスクリプトが、必要なPythonライブラリを自動で用意します)
- 新規デザインと原画の画像生成にはCodexを優先し、代替にAntigravityの `agy` を使えます。[生成例と画像を用意できない場合の進め方](skills/vrchat-outfit-modelling/references/image-generation.md)を参照してください。
- 対象アバターのデータ(このリポジトリには含みません)

Blender MCPは必須ではありません。スクリプトはバックグラウンドのBlenderで動きます(テクスチャを描く`paint_garment.py`だけは`uv run`)。

## インストール

PowerShellで、このリポジトリのルートから実行します。更新するときも同じです。

```powershell
.\install.ps1
```

`skills/vrchat-outfit-modelling/` の内容を新しいインストール先に配置します。更新時は以前のフォルダを `~/.claude/skill-backups/` に退避し、旧版にだけあったファイルが読み込まれないようにします。別途用意した補助ツールを再利用するときは、退避先から衣装ごとの作業フォルダへ取り出します。

## 使い方

Claude Codeに、アバターと作りたい服、必要な成果物、対象環境(PCのみかQuest / Androidも含むか)を伝えます。相談や手順の確認は手元の資料で進めます。Blenderは計測・造形・FBX書き出しなどで処理が必要なとき、Unityは着せ付けやそこでしか判定できない確認が依頼に含まれるときに使います。[UnityとVRChatの確認手順](skills/vrchat-outfit-modelling/references/unity-verification.md)

> PlumにタイトなTシャツを作って

スクリプトは単体でも使えます。引数は各ファイルの先頭に書いてあります。

```powershell
blender -b shirt.blend --factory-startup --python-exit-code 1 --python skills\vrchat-outfit-modelling\scripts\check_mesh.py -- --garment Shirt
```

## 構成

```
skills/vrchat-outfit-modelling/
├── SKILL.md      # 制作手順
├── THIRD_PARTY_NOTICES.md  # 同梱資料のライセンス
├── references/   # 面の割り方、UV、画像生成、揺れもの、UnityとVRChatでの着用確認
├── avatars/      # アバターごとの実測値とひな形
└── scripts/      # 計測、シワ、テクスチャ、ウェイト転送、確認、書き出し
```

## 利用規約について

`.blend`と`.fbx`は、購入したアバターの素体を含むことがあるためGitの対象外です。衣装を配布するときは、アバターの規約を必ず原文で確認してください。

## ライセンス

[MIT License](LICENSE)です。対象はこのリポジトリの内容だけで、アバターのモデルデータには及びません。
