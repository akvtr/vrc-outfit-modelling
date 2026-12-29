# プラム -Plum-

測定日: 2026-12-26 / Blender 5.3.1 / 測定元: `Plum.fbx`、MD5 `7d47ce1d638f8a3d185f9c05e696661e`

## 基本情報
| 項目 | 値 |
|---|---|
| 制作者 | こまど / komado(ショップ「あまとうさぎ」) |
| バージョン | 未確認。FBXの日付は2026-01-03で、ver1.01(2026-01-04公開)と近い |
| 元ファイル | Unityプロジェクト内の `Assets/Amatousagi/Plum/FBX/Plum.fbx`。上のMD5と一致するものを使う |
| 配布ページ | https://booth.pm/ja/items/7770415 |
| 素体の互換性 | Chocolat / Chiffon / Limeと共通素体(配布ページの記載。実測では未確認) |

**別のFBXに注意。** 多くのプロジェクトには改変版(MD5先頭 `e6063d25`、Armature Scale 1.0、顔のShape Keys 864)が入っている。衣装は上の測定元で作る。

## Armature
220ボーン。オブジェクト名 `Armature`。左右は `.L` / `.R`。UpperChestはない。

| Humanoid | ボーン |
|---|---|
| Hips / Spine / Chest / Neck / Head | 同名 |
| Shoulder / UpperArm / LowerArm / Hand | `Shoulder.L` `UpperArm.L` `LowerArm.L` `Hand.L` |
| UpperLeg / LowerLeg / Foot / Toes | `UpperLeg.L` `LowerLeg.L` `Foot.L` `Toe.L` |
| 指 | `ThumbProximal.L` `IndexIntermediate.L` `LittleDistal.L` など |

| ボーン | Headのワールド座標 (m) |
|---|---|
| Hips | 0, 0, 0.723 |
| Spine | 0, 0, 0.752 |
| Chest | 0, 0.002, 0.840 |
| Neck | 0, 0.034, 0.999 |
| Shoulder.L | 0.040, 0.040, 0.977 |
| UpperArm.L | 0.071, 0.039, 0.977 |
| LowerArm.L | 0.271, 0.040, 0.977 |
| UpperLeg.L | 0.055, 0.010, 0.643 |
| LowerLeg.L | 0.055, -0.001, 0.367 |

- 胸: `Chest` > `Breast_L_Root` > `Breast_L.001` > `Breast_L.002`(Rも同じ)。上半身の衣装には必要。
- 初期衣装と髪用で、転送しない: `Skirt_*` `Apron_Ribbon*` `SleeveRibbon_*` `Collar_*` `Zipper_Pull*` `Hair_*` `Ear_*` `Tail*`

## 首の断面
Rest Pose、体型キー0の `Body_base` を高さ±4mmの範囲で実測(ワールド座標、mm)。前が -Y。襟の内周は横と前後を別々に合わせる。

| 高さ Z | 半幅 X | 前端 Y | 後端 Y |
|---|---|---|---|
| 1010 | 32.5 | 14.6 | 61.1 |
| 1020 | 23.9 | 14.5 | 59.0 |
| 1030 | 21.9 | 12.9 | 57.8 |
| 1040 | 22.1 | 7.9 | 57.3 |

## Body mesh
| オブジェクト | 三角形数 | Material slots | 用途 |
|---|---|---|---|
| `Body_base` | 22,570 | `Plum_Body` | 素体。ウェイト転送元。頂点11,296 |
| `Body` | 10,524 | `Plum_Face`, `Plum_Face_Effect` | 顔。名前が紛らわしいので注意 |
| `Hair` / `Hair_Base` | 8,089 / 712 | `Plum_Hair` | 髪 |
| `Kemono_Ear` / `Kemono_Tail` | 2,276 / 1,178 | `Plum_Hair` | 耳、尻尾 |
| `Bra` / `Underwear` | 3,118 / 660 | `Plum_Costume` | 下着 |
| `Costume_*` 8個 | 26,151 | `Plum_Costume` | 初期衣装 |

UVはすべて `DiffuseUV` の1枚。

## Shape Keys(`Body_base`、Basisを除いて63)
**体型用: 衣装側で追従が必要**

| 名前 | 動く頂点 | 最大移動 |
|---|---|---|
| `Breasts_big` | 1,743 | 29.9 mm |
| `Breasts_small` | 1,679 | 18.0 mm |
| `Breasts_push_up` | 1,638 | 6.3 mm |
| `Waist_slim` | 470 | 4.6 mm |
| `Foot_HighHeel`(靴、靴下) | 1,768 | 32.1 mm |

`Nipple_*` は衣装に転送しない。

**素体を隠す用:** `Shoulder_OFF` `UpperArm_OFF` `Elbow_OFF` `LowerArm_OFF` `Wrist_OFF` `Hand_OFF` `Neck_OFF` `Chest_1_OFF` `Chest_2_OFF` `Spine_1_OFF` `Spine_2_OFF` `Hip_OFF` `UpperLeg_1_OFF` `UpperLeg_2_OFF` `Knee_OFF` `LowerLeg_1_OFF` `LowerLeg_2_OFF` `Ankle_OFF` `Foot_OFF` `Toe_OFF`。胴以外は `_L` / `_R` もある。

半袖で腰骨丈のTシャツで安全に隠せたもの: `Shoulder_OFF` `Chest_2_OFF` `Spine_1_OFF` `Spine_2_OFF`。`Chest_1_OFF` は丸首の襟から見える部分を含む。

**初期衣装の命名:** `Dress_Breasts_big` のように部品名が前に付く。

## 公式衣装のトポロジー(実測)
この1作者の実例。種類別の目安は `references/topology.md` を使う。密度は、裏地や重なった部品も含む値。

| オブジェクト | 三角形数 | 三角形/cm² | 四角形 | 辺の長さ 10/50/90% (mm) |
|---|---|---|---|---|
| `Costume_Dress` | 5,298 | 1.2 | 79% | 1.6 / 10.4 / 25.6 |
| `Costume_ArmSleeve`(左右) | 5,780 | 2.3 | 86% | 1.1 / 8.6 / 16.4 |
| `Costume_Socks`(左右) | 3,088 | 1.7 | 91% | 4.9 / 8.8 / 16.8 |
| `Costume_Shoes`(左右) | 3,272 | 2.6 | 91% | 1.6 / 6.9 / 14.0 |
| `Costume_Apron_Ribbon` | 1,780 | 1.0 | 85% | 2.4 / 12.7 / 24.2 |
| `Costume_MaidApron`(フリル) | 2,844 | 4.1 | 62% | 1.6 / 4.1 / 14.9 |
| `Costume_Collar`(フリル、金具) | 3,829 | 4.8 | 78% | 1.0 / 4.1 / 12.9 |

`Body_base` の1周: 上腕18、肘25、前腕16、太もも30、腰52。肘は外側だけに輪が足されている。

## 座標系
- Tポーズ、正面は-Y、足裏は約Z=0.02、顔の上端は約1.22 m、耳を含めて約1.33 m
- 読み込むとArmatureはScale 0.01、X回転90度。メッシュの頂点はワールド座標へ直してから扱う。

## 書き出し
- 元FBX: バージョン7700、FBX SDK 2020.3.7、Y-up、Front=Z、`UnitScaleFactor` 1.0(cm)
- Unity: Scale Factor 1、Use File Scale / Units ON、Bake Axis Conversion OFF、Read/Write ON、Import BlendShapes ON、Max Bones 4、Humanoid
- Blenderからのexport: `scripts/export_garment.py` の設定(回転とScaleを適用、`FBX_SCALE_ALL`、既定の軸)。Blenderへの再importで一致を確認

## 上限
- PCのGood〜Poorの上限は70,000。着せ替え用prefabが49,387(配布ページ)なので、**衣装は約20,600まで**。
- Material数の上限: 未確認。初期衣装は1枚なので、1枚を目標にする。

## 規約(VN3)
| 項目 | 可否 |
|---|---|
| 調整、改変 | 可 |
| メッシュやウェイトの値を使った衣装データの制作と配布(営利含む) | 可 |
| 値を流用しない対応衣装、テクスチャの制作と配布(営利含む) | 可 |
| 素体の再配布(無改変、改変とも) | **不可** |
| 改変の外部委託 | 利用者間に限り可 |
| 法人利用 | 要連絡 |
| クレジット | 英語版では「不要だが推奨」。別に商用時の記載義務らしき一文もあり、日本語版での確認が必要 |

出典: 配布ページからリンクされた英語参考版PDF https://drive.google.com/file/d/1dKNSq_cLcSAEfhmzdq8plhajyPjFlaWL/view (2026-12-26確認)。正文は日本語版 https://drive.google.com/file/d/1Yt5PHhQPbrv8IuSBWitSrykKyZE-NXJ_/view で、文字を抽出できず未読。

## 未確認
バージョン、日本語版規約、Material数の上限、共通素体との寸法の一致
