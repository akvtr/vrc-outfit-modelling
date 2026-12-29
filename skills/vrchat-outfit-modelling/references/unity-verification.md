# UnityとVRChatの着用・動作検証（段階8詳細）

着せ付け、Modular Avatar処理、シェーダー見た目、Animator・Constraint・PhysBone、SDK検証が依頼に含まれる場合に実行する。必ず既存Unityプロジェクトの**複製**で作業し、元のプロジェクトを書き換えない。

## 1. `OutfitCheck.cs` バッチ検査の範囲とオプション

複製プロジェクトの `Assets/Editor/` に `OutfitCheck.cs` をコピーし、**Unityエディタを閉じた状態**で実行する（描画にGPUが必要なため `-nographics` は付けない）。

```powershell
$root = (Get-Location).Path  # Run from the project workspace root
Unity.exe -batchmode -quit -projectPath "$root/unity/COPY_PROJECT" -logFile "$root/logs/08_unity_001.log" -executeMethod OutfitCheck.Run `
    -avatar Assets/.../Avatar.prefab -outfit Assets/.../Outfit.fbx -body Body_base `
    -texture Assets/.../Outfit_Color.png -keys Breasts_big,Waist_slim -hide Chest_2_OFF `
    -target PC -cull back -restPose T -toggleCheck 1 -outDir "$root/checks/08/unity"
```

| 引数 | 用途とデフォルト |
|---|---|
| `-target PC\|MOBILE` | 対象環境（既定 `PC`）。`MOBILE` では非Mobileシェーダー、Unity標準Constraint、Mobile PhysBone上限違反を自動検出 |
| `-shader NAME` | 簡易Material用Shader指定（既定：`PC` は `lilToon`→`Standard`、`MOBILE` は `VRChat/Mobile/Toon Lit`） |
| `-cull back\|off` | 既定 `back`（裏返り面を隠蔽しない）。意図的な両面布のみ `off` を指定 |
| `-restPose T\|A` / `-aPoseAngle 35` | Aポーズアバターでの腕角補正（既定 `T`） |
| `-materialPreset path.json` | 簡易Materialの影色・リム色・輪郭色プリセットJSON |
| `-fullView` / `-closeView` | カメラ直交サイズ（省略時は衣装Boundsから自動計算） |
| `-ownRoots R1,R2` | 衣装専用ボーン根の検証＋Play Mode時のPhysBoneチェック |
| `-play 1` / `-keepAnimator 0\|1` | Play ModeでPhysBone動作と終盤20フレーム発振を検証（`-quit` を外す）。Animator実動作も見るなら `-keepAnimator 1` |
| `-toggleCheck 1` / `-hideParts P1,P2` | パーツ別OFF時の穴・影残り撮影 |

手調整したMaterial・MA Blendshape Sync・PhysBone・MA Mesh Settingsを検証するときは、FBXではなく **保存済み `.prefab`** を `-outfit` へ渡す。FBXを渡すと、手設定を含まない確認用のPrefabと簡易Materialを `Assets/OutfitCheck_Generated/` の新しいフォルダに毎回作る（場所はログの `OUTFIT GENERATED`）。既存のPrefab・Materialは上書きしないが、テクスチャとFBXのImport設定は検査用に変更する。

## 2. 保存済みPrefabの必須確認項目

1. **全パーツ・Material・Bounds・Probe Anchor**
   - NDMF / Modular Avatar処理後の全SkinnedMeshRendererで、ボーン欠損なし、Materialスロット・Cull・透過ソート・Shader正常、画面端や揺れ時に消えないBounds、複数Renderer間の統一Probe Anchor（MA Mesh Settings）を確認する。
   - 質感比較は [lilToonとモバイル質感](liltoon.md) に従う。
2. **素体からの体型追従（MA Blendshape Sync）**
   - Edit ModeおよびPlay Mode（素体側のみを駆動する既存操作または検証用テストAnimation、`-keepAnimator 1`）で、全パーツが単独・複合・中間値（0.5）・0復帰まで追従することを確認する。
   - 体型変更時の陰影段差はFBXインポートの `Blend Shape Normals`（`None` / `Calculate` / `Import`）を比較する。
3. **着脱・素体非表示（MA Shape Changer）**
   - 着用・取り外し・重ね着で穴・貫通・下の服の影残り・素体非表示の復帰を確認する。
4. **Animator / Constraint / PhysBone監査（[rig-animator-constraints.md](rig-animator-constraints.md)）**
   - `OUTFIT ANIMATOR`: FX等レイヤーの **Write Defaults統一**（ON/OFF混在がないか）と、複数レイヤーによる同一BlendShape/Active競合がないか確認。
   - `OUTFIT EX_PARAMS`: 同期ビット合計 **256 bit以下**・重複名なし。
   - `OUTFIT CONSTRAINTS`: `cycles=0`、外部/null参照なし、MobileでUnity標準Constraintが0。
   - `OUTFIT PHYSBONE_TOTALS` / `PLAY_SETTLE`: 上限以内、発振（`max_tail_deg_per_frame > 3.5`）なし。
5. **VRChat SDK Builder 検証**
   - PC / Android（Quest）それぞれのビルド対象で、アバター全体のPerformance Rank、警告、三角面、SkinnedMesh、Materialスロット、テクスチャVRAM、PhysBoneを確認する。
6. **VRChatクライアント実機確認**
   - 依頼に含まれる場合はBuild & Testで実機確認する。Unity＋SDK止まりの場合は「VRChatクライアント実機：未確認」と明記する。

### 着用画像の確認項目

`OUTFIT RESULT ok` と `PLAY_SETTLE` は設定不備と発振しか見ていない。Play Modeの全姿勢を1枚ずつ拡大して確かめる。縮小した一覧だけでは、めり込みと柄の崩れを見落とす。

- **首元・袖口・前合わせ**: 左右の斜め前、斜め上、真後ろから寄って撮り、襟が首から浮いていないか、奥に暗い穴・背景・別の部品が見えないか。首を回した姿勢も見る。前髪や横髪で隠れる場合は髪を非表示にする。
- **歩行・開脚**: 裾の柄が横に伸びていないか、下の層がまだらに表へ出ていないか、すねが布を突き抜けていないか。
- **肘曲げ・前ならえ・腕下げ**: 袖が帯・帯結び・胴を通り抜けていないか。背面と側面も見る。
- **着座・しゃがみ**: 膝と腰で布が潰れたり、筒を折った形になっていないか。
- **回転**: 袖や裾が体の反対側へ抜けていないか。

## 3. 環境別フォールバック

- **GPUなし / リモート環境でUnity描画不可**: バッチレンダリングを無理に走らせず、Blender段階7までの照合＋Unity C#静的監査可能範囲のみ実施し、実機描画・Play Modeを「未確認」として報告する。
- **Modular Avatar非導入 / 汎用Unityプロジェクト**: `OutfitCheck.cs` を使わず、FBXを標準Import（Read/Write ON、Scale Factor 1、BlendShape Normals確認）してHumanoidリグ・Material・BlendShape・Shader描画を直接確認する。

## 4. 完了記録
対象アバターとPrefabの版、対象環境、確認した姿勢・体型・着脱状態、ログと画像を残し、「Unity着用」「Animator/Constraint」「SDK検証」「VRChat実機」ごとに **確認済み／要修正／未確認** を明記する。
