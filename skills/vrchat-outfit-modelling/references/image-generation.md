# 画像生成の活用と代替（フォールバック）手順

段階0のデザイン比較画、および段階4のプリント原画・生地・MatCapの生成方針。デザイン画をそのままUVへ貼ると遠近や光まで焼き込まれるため、用途を分けて使う。

## 1. 守ること（環境非依存の共通ルール）
- **購入素体・他者データの送信禁止**: 外部の画像生成サービスへ送ってよいのは自作衣装のデータ（`X_EditTarget.png` / `X_Guide.png` 等）と文章説明のみ。素体や検索画像は送らない。
- **権利と規約**: 実在ブランド・ロゴ・既存キャラクターへの類似指示をしない。配布衣装にAI生成物を含む場合は、利用サービスの規約と配布先のAI表示ルールをユーザーへ確認する。
- **検証なしの採用禁止**: 最初の1案で保存と品質を実確認し、UV編集画像は必ず `paint_garment.py --check-art` でUV輪郭からのズレがないか照合する。
- **権限確認**: 確認を省略するフラグ（`--dangerously-skip-permissions` 等）は事前にユーザーの明示許可を取り、専用作業フォルダ＋サンドボックス内でのみ一時使用する。

## 2. 段階0：デザイン比較画の作成方針
- 1案につき1枚、全案で同じ縮尺・視点・背景・照明にする（正面＋背面を並べ、留め具や重なりが前後で整合しているか確認）。不整合は提示前に描き直す。
- 曖昧な形容詞（「かわいく」等）ではなく、シルエット・丈・重ね順・地色・主柄・差し色・素材感を具体的に書く。

```text
Generate one original garment concept sheet using image generation only. Do not run commands or read other files.
Show the same complete outfit from the front and back, side by side, on invisible forms.
Neutral background, consistent scale, arms slightly out, clear seams, no text or logos.
Shared constraints: <garment, occasion, style, palette, decoration level>.
This variant: <silhouette, layering, fabric, fastenings, placement of focal details>.
```

## 3. 段階4：テクスチャ原画・UV編集の手順
1. **案内図出力**: `paint_garment.py --guide` で `X_EditTarget.png` と色分け展開図 `X_Guide.png` を作る。
2. **方式の選択**:
   - **推奨（複雑な衣装・多パーツ）**: 地色と立体影は `paint_garment.py` ＋ `bake_maps.py`（`BakedNormal`/`BakedAO`）に任せ、画像生成は**単体のプリント原画**（平らな緑 `#00FF00` 背景で「絵に緑・影・光彩を含めない」、枠の90%サイズ）と **MatCap球**（黒背景・四辺に接する球1個）に限定する。
   - **全面UV位置維持編集**: 単一シンプル展開でのみ使い、生成後は必ず `paint_garment.py --check-art 案.jpg` で緑輪郭のはみ出しを確認する。
3. **組み立て**: 縫い線・ステッチ・リブ・細い縁取りは生成画像へ任せず、`paint_garment.py` で原寸描画して精度を担保する。

### UV編集プロンプト雛形（英語）
```text
Use the image generation tool once to EDIT an image, then stop. Only generate the image:
do not run commands, do not modify or read any other files.
Input image 1 (edit target): X_EditTarget.png - UV texture of a 3D <garment>.
Input image 2 (layout guide): X_Guide.png - <color> = FRONT, <color> = BACK, <color> = trim, dark gray = unused.
Largest square output available, 1:1.
HARD RULES: keep every UV island at exactly the same position, size, outline and orientation as image 1;
flat 2D layout; dark gray background; no perspective, mannequin, labels, real logos or readable text.
PAINT QUALITY: crisp shading matched to target art style; tapering folds; subtle material grain; never washed out.
ART DIRECTION: <base color, gradient, motifs, trim colors>
Reply with the absolute path of the saved image.
```

## 4. 画像生成CLIが使えない場合のフォールバック
CLI未導入・認証不可・上限到達時は、無断で別サービスへ切り替えずユーザーへ相談する。
- **段階0**: 参考資料・三面図・ユーザー提供画、または簡易ブロックアウト（段階2）でデザイン承認を取る。
- **段階4**: ①ユーザー提供原画を `decals` で配置 ②`paint_garment.py` のプロシージャル描画（`materials` / `lines` / `bands` / `ribs` / `shadow_style` / `pbr`）＋ `bake_maps.py` ③Blender上の3D投影・プロシージャルシェーダーベイクで完結させる。

### 最小プロシージャル `paint.json` テンプレート（フォールバック用）
```json
{
  "size": 2048,
  "light": [-0.35, -0.65, 0.68],
  "shadow_style": {"tint": [0.72, 0.70, 0.78], "pale_tint": [0.88, 0.86, 0.90], "gamma": 1.10, "saturation": 1.15},
  "fold_shade": [0.06, 0.20],
  "fold_deep": [0.22, 0.40],
  "fold_light": [0.10, 0.28],
  "occlusion_shade": [0.45, 0.75],
  "occlusion_deep": [0.20, 0.45],
  "panels": {"0": "main", "1": "trim"},
  "materials": {
    "main": {"base": "#E8E4DC", "shade": "#C8C2BA", "deep": "#A49E98", "light": "#F6F4F0", "occlusion": 0.9},
    "trim": {"base": "#364052", "shade": "#242B38", "deep": "#181D27", "light": "#4C586E", "occlusion": 1.0}
  },
  "lines": [{"curve": "0|1", "width": 0.0012, "soft": 0.0006, "color": "#262B35", "strength": 0.85, "relief": -0.4}]
}
```

---

## 付録：動作確認済みローカルCLI呼び出し例（環境依存）

モデル名・フラグ・保存先パスはCLI更新で変わるため、実行前に `--version` と1枚試作で確認する。

- **新規デザイン・単体原画・MatCap**: `codex` を先に試す（例：Windows PowerShell）。
  ```powershell
  Get-Content -Raw prompt.txt | codex exec -m <image-model> -s workspace-write --skip-git-repo-check --json - > result.jsonl
  ```
- **2画像入力のUV位置維持編集**: `agy`（または2画像編集対応CLI）を試す。並列実行時は制限時間（例：170秒）を付け、応答IDで出力画像を特定する。
  ```powershell
  $prompt = Get-Content -Raw prompt.txt
  $job = Start-Job -ScriptBlock {
      param($dir, $text)
      Set-Location $dir
      agy -p $text --sandbox --dangerously-skip-permissions --add-dir $dir --output-format json
  } -ArgumentList (Get-Location).Path, $prompt
  if (Wait-Job $job -Timeout 170) { Receive-Job $job > result.json } else { Stop-Job $job; throw "agy timed out" }
  Remove-Job $job
  ```
  Bash環境では `timeout 170 agy -p "$(cat prompt.txt)" --sandbox --dangerously-skip-permissions --add-dir "$PWD" --output-format json </dev/null > result.json`。
