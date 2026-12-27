# <アバター名>

測定日: / 測定元ファイルとMD5: / 測定方法: `scripts/measure_avatar.py`
読み取れない項目は「未確認」と書く。

## 基本情報
| 項目 | 値 |
|---|---|
| アバター名 / 制作者 | |
| バージョン | |
| 元ファイルの場所 | |
| 配布ページ | |
| 素体の互換性 | |

## Armature
- ボーン数、Humanoidの対応表(Unityの`.fbx.meta`の`humanDescription`から)
- 衣装の付け根になるボーンのワールド座標(m)
- 揺れもの用など、衣装に転送しないボーン

## Body mesh
| オブジェクト | 三角形数 | Material slots | 用途 |
|---|---|---|---|

## Shape Keys
- 体型用(衣装側で追従が必要): 名前、動く頂点数、最大移動量
- 素体を隠す用(衣装の下でONにする)
- 既存衣装での命名

## 座標系・リグプロファイル
スケール / 正面軸 / Rest Pose（T または A・腕下げ角°） / 身長 / `measure_avatar.py --rig-profile-out` の対応状況

## 書き出し
- 元FBXの軸、UnitScaleFactor
- UnityのModelImporter設定
- 元に合うFBX export設定

## 上限
衣装に使える三角形数とMaterial数、計算の根拠

## 規約
| 項目 | 可否 | 条件 |
|---|---|---|
出典と確認日:

## 未確認
