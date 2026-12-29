# AGENTS.md

3Dモデル・VRChat衣装制作のClaude Code Skillを開発するリポジトリ。概要と動作環境は [README.md](README.md) を見る。

## 構成
- `skills/vrchat-outfit-modelling/`: 配布するSkill本体。特定の衣装や単一アバターに依存しない汎用内容だけを置く。
- `~/.claude/skills/vrchat-outfit-modelling/`: 実際に読み込まれるコピー。自動同期されないため、Skill更新後は `.\install.ps1`（macOS/Linuxは `./install.sh`）で反映する。
- `tests/`: 購入素体を一切使わない合成プリミティブによる自動回帰テスト。
- `work/`: 手元の試作置き場（Git対象外）。個別衣装の寸法や生成物はここに置き、Skill本体へ入れない。

## 守ること
- 購入したアバターの素体を含むファイル（`.blend`、`.fbx`など）をコミットしない。`git add -f` も使わない。
- 元のアバターファイルと既存のUnityプロジェクトを変更しない。複製で作業し、元ファイルのハッシュを前後で照合する。
- `avatars/*.md` の値は実測か出典のあるものだけにする。分からない項目は「未確認」と書く。
- 確認画像では、素体が見える部分に仮の服を着せる。
- MIT外部スキル由来の記述・コードは本Skillへ直接統合して矛盾を解消してよいが、著作権表示と帰属表は [THIRD_PARTY_NOTICES.md](skills/vrchat-outfit-modelling/THIRD_PARTY_NOTICES.md) に正確に維持する。

## 書き方
- `SKILL.md`、`avatars/`、`references/`、READMEは日本語。UI名は英語表記（Shape Keys、Weight Paint、Write Defaultsなど）。
- コードとコメントは英語。コメントには理由を書く。
- `SKILL.md` には手順・品質ゲート・優先順位・理由を書き、アバター固有値は `avatars/`、詳細手順は `references/`、引数説明は各スクリプト先頭に置く。重複や矛盾を生まないよう単一の正本を維持する。
- スクリプトの追加・削除・改名をしたら、`SKILL.md` の「同梱スクリプト」と下の確認表・`tests/run_tests.py` も同時に更新する。
- 対応アバターを増やしたら、READMEの表に足す。

## 変更の確認
- 文書の変更は差分・内部リンク切れ・関連手順との整合を確認する。
- スクリプトの変更は、まず `python tests/run_tests.py` で合成フィクスチャの全スクリプト回帰テストを通し、必要に応じて `work/` の実衣装でも画像と出力を確認する。

| スクリプト | 合格の目安 |
|---|---|
| `measure_avatar.py` | シーンを変更せず `HEIGHT_M` / `RIG_DETECT` / `MESH` を出力。`--rig-profile-out` で `rig.json` を生成 |
| `inspect_avatar.py` | シーンを変更せず `== アバター検査` で面数・推定VRAM・ランク・非多様体・循環参照を出力（`--mode` 切替可） |
| `simulate_cloth.py` | 1m複製でシミュレーション保存し、仮ポーズ撮影（`elbows_bent` X軸含む）が破綻しない |
| `check_mesh.py` | 単体・複数パーツで `TOPOLOGY`・`DENSITY`・`POLYGONS`・`UV`（共有時は `ATLAS`、局所歪みは `uv_stretched_parts`）・`--check-weights`（LBS/`Preserve Volume`・中置 `_L_` 含む対称性・`--strict-symmetry`）を判定。`--strict` がHard Failと `UNMEASURED`（Armatureなしの `--check-weights`）で終了コード2を返す |
| `compare_shape.py` | 双方向の `p95_mm` / `max_mm` を出力し、上限超過時にエラー終了する |
| `diagnose_topology.py` | `POSE.json` と6方向画像を出力。`--folds`・`--compare-rest`・`--highlight-defects`・`--weights`・`--weight-bone` が機能する |
| `render_views.py` | 4方向、ワイヤー、セル調、`--face-orientation`、`--closeup-bone` が破綻なく撮れる |
| `bake_maps.py` | `_BakedNormal.png` / `_BakedAO.png` / `_Curvature.png` を出力（OpenGL/DirectX対応、パーツ隔離） |
| `sculpt_folds.py` | `--export-only` および補助シワ実行後に `paint.npz` を出力し、`check_mesh.py --strict` の `self_intersections` が0 |
| `paint_garment.py` | Colorと `--maps`（BakedNormal使用時は補助シワ法線を二重合成しない、`--pbr` 出力可）が正常生成される |
| `skin_garment.py` | Robust Weight Transfer（距離・法線フィルタ＋調和補間・陰的平滑）、`--fit`・`--inpaint-mask`・`--lining-from`/`--lining-group`・`--rigid-groups`・`--proxy-source`・`--mirror-x`・`--clean-non-deform` が動作し `Preserve Volume` OFF・`unassigned 0`・`<=4`・`unnormalized 0` |
| `check_poses.py` | T/Aポーズ・VRChat/FBT姿勢（`arms_cross`/`breast_bounce`/`fbt_sit`/`wrist_ankle`等）・複合/中間Shape Key・`--check-layers`・`--cover-range`・`INTERSECTION` が動作し、`STATUS`・`RESULT` が `FAIL`/`UNMEASURED`/`WARN`/`N/A` を区別して `--strict` は前2者で終了コード2を返し、`REST` 固定アーマチュア自動 `POSE` 評価と `Preserve Volume` 警告が機能する |
| `check_openings.py` | 首から浮いた襟は `OPENING` と `FAIL`（`--strict` で終了コード2）、首に沿う襟は `PASS`、`--not-applicable` は `N/A` になる |
| `export_garment.py` | `Pin` 等の非Deformグループを安全整理し、`REIMPORT matches`・`REPORT` を出力（`--static` / `--triangulate` 含む） |
| `OutfitCheck.cs` | 複製プロジェクトで `OUTFIT RESULT ok`、Animator/WD・EX Parameters・Constraints・PhysBone発振ログと画像を照合 |

- 数値が合格でも必ず画像を見る。確認できなかった項目（Unity実機・VRChatクライアント等）は「未確認」として報告する。
