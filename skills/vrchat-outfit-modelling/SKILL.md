---
name: vrchat-outfit-modelling
description: VRChatアバター用衣装および汎用3Dモデル（リグ付き衣装・小物・ハードサーフェス・プロップ）の設計、Blenderでの制作・検証・バグ切り分け、Unity/VRChatでの着用・動作確認に使う。依頼に必要な工程を選ぶ。デザイン、型紙、シルエット、シワ・ハードサーフェス造形、リトポロジー、UV、ベイク、質感、ウェイト、Shape Keys、貫通・変形・Constraint・Animatorバグ解析、FBX書き出し、Modular Avatar着せ付けが対象。
---

# 3Dモデル・VRChat衣装制作

**選んだデザインの特徴とシルエットが、静止時だけでなく動いたときにも保たれる3Dモデルを作る。** まず対象環境と品質基準を宣言し、見本の造形に承認を得てから、動かすための面を張る。すべての工程で数値検査と画像検査の両方を使い、片方だけで完了としない。

## ルールの優先順位と品質ゲート

指示や目安が競合した場合は、次の順で優先する。
1. **ユーザーの明示的な要件・納品仕様**（対象環境、予算、表現方針、除外事項）
2. **本Skillの Hard Fail ゲート**（下記。解消するまで次工程・納品へ進まない）
3. **本Skillの Soft Warn 目安**（密度目安、充填率、意図的UV再利用など。構造上の理由と影響を報告すれば進行可）

### 品質ゲート（Hard Fail / Soft Warn）

| 区分 | 基準（原則すべて満たす／報告する） |
|---|---|
| **Hard Fail（要修正）** | 非多様体（3面以上共有辺・非多様体頂点・ワイヤー辺）、重複頂点・孤立頂点・重複面、Nゴン（5角以上）、法線不整合・裏返り、同一パーツ内の自己交差、UV欠損・範囲外・意図外の重複/反転・極端な狭マージン（2048pxで4px未満）、未割当ウェイト・Deform影響5本以上・ウェイト合計≠1.0・Armature `Preserve Volume` 有効（Unity LBS不一致）、非ゼロShape Key残留・未適用Modifier（Armature以外）、Constraint循環参照、予算超過、FBX再import不一致、原本ハッシュ不一致・ローカルパス混入 |
| **Soft Warn（理由記録で可）** | 密度目安超過（シワや細部のため）、`uv_used < 70%`、意図的なUV再利用（`uv_reuse`属性で明示）、均一グリッド警告（`trim`/`accessory`/`hard_surface`/`prop`は自動免除）、Custom Split Normalsの意図的使用、Animator Write Defaults混在（既存アバター側由来の場合） |

### トレードオフ優先順位と撤退基準
- **軽量化・修正の優先順位**: ①関節破綻・貫通・非多様体の解消 → ②全体シルエットと開口部の輪郭 → ③中遠景で読める主なシワ山谷・ハードエッジ → ④裏地・微細装飾（Normal/Textureへ委譲）。
- **撤退・エスカレーション基準**: 同一症状（例：特定姿勢の貫通や法線破綻）に対し**3試行続けて改善しない・別部位が悪化する場合**は、場当たり修正を止め、前段階のチェックポイント `.blend` へロールバックして原因仮説を切り替える（形 vs ウェイト vs 支点 vs リグ）。それでも物理的制約で解消不能な姿勢が残る場合は、姿勢・画像・ログを添えてユーザーへ対応範囲を相談する。

## どこから始めるか

| 依頼 | 開始工程 | まず読む資料 |
|---|---|---|
| デザイン未確定 | 0 | [画像生成と代替手順](references/image-generation.md) |
| デザイン確定済み（新規制作） | 1 | [対象プロファイル](references/target-profiles.md)、[素材設計](references/materials.md) |
| 既存モデルの貫通・変形・リグ不具合修正 | 6（原因特定） | [3Dバグ解析・切り分け](references/rig-animator-constraints.md) |
| トポロジー・UV修正のみ | 3-B | [トポロジー設計](references/topology.md)、[UVワークフロー](references/uv-workflow.md) |
| 質感・ベイク・Materialのみ | 4 | [素材設計](references/materials.md)、[lilToonとモバイル質感](references/liltoon.md) |
| ウェイト・スキニング・Shape Keys修正のみ | 5 | [ウェイト・スキニング設計](references/weight-painting.md)、[揺れる衣装の手順](references/dynamics.md) |
| Unity着せ付け・SDK・Animator/PhysBone検証のみ | 8 | [Unity・VRChat着用確認](references/unity-verification.md)、[3Dバグ解析](references/rig-animator-constraints.md) |

- **デザイン選択（段階0）、シルエット（段階2）、詳細造形見本（段階3-A）** では、各工程の画像を提示してユーザーの承認を待つ。ユーザーが確定済みのデザインは採用済みとして扱う。

### 変更時の再実行マトリクス（手戻りルール）

| 変更した工程 | 必須の再実行範囲 |
|---|---|
| 形状・トポロジー・三角化（3-B） | `check_mesh.py` → UV再検証 → Bake再実行（4）→ `sculpt_folds.py --export-only` → テクスチャ再生成 → ウェイト・Shape Key再転送（5）→ 全姿勢再検査（6）→ FBX再書き出し（7） |
| UVレイアウト・シーム（3-B） | `check_mesh.py`（UV/ATLAS）→ Bake再実行 → `sculpt_folds.py --export-only` → 全マップ再生成 → FBX再書き出し |
| テクスチャ・Material（4） | 質感比較撮影 → 段階8（Unity確認が依頼範囲の場合） |
| ウェイト・ボーン・Shape Keys（5） | `check_mesh.py --check-weights` → 全対応姿勢・体型再検査（6）→ FBX再書き出し（7）→ Unity確認（8） |

### Blender・Unityの使用条件と環境フォールバック
- 相談・設計・静的コードレビューは資料とログで進め、シーン処理・撮影・ビルドが必要なときだけBlender / Unityを起動する。
- **環境制約時のフォールバック**:
  - **Unity / GPUなし環境**（`-nographics`不可）: Blenderで段階7の再import照合と `--face-orientation`・`--texture` 撮影まで完了し、Unity実機確認欄を「未確認」と明記する。
  - **Quest / Mobile（lilToon不可）**: 段階1で `VRChat-Mobile` プロファイルを選び、Materialは `VRChat/Mobile/Toon Lit` 等、Constraintは `VRCConstraint` に統一し、`OutfitCheck.cs -target MOBILE` で検証する。
  - **非Modular Avatar / 汎用Unity・PBR環境**: 段階7のFBX（必要に応じ `--static` / `--triangulate`）とPBRマップ（`paint_garment.py --maps --pbr`、`bake_maps.py --normal-orientation opengl|directx`）を納品し、Unity標準インポート確認を行う。
  - **画像生成CLI不在**: [画像生成と代替手順](references/image-generation.md) のプロシージャル `paint.json`・手持ち原画・Blender 3D投影へ切り替える。

## 出力先の固定（全工程共通）

ファイルを作る前に案件ルートを `work/<project>/` に決める。保存先の指定があればそこをルートにする。途中工程からでも以下の配置を守り、使うディレクトリだけ先に作る。直下のファイルは作業記録 `README.md` のみに限定し、表にないフォルダを直下に増やさない。

| 相対パス | 保存するもの |
|---|---|
| `input/` | 原本の作業用コピー・参照資料 |
| `design/` | デザイン候補・採用画像・原画 |
| `blend/` | 段階番号付きチェックポイントとBlenderの自動バックアップ |
| `config/` | 再実行に使うリグ・構図・姿勢・描画設定、案件専用スクリプト |
| `build/` | 描画用NPZ、`bakes/` にベイク素材、`textures/` に試作・検証中のマップ、`export/` に照合前のFBX |
| `checks/<段階>/<検査名>/` | 確認画像・検査JSON・比較結果。画像とJSONを同時に出す診断は同じ場所に保つ |
| `logs/` | 標準出力・標準エラー、Blender・Unityの実行ログ、失敗時のトレース |
| `unity/` | 検証用の複製プロジェクト。Unityが内部管理するファイルは移動しない |
| `tmp/` | 使い捨てスクリプト・一時変換・キャッシュ。再開に必要なものは置かない |
| `deliverables/` | 検証済みの依頼成果物のみ。FBXは直下、使用する最終マップは `textures/` にまとめる |

- 以下の例のデータパスは案件ルート基準。実行時は絶対パスに解決し、同梱スクリプトはSkillの `scripts/` から呼ぶ。出力先を明示してから実行する。
- 標準出力と標準エラーを保存するときは `logs/<段階>_<処理名>_<連番>.log` にまとめる（例 `logs/06_check_poses_001.log`）。再試行は連番を進め、終了コードも確認する。比較用に残す検査結果は検査名の下に同じ連番のサブディレクトリを作る。
- **引き渡し前の必須確認**：依頼範囲の検証を通ったファイルだけを個別に `deliverables/` へコピーし、参照先を再確認する。案件直下と納品物一覧を調べ、ログ・中間物・旧版・購入素体の混入があれば解消する。既存案件のファイルは無断で移動・削除せず、配置の例外を記録する。作業記録に採用版と確認結果の相対パスを残し、ユーザーには成果物と代表画像の場所を伝える。

## データ保全・Transform統一ポリシー・作業記録

1. **原本保全**: 元のFBX / `.blend` のハッシュを読み込み前に記録し、複製で作業して初回保存後と完了時に照合する。Unity検証も複製プロジェクトで行う。操作安全とバックアップ手順は [Blender安全作業ガイド](references/blender-mcp-workflow-safety.md) に従う。
2. **段階ファイル管理**: `blend/` に `01_base.blend`、`02_blockout.blend`、`03A_high.blend`、`03B_game.blend`、`05_skinned.blend` のように段階別チェックポイントを残し、失敗時は前段階へ戻せるようにする。
3. **Transform統一ポリシー**:
   - リグ付き衣装の**作業中**は、素体（例：Unity FBX由来の Scale 0.01 / X回転90°）と同一の座標空間・Armatureを保つ。UV展開前にScaleを適用する場合は**作業用複製またはワールド座標変換で行い、元の作業メッシュの行列だけ単独で変えない**（`skin_garment.py` のShape Key保持再転送で素体と行列一致が必要なため）。
   - **最終書き出し時**は `export_garment.py` が空セッションへappendした上でArmatureと全衣装へ一括 `Rotation & Scale Apply` を行い、Scale=1 / Rot=0 のクリーンなFBXを出力する。
   - 静的プロップ（`--static`）は段階1から Scale=1 / Rot=0（1 unit = 1 m）で作業する。
4. **権利とプライバシー**: 購入素体やそれが写った画像を外部画像生成サービスへ送らない。確認画像では素体を単色にし露出部へ仮の服を着せる。配布物から素体・仮の服・検査用オブジェクト・ローカルパスを除く。
5. **作業記録**: 案件直下の `README.md` に採用画像、ターゲットプロファイル、寸法根拠（実測／資料／仮定の区別）、着脱単位、対応体型・姿勢、予算、承認ログ、未確認・残件を残す。

---

## 0　デザインを選ぶ

1. 依頼の題材・用途・雰囲気から参考資料を集め、丈・前後構造・重なり・素材・装飾密度を比較する（見ていない資料を根拠にしない）。
2. 未確定なら [画像生成と代替手順](references/image-generation.md) に従い、正面・背面を同条件で原則3案作る。購入データや検索画像は送らず、観察特徴を文章で渡す。
3. A・B・Cの違いと変形上の注意点を添えて提示し、**画像での選択を待つ**。
4. 個別に着脱するパーツ単位（＝オブジェクト分離単位）と内側から外側への重ね順を記録する。単独で外さない部品は1オブジェクトにまとめ、SkinnedMeshRenderer増加を抑える。

---

## 1　対象プロファイル・アバター実測・基準を決める

1. [対象プロファイル](references/target-profiles.md) と [上限表](references/limits.md) を読み、対象（`VRChat-PC` / `VRChat-Mobile` / `VRM` / `Generic-PBR` / `Static-Prop`）とモデル種別（密着服 / ゆとり布 / 揺れもの / ハードサーフェス・靴 / 静的プロップ）を確定する。
2. 既存アバター対象なら `avatars/<avatar>.md` を確認する。未登録または元ファイルが異なる場合は `measure_avatar.py --rig-profile-out config/rig.json` で実測し、[ひな形](avatars/_template.md) へ実測値のみ記録する（不明は「未確認」）。
   - VRChatアバターは慣例上、顔メッシュが `Body`、素体が `Body_base` / `BodyBase` / `Body2` であることが多い。`measure_avatar.py` は既定で `Body` の大量の表情キーを要約し、正面軸・T/Aポーズ・Humanoidボーン対応を自動検出して `rig.json` を書き出す。
3. 着用後アバター全体（`inspect_avatar.py --target PC|MOBILE`）から衣装・モデルへ割り当てられる三角形数・Material数・VRAM・PhysBoneの予算を決める。
4. [素材設計](references/materials.md) に沿って部位ごとの素材・支点・表現分担（形状 / Bake / テクスチャ / シェーダー）を決め、主要基準点（肩先・胸囲・腰・手首・靴底等）の目標寸法と許容差を記録する。
   - **Pass条件**: `01_base.blend` 作成、原本ハッシュ記録、`rig.json`（リグありの場合）と予算・仕様表の確定。

---

## 2　シルエットを承認する

詳細は [採寸から見本造形まで](references/garment-form.md) を参照する。肩・腰・取り付け面など支点を決め、内側から外側へ（重ね間隔の起点は2〜4mm）作る。
- **密着服**: 素体面を複製（規約確認の上、配布物へ素体残骸を残さない）して法線方向へ離し、へそ・脇・股の不要な凹みを橋渡しする。胸部は断面で布が沿う範囲と離れる範囲を決める。
- **筒状トップス**: 水平断面の凸包から垂らし、袖は腕軸に沿う筒にして肩線（セットイン／ドロップ／ラグラン）をこの段階で出す。開口部は結合後に局所的に切る。
- **前開き上着・スカート・パンツ**: 前開きは左右身頃を別面で作る。スカートはウエスト固定線から広がり角度と波打ちを直接作る。パンツは股下より下を**左右独立した筒**として作る。
- **ハードサーフェス・靴・プロップ**: 全体の外寸・厚み・面取りの方向と取り付けクリアランスをブロックアウトする。
- 揺れる部位は [揺れる衣装の手順](references/dynamics.md) で支点と自由範囲を決め、着脱単位ごとに `Costume_Jacket` のように命名する（トグル用Animationは作らない）。

`render_views.py` で4方向を撮影し、全身と寄りの `FRAME` を `--frame-file` で保存して以降固定する。**4方向と仮定箇所を提示して承認を待つ。**
- **Pass条件**: ユーザーによるシルエット承認、`02_blockout.blend` と固定構図 `FRAME` の保存。

---

## 3-A　見本（ハイポリ／詳細造形）を作る

詳細は [採寸から見本造形まで](references/garment-form.md) を参照する。見本は書き出さず、面数制約なしで輪郭・垂れ・ねじれ・シワ・縁の厚み・面取りを完成させる。
- **布の5つの力**（引っ張り・重み・たるみ・ねじれ・曲げ）の順に大きな流れから細部へ作る。Clothを使う場合は `simulate_cloth.py --rig-profile config/rig.json` でワールド1mスケール複製上にて内層→外層の順に計算する（発散・貫通が収束しない場合の直接造形フォールバックは `garment-form.md` 参照）。
- 腕下げ・肘曲げ等の仮ポーズ確認は `simulate_cloth.py --skip-sim --pose-preview-dir checks/03A/preview --rig-profile config/rig.json` でメモリ上のみ実行し、**仮ポーズをRest Poseに焼き込まない**。
- **Pass条件**: 粘土色4方向・仮ポーズ・特徴部寄りを提示してユーザー承認、`03A_high.blend` 保存。

---

## 3-B　動かす面を張り、トポロジー・形状・UVを検証する

詳細は [トポロジー設計](references/topology.md) と [UVワークフロー](references/uv-workflow.md) を参照する。

1. **リトポロジー**: 開口部・縫い目 → 関節（肘/膝は外側3・内側2、脇は肩側多め・脇下2本以上） → 主なシワ山谷 → 膨らみ → 平坦部の順に面を張る。胸部は身頃・層ごとに密着とゆとりの範囲を読み、[断面に合う面の流れ](references/topology.md#胸部の面の流れ)を選ぶ。ハードサーフェスは面取り・サポートエッジ・Weighted Normalsを整える。
2. **縁・裏地・法線・Modifier**: 閉じ気味の服は縁を約1cm内側へ表沿いに折り返し、内側が大きく見える服は低密度裏地か両面描画の条件を決める。段差の境目のみSharpにし、折り返し外周は滑らかに保つ。Armature以外のModifierは作業コピーでApplyする。**ハードエッジ（Sharp Edge）には必ずUVシームを入れてアイランドを分割する**（Bake時の黒筋防止）。
3. **形状照合**: `compare_shape.py --reference High --garment Low` で双方向距離（`p95_mm`, `max_mm`）を測り、同構図の粘土画像と見本を比較する。初期目安：密着服 `p95 ≤ 1.0mm`、標準服 `p95 ≤ 2.5mm`、ハードサーフェス `p95 ≤ 0.5mm`（構造差や折り返しは別枠記録）。
4. **UV設計・展開**: `Mark Seam` + `Unwrap`、衣装は手描きしやすい型紙状のまとまりを優先し、直線で描きたい等幅の帯に限り `Follow Active Quads`、箱型硬質は `Cube Project` を使い、最終UVに `Smart UV Project` は使わない。`Average Islands Scale` で密度をそろえ、主面は正立、余白は2048pxで8〜16px（最小4px）以上、単一0–1空間へ収める。面属性 `uv_part` を付与し、例外的な重複・ミラーUVは `uv_reuse`（`1`=重複、`2`=Bake用U+1オフセット）で明示する。
5. **自動＆視覚検査**:
   - `check_mesh.py --garments ... --kinds ... --body ... --budget ... --tex-size 2048 [--shared-uv] [--allow-uv-reuse] --strict --json-out checks/03B/mesh/report.json`
   - `render_views.py --wire` および `render_views.py --face-orientation`（青＝表、赤＝裏）で4方向・寄りを撮影し、[ワイヤーフレームへの問い](references/topology.md#ワイヤーフレームへの問い) を確認する。
   - `diagnose_topology.py --folds --highlight-defects` で境界・引き伸ばし・自己交差・非多様体箇所を確認する。
- **Pass条件**: `check_mesh.py --strict` のHard Failが0、ワイヤー・表裏・形状比較に破綻なし、衣装はUV上で試し描きした柄・縁取りを着用状態で確認済み、`03B_game.blend` 保存。

---

## 4　形を保ったままベイクと質感を作る

詳細は [素材設計](references/materials.md) と [lilToonとモバイル質感](references/liltoon.md) を参照する。

1. **高密度からのベイク**: `bake_maps.py --low ... --high ... --body ... --out-dir build/bakes --prefix Outfit --normal-orientation opengl` で `*_BakedNormal.png`、`*_BakedAO.png`、`*_Curvature.png` を出力する（パーツ隔離ベイクにより着脱可能な上着の影が内層へ焼き付かない）。Unreal/DirectX向けは `--normal-orientation directx`。四角面の対角線陰影ズレを避けたい場合は三角化確定後にBake＆Exportする。
   - 色に合成する前にAOを単独で確認する。ひだに沿わない黒い縞や斑点があれば、[素材設計](references/materials.md) に従い `--ao-source low` と比較し、採用した条件を記録する。
2. **描画データ出力（＋必要時のみ補助シワ）**: `sculpt_folds.py --garments ... [--body ...] --export-only --data build/paint.npz` を実行する。補助シワを足す場合のみ `--design` を渡し、変形後に段階3-Bの `check_mesh.py --strict` を再実行する。
3. **色・マップ生成**:
   - 衣装は確定UVに合わせた手描き用ガイドと、色替え・加筆ができる編集データを残す（[素材設計](references/materials.md)）。
   - 原画・柄・MatCapが必要な場合は [画像生成と代替手順](references/image-generation.md) で用意する。
   - `uv run paint_garment.py --data build/paint.npz --paint config/paint.json --out build/textures/Outfit_Color.png --baked-normal build/bakes/Outfit_BakedNormal.png --baked-ao build/bakes/Outfit_BakedAO.png` でColorを作り、`--maps` で `_Normal`（BakedNormalと縫い目凹凸のみRNM合成、補助シワ法線は二重適用しない）、`_ShadowColor`、`_AO`、`_MatCapMask`（または `_Foil`）、必要時 `--knit` / `--pbr`（`_Roughness`, `_Metallic`） / `outline_mask` を出す。
   - 1024pxで試し、最終は2048〜4096px（モバイルはVRAM上限に合わせ調整）。
4. **見た目確認**: `render_views.py --focus Top --out checks/04/materials --texture build/textures/Outfit_Color.png` で粘土色と同構図比較し、縫い線の切れ、影の縞、柄の歪み、着脱後の影残り、VRAM概算（`inspect_avatar.py --mode outfit`）を確認する。lilToonやUnityシェーダーの最終質感は段階8まで「未確認」として扱う。
- **Pass条件**: 全マップ生成完了、セル調／テクスチャ比較に破綻なし、VRAM予算内。柄物は[試し描き](references/uv-workflow.md#衣装の試し描きbake前目視)と同じ構図で最終柄の縦横比と線幅を照合し、UV充填率だけで合否を決めない。

---

## 5　ウェイトと体型（Shape Keys）を合わせる

静的プロップは本段階をスキップして段階7へ進む。設計原則とパーツ別の正本は [ウェイト・スキニング設計](references/weight-painting.md)、揺れものは [揺れる衣装の手順](references/dynamics.md)、不具合の切り分けは [3Dバグ解析](references/rig-animator-constraints.md) を参照する。

1. **パーツ種別に応じた転送（Robust Weight Transfer）**: Rest Pose・全Shape Keys=0・非Armature Modifier適用済み・Armature `Preserve Volume = OFF`（Unity LBS一致）で `skin_garment.py` を実行する。
   - **密着服**は `--fit fitted`（ブラー0mmで素体一致）、**標準服**は `--fit standard`、**ゆとり服・アウター**は `--fit loose` を選び、脇・股・スカート裾など誤吸着しやすい領域は `--inpaint-mask` でHarmonic Inpaintingへ送る。
   - **裏地・折り返し**は素体から独立転送せず、`--lining-from <表地>`（別オブジェクト）または `--lining-group <裏地グループ>`（同一メッシュ）で表地から1:1同期する。
   - **硬質パーツ（ボタン・金具・靴ヒール）**は `--rigid-groups` で連結島ごとに剛体化する（複数ボーン境界のボタンは既定 `--rigid-mode centroid`、単一支点は `--rigid-mode single`）。
   - **プリーツスカート・フリル**はシンプル筒プロキシ経由（`--proxy-source`）、**対称衣装**は `--mirror-x` で厳密ミラー、**揺れボーン・手直し済みボーン**は `--preserve-bones` で保護、**硬い襟**は `--exclude-bones Head,...` で頭影響を遮断する。
2. **数値監査**: `check_mesh.py --garments ... --check-weights --strict [--strict-symmetry]` を実行し、**未割当0・Deform影響4本以下・合計1.0・`Preserve Volume` OFF・非Deformグループ（`Pin`/`InpaintMask`等）なし・反対側ボーン汚染なし（対称服）**を確認する。
3. **ウェイト可視化＋実戦ポーズ確認**: `diagnose_topology.py --out checks/05/weights --weights --compare-rest --pose arms_down --rig-profile config/rig.json`（必要に応じ `--weight-bone UpperArm.L` 等）で、**ボーン色分け図・欠陥ヒートマップ・変形伸縮**を目視確認し、腕下げ・胸前交差（`arms_cross`）・ねじれ（`forearm_twist` / `upperarm_roll`）・開脚（`wide_stance`）・FBT座り（`fbt_sit`）・胸揺れ（`breast_bounce`）に破綻があれば手直し後に再検査する。
- **Pass条件**: `check_mesh.py --check-weights --strict` 合格、ウェイト可視化画像に誤吸着・表裏ズレ・剛体歪みなし、Constraint循環参照0、`05_skinned.blend` 保存。

---

## 6　変形・貫通・リグ挙動を検証し原因を切り分ける

切り分け手順の全体は [3Dバグ解析・切り分け](references/rig-animator-constraints.md) を参照する。

1. `check_poses.py --body Body_base --garments Inner,Outer --check-layers --rig-profile config/rig.json --cover-range 0.06 --extended-poses --keys Breasts_big,Breasts_big+Waist_slim,Foot_HighHeel@0.5 --report checks/06/poses/report.json --out checks/06/poses` を実行する。
   - フレアスカート・コート・マント等は `--cover-range 0.20 --outer-mode all` を指定し、垂れる袖・裾は `--separate-faces` で分離測定する。
   - 覆うべき素体範囲を固定追跡する場合は `--probe-group` / `--coverage-group`、別メッシュ層との同期は `--against` + `--sync-key` を使う。
2. `COVERED`、`POSE` / `SEPARATE` / `PROBE` / `LAYER` の `poke`・`worst_mm`・`near_opening`、`INTERSECTION` の面ペア数と座標サンプル、および出力画像をすべて照合する。`UNMEASURED` を貫通0とみなさない。
3. 衣装自身の変形後自己交差が疑わしい姿勢は、検査用複製で姿勢を `Convert > Mesh` 固定して `check_mesh.py --strict` を回す。
4. 素体非表示キー（`*_OFF` 等）は1つずつ試し、開口部や着脱時に穴が見えない最小限の組み合わせだけを記録する。
5. 症状別の原因切り分け（形状 vs ウェイト vs 関節ループ vs 支点 vs 複合/中間Shape Key）は [rig-animator-constraints.md](references/rig-animator-constraints.md) に従い、1要因ずつ修正して全姿勢を再検査する。
- **Pass条件**: 対応姿勢・複合/中間体型キー・層間での可視貫通・破綻が解消（または撤退基準に基づき対応範囲を明示合意）。

---

## 7　FBXを書き出して再import照合する

1. `export_garment.py --blend blend/05_skinned.blend --garments ... --out build/export/Outfit.fbx --budget ... [--triangulate] [--static] --json-out checks/07/export/report.json` を実行する。
   - 開いた作業 `.blend` から直接書き出さず、空セッションへappendして必要ボーンと衣装だけを書き出す。一時的な `Pin` 等の非ボーンVertex Groupは自動除去されログに残る。
2. 再import照合で `REIMPORT matches` を確認し、**毎回ユーザーへ次を報告する**（照合失敗または予算超過は完了扱いにしない）：
   - パーツ別のオブジェクト名・三角形数・全パーツ合計・予算比
   - 分離パーツ（SkinnedMeshRenderer）数と重複なしMaterial数・各スロット数
   - 前回書き出しからの三角形数増減（2回目以降）
   - 最終 `check_mesh.py` の密度・トポロジー・UV・ウェイト判定と残件
- **Pass条件**: `REIMPORT matches`、パス非混入、予算内、原本ハッシュ一致。

---

## 8　Unity・VRChatで着用・Animator・Constraint・PhysBoneを確認する

Unity確認が依頼に含まれる場合に実施する（FBXまでの依頼は段階7で完了）。詳細は [Unity・VRChat着用確認](references/unity-verification.md) および [3Dバグ解析](references/rig-animator-constraints.md) を参照する。

1. 複製Unityプロジェクトに衣装を着せ、最終Material・MA Blendshape Sync・PhysBone・Collider・MA Mesh Settings（統一Probe Anchor/Bounds）を設定してPrefabを保存する。
2. バッチ検査を行う場合はエディタを閉じた複製で `OutfitCheck.cs` を実行する（Aポーズは `-restPose A -aPoseAngle 35`、モバイルは `-target MOBILE`、片面チェックは既定 `-cull back`、両面布は `-cull off`、Play Modeは `-play 1`、Animator連動確認時は `-keepAnimator 1`）。
3. ビルド後の `OUTFIT RESULT ok`、全パーツの体型追従・着脱表示、Material・Bounds・VRAM、**Animator（Write Defaults整合・レイヤー競合・EX Parameters 256bit）、Constraint（循環参照・Mobile禁止）、PhysBone（上限・Play Mode発振）**、対象環境ごとのVRChat SDK Performance Rankを確認する。
4. 確認済み／要修正／未確認（VRChatクライアント実機確認を含む）を環境別に記録して引き渡す。

---

## 視覚検証（Visual QA）チェック表

数値が合格しても、各工程の画像で次を必ず目視確認する。

| 工程・撮影種別 | 必ず見る異常パターン |
|---|---|
| シルエット（粘土 4方向） | 胸・腰・背中の不自然な吸い付き、肩先・丈・袖幅のズレ、股間の癒着、左右差の破綻 |
| 造形（ワイヤー＋表裏 `--face-orientation`） | 赤面（裏返り）、開口部の途切れ・角張り、脇の膜、関節ループ不足、高曲率部の極集中 |
| 質感（セル調・Unity 3光角＋視点回転） | シームでの柄/縫い線断絶、Normal凹凸反転、影の縞、外せる上着の影残り、モアレ、透過ソート破綻 |
| ウェイト（`diagnose_topology.py --weights` / `--weight-bone`） | 欠陥マップの赤（未割当/5本以上/未正規化）・マゼンタ（反対側ボーン汚染）・オレンジ（左右非対称）、袖への胴体色混入、スカート中央の脚色割れ、表地と裏地の色ズレ、ボタン等の剛体パーツ内グラデーション |
| 変形・着用（全姿勢＋複合/中間体型） | 肌/内層の黒点・突き抜け、胸前交差・胸揺れ時の乳ボロン、肘・手首のねじれ潰れ、開脚/FBT座り時の中央裂け、浮きすぎ・硬質部品の歪み |

---

## 同梱スクリプト

引数と実行例は各ファイルの先頭にある。Blender用は `blender -b FILE --factory-startup --disable-autoexec --python-exit-code 1 --python SCRIPT -- 引数` で実行する（`measure_avatar.py` と `export_garment.py` は `FILE` を渡さない）。

| ファイル | 使う目的 |
|---|---|
| `scripts/measure_avatar.py` | モデル／アバターの軸・単位・T/Aポーズ・ボーン・Shape Keys実測と `rig.json` 生成 |
| `scripts/inspect_avatar.py` | アバター・衣装・静的プロップの読み取り専用検査（面数・VRAM概算・非多様体・ウェイト・循環参照） |
| `scripts/simulate_cloth.py` | ワールド1mスケール複製での多層Cloth計算と仮ポーズプレビュー |
| `scripts/check_mesh.py` | 単体・複数パーツのトポロジー・非多様体・シェーディング・UV/共有アトラス・ウェイト（LBS/4本/対称性/汚染）・交差・予算検査 |
| `scripts/compare_shape.py` | 見本と軽量版の双方向表面距離（p95 / max）測定 |
| `scripts/diagnose_topology.py` | 境界・引き伸ばし・折れ・静止時比較の変形伸縮・欠陥ハイライト・ウェイト色分け/ヒートマップ可視化 |
| `scripts/render_views.py` | 固定構図4方向・ボーン基準寄り・ワイヤー・セル調・表裏（Face Orientation）撮影 |
| `scripts/bake_maps.py` | パーツ隔離Cyclesベイク（Tangent Normal OpenGL/DirectX・AO・Curvature、カスタムCage対応） |
| `scripts/sculpt_folds.py` | `paint.npz` 出力（`--export-only`）および任意補助シワ造形 |
| `scripts/fold_field.py` | 補助シワ造形・描画の共通計算（単体実行しない） |
| `scripts/paint_garment.py` | 色・描き影・lilToon用＆PBR用マップ作成、`--guide`/`--check-art`（`uv run` で実行） |
| `scripts/skin_garment.py` | Robust Weight Transfer（距離・法線フィルタ＋コタンジェント調和補間・陰的平滑）・裏地同期・剛体化・プロキシ転送・ミラー対称化・多層Shape Keys転送 |
| `scripts/check_poses.py` | T/Aポーズ・VRChat/FBT姿勢（胸前交差・胸揺れ・ねじれ・開脚・あぐら等）・複合/中間体型・層間貫通・面交差の統合検査 |
| `scripts/export_garment.py` | リグ付き衣装／静的プロップのクリーンFBX書き出し（非Deform整理・任意三角化）と再import照合 |
| `scripts/OutfitCheck.cs` | Unityバッチでの着せ付け・Animator/WD/Constraint/PhysBone監査・Aポーズ/Mobile対応・Play Mode発振確認 |
| `scripts/_common.py` / `_rig.py` | スクリプト群の共通ユーティリティ・リグ/ポーズ計算（単体実行しない） |
