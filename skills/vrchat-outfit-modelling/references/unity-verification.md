# UnityとVRChatの着用確認

着せ付けや動作確認が依頼に含まれるときに読む。対象アバター、対応環境、体型キー、着脱単位を確認し、複製プロジェクトで最終候補のPrefabを検証する。

## バッチで確認できる範囲

`OutfitCheck.cs` は任意の簡易検査に使う。FBXを入力するとプレビューMaterialでPrefabを作り、対象の各SkinnedMeshRendererにBlendshape Syncを追加する。ビルド時のボーン・ウェイト確認と体型撮影では、全パーツが対象に含まれたかログと画像を照合する。体型撮影では素体と衣装の値を別々に直接変更する。`-play 1` はAnimatorを無効にした状態でPhysBoneを動かす。必要な確認結果がすでにそろっていればこの実行は省く。

使う場合はエディタで開いていない複製で実行し、今回の `OUTFIT RESULT ok` と撮影画像を照合する。手調整したMaterial、同期やPhysBoneを再検査するときは、設定済みPrefabを入力にする。

## 保存済みPrefabの確認

質感は[lilToonの保存後の判定](liltoon.md#保存後の判定)に従い、同一条件で比較する。衣装単体で確認済みでも、着用後に変わったMaterialや描画条件は再確認する。

1. **全パーツとMaterial**。PrefabとModular Avatarの処理後に、対応する全SkinnedMeshRendererの骨格、ウェイト、描画状態、Materialスロットを照合する。付属衣装と並べた全身、縫い目やシワの寄り、開口部の表裏と透過を確認する。通常の描画条件で、画面端や揺れものの可動範囲で消える場合はBoundsを見直す。質感差はProbe Anchor、体型変化による陰影の段差はBlend Shape Normalsも調べる。
2. **素体からの体型追従**。各パーツのMA Blendshape Syncで参照元と対象キーを確認する。Edit Modeで素体側の値を変えて追従を確認し、Play Modeでは既存の操作や、検証用の複製で素体側だけを駆動するテスト用Animationから、全対応パーツが追従することを確かめる。対応するキーの中間値、組み合わせ、値を戻した状態を真横と問題箇所の寄りで見る。衣装側のキーを直接操作する撮影は、形状の確認に使う。[MA Blendshape Sync](https://modular-avatar.nadena.dev/docs/reference/blendshape-sync)
3. **着脱と揺れ**。着用・取り外し・重ね着で、穴、貫通、下の服に残る影、素体非表示の復帰を確認する。既存の切り替えがある場合は実際の操作でも確認する。MA Shape Changerを使ったときは、対象パーツと素体が正しく連動することを確かめる。動くパーツは[PhysBoneの確認](dynamics.md)も行う。
4. **対象環境ごとのSDK検証**。VRChat SDKのBuilderで、衣装を含むビルド後のアバター全体のPerformance Rank、警告、三角形数、Skinned Mesh、Materialスロット、テクスチャメモリ、PhysBoneを確認する。PCとQuest / Androidを対象にする場合は、それぞれのビルド対象で確認する。Android向けは `vrchat-avatar-blender-guide` の `references/limits.md` を参照し、対象に対応するMaterialと揺れものの設定で検証する。[対象環境の設定](https://creators.vrchat.com/platforms/android/cross-platform-setup/) · [Performance Ranks](https://creators.vrchat.com/avatars/avatar-performance-ranking-system/)
5. **VRChatクライアントでの動作**。依頼に含まれる場合はSDKのBuild & Testなどで、対象環境のクライアントで実際の着用、既存の操作、動きと見た目を確認する。UnityとSDKだけで確認した場合はクライアント欄を「未確認」とする。[VRChatのテスト手順](https://creators.vrchat.com/avatars/creating-your-first-avatar/)

## 完了の記録

対象アバターとPrefabの版、対象環境、見た姿勢・体型・着脱状態、確認に使った画像とログを残す。各環境のUnity着用、SDK検証、VRChat内動作に「確認済み」「要修正」「未確認」を付け、要修正の箇所と次に確認する条件を添える。
