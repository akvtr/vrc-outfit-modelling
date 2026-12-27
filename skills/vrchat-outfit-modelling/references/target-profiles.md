# 対象プロファイル・モデル種別ガイド

> 一部内容は [YabusameR/vrchat-skills](https://github.com/YabusameR/vrchat-skills) `vrchat-avatar-blender-guide`（MIT License、詳細は [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)）を本Skillへ統合・改変しています。

特定の環境や題材に引きずられないよう、段階1で **ターゲットプロファイル** と **アセット種別** を宣言し、以降のトポロジー・UV・シェーダー・書き出し基準を揃える。

## 1. ターゲット環境別プロファイル

| 項目 | `VRChat-PC` | `VRChat-Mobile` (Quest/Android/iOS) | `VRM` (0.x / 1.0) | `Generic-Unity / PBR` | `Static-Prop` |
|---|---|---|---|---|---|
| 座標・単位 | 1 unit = 1 m、UnityでY-up（Blender正面 `-Y`） | 同左 | Tポーズ基準、1 unit = 1 m | エンジン規約確認（Unity: +Y / Unreal: -Y Normal） | 1 unit = 1 m、Scale=1 / Rot=0 |
| シェーダー | `lilToon` 等 | **`VRChat/Mobile/*` のみ**（lilToon不可） | `MToon`（アルファマスク・MatCapは一部焼き込み） | `Standard` / `URP Lit` / `Unreal PBR` | 同左 |
| Normal向き | OpenGL (`+Y`) | OpenGL (`+Y`) | OpenGL (`+Y`) | Unity: OpenGL (`+Y`) / Unreal: DirectX (`-Y`) | ターゲットに合わせる |
| リグ・制約 | Humanoid（`UpperChest`非割当推奨）、1頂点4ボーン | 同左＋Unity標準Constraint不可（`VRCConstraint`使用） | Humanoid必須、Tポーズ書き出し | Humanoidまたは任意リグ（4ボーン上限） | Armature不要（`--static`） |
| 揺れもの | PhysBone（ClothはPC限定・軽量のみ） | PhysBone（上限超過で全剥奪、Cloth不可） | SpringBone（内側コライダー不可） | 物理ボーンまたはアニメーション | なし |
| 目標上限 | [limits.md](limits.md)（70,000面内、Skinned最小化） | **15,000面以下（Medium目標）**・VRAM 18–25MB | 配布先規約に従う | プロジェクト予算に従う | LOD/予算に従う |

## 2. 制作対象ごとのルール分岐（矛盾させない原則）

同じ3Dモデリングでも「既存アバターへの追加衣装」と「アバター本体制作／改変」「ハードサーフェス・プロップ」ではルールが異なる。

| 論点 | 既存アバター用「追加衣装」 | アバター本体制作・全面改変 | ハードサーフェス・静的プロップ |
|---|---|---|---|
| **素体の肌削除** | **禁止**（素体データを編集・再配布しない）。素体の非表示Shape Key（`*_OFF`）またはMA Shape Changerを使う | 脱がない服の下は**書き出し用コピーから**削除可（袖口・裾の奥は少し残す）。着脱するならShape Keyで縮める | 該当なし |
| **関節トポロジー** | 密着服は素体ループに寄せ、ゆとりのある服は [topology.md](topology.md) のシワ沿い・外側3/内側2を優先 | 素体の目・口・関節ループを基準に組む | 曲げない部品は1ボーン固定。面取り・サポートエッジ・Weighted Normalsを優先 |
| **作業中Transform** | 素体のScale（例0.01）を保ち、`export_garment.py` で一括Apply | Scale=1 / Rot=0 に統一してから作業 | 段階1から Scale=1 / Rot=0 |
| **リップシンク15種** | 不要（`inspect_avatar.py --mode outfit`） | 必須（`vrc.v_*` 15種、`limits.md` 参照） | 不要（`inspect_avatar.py --mode prop`） |
| **密度・グリッド評価** | `check_mesh.py --kind top|outer|skirt|pants|socks|shoes|fitted|trim`（身長比で正規化） | 顔・指を優先配分、見えない所を減らす | `--kind hard_surface|accessory|prop`（布密度・均一グリッド免除） |

## 3. AI生成3Dモデル（Tripo / Meshy / Hunyuan3D等）のクリーンアップ前処理

AI生成メッシュを下地やプロップ素材として使う場合は、必ず次の順序で前処理する。
1. **実寸スケール適用**: 距離ベースの処理は大きさに依存するため、最初に実寸（1 unit = 1 m）へ合わせて Scale を Apply する。
2. **選択的な重複頂点結合**: UVの継ぎ目で切れたままだと減面やウェイトで裂けるため結合する（身長1〜2mで `dist=1e-4` 目安）。ただし、閉じた唇・まぶた・指の間・重ね着の布は癒着するため対象から外すか距離を絞る。結合後は開いた辺と全Shape Keyの動作を確認する。
3. **意図に沿ったリトポロジー**: 自動一括リメッシュは顔・指・角を潰すため使わず、見本として固定したうえで段階3-Bの面張りを行う。
4. **色情報の焼き直し**: 元色をEmissionへ繋ぎ `Emit` でベイクするとライトや不要な影が混ざらない。元テクスチャに焼き込まれた光源影は段階4で除去・描き直す。

## 4. リグ・軽量化・FBX書き出しの基本原則

- **Humanoidボーン**: `Hips → Spine → Chest → Neck → Head` と左右の腕・脚を保ち、既存ボーンの名前・親子関係・Rollを変えない。VRChatでは `UpperChest` をUnity Humanoid設定で外すとIK安定性が高い（存在する場合もボーン階層自体は壊さない）。
- **軽量化の優先順**: **①MaterialスロットとSkinnedMeshRenderer削減 → ②テクスチャ解像度・VRAM削減 → ③ポリゴン数削減**。モバイル版はPC版の自動減面で済ませず、シェーダー差とVRAMを踏まえて別設定で作る。
- **FBX書き出し設定**:
  - `use_mesh_modifiers=False`（Shape Keys保護のため、形を決めるModifierは事前Apply）、`add_leaf_bones=False`、`apply_scale_options='FBX_SCALE_ALL'`、`mesh_smooth_type='OFF'`。
  - アーマチュアがある場合は `bake_space_transform=True` を使わない（骨格が崩れやすい）。
  - 書き出しと再import照合は `export_garment.py` を標準とし、静的プロップは `--static`、Normal Mapの対角線陰影を完全一致させたい場合は `--triangulate` を使う。
- **暗い環境対策**: 暗いワールドで顔や服が沈む問題はUnityシェーダー側の明るさ下限（lilToonの `LightMinLimit` 等）で対処し、ベーステクスチャを白飛びさせない。
