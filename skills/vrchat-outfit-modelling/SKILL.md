---
name: vrchat-outfit-modelling
description: VRChatアバター用衣装および汎用3Dモデル（リグ付き衣装・小物・ハードサーフェス・プロップ）の設計、Blenderでの制作・検証・バグ切り分け、Unity/VRChatでの着用・動作確認に使う。依頼に必要な工程を選ぶ。デザイン、型紙、シルエット、シワ・ハードサーフェス造形、リトポロジー、UV、ベイク、質感、ウェイト、Shape Keys、貫通・変形・Constraint・Animatorバグ解析、FBX書き出し、Modular Avatar着せ付けが対象。
---

# 3Dモデル・VRChat衣装制作

## 制作の進め方

依頼に合う工程から始め、各工程の**完了条件**にある画像・ログ・ファイルを確認してから次へ進む。途中から始めるときは、使う入力に対応する既存の確認結果を再利用できる。変更で無効になった確認は[再検査](#変更時の再検査)する。

| 依頼 | 開始工程 |
|---|---|
| 新規制作 | デザイン未定は0、確定済みは1 |
| トポロジー・UV修正 | 3-B |
| 質感・ベイク・Material調整 | 4 |
| ウェイト・Shape Keys修正 | 5 |
| 変形・貫通・リグ不具合 | 6で症状を再現し、原因の工程へ |
| FBX書き出し／Unity着せ付け・検証 | それぞれ7／8 |

- 工程0・2・3-Aは画像を提示して承認を待つ。自動承認を指定された案件では、同じ画像と完了条件で作業者が判定し、根拠を記録する。
- 数値、画像、承認のうち各工程で求める確認を揃える。確認できない項目は「未確認」とし、実施できた範囲を報告する。
- 原本は複製で扱う。着手時に[作業場所](#出力先の固定全工程共通)と[原本の扱い](#データ保全transform統一ポリシー作業記録)を確認する。

## ルールの優先順位と品質ゲート

ユーザーの明示要件・納品仕様 → Hard Fail → Soft Warn の順で判断する。Hard Fail は修正して再検査する。Soft Warn は影響と採用理由を記録する。軽量化では、関節・貫通・非多様体 → 輪郭・開口部 → 主なシワ・硬い縁 → 裏地・微細装飾の順に優先する。

| 区分 | 判定 |
|---|---|
| Hard Fail | 非多様体（3面以上共有辺・非多様体頂点・ワイヤー辺）、重複頂点・孤立頂点・重複面、5角以上の面、法線不整合・裏返り、同一パーツ内の自己交差、UV欠損・範囲外・意図外の重複や反転・極端な狭マージン（2048pxで4px未満）、未割当ウェイト・Deform影響5本以上・合計≠1.0・Armature `Preserve Volume` 有効、未適用の非Armature Modifier（検査・ベイク・書き出しの形が食い違う）、書き出し時の非ゼロShape Key残留、Constraint循環参照、予算超過、FBX再import不一致、原本ハッシュ不一致・ローカルパス混入 |
| Soft Warn | 密度目安超過、`uv_used < 70%`、`uv_stretched_parts`（描いた円が2倍超の楕円になる面が部位の10%超）、6価以上の極、`uv_reuse` 属性で明示した意図的UV再利用、均一グリッド警告（`trim` / `accessory` / `hard_surface` / `prop` は免除）、意図的なCustom Split Normals、既存アバター由来のAnimator Write Defaults混在 |

**検査のFAILを誤検出として扱う条件**　検出点の全件を位置で分類し（裾より外の足、首・袖口の開口部、非表示キーで隠れる面など）、どれも見えないか正常である根拠を画像と件数で残したときに限る。最悪点だけの確認では足りない。1件でも説明できなければ未解決のFAILとして報告する。逆に、合格した検査が測っていない不具合も残るので、`RESULT ok` を着用品質の根拠にしない。

同じ症状に3回試して改善しないか他の部位が悪化したら、前段階のチェックポイントに戻って原因の仮説を切り替える。物理的な制約で解消できない姿勢が残るときは、画像とログを添えて対応範囲を相談する。

## 0　デザインを選ぶ

参考資料から丈・前後構造・重なり・素材・装飾密度を比較する。未確定なら正面と背面を同条件で原則3案作り、違いと変形上の注意点を添える。画像生成には観察特徴を文章で渡す。手順と環境別の代替は[画像生成と代替手順](references/image-generation.md)を参照する。

**完了条件**　採用画像、画像での選択、着脱単位と内側から外側への重ね順を記録した。単独で外さない部品は同じオブジェクトにまとめる。

## 1　対象と評価基準を決める

1. [対象プロファイル](references/target-profiles.md)と[上限表](references/limits.md)から対象環境とモデル種別を選ぶ。着用後の全体予算を `inspect_avatar.py` で見積もり、衣装に使える三角形・Material・VRAM・PhysBoneの枠を決める。
2. 既存アバターは `avatars/<avatar>.md` を参照し、未登録または原本が異なれば複製を `measure_avatar.py --rig-profile-out config/rig.json` で実測する。記録は[ひな形](avatars/_template.md)を使い、不明は「未確認」とする。
3. 対応する体型・姿勢、主要寸法と許容差を決める。歩行・着座・肘曲げは日常動作として必ず含める。脚をまたぐ細い裾や長い袖があれば、[開き方と逃がし方](references/dynamics.md#脚をまたぐ細身の長い裾)をこの時点で選ぶ。[素材設計](references/materials.md)に沿い、主素材とアクセントの陰影・光沢をどの部位・距離で確認するか記録する。

**完了条件**　`01_base.blend`、原本ハッシュ、対象・寸法・予算・素材の評価基準、リグ付きなら実測した `rig.json` が揃った。

## 2　シルエットを確認する

[採寸から見本造形まで](references/garment-form.md)を使い、肩・腰・取り付け面などの支点から、内層→外層の順にブロックアウトする。[揺れる衣装](references/dynamics.md)は自由範囲も決める。全身と寄りは `render_views.py --frame-file` の構図を以降も使う。

**完了条件**　粘土色の4方向・寄りで肩先、胸と腰の断面、丈、袖幅、開口、左右差を確認した。首元・袖口・裾の[隙間の寸法](references/garment-form.md#首元袖口裾の隙間)を決め、首まわりは前・斜め・横・後ろに分けて実測した。画像と仮定箇所を提示して承認を得て、`02_blockout.blend` と構図を保存した。

## 3-A　詳細造形の見本を作る

[造形手順](references/garment-form.md)に従い、見本の垂れ・ねじれ・シワ・縁の厚み・面取りを仕上げる。Clothは `simulate_cloth.py` でワールド1mの複製上で内層から計算する。腕下げ・肘曲げなどの仮ポーズはプレビューに使い、Rest Poseには焼き込まない。

**完了条件**　粘土色4方向、仮ポーズ、特徴部の寄りでシルエットと主な折れを確認した。画像で承認を得て `03A_high.blend` を保存した。

## 3-B　面を張り、UVを確定する

1. [トポロジー設計](references/topology.md)に沿って開口部・縫い目・関節から面を張り、裏地・Sharp Edge・UVシームを整える。`compare_shape.py` で見本との差を双方向に測って同構図で確認する。p95の初期目安は密着服1.0mm、標準服2.5mm、ハードサーフェス0.5mm。構造差や折り返しは別途記録する。
2. [UVワークフロー](references/uv-workflow.md)に従い、縫い目で切って型紙に近く展開する。フレアや膨らみの幅を残し、矩形化は等幅の帯などに使う。島の縮尺、向き、余白、`uv_part` を確認し、意図的な重複とBake用U+1オフセットは `uv_reuse` で明示する。`uv_stretched_parts` に出た部位は[歪みの原因](references/uv-workflow.md#部位ごとの歪みを直す)を調べて直す。
3. `check_mesh.py --strict` に加え、ワイヤー・表裏・欠陥画像で関節ループ、開口、法線、交差を確認する。衣装は `check_openings.py --strict` で、開口部から中が透けないことを確かめる。ベイク前なら形を直しても手戻りが少ない。続けて着用状態に `UV Grid` と[仮柄](references/uv-workflow.md#衣装の試し描きbake前目視)を貼り替え、正面・側面・背面・継ぎ目の寄りで伸び、線幅、柄合わせを見る。無地にも確認用の円や二重線を置く。

**完了条件**　数値検査と形状・表裏の確認を通過した。柄を描く部位に `uv_stretched_parts` が残らず、残した部位は理由を記録した。衣装では、確定予定のUV図と仮柄の着用画像を `checks/03B/uv/` に保存し、伸びやずれが残る箇所は展開または原画を修正して撮り直した。採用版を `03B_game.blend` に保存した。

## 4　ベイク・本描き・質感を仕上げる

**開始前**　衣装のベイクや本描きに入る直前に、使うUVと工程3-Bの仮柄着用画像が同じ版か、伸び・線幅・継ぎ目を確認済みかを照合する。画像がなければ既存UVでも[試し描き](references/uv-workflow.md#衣装の試し描きbake前目視)を行い、歪みやずれがあれば工程3-Bで修正する。既存マップを使ったShader設定のみの調整は、素材比較から始める。

1. [素材設計](references/materials.md)に従い、必要なNormal・AO・Curvatureを `bake_maps.py` で部品ごとに焼く。三角化する場合はベイク前に対角線を確定する。AO単体を見て実際の谷と異なる影があれば投影先や `--ao-source low` を比較する。
2. `sculpt_folds.py --export-only` で描画データを出し、確定UV上に編集可能な原稿を残す。`paint_garment.py` などでColorと対象Shaderに必要なマップを作る。ベイク済みの凹凸を補助シワ法線で重ねない。補助シワで形状を変えたら更新した形状で検査とベイクをやり直す。
3. 仮柄と最終柄を同じ構図で比べる。続けて、地色・柄だけの版と最終Materialを同じ照明で比較し、主素材の起伏・光沢の違い・反射の境界・縫い目を確認する。確認方法と修正順は[素材の比較と修正](references/materials.md#5-素材の比較と修正)に従う。

**完了条件**　必要なマップと[編集用データ](references/materials.md#衣装の手描き用データ)が揃い、柄や縫い線に破綻がなく、素材ごとの狙いを `checks/04/materials/` の比較画像で示せる。VRAMは予算内。対象Shaderで判断する効果は工程8へ引き継ぐ。

## 5　ウェイトと体型を合わせる

[ウェイト・スキニング設計](references/weight-painting.md)と[揺れる衣装の手順](references/dynamics.md)に従い、Rest Pose・全Shape Keysが0・非Armature Modifier適用済み・`Preserve Volume` OFFの作業コピーで `skin_garment.py` を実行する。密着度に応じて転送を選び、裏地は表地から同期、金具は剛体化、調整済みの揺れボーンは保護する。

**完了条件**　`check_mesh.py --check-weights --strict` で未割当0・影響4本以下・合計1.0・非Deformグループなしを確認した。ウェイトと変形の画像で誤吸着、左右、裏地、金具の追従を見て、Constraint循環0を確認し `05_skinned.blend` を保存した。静的プロップは工程5・6を省く。

## 6　姿勢と体型を変えて検査する

1. `check_poses.py` で対応する姿勢、複合・中間Shape Keys、層間を検査する。フレアや垂れる布は適切な `--cover-range`、`--outer-mode all`、`--separate-faces` で測る。画像と `COVERED`、`poke`、`near_opening`、`INTERSECTION` の位置を照合する。
   - 終了行 `RESULT check_poses` と `STATUS` で判定する。`FAIL` は修正する。`UNMEASURED` は測れていないので合格にせず、`--cover-range`・`--outer-mode`・`rig.json` のボーン対応を直して測り直す。`WARN`（面交差・開口部付近の貫通）は終了コード0でも、位置を画像で見て採否を記録する。
   - ボーンや部位がない正当な理由があるときだけ `--not-applicable 名前=理由` で `N/A` にする。
2. 素体との貫通検査だけで終えず、衣装自身の変形も `walk`・`sit`・`squat`・`elbows_bent` と、長い袖があれば `arms_cross` で測る。揺れる部位は、垂れた状態を `--pose-file` で再現した姿勢も加える。

   | 見る不具合 | 測り方 | 合格の目安 |
   |---|---|---|
   | 袖と帯など部品同士のめり込み | 別オブジェクトなら `check_poses.py --against 相手`、重ね着は `--check-layers`。同じオブジェクト内の部品は検査用複製で分けて `--against` で測る | 静止時になかった交差が、外から見える位置にない |
   | 襟・袖口・裾・重なりから中が透ける隙間 | `check_openings.py` を `rest`・`arms_down`・`neck_turn` と日常動作で実行し、`OPENING` の位置と向きを `render_views.py --face-orientation` で撮る（赤が見えたら穴） | `RESULT check_openings PASS`。意図した開きだけを理由付きで `N/A` にする |
   | 布と柄の伸び | `diagnose_topology.py --compare-rest --pose walk` など。JSONの `flagged` を `part` ごとに集計する | 柄のある面で辺の `maximum` が1.5以下（初期目安）。超えたら柄を貼った画像で確認し、構造かウェイトを直す |
   | 同じ部品の層の突き抜け（前合わせの上下など） | 姿勢を固定した検査用複製の自己交差と、柄を貼った寄り画像 | 下の層の色が表に出ない |

3. [バグの切り分け](references/rig-animator-constraints.md)で形・面の流れ・ウェイト・支点・体型キーを一つずつ調べる。変形後の自己交差は姿勢を固定した検査用複製で測る。素体非表示キーは必要な箇所だけ使い、開口や着脱時も確認する。

**完了条件**　対応する条件で見える貫通、開口部から中が透ける隙間、部品同士のめり込み、布と柄の伸び、関節のつぶれ、層の逆転、硬い部品の歪みを解消した。姿勢ごとの数値と画像を `checks/06/` に揃えた。未解消の条件は画像とログを添えて対応範囲を明示合意した。

## 7　FBXを書き出して再import照合する

`export_garment.py` で空セッションへappendし、作業ファイルから書き出し対象だけを選ぶ。目的に応じて `--static` などを使う。

**完了条件**　`REIMPORT matches`、予算内、ローカルパス混入なし、原本ハッシュ一致。ユーザーへパーツ別・合計三角形数と予算比、前回との差、Renderer・固有Material・スロット数、最終メッシュ検査と残件を報告する。FBXまでの依頼はここで引き渡す。

## 8　Unity・VRChatで着用を確認する

1. [Unity・VRChat着用確認](references/unity-verification.md)に従い、複製Unityプロジェクトに最終Material・MA Blendshape Sync・PhysBone・Collider・Probe Anchor/Boundsを設定し、Prefabを保存する。
2. 検査は保存済みPrefabを使う。着脱・体型追従・Bounds・VRAM・同期・SDK Performance Rankを確認する。バッチ検査を使う場合は `OutfitCheck.cs` の結果からAnimator（Write Defaults・競合・EX Parameters）、Constraint（循環）、PhysBone（上限・Play Modeの発振）を確認する。
3. [最終Materialの比較](references/liltoon.md#4-保存後の判定と-outfitcheckcs-の使い方)で、素材差・影・Normal・モアレ・透過を照明と視点を変えて確認する。バッチ検査の `OUTFIT RESULT ok` とは別に画像で判定する。

**完了条件**　依頼範囲の検査結果と着用・比較画像が揃った。Play Modeを行った場合は、全姿勢の正面・背面・側面を拡大して[着用画像の確認項目](references/unity-verification.md#着用画像の確認項目)を見て、不具合を工程5・6へ戻して直した。Unity、Play Mode、VRChatクライアントは実施した環境ごとに確認済み／要修正／未確認を記録した。

## 変更時の再検査

| 変更 | 再検査・再生成 |
|---|---|
| 形状・トポロジー・三角化 | メッシュとUVを再検査し、影響するベイク・マップ・ウェイト・Shape Keysを更新。姿勢を再検査しFBXを再書き出し |
| UV配置・シーム | UVの数値と仮柄の着用画像を再確認してから、依存するベイク・描画データ・全マップ・FBXを更新 |
| テクスチャ・Material | 同条件の質感比較。Unity確認が対象なら保存済みPrefabで再比較 |
| ウェイト・ボーン・Shape Keys | ウェイトと全対応姿勢・体型を再検査し、FBXを再書き出し。Unity確認が対象なら再検査 |

## 環境に応じた進め方

- シーン処理・撮影・ビルドが必要な段階でBlenderやUnityを起動する。UnityやGPUが使えなければ、Blenderでの再import・表裏・テクスチャ確認まで行い、Unity実機は未確認とする。
- Quest / Mobileは `VRChat-Mobile` の[対象プロファイル](references/target-profiles.md)と[モバイル用Shader](references/liltoon.md)を使う。Constraintは `VRCConstraint` に統一し、`OutfitCheck.cs -target MOBILE` で検証する。
- 非Modular Avatarや汎用PBR向けは、FBXと対象Shader用のPBRマップを渡す。Normalの向きは[素材設計](references/materials.md)で確認する。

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
| `deliverables/` | 検証済みの依頼成果物のみ。FBXは直下、使用する最終マップは `textures/`、改変用のUVガイド・部位マスク・レイヤー原稿は `edit/` にまとめる |

- 手順中のデータパスは案件ルート基準。実行時は絶対パスに解決し、同梱スクリプトはSkillの `scripts/` から呼ぶ。出力先を明示してから実行する。
- 標準出力と標準エラーを保存するときは `logs/<段階>_<処理名>_<連番>.log` にまとめる（例 `logs/06_check_poses_001.log`）。再試行は連番を進め、終了コードも確認する。比較用に残す検査結果は検査名の下に同じ連番のサブディレクトリを作る。
- **要件との照合**：引き渡し前に、対象環境での動作、トポロジー、UVと改変のしやすさ、見た目の自然さを、納品するFBXとテクスチャから撮り直した画像で一つずつ確認する。作業中の検査結果の転記で済ませず、弱い点は完成報告に書く。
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
| `scripts/check_openings.py` | 襟・袖口・裾・重なりの隙間から中が透ける箇所の検出（片面表示を想定、姿勢別） |
| `scripts/export_garment.py` | リグ付き衣装／静的プロップのクリーンFBX書き出し（非Deform整理・任意三角化）と再import照合 |
| `scripts/OutfitCheck.cs` | Unityバッチでの着せ付け・Animator/WD/Constraint/PhysBone監査・Aポーズ/Mobile対応・Play Mode発振確認 |
| `scripts/_common.py` / `_rig.py` | スクリプト群の共通ユーティリティ・リグ/ポーズ計算（単体実行しない） |
