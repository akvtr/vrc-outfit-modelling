# lilToon・モバイルシェーダーのMaterialと質感確認

[素材設計](materials.md)で決めた見え方を、対象環境のShaderで再現・比較する手順。着用・同期・Bounds・Animator/Constraint/SDK検証は [Unity・VRChat着用確認](unity-verification.md) を参照。

## 1. Materialを分ける基準

- 同じ描画方式で色・布目強さ・光沢だけが違うなら、共通Material＋マスクで試す（着脱別メッシュでもMaterial共有可）。
- 表裏設定（Cull）、不透明 vs Cutout vs Transparent、Shader種別、布目向き・縮尺差をマスクで扱えない場合のみスロットを分ける。
- 分割前後でスロット数・固有Material数・VRAM・Frame Debuggerの描画イベントを比較し、見た目差がない機能は無効化する。

## 2. lilToon（PC向け）の設定順と確認項目

最初はMain Colorのみの比較用Materialを保存し、同一メッシュで以下を1つずつ有効化して寄りで差を比べる。

| 機能 | 割り当てと確認 |
|---|---|
| Main Color / 2nd | 色画像は **sRGB ON**。2ndで細かな色むらを反復する場合はBlend Maskで金属・箔から除く |
| Normal Map | Texture Type = **Normal map**（sRGB OFF）。`X_Normal.png` を割り当てScaleを0から上げる。平坦部が荒れたら戻す |
| Normal Map 2nd | 反復織り目（Repeat）。Knitは編地のみ。Scale Maskで強度を分ける |
| Shadow | ShadowColor / 2nd / Border / Blurを調整。白地が濁るなら `X_ShadowColor.png` を使う。AOがColorに既にあれば遮蔽を重ねすぎない |
| Reflection / Anisotropy | SmoothnessとReflection Maskで金属と布を分ける。異方性光沢は視点回転でUV境界の飛びがないか確認 |
| MatCap | `X_MatCapMask.png`（または `X_Foil.png`）をBlend Mask、`X_MatCap.png`（または `X_FoilMatCap.png`）をMatCap Texへ。暗所での不自然な発光と白飛びを確認 |
| Rim Light / Outline | Normal由来の縞が出るなら `RimNormalStrength` を下げる。`X_OutlineWidthMask.png` で細紐や折り返しの二重線を抑える |

数値マップ・マスクは必ず **sRGB OFF**。縮小時のモアレ・ちらつきは Mip Maps → フィルタ → 圧縮 → 織り目強さの順で切り分ける。

光沢布と金属が同居する場合は、それぞれのマスクを単独表示して境界を確かめる。地色の近い別素材まで色域抽出に入る場合は、部位やデカールのマスクで分ける。まず布のShadowとNormalを整え、金属の反射を足す。光沢布にも別の反射が必要なら、対象Shaderと予算に応じてReflectionやMatCap 2ndを試す。各効果を切り替え、意図した部位だけで明部の幅や動きが変わるかを見る。

## 3. モバイル（Quest / Android）シェーダーの代替設定

モバイルでは **lilToonは使用不可**。必ず `VRChat/Mobile/*` を使う。
- **トゥーン衣装**: `VRChat/Mobile/Toon Lit`（軽量・MainTexのみ、影やAOはColorへ控えめに焼き込む）または `VRChat/Mobile/Toon Standard`（対応SDK版でNormal/Shadow/MatCapが必要な場合）。
- **リアル調・金具**: `VRChat/Mobile/Standard Lite` または `VRChat/Mobile/MatCap Lit`。
- **注意**: 透過（Cutout/Transparent）はモバイルで負荷が高く非推奨・制約が多いため、可能な限り不透明ジオメトリで設計する。

## 4. 保存後の判定と `OutfitCheck.cs` の使い方

1. 保存済みMaterial/Prefabを読み直し、全スロットのShader・Texture参照・Import Max Size・sRGB・Cull設定を照合する。
2. 同一カメラ・露出・メッシュで「Main Colorのみ」と「最終Material」を全身・中距離・接写で比較する。
3. **3光角＋視点移動**: カメラ固定で正面光・斜光・背面光（逆光）を切り替え、次に照明固定で視点を回して黒潰れ・白飛び・Normal凹凸反転・モアレ・透過ソート破綻を確認する。
4. `OutfitCheck.cs` はバッチ検証用の簡易Materialを生成する（既定は片面 `-cull back` で法線反転を見逃さない設計。両面布は `-cull off`、モバイルは `-target MOBILE`、独自ルックは `-materialPreset preset.json` を渡す）。本調整後は必ず **保存済みPrefab** を `-outfit` へ渡して検証する。
5. **手動確認の範囲**: `OutfitCheck.cs` の簡易設定では、PBR用のRoughness・Metallicや独自のMatCap 2ndは自動設定されない。保存したMaterialで機能の有効状態・マスク・強度を確認する。上記の比較撮影と[素材ごとの判定](materials.md#5-素材の比較と修正)はバッチ結果と分けて行い、Unity・Shaderの版、対象環境、比較画像、未確認項目を記録する。
