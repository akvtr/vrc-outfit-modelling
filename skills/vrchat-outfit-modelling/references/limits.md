# VRChatパフォーマンス上限・VRAM概算・命名基準

> 一部内容は [YabusameR/vrchat-skills](https://github.com/YabusameR/vrchat-skills) `vrchat-avatar-blender-guide/references/limits.md`（MIT License、詳細は [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)）を本Skillへ統合・拡張しています。

公式ドキュメント基準（2026年12月確認）。公開直前や上限ぎりぎりの場合は公式ページを再確認する。
- Performance Ranking: https://creators.vrchat.com/avatars/avatar-performance-ranking-system/
- Avatar Optimization: https://creators.vrchat.com/avatars/avatar-optimizing-tips
- Mobile Limitations: https://creators.vrchat.com/platforms/android/quest-content-limitations

全体のPerformance Rankは**最も悪い1項目**で決まる。ポリゴン数がGoodでもVRAMやPhysBoneがPoorなら全体がPoorになる。

## 1. 上限表（Excellent / Good / Medium / Poor）

| 項目 | PC | モバイル（Quest / Android / iOS） |
|---|---|---|
| 三角面 | 32,000 / 70,000 / 70,000 / 70,000 | 7,500 / 10,000 / 15,000 / 20,000 |
| テクスチャメモリ (MB) | 40 / 75 / 110 / 150 | 10 / 18 / 25 / 40 |
| Skinned Mesh | 1 / 2 / 8 / 16 | 1 / 1 / 2 / 2 |
| Materialスロット | 4 / 8 / 16 / 32 | 1 / 1 / 2 / 4 |
| ボーン | 75 / 150 / 256 / 400 | 75 / 90 / 150 / 150 |
| PhysBoneコンポーネント | 4 / 8 / 16 / 32 | 0 / 4 / 6 / 8 |
| PhysBone Affected Transforms | 16 / 64 / 128 / 256 | 0 / 16 / 32 / 64 |
| PhysBone Colliders | 4 / 8 / 16 / 32 | 0 / 4 / 8 / 16 |
| PhysBone Collision Check Count | 32 / 128 / 256 / 512 | 0 / 16 / 32 / 64 |
| EX Parameters（同期ビット） | 最大 **256 bit**（Bool=1, Int/Float=8） | 同左 |

### 目標の決め方
- **PC**: 70,000三角面を1でも超えるとVery Poor。衣装単体でのSkinnedMeshRenderer増加とMaterial増加を最小限に抑える。
- **モバイル**: 目標は **15,000面以下（Medium）**・VRAM **18〜25 MB以内**。20,000面はPoor上限であり、初期設定では他者から非表示になる。モバイルでVery Poorになると、個別表示されても **PhysBone・Contact・Constraintがすべて無効化** される。

## 2. テクスチャVRAMの概算式（段階4での事前チェック用）

圧縮HQ（PC: BC7 / Mobile: ASTC 4×4、いずれも約1 Byte/px）＋Mipmap（×1.333）で概算する。

```text
VRAM (MB) ≈ Width × Height × 1.0 × 1.333 / (1024 × 1024)
```

| 解像度（1枚あたり） | BC7 / ASTC 4×4（Mipmap込み） | DXT1 / BC1（Alphaなし約0.5 B/px） |
|---|---:|---:|
| 512 × 512 | 約 0.33 MB | 約 0.17 MB |
| 1024 × 1024 | 約 1.33 MB | 約 0.67 MB |
| 2048 × 2048 | 約 5.33 MB | 約 2.67 MB |
| 4096 × 4096 | 約 21.33 MB | 約 10.67 MB |

- 4096pxをColor + Normal + ShadowColorの3枚使うだけで **約64 MB** に達し、PC Good（75MB）の大半を衣装1着で消費する。Colorのみ2048〜4096px、Normal/AO/Maskは1024〜2048pxに抑える設計を徹底する。`inspect_avatar.py` でも概算VRAMを自動集計する。

## 3. モバイル（Quest / Android）で使えないもの
- シェーダーは `VRChat/Mobile/*` のみ（トゥーンは `VRChat/Mobile/Toon Lit` / `Toon Standard`）。**lilToon・Poiyomi等は不可**。
- Unity標準Constraint（**`VRCConstraint` を使う**）、Unity Cloth、ライト、カメラ、AudioSource、Dynamic Bone、Rigidbody、Collider、Joint。

## 4. リップシンク（15種：アバター本体・顔制作時のみ）
`vrc.v_` に次を付ける：`sil` `pp` `ff` `th` `dd` `kk` `ch` `ss` `nn` `rr` `aa` `e` `ih` `oh` `ou`。
衣装単体制作では不要（`inspect_avatar.py --mode outfit` で検査除外）。既存アバターの表情キー名はアニメーションが参照しているため変更しない。
