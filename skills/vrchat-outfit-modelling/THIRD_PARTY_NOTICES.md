# Third-Party Notices

This skill embeds and adapts content derived from third-party open-source projects under the MIT License.

## YabusameR/vrchat-skills

- Repository: https://github.com/YabusameR/vrchat-skills
- Source version: v1.2.0 (commit `03a55af015fe7b8f3af564c2f94b4bed0382dfb8`)
- License: MIT License

### Embedded & adapted files

| File in this skill | Upstream path | Notes |
|---|---|---|
| `references/blender-mcp-workflow-safety.md` | `plugins/blender-mcp-workflow-safety/skills/blender-mcp-workflow-safety/SKILL.md` | Embedded and harmonized with stage checkpoints, CLI flags (`--disable-autoexec`, `--debug-depsgraph`), and pose/mode guards |
| `references/target-profiles.md` | `plugins/vrchat-avatar-blender-guide/skills/vrchat-avatar-blender-guide/SKILL.md` | Embedded, harmonized to resolve avatar-body vs outfit/prop rule conflicts, and expanded with cross-platform target profiles |
| `references/limits.md` | `plugins/vrchat-avatar-blender-guide/skills/vrchat-avatar-blender-guide/references/limits.md` | Embedded and expanded with VRAM estimation, PhysBone sub-limits, and EX Parameter bit budget |
| `scripts/inspect_avatar.py` | `plugins/vrchat-avatar-blender-guide/skills/vrchat-avatar-blender-guide/scripts/inspect_avatar.py` | Extended with `--mode avatar|outfit|prop`, VRAM estimation, full non-manifold & cycle checks, `--json-out`, and `--strict` while preserving the MCP API |

### License text

```text
MIT License

Copyright (c) 2026 YabusameRyoma

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## arjun988/blender-skills

- Repository: https://github.com/arjun988
- License: MIT License

### Embedded & adapted files

| File in this skill | Upstream basis | Notes |
|---|---|---|
| `references/uv-workflow.md` | `uv-workflow` (`SKILL.md`, `references/texel-density.md`, `references/trim-sheets.md`) | Adapted for VRChat/real-time 0–1 UVs, hard-edge UV seam splitting, `uv_reuse` `+1` bake offset, and shared-atlas verification via `check_mesh.py` |
