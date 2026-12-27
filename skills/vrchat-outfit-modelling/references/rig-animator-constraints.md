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

| 症状・不具合 | 自動検出コマンド・確認手段 | 判断基準 | 原因の切り分けと修正手順 |
|---|---|---|---|
| **未割当・影響5本以上・正規化漏れ・ゴミウェイト** | `check_mesh.py --check-weights --strict` / `inspect_avatar.py` | 未割当 **0**、5本以上 **0**、未正規化 **0** | Unityは4本超過分を機械的に切り捨て再正規化するためBlenderと曲がり方がズレる。Weight Paint手直し後は必ず `Clean (0.005)` → `Limit Total (4)` → `Normalize All`（Deformロック）を実行する |
| **非Deformグループ（`Pin`等）の残留** | `check_mesh.py --check-weights`（`non_deform_groups`） | 最終FBXで **0** | Cloth用 `Pin` 等が残ると誤カウントや他ツールエラーの原因になる。`skin_garment.py --clean-non-deform` または `export_garment.py` で除去確認する |
| **左右ミラー対称性の崩れ・反対側ボーン汚染** | `check_mesh.py --check-weights`（`weight_asymmetric_pairs`, `opposite_side_bleed_samples`）＋ `check_poses.py --poses wide_stance,squat` | 対称設計部で反対側汚染 **0**、中心線X=0が左右均等 | 股・スカート中央・脇で反対側ボーン（例：`+X` 側に `UpperLeg.R`）が混ざると開脚・しゃがみで中央が裂ける。該当座標サンプルから反対側グループを0で消去し、中心線は左右0.5:0.5へ正規化する |
| **関節の潰れ・キャンディラッパー（ねじれ潰れ）** | `check_poses.py --extended-poses`（`elbows_bent`, `forearm_twist`, `upperarm_roll`）＋ `diagnose_topology.py --out checks/06/topology --compare-rest` | 極端な圧縮（面積比<0.5）・体積消失なし | Unity標準スキニングはLBS（Linear Blend Skinning）のため1軸90〜180°ねじれで細く潰れる。①アバターにツイスト補助ボーン（`LowerArm_Twist`等）があれば手首〜肘へ線形分配する ②肘・膝は外側3・内側2ループ＋ウェイト遷移幅を広げる ③密着服は素体ループと位置を揃える |
| **硬質パーツ（留め具・バックル・ボタン）の歪み・浮き** | 静止・曲げ・体型キーで部品の外寸と取付先距離を比較 | 外寸変化なし、浮き・食い込みなし | 複数ボーンの重みを混ぜるとLBSで縮む。拡縮しない最寄り支点ボーン **1本に1.0固定** し、周囲の布側で段階的に元ウェイトへ戻す |
| **揺れ物・胸ボーンとの干渉（硬い上着が胸でゴムのように揺れる等）** | `skin_garment.py --breast-dampen` ログ＋ `check_poses.py --check-layers` | `BREAST_DAMPEN` 適用ボーン数>0、層間貫通0 | 張り感のあるアウターは `--breast-dampen 0.2〜0.4` で胸ボーン比率を `Chest` 側へ逃がし、内層と外層のウェイト差で沈まないよう `--layer-chain` で同調させる |
| **複合Shape Key・中間値（0.5）での貫通** | `check_poses.py --keys A+B,C@0.5` | 単独・複合・中間値すべて `poke 0` | 回転や円弧移動を伴うキー（ハイヒール足首等）は線形補間の0.5で直線ショートカットし食い込む。中間値で断面を確認し、衣装側のクリアランスをわずかに広げるか遷移形状を調整する |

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
