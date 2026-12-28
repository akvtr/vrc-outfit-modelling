# VRChat最適化ウェイト・スキニング設計ガイド

**「素体に沿う面は忠実に一致させ、離れた面・入り組んだ面は距離と法線で弾いて滑らかに補間し、パーツ構造（裏地・剛体・揺れもの）ごとに役割を分ける。」** 自動転送は80点の下塗りであり、必ず **LBS（`Preserve Volume` OFF）＋VRChat実戦ポーズ＋ウェイト可視化画像** で仕上げる。

---

## 1. VRChat / Unity スキニングの必須前提

1. **Unity標準は Linear Blend Skinning（LBS）のみ（`Preserve Volume` 厳禁）**
   - Blenderの `Armature` モディファイアで **`Preserve Volume`（Dual Quaternion Skinning）** を有効にすると、Blender上だけ肘・肩・ねじれの潰れが隠れてしまい、Unity/VRChatへ持ち込んだ瞬間に別物のように破綻する。
   - 必ず **`Preserve Volume = OFF`** で作業・ポーズ検証する（`skin_garment.py` は自動でOFF化し、`check_mesh.py --check-weights --strict`・`inspect_avatar.py`・`check_poses.py --strict` はONを Hard Fail として検出する）。
2. **最大4ボーン制限・微小ウェイト掃除・正規化の順序**
   - VRChat（PC / Quest・Android 共通で実行時は最大4ボーンが標準）では、1頂点に5本以上のボーン影響があるとUnityが上位4本だけ残して機械的に切り捨てるため、関節の曲がり方がズレる。
   - 手直し後の確定手順は必ず **①不要グループ/非Deform除去 → ②`Clean (0.005〜0.01)` → ③`Limit Total (4)`（Deformのみ） → ④`Normalize All`（Deformロック） → ⑤再Clean/再正規化** の順で行う。
   - **Quest / Mobile 配慮**: 袖口に指ボーンが1%漏れる、襟に `Head` や `Hair_` が漏れるといった微小混入を断つことで、不要なボーン依存・SkinnedMesh負荷・引きつれを同時に防げる。
3. **Unity Humanoid と Twist ボーンの現実**
   - UnityのHumanoidリグは標準では `LowerArm_Twist` / `UpperArm_Twist` 等の補助ボーンを駆動しない。アバター素体側に `VRCRotationConstraint` 等で駆動されるTwistボーンが存在する場合に限り素体から継承する。素体にないTwistボーンを衣装側だけ独自に追加してもVRChatでは動かない（別途Constraint設計が必要）。
4. **BlendShape（Shape Keys）とスキニングの評価順**
   - Unityでは **BlendShapeが先に頂点を動かし、その後にSkinnedMeshRendererのボーンウェイトが適用**される。`Breasts_big` や `Foot_HighHeel` のように変位が大きいキーは、最大値・中間値（`0.5`）とポーズ（腕交差・胸揺れ・足首曲げ）の組み合わせで必ず検証する。
5. **素体非表示キー（`*_OFF` / `MA Shape Changer`）との役割分担**
   - 密着服で常時完全に隠れる胴体・太ももポリゴンまでウェイトだけで貫通0にするのは非効率かつ負荷増になる。**「常時隠れる素体は非表示キーで消す前提」＋「襟・袖口・裾・スリット・着脱境界のウェイトを徹底的に詰める」**設計を基本とする。

---

## 2. Robust Weight Transfer（距離・法線フィルタ＋Harmonic Inpainting）

単純な「全頂点への最近傍コピー＋一律ブラー」は、①密着部では素体とウェイトがズレて貫通する、②脇・股・裾では対向面や反対側脚のウェイトを誤吸着しブラーで汚染を広げる、という二律背反を起こす。

`skin_garment.py` は **SIGGRAPH Asia 2023 *Robust Skin Weights Transfer via Weight Inpainting*** に基づく2段階方式＋陰的コタンジェント平滑化を採用している。

1. **第1段階：高信頼マッチのみの直接コピー**
   - 三角化済み素体表面への最近傍距離が `--max-distance-mm` 以内、かつ衣装頂点法線と素体平滑法線の角度差が `--max-normal-deg` 以内、さらに中心線（`X=0`）を跨ぐ明らかな反対側吸着でない頂点だけを直接コピーする（密着部はボケない）。
   - 脇・股・スカート裾など意図的に素体から切り離して滑らかに繋ぎたい領域には、Vertex Group に **`--inpaint-mask InpaintMask`**（ウェイト `>= 0.5`）を塗って明示的に第2段階へ送れる。指定したグループ名（`--lining-group`・`--rigid-groups` も同様）がどの衣装にも塗られていなければエラーで止まる。部位ごとの対象頂点数はログの `MASK` で確認する。
2. **第2段階：コタンジェントラプラシアンによる Harmonic Inpainting**
   - 第1段階で弾かれた未マッチ頂点（脇の橋渡し・股・フレア裾・垂れ袖など）は、高信頼マッチ頂点を固定境界条件としてメッシュ接続トポロジー上の調和方程式を解き、滑らかに補間する（離散最大値原理により `[0, 1]` 外への飛び出しや負ウェイトが起きない）。
   - どの頂点もマッチしない孤立シェル（浮いたブローチ等）は、近傍の解決済み衣装頂点（または素体）から安全にフォールバックする。
3. **第3段階：陰的平滑化（Screened-Poisson）と `--fit` プリセット**
   - 陽的ステップ打ち切りのない陰解法 $(M + t L) W = M W_0$ を用い、`--preserve-bones` 固定頂点を動かさずに平滑化する。

| `--fit` プリセット | 距離上限 | 法線上限 | 平滑半径 | 適した衣装 |
|---|---:|---:|---:|---|
| `fitted` | 25 mm | 45° | **0 mm** | インナー、タイツ、靴下、タイトTシャツ（素体ウェイト完全一致を優先） |
| `standard`（既定） | 40 mm | 40° | **3 mm** | 標準トップス、パンツ、ジャケット、ワンピース |
| `loose` | 35 mm | 35° | **8 mm** | オーバーサイズ上着、ワイド袖、マント、ゆとりスカート |
| `legacy` | 無制限 | 180° | 14 mm | 比較・フォールバック用（通常は使わない） |

---

## 3. パーツ種別ごとのウェイト戦略

| パーツ種別 | 適切なウェイト方針 | `skin_garment.py` の指定例 |
|---|---|---|
| **密着服**<br>（インナー・タイツ・靴下・タイトT） | 素体ウェイトと極力一致させ、全面スムーズを掛けない。関節ループ位置を素体に揃える。 | `--fit fitted --mirror-x` |
| **ゆとり服・アウター**<br>（パーカー・上着・ワイド袖） | 距離・法線フィルタ＋インペインティングで脇・裾の誤吸着を遮断。多層重ね着は `--layer-chain` で内層を優先継承し、二重ブラーを避ける。 | `--fit standard --layer-chain --inpaint-mask InpaintMask` |
| **裏地・折り返し・厚み・パイピング** | **素体から独立転送しない**（法線が逆でズレて必ず貫通する）。表地を先に仕上げ、対応する表地から法線無視・平滑0で1:1コピーする。 | 別オブジェクト：`--lining-from OuterJacket`<br>同一メッシュ：`--lining-group Lining` |
| **硬質・剛体パーツ**<br>（ボタン・バックル・金具・ブローチ・靴底・ヒール） | 連結島ごとに剛体化する：<br>・**`centroid`（既定・推奨）**：島全体の平均ウェイト配列を全頂点へ統一適用。複数ボーン境界（胸・腰）でも布に追従しつつボタンが楕円に歪まない。<br>・**`single`**：最有力ボーン1本へ `1.0` 固定。肩金具・靴ヒール・ベルトバックル等。 | `--rigid-groups Buttons,Buckles --rigid-mode centroid`（または `single`） |
| **スカート・プリーツ・フリル** | 素体の脚（`UpperLeg`）を直接転送すると開脚・座りで中央が裂ける。**シンプルな筒状プロキシメッシュ**に綺麗なグラデーションや揺れボーンウェイトを作り、本番メッシュへ転送する。揺れボーン設計は [dynamics.md](dynamics.md) を参照。 | `--proxy-source SkirtProxy --fit fitted` |
| **襟・首周り** | 硬い立て襟・セーラー襟は **`Head` ボーンを除外**（`--exclude-bones Head`）して `Chest`/`Neck` 中心にする（首振り時の襟のグニャり防止）。柔らかいタートルネックのみ `Neck` へ滑らかに繋ぐ。 | `--exclude-bones Head,Hair_,Tail_` |
| **靴・ブーツ・ハイヒール** | 靴底・ヒール・硬い甲は `Foot`（先端のみ `Toe`）へ剛体寄りに配分し、`LowerLeg` や反対側脚の混入を遮断。`Foot_HighHeel` 等のShape Key併用時は `wrist_ankle` ポーズで足首の折れを確認。 | `--rigid-groups Heel,Sole --rigid-mode single --mirror-x` |
| **胸（`Breast_L` / `Breast_R`）** | 原則は素体の胸ボーンと同名マージ（または `MA Bone Proxy`）で**素体側PhysBoneに追従**させ、衣装側で別PhysBoneを二重駆動しない。張り感のあるアウターで `--breast-dampen 0.25〜0.5` を使う場合は、必ず **`breast_bounce` ポーズ＋最大胸Shape Key** で「乳ボロン（貫通）」が起きないか（または `Chest_2_OFF` 前提か）を確認する。 | `--breast-dampen 1.0,0.35` |

---

## 4. 左右対称化と手動 Weight Paint のコツ

1. **対称衣装は `--mirror-x` で強制ミラー**
   - 自動転送後の左右微差や反対側汚染（Plumの `Breast_L.001` / `Breast_L_Root` や `Skirt_L_01` 等の中置命名含む）は、`skin_garment.py --mirror-x` で `+X -> -X` へ厳密ミラーし中心線を `0.5 : 0.5` に揃える。
   - 対称設計の検証では `check_mesh.py --check-weights --strict --strict-symmetry` を回し、反対側汚染と左右非対称を Hard Fail として潰す。
2. **Blender UI で手直しするときの鉄則**
   - **T/Aポーズのまま静的に塗らない**：Armatureを `Pose Mode` にして実際に腕下げ・腕交差・しゃがみをさせた状態で、リアルタイムに崩れを見ながら修正する。
   - **筆でチマチマ塗らず `Gradient`（Linear Gradient）の引き算を使う**：まず影響範囲を `1.0` で通し、不要領域を `0.0` のグラデーションで抜くと裏側やフリルに塗り残しが出ない。
   - **肘・膝・脇の境界**：関節中心線に `0.5`（緑）の帯を綺麗に通し、脇下は `Chest` / `Shoulder` / `UpperArm` の3者でなだらかに逃がす。
   - **手直し後の締め**：`Clean (0.005)` → `Limit Total (4)` → `Normalize All`（`Lock Active` 解除、`Deform Pose Bones` 対象）を実行し、再度 `check_mesh.py --check-weights --strict` で確認する。

---

## 5. 視覚検証とVRChat実戦ポーズチェック

数値（`unassigned 0` / `<= 4` / `normalized`）が合格しても、**必ずウェイト可視化画像と実戦ポーズ画像を見る**。

1. **ウェイト可視化（`diagnose_topology.py`）**
   ```powershell
   blender -b blend/05_skinned.blend --factory-startup --disable-autoexec --python-exit-code 1 \
       --python scripts/diagnose_topology.py -- --garment Jacket --pose arms_down \
       --rig-profile config/rig.json --weights --compare-rest --out checks/05/weights
   ```
   - `*_weights_bones_*.png`（ボーン色分けブレンド）：袖が胴体色を拾っていないか、スカートが左右太もも色に割れていないか、表地と裏地の色が一致しているか、剛体ボタンが単一色かを一目で確認する。
   - `*_weights_health_*.png`（欠陥・構造マップ）：**赤**＝Hard欠陥（未割当・5本以上・未正規化）、**マゼンタ**＝反対側ボーン汚染、**オレンジ**＝左右非対称、**黄**＝4ボーン上限境界、**水色**＝単一ボーン1.0剛体、**灰**＝正常な2〜3ボーン混合。
   - 特定ボーンのグラデーション確認は `--weight-bone UpperArm.L`（青→水色→緑→黄→赤）を併用する。
2. **VRChat / FBT 実戦ポーズ（`check_poses.py --extended-poses`）**
   - 従来の基本ポーズに加え、以下を必ず点検する：
     - `arms_down`（72°＋肩10°＝自然な気をつけでの脇下・二の腕貫通）
     - `arms_up` / `arms_overhead`（肩すくめ・バンザイでの肩潰れ）
     - `arms_cross`（VR最頻動作：胸の前で腕交差したときの二の腕・胸干渉）
     - `elbows_bent` / `forearm_twist` / `upperarm_roll`（肘潰れ・キャンディラッパー）
     - `squat` / `sit` / `wide_stance` / `fbt_sit` / `back_bend`（FBTあぐら・開脚・後屈での股裂け・スカート貫通）
     - `breast_bounce`（胸ボーン揺れ変位×最大胸Shape Keyでの「乳ボロン」確認）
     - `neck_turn` / `wrist_ankle`（襟の首追従、袖口・靴・靴下の折れ）
