# AGENTS.md

VRChat衣装制作のClaude Code Skillを開発するリポジトリ。概要と動作環境は[README.md](README.md)を見る。

## 構成
- `skills/vrchat-outfit-modelling/`: 配布するSkill本体。どの衣装やアバターにも使える内容だけを置く。
- `~/.claude/skills/vrchat-outfit-modelling/`: 実際に読み込まれるコピー。自動では同期されないので、Skillを直したらREADMEの手順で更新する。
- `work/`: 手元の試作置き場。Gitの対象外。その衣装だけの寸法や形、生成物はここに置き、Skillには入れない。

## 守ること
- 購入したアバターの素体を含むファイル(`.blend`、`.fbx`など)をコミットしない。`git add -f`も使わない。素体の再配布は規約違反になる。
- 元のアバターファイルと既存のUnityプロジェクトを変更しない。複製で作業し、元ファイルのハッシュを前後で照合する。
- `avatars/*.md`の値は実測か出典のあるものだけにする。分からない項目は「未確認」と書く。
- 確認画像では、素体が見える部分に仮の服を着せる。

## 書き方
- `SKILL.md`、`avatars/`、READMEは日本語。UI名は英語表記(Shape Keys、Weight Paintなど)。
- コードとコメントは英語。コメントには理由を書く。
- `SKILL.md`には手順と理由だけを書く。アバター固有の値は`avatars/`、引数の説明は各スクリプトの先頭に置く。
- 同梱した`references/vrchat-avatar-blender-guide.md`、`references/limits.md`、`references/blender-mcp-workflow-safety.md`にある内容は`SKILL.md`で繰り返さない。
- スクリプトの追加、削除、改名をしたら、`SKILL.md`の「同梱スクリプト」も直す。
- 対応アバターを増やしたら、READMEの表に足す。

## 変更の確認
文書の変更は差分と関連手順の整合を確認する。スクリプトの動作に関わる変更では、`work/`で衣装を1着使い、変えた処理に必要な工程の出力と画像を見る。BlenderとUnityは、対象の出力や挙動を確認するために必要な場合だけ使う。引数は各スクリプトの先頭にある。

| スクリプト | 合格の目安 |
|---|---|
| `inspect_avatar.py` | シーンを変更せず、`== アバター検査` で面数・ランク・要確認項目が出力される |
| `render_views.py` | 4方向の画像が撮れ、破綻がない |
| `check_mesh.py` | `TOPOLOGY`、`DENSITY`、`POLYGONS`、`UV`がok。アトラスごとに`uv_overlap_pixels`、`uv_flipped`、`uv_out_of_bounds`が0。共有時は`ATLAS`もok。意図的な再利用面は面数と見え方を照合する。`self_intersections`、`inconsistent_normals`は0 |
| `sculpt_folds.py` | 実行後も`check_mesh.py`の`self_intersections`が0 |
| `paint_garment.py` | セル調の画像で、縫い線が途切れず、影が縞にならない。`--maps`はUnityの寄り画像でも見る |
| `skin_garment.py` | `unassigned 0`、`max influences`が4以下 |
| `check_poses.py` | `poke`が変更前より増えない |
| `export_garment.py` | `REIMPORT matches`。`REPORT`に三角形数が出る |
| `OutfitCheck.cs` | バッチ検査は `OUTFIT RESULT ok` と今回の画像を照合。最終Prefabは[着用確認の手順](skills/vrchat-outfit-modelling/references/unity-verification.md)で確認 |

- 数値が合格でも画像を見る。測定は近似で、見落としがある。
- `OutfitCheck.cs`は、アバターのUnityプロジェクトを複製した検証用で動かす。そのプロジェクトをUnityで開いたままだと動かない。
- 確認できなかった項目は、未確認として報告する。
