# 複雑な3Dバグ解析・切り分けプレイブック

メッシュ破綻、ウェイト異常、Constraint・Animator・PhysBoneの複雑な挙動を「目視で探す」のではなく、**検出手段 → 判断基準 → 原因切り分け → 修正 → 再検証** の順で再現性高く潰すための手順書。

---

## 1. メッシュ破綻・シェーディング破綻

| 症状・不具合 | 自動検出コマンド・確認手段 | 判断基準 | 原因の切り分けと修正手順 |
|---|---|---|---|
| **非多様体**（3面以上共有辺・ボウタイ頂点・ワイヤー辺） | `check_mesh.py --strict`（`edges_over_two_faces`, `non_manifold_vertices`, `wire_edges`）＋ `diagnose_topology.py --highlight-defects` | すべて **0** | ワイヤー辺はClothのSewing辺消し忘れが多い→削除。3面共有辺は裏地と表地の誤結合→分離。ボウタイ頂点は頂点分割または面張り直し |
| **重複面・重複頂点・孤立頂点** | `check_mesh.py --strict`（`duplicate_faces`, `duplicate_vertices`, `loose_vertices`） | すべて **0** | 重複面は押し出しキャンセル直後の残骸が多い→片方削除。重複頂点は重ね着や唇を避けて対象部位のみ `Merge by Distance` |
| **法線反転・表裏不整合** | `check_mesh.py`（`inconsistent_normals`, `turned_over_faces`）＋ `render_views.py --face-orientation`（青=表 / 赤=裏）＋ Unity `-cull back` | 不整合 **0**、表側から赤面が見えない | 負のスケールがないか確認→ `Recalculate Outside`。折り返しや袖口だけ赤なら該当面の法線反転または折り返し方向を修正 |
| **自己交差・層間クリッピング** | `check_mesh.py --strict`（`self_intersections` と `self_intersection_samples` の座標）＋ `diagnose_topology.py --highlight-defects`（黄色ハイライト） | 同一パーツ内 **0** | 座標サンプルの断面を開く。裏地が表へ突き抜けているなら表沿いへ押し戻し＋層間隔2〜4mm確保。姿勢時のみ交差するなら `Convert > Mesh` 複製で検査し関節ループかウェイトを修正 |
| **Nゴン・高価極（Pole）による引きつれ** | `check_mesh.py`（`faces_over_four_sides`, `poles_6_plus_samples`）＋ `render_views.py --wire` | Nゴン **0**、関節・輪郭上に6価極なし | Nゴンは流れに沿って四角＋終端三角へ割る。関節曲げ中心や山頂の極（3/5/6価）は平らで動きの小さい側へ1〜2列逃がす |
| **ハードエッジのベイク黒筋** | `check_mesh.py`（`sharp_edges_without_uv_seam`） | Bake対象で **0** | Hard/Sharp Edgeを挟んだ面が同一UVアイランドだとTangent Normalが補間破綻する。Sharp Edgeには必ず `Mark Seam` を入れてUVアイランドを分割しマージンを空ける |
| **Unityで対角線に沿った陰影割れ・Normal歪み** | 同じ光角でBlenderとUnityを比較、`bake_maps.py` の非三角面注意ログ | 対角線の筋なし | 四角面の自動三角化方向がBlender（Bake時）とUnity（Import時）で食い違っている。作業コピーへ `Triangulate` 適用または `export_garment.py --triangulate` で三角分割を固定し、同じメッシュで再Bakeする |
| **Normal Mapの凹凸が逆に見える** | 左右斜光で山谷の明暗を確認 | 光源側が明るい | OpenGL (`+Y`) と DirectX (`-Y`) の取り違え。Unity/VRChat/Blenderは `+Y`（`bake_maps.py --normal-orientation opengl`）、Unrealは `-Y`。外部NormalならGreenチャンネル反転で確認 |
| **Custom Split Normalsの黒ずみ・段差** | `check_mesh.py`（`has_custom_normals`）＋ Unityの `Blend Shape Normals` 設定 | 意図外の陰影なし | インポートやData Transfer由来の破損カスタム法線を `Clear Custom Split Normals Data` で消去して比較。体型キー変化時の段差はUnityインポート設定の `Blend Shape Normals: None` と `Calculate` を切り替えて比較する |

---

## 2. ウェイト・スキニング・Shape Keys破綻

設計原則とパーツ別の正本は [weight-painting.md](weight-painting.md) を参照する。

| 症状・不具合 | 自動検出コマンド・確認手段 | 判断基準 | 原因の切り分けと修正手順 |
|---|---|---|---|
| **Blenderだけ綺麗でUnityで関節が潰れる（`Preserve Volume` 罠）** | `check_mesh.py --check-weights --strict`（`preserve_volume_modifiers`）／`inspect_avatar.py`／`check_poses.py`（`PRESERVE_VOLUME_WARNING`） | 全Armatureモディファイアで **`Preserve Volume` = OFF** | Unity/VRChatの `SkinnedMeshRenderer` は Linear Blend Skinning（LBS）のみ。Dual Quaternion（`Preserve Volume`）をOFFに戻してポーズ確認し、関節ループとウェイト勾配をLBS基準で直す |
| **未割当・影響5本以上・正規化漏れ・ゴミウェイト** | `check_mesh.py --check-weights --strict` / `inspect_avatar.py` | 未割当 **0**、5本以上 **0**、未正規化 **0**、ダスト極小 | Unityは4本超過分を機械的に切り捨て再正規化するためBlenderと曲がり方がズレる。手直し後は必ず `Clean (0.005)` → `Limit Total (4)` → `Normalize All`（Deformロック）→ 再確認を実行する |
| **非Deformグループ（`Pin`等）の残留** | `check_mesh.py --check-weights`（`non_deform_groups`） | 最終FBXで **0** | Cloth用 `Pin` や `InpaintMask` 等が残ると誤カウントや他ツールエラーの原因になる。`skin_garment.py --clean-non-deform` または `export_garment.py` で除去確認する |
| **脇・股・裾の誤吸着・反対側ボーン汚染・左右非対称** | `check_mesh.py --check-weights [--strict-symmetry]`（`opposite_side_bleed`, `weight_asymmetric_pairs`）＋ `diagnose_topology.py --weights`（マゼンタ／オレンジ表示）＋ `check_poses.py --poses arms_down,arms_cross,wide_stance,fbt_sit` | 対称設計部で反対側汚染 **0**、中心線X=0が左右均等 | 距離・法線無制限の最近傍転送や過度な一律ブラーが原因。`skin_garment.py` の `--fit`（密着は `fitted`、ゆとりは `standard`/`loose`）と `--inpaint-mask` で距離・法線フィルタ＋Harmonic Inpaintingを使い、対称服は `--mirror-x` で厳密対称化する |
| **裏地・折り返しの表裏貫通** | `diagnose_topology.py --weights`（表裏の色ズレ確認）＋ `check_poses.py --check-layers` | 表地と裏地の対応点ウェイト一致、層間貫通 **0** | 裏地を素体から独立転送すると法線反転と距離差で表地とズレる。別オブジェクトなら `skin_garment.py --lining-from <表地>`、同一メッシュなら `--lining-group <裏地グループ>` で表地から1:1同期する |
| **関節の潰れ・キャンディラッパー（ねじれ潰れ）** | `check_poses.py --extended-poses`（`elbows_bent`, `forearm_twist`, `upperarm_roll`, `arms_overhead`）＋ `diagnose_topology.py --out checks/06/topology --compare-rest --weight-bone LowerArm.L` | 極端な圧縮（面積比<0.5）・体積消失なし | Unity標準スキニングはLBSのため1軸90〜180°ねじれで細く潰れる。①Unity HumanoidはTwistボーンを自動駆動しないため、アバター素体側にVRCConstraint駆動のTwistボーンがある場合のみ継承する ②肘・膝は外側3・内側2ループ＋関節中心0.5帯 ③密着服は `--fit fitted`（ブラー0mm）で素体ウェイトへ一致させる |
| **硬質パーツ（留め具・バックル・ボタン・靴ヒール）の歪み・浮き** | `diagnose_topology.py --weights`（水色＝単一ボーン／島内同色を確認）＋静止・曲げ・体型キー比較 | 外寸・形状のせん断歪みなし、浮き・食い込みなし | 複数ボーンの勾配が通るとLBSで楕円に伸びる。`skin_garment.py --rigid-groups <Group>` を使い、複数ボーン境界のボタン・ブローチは `--rigid-mode centroid`（島内同一ウェイトで追従しつつ無歪み）、靴ヒール・単一支点金具は `--rigid-mode single`（単一ボーン1.0固定）にする |
| **揺れ物・胸ボーンとの干渉（乳ボロン／硬い上着の不自然な揺れ）** | `skin_garment.py --breast-dampen` ログ＋ `check_poses.py --extended-poses`（`breast_bounce`・`arms_cross`・`--check-layers`） | `BREAST_DAMPEN` 適用ボーン数>0、`breast_bounce` かつ最大胸キーで貫通0 | 衣装側に別PhysBoneを二重設定せず素体の胸ボーンへ追従させる。張り感のあるアウターで `--breast-dampen 0.25〜0.4` を使う場合は、`breast_bounce` × `Breasts_big` で突き抜けないか必ず検証し、必要に応じ `Chest_2_OFF` を組み合わせる |
| **複合Shape Key・中間値（0.5）での貫通** | `check_poses.py --extended-poses --keys A+B,C@0.5` | 単独・複合・中間値すべて `poke 0` | Unityは BlendShape → Skinning の順で評価する。回転や大移動を伴うキー（ハイヒール足首・大胸等）は `0.5` や `breast_bounce` / `wrist_ankle` 併用で断面を確認し、クリアランスや遷移形状を調整する |

---

## 3. Constraint（コンストレイント）の複雑な挙動

### 検出・確認すべき4大バグ

1. **循環参照（Dependency Cycle）**
   - **検出**:
     - Blender: CLI起動時に `--debug-depsgraph` を付けて `Dependency cycle detected` が0件であること、`inspect_avatar.py` / `check_poses.py` / `export_garment.py` の `detect_constraint_cycles` が0件であること。
     - Unity: `OutfitCheck.cs` の `OUTFIT CONSTRAINTS ... cycles=0`。
   - **典型原因**: 親ボーンの回転を子ボーン由来のTargetが参照している、A→B→Aと相互にAim/Rotation Constraintを掛けている、MA Bone Proxyの参照先が自身の配下にある。
   - **切り分け・修正**: Constraintを1つずつMute/Disableして振動・1フレーム遅延が止まる個所を特定し、依存グラフを有向非巡回（DAG）に組み直す（補助親Emptyを階層外に置く等）。

2. **軸反転・ジンバルロック（180°フリップ）**
   - **検出**: Aim / LookAt / Rotation Constraint を使う補助ボーン（肩補助・スカート脚追従・サスペンダー等）を、対象関節の可動域極限（腕真上・前屈90°・深いしゃがみ・首ひねり）と中間角で連続回転させて確認する。
   - **典型原因**: Euler角補間によるジンバルロック、Aim ConstraintのAim軸とWorld Upベクトルが平行になる瞬間（特異点）での180°反転。
   - **修正**:
     - Up Typeは固定ワールド軸より **Object Rotation Up**（親ボーン＝例：`Chest` や `Hips` のローカル軸）を選び、可動域内でAim軸と平行にならない軸をUpに設定する。
     - ねじれ抽出（Twistボーン）はEulerの直接コピーではなく、QuaternionベースまたはSwing-Twist分解相当のAim/Rotation組み合わせにする。

3. **評価順のバグ（Bone Hierarchy / Execution Order）**
   - **VRChat / Unityの評価順**: 基本は **`Animator` → `VRCConstraint`（ソース依存順・親子順） → `VRCPhysBone`**。
   - **典型バグ**:
     - PhysBoneで揺れるボーンの動きを別のConstraintが追従する場合、Unity標準Constraintだと評価順が噛み合わず **1フレーム遅延・引きちぎれ** が起きる。
     - 親のスケール変更（`Scale`）が `Inherit Scale` 経由で子ConstraintやPhysBoneへ伝播し、モデルが歪む。
   - **修正**: VRChat向けは `VRCConstraint`（`SolveInLocalSpace` / `FreezeToWorld` の要否を確認）へ統一し、PhysBone配下への追従が必要な場合はPhysBoneの設計自体を見直す（同一PhysBoneツリー内に収める等）。

4. **プラットフォーム制限（Mobile / Quest）**
   - `limits.md` の通り、**Unity標準Constraint（`ParentConstraint`, `RotationConstraint`, `AimConstraint` 等）はMobileで自動削除** される。`OutfitCheck.cs -target MOBILE` で0件を確認し、必ず **`VRCParentConstraint` / `VRCRotationConstraint` / `VRCAimConstraint`** を使う。

---

## 4. Animator / FXレイヤー / Write Defaults / パラメータ競合

`OutfitCheck.cs` の `OUTFIT ANIMATOR`・`OUTFIT EX_PARAMS` ログおよびUnity Animatorウィンドウで以下を必ず確認する。

1. **Write Defaults（WD）混在による固着・初期化バグ**
   - **症状**: 衣装を着脱・体型変更したあと元に戻らない、あるいは無関係な表情を変えた瞬間に服のShape Keyや表示状態が勝手にリセットされる。
   - **検出**: `OutfitCheck.cs` の `OUTFIT ANIMATOR FX wd_on=X wd_off=Y` で **ONとOFFが混在** していないか確認する（UnityではController全体で統一するのが原則）。
   - **切り分け・修正**:
     - 既存アバターのFXコントローラーが WD OFF 統一なら、衣装側で追加するレイヤーも WD OFF に揃え、すべてのStateで影響プロパティの明示的なON/OFFキーフレーム（2フレーム以上または確実なDefault値）を持たせる。
     - WD ON 統一なら、同一プロパティを別レイヤーで同時に書き換えていないか確認する。

2. **レイヤー優先順とプロパティ奪い合い競合**
   - **症状**: 素体の体型スライダーや既存衣装OFFアニメが効かなくなる／衣装の `MA Blendshape Sync` や `MA Shape Changer` が上書きされて貫通する。
   - **検出**:
     - `OutfitCheck.cs` の `multi-layer animation conflict on <path>:<property> across layers [...]` を確認。
     - Play Modeで `-keepAnimator 1` を付け、素体側パラメータのみを操作して全パーツが追従し、他のトグル操作後も崩れないことを確認。
   - **切り分け・修正**: Animatorは**下のレイヤーほど後勝ちで上書き**される。競合する素体BlendShape（例：`Chest_2_OFF` や `Breasts_big`）を既存レイヤーと新レイヤーの両方が駆動している場合、MA Shape Changerの優先条件やParameter条件を排他にする。

3. **EX Parameters（Avatar Parameters）の競合・ビット上限超過**
   - **検出**: `OutfitCheck.cs` の `OUTFIT EX_PARAMS count N synced_bits B/256` と重複名チェック。
   - **判断基準**: 同期ビット合計 **256 bit以下**、同名パラメータの型不一致（Bool vs Int/Float）や意図しない `Saved` 状態による次回ログイン時の破綻がないこと。

4. **PhysBoneの動的破綻（発振・すり抜け・上限超過）**
   - **検出**: `OutfitCheck.cs -play 1` の `OUTFIT PHYSBONE_TOTALS`（コンポーネント数・Affected Transforms数）と `OUTFIT PLAY_SETTLE <pose> max_tail_deg_per_frame=...`（終盤20フレームの角速度が収束しているか。`> 3.5 deg/frame` で発振警告）。
   - **切り分け・修正**:
     - 発振（ジッター）: コライダー半径が大きすぎて静止時から押し出されている、または `Spring` / `Pull` が高すぎる。コライダーを一度外して止まるか切り分け、半径と `Limit Angle` を1項目ずつ調整する。
     - すり抜け: ボーン節が長すぎる（コライダーをまたぐ）か、Colliderの `Radius` / `Height` 不足。節を短くするか、胴・太ももコライダーの配置を屈伸姿勢の断面で合わせる。
