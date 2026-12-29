# vrc-outfit-modelling

VRChatアバター用衣装および汎用3Dモデル（リグ付き衣装・小物・ハードサーフェス・プロップ）をBlenderで制作・検証し、Unityで着用・動作確認するまでを一貫して進める Claude Code Skill です。段階ごとの品質ゲート（Hard Fail / Soft Warn）、数値検査と視覚検査の両立、T/Aポーズや多様なボーン命名への対応、Animator・Constraint・PhysBoneの複雑なバグ切り分けまで1つのSkillへ統合しています。

## できること

| 段階 | 内容 |
|---|---|
| 0. デザイン | 未確定なら資料調査＋候補生成で選択を取る。確定済みなら採用資料と着脱単位を記録して段階1へ |
| 1. 基準と実測 | [対象プロファイル](skills/vrchat-outfit-modelling/references/target-profiles.md)（PC/Mobile/VRM/PBR/静的）と予算を決め、`measure_avatar.py` で実測＋ `rig.json`（軸・T/Aポーズ・ボーン対応）を出力 |
| 2. シルエット | [採寸から見本造形](skills/vrchat-outfit-modelling/references/garment-form.md)に沿って大まかな形を作り、固定構図4方向で承認を取る |
| 3-A. 見本造形 | ワールド1mスケールの多層Cloth（`simulate_cloth.py`）・スカルプト・ハードサーフェス面取りで見本を承認 |
| 3-B. トポロジー・UV | [トポロジー設計](skills/vrchat-outfit-modelling/references/topology.md)と[UVワークフロー](skills/vrchat-outfit-modelling/references/uv-workflow.md)に沿って面を張り、`check_mesh.py --strict`・`compare_shape.py`・`diagnose_topology.py`・表裏撮影で検証 |
| 4. ベイクと質感 | `bake_maps.py`（OpenGL/DirectX Normal・AO・Curvature）と `paint_garment.py`（セル調＆PBRマップ）で[素材設計](skills/vrchat-outfit-modelling/references/materials.md)を再現し、[lilToonとモバイル質感](skills/vrchat-outfit-modelling/references/liltoon.md)で比較 |
| 5. ウェイト・体型 | [ウェイト設計](skills/vrchat-outfit-modelling/references/weight-painting.md)に沿って `skin_garment.py`（Robust Weight Transfer・裏地同期・剛体化・プロキシ転送・ミラー対称化）でウェイト＆多層Shape Keysを転送し、4ボーン・LBS（`Preserve Volume` OFF）・対称性・ヒートマップ可視化で検査 |
| 6. 変形・バグ解析 | `check_poses.py` でT/Aポーズ・VRChat/FBT姿勢（胸前交差・胸揺れ・あぐら・ねじれ・開脚等）・複合/中間体型・層間貫通・面交差を測り、`check_openings.py` で襟や袖口から中が透ける隙間を探し、[3Dバグ解析プレイブック](skills/vrchat-outfit-modelling/references/rig-animator-constraints.md)で原因を切り分ける |
| 7. FBX書き出し | `export_garment.py` でクリーンセッションから書き出し（非Deform整理・任意三角化・静的プロップ対応）、再import照合とポリゴン数報告を実施 |
| 8. Unity検証 | 必要な依頼で、`OutfitCheck.cs` と[Unity着用確認](skills/vrchat-outfit-modelling/references/unity-verification.md)によりPrefabの体型追従・着脱・Animator（Write Defaults/競合/EX 256bit）・Constraint循環・PhysBone発振・SDKランクを確認 |

揺れる衣装や補助ボーンは [dynamics.md](skills/vrchat-outfit-modelling/references/dynamics.md) を参照してください。

## 対応アバター

| アバター | 対応ファイル | 試作 |
|---|---|---|
| プラム -Plum- | [plum.md](skills/vrchat-outfit-modelling/avatars/plum.md) | Tシャツで段階1〜8、振袖で揺れものの確認を試行。振袖は深いしゃがみと尻尾に貫通が残る |

ほかのアバターは `measure_avatar.py --rig-profile-out config/rig.json` と [_template.md](skills/vrchat-outfit-modelling/avatars/_template.md) で実測値とボーン対応をそのまま追加できます。

## 必要なもの

- OS: Windows 11（PowerShell）/ macOS・Linux（Bash）
- Blender 4.3〜5.x（動作確認：Blender 4.5 / 5.3.1）
- Unity 2022.3.22f1、VRChat SDK Avatars 3.10.5、Modular Avatar、lilToon（Unity検証・PC VRChat衣装時）
- [uv](https://docs.astral.sh/uv/)（`paint_garment.py` のPython依存 `numpy`, `scipy`, `pillow>=10.1` を自動解決）
- 外部MITスキルのガイドと検査ツールを本Skillへ統合済み（[THIRD_PARTY_NOTICES.md](skills/vrchat-outfit-modelling/THIRD_PARTY_NOTICES.md)）
- 対象アバターデータ（このリポジトリには含みません）

## インストール

### Windows (PowerShell)
```powershell
.\install.ps1
```

### macOS / Linux (Bash)
```bash
./install.sh
```

`skills/vrchat-outfit-modelling/` を `~/.claude/skills/vrchat-outfit-modelling/` へ配置します。更新時は旧版を `~/.claude/skill-backups/` へ安全に退避します。

## 使い方と回帰テスト

Claude Codeに、対象アバター（または3Dモデル種別）、作りたいもの、対象環境（PC / Quest・Android / VRM / PBR）を伝えます。

> PlumにタイトなTシャツを作って

制作データは案件ごとに `work/<project>/` にまとめます。納品物は `deliverables/`、確認画像と検査結果は `checks/`、実行ログは `logs/` に分けます。詳細は [Skillの出力先ルール](skills/vrchat-outfit-modelling/SKILL.md#出力先の固定全工程共通) を参照してください。

スクリプト単体実行の例（引数は各ファイル先頭を参照）：

```powershell
blender -b work/outfit/blend/03B_game.blend --factory-startup --disable-autoexec --python-exit-code 1 `
    --python skills\vrchat-outfit-modelling\scripts\check_mesh.py -- --garment Shirt --strict
```

購入アバターを一切使わない合成フィクスチャでの全スクリプト自動回帰テスト：

```powershell
python tests\run_tests.py
```

## 構成

```
skills/vrchat-outfit-modelling/
├── SKILL.md                  # 制作手順・品質ゲート・再実行マトリクス
├── THIRD_PARTY_NOTICES.md    # 統合したMIT資料のライセンス表記
├── references/               # プロファイル、上限、安全作業、造形、トポロジー、UV、素材、質感、揺れ、3Dバグ解析、Unity検証、画像生成
├── avatars/                  # アバター別実測値とひな形
└── scripts/                  # 実測、検査、Cloth、ベイク、描画、スキニング、ポーズ、書き出し、Unityバッチ
tests/
└── run_tests.py              # 合成モデルによる全スクリプト自動回帰テスト
```

## 利用規約・ライセンス

`.blend` と `.fbx` は購入素体を含む恐れがあるためGit対象外です。配布前にアバター原文規約を確認してください。リポジトリ本体のライセンスは [MIT License](LICENSE) です。
