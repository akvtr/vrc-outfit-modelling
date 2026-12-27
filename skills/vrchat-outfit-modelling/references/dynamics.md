# 揺れる衣装・補助ボーンの制作と確認

密着服や剛体プロップには不要な揺れボーンを増やさない。揺れる部位（長い袖・フレアスカート・マント・リボン・紐）で参照する。

## 1. 段階2・3：支点と自由範囲の設計

| 部位 | 固定する所（体追従） | 自由に動かす所（衣装ボーン） | 特に見る姿勢 |
|---|---|---|---|
| 長い袖 | 腕に沿う筒 | 腕の下から垂れる布と縁取り | 腕下ろし、前ならえ、手首ひねり |
| スカート・マント | 腰・肩の縫い付け線 | 前後左右のひだと裏地 | 開脚（`wide_stance`）、深いしゃがみ、着座 |
| リボン・紐 | 結び目や留め具 | 垂れた先 | ひねり、回転（左右交差しないか） |

仮ポーズで垂れ方を見せた場合は仮ポーズと明記し、**傾けた角度をRest Poseへ焼き込まない**（Unityで重力や腕回転が二重適用される）。

## 2. 段階5：ボーン作成・ウェイト配分・変形追跡

1. 作業用ArmatureをEdit Modeで開き、支点の体ボーンを親にして Keep Offset で衣装専用の根を作る。既存ボーンの位置・名前・Rollは変更しない。衣装ボーンには衝突しない固有接頭辞（例：`Swing_`）を付け、ウェイトを持つボーンは `Deform` を有効にする。
2. 支点から先端へ曲がる節を置き、幅広の布は複数列を並べて向きとRollを揃える。
3. 素体から `skin_garment.py` で転送後、Weight Paintで支点は体側、先端は衣装側へ数ループかけて連続移行する。表地・裏地・縁飾りの対応点は同じ配分に揃える。硬い留め具は拡縮しない1ボーンへ1.0固定する。
4. 再転送時は `skin_garment.py --preserve-bones Swing_ --clean-non-deform --check-symmetry` で衣装ボーンを保護し、残りの枠と重みを素体から補う。
5. `check_mesh.py --check-weights --strict` で **未割当0・Deform影響4本以下・合計1.0・反対側ボーン汚染なし** を確認する。
6. `diagnose_topology.py --out checks/05/topology --compare-rest --rig-profile config/rig.json` で、静止時比の圧縮（青）・伸長（赤）・両方（紫）を補正前後で追跡する。一列だけ潰れるならウェイト遷移幅を広げ、橋渡し面が折れるなら節位置にループを移す。手動振り確認はボーン追従までとし、PhysBoneの遅れ・衝突・発振は段階8のPlay Modeで確認する。

## 3. 段階6：揺れる布の分離測定と層間貫通

統合された `check_poses.py` で、まず全体と層間（`--check-layers`）を測り、必要に応じて `--separate-faces` で揺れる布を分離測定する。
- フレアスカート・マント・ワイド袖など素体から6cm以上離れる布では、必ず **`--cover-range 0.20`（適宜調整）** と **`--outer-mode all`** を指定し、自動被覆の抜けを防ぐ。
- `POSE`・`SEPARATE`・`LAYER`・`INTERSECTION`（面ペア数と座標サンプル）と出力画像を照合し、`--extended-poses`（`forearm_twist`, `upperarm_roll`, `wide_stance` 等）および複合・中間体型キー（`A+B`, `C@0.5`）も確認する。

## 4. 段階7・8：書き出しとPhysBone設定・発振検査

1. `export_garment.py` はウェイトを持つボーンとその祖先だけを残すため、無ウェイトの末端目印ボーンは省略される。Unity側の `VRC Phys Bone` の **`Endpoint Position`** に最後の節から布端までのローカルベクトルを設定し、Gizmosで向きと長さを確認する。
2. 各根に `VRC Phys Bone` を配置し、`Root Transform` を合わせる（枝分かれの根を固定するなら `Multi-Child Type: Ignore`）。
3. `Gravity` → `Pull` → `Spring` → `Limit Type / Angle` の順に**1項目ずつ**調整する。胴・太もも等の `VRC Phys Bone Collider` を衣装Prefab内に置く場合は `MA Bone Proxy` で追従先を指定し、静止時の押し上げと屈伸時のすり抜けを両確認する。
4. **上限確認（[limits.md](limits.md)）**: コンポーネント数だけでなく **Affected Transforms・Colliders・Collision Check Count** をPC/Mobile上限内に収める。
5. **設定済みPrefab** でPlay Modeを確認する（バッチ時は `OutfitCheck.cs -outfit Assets/.../Saved.prefab -ownRoots ... -play 1`）。
   - ログで `OUTFIT PHYSBONE`、`OUTFIT PHYSBONE_TOTALS`、`OUTFIT PLAY manager True`、`OUTFIT PLAY_SETTLE <pose> max_tail_deg_per_frame=...`（`> 3.5 deg/frame` なら発振/ジッターを疑いコライダーとSpringを再調整）、`OUTFIT PLAY done`、`OUTFIT RESULT ok` と全角度画像を照合する。
   - 連続した振動・戻りの質感はGameビューで動的に確認し、未確認の姿勢は残件に記す。
