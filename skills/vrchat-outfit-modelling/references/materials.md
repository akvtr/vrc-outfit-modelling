# 素材設計・ベイク・質感制作（段階1・4詳細）

段階1で部位ごとの表現分担を決め、段階4で `bake_maps.py` と `paint_garment.py` を用いて一貫したテクスチャ一式を作る手順。

## 衣装の手描き用データ

[UVワークフロー](uv-workflow.md)で試し描きを終えたら、最終Colorと同じ解像度・原点で編集用の原稿を作る。

1. 最上段に非出力のガイドを置く。UVの外周と内部のワイヤーは個別に非表示にできるようにし、前後・着用者から見た左右・上方向・縫い合わせの合印を記す。細かい面線を消しても輪郭に沿って描ける状態にする。
2. 部位ごとの選択マスクを保存し、地色、総柄・プリント、縁取り・縫い線、シワの陰影を分ける。例えば色違いは地色だけ差し替え、同じ襟の線と陰影を再利用する。生成画像は下地として保持し、手描きの加筆を再生成で上書きしない。
3. 編集用レイヤーまたは位置の揃った透過PNG一式を作業記録に残す。出力時はガイドを隠し、島の外へ塗り足す。Color・Normal・各マスクを重ねて縁の位置を照合し、色替え後も柄と陰影がずれていないか確認する。

## 1. 部位別の素材出発点

| 素材の想定 | 輪郭・シワ（形状） | 表面・光・マップ設計 |
|---|---|---|
| 綿の平織り | 縫い止め周りの短い折れ、広い面の浅いたるみ | 細い縦横糸。光沢控えめ、白地の影に色を残す |
| 絹の薄地 / サテン | 支点から長く流れる山・丸い折り返し | 視点移動で流れる明部。白い筋をColorに固定しない。織り方向が分かれば異方性を検討 |
| デニム | 厚い縫い代、肘・股の角ある折れ | 斜め綾目＋稜線擦れ。裏色が違うなら裏地UVを分ける |
| ニット | リブで絞った膨らみ、伸び方向 | 編み目向き・大きさをリブと身頃で分ける（`--knit` は編地のみ） |
| 革 | 広い張り面＋曲げ部へ集中する折れ | シボ凹凸と擦れによるRoughness/Reflection差 |
| 金属・箔・ハードサーフェス | 金具は厚みと面取り、箔は下の布に追従 | 地金と反射/MatCapを分離。マスクで布への漏れを防ぐ。PBRは `Metallic/Roughness` 出力 |
| レース・シースルー（透過） | 外周の大きな波と自由端 | 糸と穴をAlpha分離。Cutout vs Transparentの描画順と遠距離縮小時の穴消失を確認 |

## 2. 情報の持たせ方（5層分担）

1. **形（Mesh）**: 全身で見える縁・裾の波・関節の折れ・金具の面取りはメッシュに残す。中距離で消える細部のみBakeへ移す。
2. **色と接触影（Color）**: 染め・柄・擦れをColorへ。襟下・帯縁・脇などの接触AOは弱く反映する。**着脱できる外層の影を内層へ焼き込まない**。光源方向の影を固定しすぎると逆光で破綻する。
3. **凹凸（Normal Bake ＋ 縫い目RNM合成）**:
   - 高密度見本から低密度メッシュへ `bake_maps.py` で隔離ベイクする（`{prefix}_BakedNormal.png`, `{prefix}_BakedAO.png`, `{prefix}_Curvature.png`）。
   - Normal向きは **Unity / VRChat / Blender = `--normal-orientation opengl` (`+Y`)**、**Unreal / DirectX = `--normal-orientation directx` (`-Y`)**。
   - **重要**: 同じメッシュに `BakedNormal` と `fold_field` の補助シワ法線を重ねると凹凸が二重化する。`paint_garment.py` は `--baked-normal` 指定時、既定で補助シワ法線を除外し、**BakedNormalと縫い目・ステッチ・デカールの凹凸だけをRNM合成**して `X_Normal.png` を出力する。
   - 裏地や隣の袖を誤投影する場合は `--cage` で専用ケージを渡すか、`--extrusion` / `--ray-distance` を調整する。
   - UV継ぎ目・脇・谷で黒い抜けや反対面写り込みがないか、左右斜光で確認する。
4. **織り目（2nd Normal / Tile）**: 反復する布目はシームレス小画像（512px目安）へ分ける。実寸ベースでTilingを計算する（例：UV上の10cmが0.08で、その間にタイル2枚置くなら `Tiling = 2 ÷ 0.08 = 25`）。
5. **反射・MatCap・PBR**:
   - アニメ調（lilToon）: `paint_garment.py --maps` で `_ShadowColor`, `_AO`, `_MatCapMask`（または互換の `_Foil`）, `_OutlineWidthMask` を出力する。`paint.json` の `"shadow_style"` で影色ティントを作品に合わせて設定する（紫影固定にしない）。金属・光沢部の色域抽出は `"matcap_color_range"` またはデカールの `"matcap_mask": true` で汎用指定する。
   - PBR（Unity Standard / URP / Unreal）: `paint_garment.py --maps --pbr` と `paint.json` の `"pbr"` 指定で `_Roughness.png` と `_Metallic.png` を出力する。

## 3. 透過・半透明マテリアル（Cutout / Transparent）の設計・検証

- **Cutout（Alpha Clip）を優先**: レース、穴あき生地、フリル端、刺繍の抜きはZ-Bufferに書き込める **Cutout** を優先する（描画順破綻・ソート逆転が起きにくい）。遠距離のMipmapで穴が潰れたり消えたりしないか `Alpha Cutoff` と線幅を確認する。
- **Transparent（半透明）を使う場合**: シースルー、オーガンジー、ガラスなど本当に半透明が必要な箇所だけ独立Materialへ分離し、不透明メッシュとは別スロットにする。
  - **ZWrite / RenderQueue確認**: 裏面と表面が交差・重なり合うと描画順が逆転して奥の面が手前へ飛び出す（Alpha Sorting破綻）。必要に応じて裏表2パス描画（lilToonの透過設定）やZ-Prepassを検討し、**視点を360°回転させて破綻がないか** Unityで確認する。

## 4. 描画データ出力とテクスチャ生成手順

1. `sculpt_folds.py --garments Top,Jacket --body Body_base --export-only --data build/paint.npz` でUV・法線・タンジェント・接触遮蔽・部品境界曲線を書き出す（補助シワを足す場合のみ `--design config/design.json --out blend/04_folded.blend` を使用し、実行後に `check_mesh.py --strict` を再確認）。
2. `bake_maps.py --low Top,Jacket --high Top_High,Jacket_High --body Body_base --out-dir build/bakes --prefix Outfit --size 2048` で見本からNormal・AO・Curvatureを焼く。
   - 黒い縞がAO単体にも出る場合、同じ素体・解像度・遮蔽距離で `--maps ao --ao-source low --prefix OutfitLow` を追加して別名で焼く。見本と投影先が近接する箇所で、実際の谷や接触部に対応しない影が消えるか、必要な陰影まで失われないかを見比べる。
   - 直接ベイクを採用したら、後続の `--baked-ao` に `OutfitLow_BakedAO.png` を指定し、Colorと関連マップを再生成する。NormalとCurvatureは見本からの投影を維持する。両方で異常が残れば、面の交差・法線・UVの重複を再点検する。
3. 必要に応じて [画像生成と代替手順](image-generation.md) で原画・柄・MatCapを用意する。
4. `uv run paint_garment.py --data build/paint.npz --paint config/paint.json --out build/textures/Outfit_Color.png --size 1024 --baked-normal build/bakes/Outfit_BakedNormal.png --baked-ao build/bakes/Outfit_BakedAO.png` で試作し、問題なければ最終解像度（2048〜4096px、VRAMは [limits.md](limits.md#2-テクスチャvramの概算式段階4での事前チェック用) で確認）でColorと `--maps` を出力する。
5. 縫い線・ステッチの継ぎ目（UVシーム両側の幅一致）、柄の縦横比（基準線からの距離と比率）、遠景での色面視認性、近景での縫製細部を確認し、[lilToonとモバイル質感](liltoon.md)（PBR案件はターゲットエンジン）へ進む。

## 5. 素材の比較と修正

1. **比較箇所を決める**。段階1の参考画像から、主素材の広い面、折れや重なり、異素材が接する境界を選ぶ。単一素材なら平坦部と折れた部分を比べる。意図的に影や光沢を抑える作風では、残したい形や色面の境界を基準にする。
2. **条件を揃える**。メッシュ・ポーズ・カメラ・照明・露出・色管理を固定し、同じShaderで地色と柄だけの版、調整版を撮る。改修時は旧版も残す。全身で明暗のまとまり、中距離でひだや素材の違い、接写で縫製や織り方向を確認する。柄が強いときは一時的に柄を外し、布の起伏が残るか見る。
3. **原因ごとに直す**。粘土色でも形が読めなければ段階2〜3へ戻る。形が読めるなら下表から該当する要素を一つずつ変え、同じ構図で見直す。全体へのノイズ追加や高解像度化だけでは、折れの位置や素材ごとの反射は変わらない。

| 見え方 | 最初に確認すること | 修正後の目安 |
|---|---|---|
| 白布が一面白く、暗い布は柄しか見えない | 露出と地色の明暗の余裕、Shadowの境界、AOの二重適用。縫い止めからの折れと重なりに沿って陰影を調整 | 明部にも谷の色が残り、暗部でも山と谷を追える |
| 綿・光沢布・金具が一様に光る | 素材マスクを単独表示し、反射を一つずつ切る。綿は弱く拡散した明部、サテンは折れに沿う帯、金具は面取りに沿う反射へ調整 | 視点を変えると明部の幅・強さ・移動に違いがあり、隣の布には漏れない |
| 刺繍や留め具が平らな印刷に見える | 糸の盛り上がりはNormal、固定部の接触は局所AO、輪郭に出る厚みは形状へ分ける。印刷や箔には一律に厚みを付けない | 斜光で縁と地布の関係が読め、逆光で固定した白線や黒縁が残らない |
| 近くで砂目に見え、離れるとちらつく | UVの実寸、織り方向、Normal強度、Mip Mapsを確認。布目を金具やプリントと分ける | 接写で織りが読め、離れると自然に色面へ馴染む |

4. **根拠を残す**。`checks/04/materials/` に比較画像を保存し、作業記録に「部位・狙い・変更点・画像で確認した差・未確認の効果」を記す。`render_views.py --texture` はColorのセル調確認用。反射やNormalはマップを接続したMaterialで確認し、Unityの判定は[保存後の比較手順](liltoon.md)に従う。
