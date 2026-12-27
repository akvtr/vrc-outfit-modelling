# UVワークフロー（衣装・汎用3Dモデル共通）

> 基礎工程・テクセル密度・トリムシート設計は [arjun988/blender-skills](https://github.com/arjun988) `uv-workflow`（MIT License、詳細は [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)）を本SkillのVRChat・汎用3D要件へ統合・調整しています。

段階3-Bのトポロジー設計（[topology.md](topology.md)）と一体でUVを計画する。面を張り終えてから場当たり的にシームを切らない。

```text
UV設計(面張り中) → シーム配置(＋ハードエッジ分割) → 展開 → テクセル密度統一
  → パッキング・アトラス配置 → 反転・重複(uv_reuse)判断 → check_mesh.py 検証
```

## 1. シーム配置ルール

### 置く場所
- 実物の縫い目・パネル境界（脇線、肩線、袖ぐり、袖の内側、内股、後ろ開き中心線）
- 折り返しの裏側、帯や上着の下に隠れる線
- **ハードエッジ（Sharp Edge）と鋭角の角**: **Normal Bakeを行うメッシュでは、Sharp Edgeを挟んだ面を必ずUVシームで分割してアイランド間に余白を空ける**（繋がったままだとミップマップとTangent補間で角に黒い筋が出る。`check_mesh.py` の `sharp_edges_without_uv_seam` で自動検出）。

### 避ける場所
- 前後身頃の正面などプリント・柄が大きく乗る主面、視線が集まる正面の輪郭線
- 肘・膝・脇など大きく曲がる関節の屈曲中心そのもの

シームが辺ループに沿わず階段状になる場合は、展開前にトポロジー側を直す。

## 2. 展開方式の使い分け

展開前にスケール歪みを防ぐ（[SKILL.md のTransform統一ポリシー](../SKILL.md#データ保全transform統一ポリシー作業記録)に従い、素体0.01スケールの作業中メッシュは作業用コピーまたは均一スケール状態で展開し、本体行列だけ単独で崩さない）。

| 方式 (Blender UI) | 使う場面 | 注意点 |
|---|---|---|
| `Mark Seam` + `Unwrap` (`Angle Based` / `Conformal`) | **本番の基本**（身頃・スカート・パンツ・有機立体） | 曲面が多い布は `Angle Based`、平らな布の伸び抑制は `Conformal` も比較 |
| `Follow Active Quads` | **帯状・細長いパーツ**（襟リブ、袖口、折り返し、ベルト、リボン、トリム、縞柄の袖） | 水平・垂直の直線に整列し斜めジャギーを防ぐ。基準面を長方形に整えてから実行 |
| `Cube Project` | **箱型ハードサーフェス**（バックル・金具・建築/機械小物） | 展開後に重なりと向きを整理 |
| `Smart UV Project` | **段階2〜3の仮確認専用** | **最終UVには禁止**（細断によるミップマップ滲み・柄断絶の原因） |
| `Lightmap Pack` | 静的ライトマップ専用 | 動的Skinned Mesh（VRChatアバター等）では不要。静的建築アセットで第2UVが要求された場合のみ使用 |

展開直後に `UV Grid` / `Color Grid` と `Display Stretch` でチェッカーが正方形に近く、極端な伸びや斜行がないことを確認する。

## 3. テクセル密度 (Texel Density)

```text
Texel Density (px/m) = 解像度R × √(UV面積 / 3D面積[m²])
```

1. 同じMaterial（テクスチャ）を共有する全パーツを同時に Edit Mode で開き、`Average Islands Scale` で基準密度を揃える。
2. 至近距離で見るVRChatアバター衣装では固定値よりも、**同一アトラス内の見える面で密度が揃っていること**と、素体・付属衣装の解像感と乖離しないことを優先する。
3. 意図的に差を付けてよい範囲：胸ロゴ・襟元・顔近くの細部はやや広め、隠れる裏地・折り返し内側・単色小金具はやや小さめ（ただしミップマップ滲みを防ぐ余白は維持）。
4. `check_mesh.py` の `uv_texel_density_px_m`（`[5%, 中央値, 95%]`）と `uv_scale_5_95` で偏りを確認する。

## 4. パッキング・向き・マージン

- **マージン（パディング）**: アイランド間および0–1外周に **2048px基準で8〜16px以上**（UV単位 `0.004〜0.008`、4096pxでは16〜32px相当）。最小下限 **0.002 UV（2048pxで約4px）** を下回ると `check_mesh.py` で **Hard Fail** となる。
- **向き**: 主面（前後身頃・袖・スカート等）はUV上で **上を上（正立）** に保つ（布目・グラデーション・`paint_garment.py`・画像生成編集の安定化）。自由回転してよいのは方向性のない単色パーツ・裏地・小金具のみ。
- **充填率 (`uv_used`)**: 単体または共有アトラス合算で **70〜75%以上** が目安（Soft Warn）。マージンを削ったり主面を斜めに回転してまで無理に詰めない。

## 5. 共有アトラスとトリム帯

- **複数分離メッシュの共有アトラス**: 着脱単位でオブジェクトを分けつつMaterialを1枚にまとめる場合、全パーツを同時編集して密度を揃え、重複しない領域へ配置する。面属性 `uv_part`（整数）で部位を区別して段階4へ引き継ぐ。
- **トリム帯 (Trim Strips)**: 襟リブ・袖口・ベルト・リボン・レース縁は `Follow Active Quads` で水平／垂直に揃え、端へまとめて配置する（帯間も最低4px、標準8px以上）。

## 6. 反転・重複UV（`uv_reuse`）とBake前 `+1` オフセット

- **原則**: 非重複・非反転のユニーク0–1 UV（左右非対称シワ・Bake・`paint_garment.py` のため）。
- **例外（ミラー・重複再利用）**: 左右完全対称の靴・靴下・多数の同一ボタン・繰り返しトリムで解像度を稼ぐ場合に許可。
  1. コピー側の面だけに Face ドメイン整数属性 **`uv_reuse`** を付ける（`0`=参照元/通常、`1`=0–1へ重ねた再利用面、`2`=Bake用にU方向へ `+1.0` オフセットした面）。
  2. Bake時はコピー側を `U + 1.0`（`uv_reuse = 2`）へずらして `bake_maps.py` を実行する（`bake_maps.py` は0–1外のマスクを自動無視するため競合しない）。最終FBX出力前に0–1へ戻す（`uv_reuse = 1`）。
  3. `paint_garment.py` は0–1のみラスタライズするため、重複コピーは描画元から外すか片側のみ参照させる。
  4. `check_mesh.py --allow-uv-reuse` で `uv_reuse_faces` / `uv_bake_offset_faces` が想定面数と一致し、`uv_invalid_reuse_faces == 0` であることを確認し、実際の柄と法線の向きを目視照合する。

## 7. ターゲット固有制約

- **VRChat / リアルタイムゲーム衣装**: UDIM（1001, 1002...）は使わず、テクスチャごとに単一0–1空間へ収める。不要な第2UV（Lightmap UV等）は削除する。対象アバターのUV命名規約（例：Plumは `DiffuseUV`）があれば合わせる。
- **オフラインレンダリング / PBR背景等**: ターゲット仕様でUDIMや第2UVが明示要求された場合のみ使用する。

## 8. `check_mesh.py` による検証手順

1. 単体パーツ:
   ```powershell
   blender -b 03B_game.blend --factory-startup --disable-autoexec --python-exit-code 1 --python scripts/check_mesh.py -- \
       --garment Top --tex-size 2048 --uv-image uv_top.png --strict
   ```
2. 共有アトラス（複数分離パーツを非結合のまま一括検査）:
   ```powershell
   blender -b 03B_game.blend --factory-startup --disable-autoexec --python-exit-code 1 --python scripts/check_mesh.py -- \
       --garments Top,Jacket,Trim --kinds top,outer,trim --shared-uv --tex-size 2048 --uv-image uv_atlas.png --strict
   ```
   複数Materialスロットを持つオブジェクトで特定スロットのみ合わせる場合は `--uv-slot OBJECT INDEX` を併用する。

### 合格チェックリスト
- [ ] `UV`（共有時は `ATLAS` も）が `ok`（Hard Fail 0）
- [ ] `uv_out_of_bounds`, `uv_overlap_pixels`, `uv_flipped` が0（`--allow-uv-reuse` 指定面は目視照合済み）
- [ ] `uv_min_margin_px >= 8px`（2048px基準目標、最小4px未満はFail）かつ `uv_border_margin_px >= 4px`
- [ ] `sharp_edges_without_uv_seam == 0`（Bake対象メッシュ）
- [ ] `uv_texel_density_px_m` / `uv_scale_5_95` で見える主面の密度が揃っている
- [ ] 不要な `uv_layers` がなく、段階4用の `uv_part` 属性が設定済み
- [ ] `UV Grid` で極端な歪み・主面の逆さま・シーム断絶がない
