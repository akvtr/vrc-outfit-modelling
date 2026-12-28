#!/usr/bin/env bash
set -euo pipefail

CLAUDE_DIR="${1:-$HOME/.claude}"
SKILL_NAME="vrchat-outfit-modelling"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$SCRIPT_DIR/skills/$SKILL_NAME"

if [[ ! -f "$SOURCE/SKILL.md" ]]; then
  echo "ERROR: SKILL.md not found in $SOURCE" >&2
  exit 1
fi

SKILLS_ROOT="$CLAUDE_DIR/skills"
BACKUP_ROOT="$CLAUDE_DIR/skill-backups"
DESTINATION="$SKILLS_ROOT/$SKILL_NAME"

mkdir -p "$SKILLS_ROOT" "$BACKUP_ROOT"
# Staging below changes directory, so a relative CLAUDE_DIR would otherwise point inside the package source.
SKILLS_ROOT="$(cd "$SKILLS_ROOT" && pwd)"
BACKUP_ROOT="$(cd "$BACKUP_ROOT" && pwd)"
DESTINATION="$SKILLS_ROOT/$SKILL_NAME"
SOURCE_REAL="$(cd "$SOURCE" && pwd -P)"
SKILLS_REAL="$(cd "$SKILLS_ROOT" && pwd -P)"
if [[ "$SOURCE_REAL" == "$SKILLS_REAL/$SKILL_NAME" ]]; then
  echo "ERROR: Package source and installation directory are identical: $SOURCE_REAL" >&2
  exit 1
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
TX_DIR="$BACKUP_ROOT/$SKILL_NAME-$STAMP-$$"
INCOMING="$TX_DIR/incoming"
PREVIOUS="$TX_DIR/$SKILL_NAME"
mkdir -p "$INCOMING"

# Stage a clean copy excluding __pycache__ before replacing the live installation.
(
  cd "$SOURCE"
  find . -type f ! -path '*/__pycache__/*' | while IFS= read -r rel; do
    mkdir -p "$INCOMING/$(dirname "$rel")"
    cp "$rel" "$INCOMING/$rel"
  done
)

if [[ ! -f "$INCOMING/SKILL.md" ]]; then
  echo "ERROR: No SKILL.md in the staged package: $INCOMING" >&2
  exit 1
fi

if [[ -e "$DESTINATION" ]]; then
  mv "$DESTINATION" "$PREVIOUS"
fi
if ! mv "$INCOMING" "$DESTINATION"; then
  if [[ -e "$PREVIOUS" && ! -e "$DESTINATION" ]]; then
    mv "$PREVIOUS" "$DESTINATION"
  fi
  exit 1
fi

echo "Installed: $DESTINATION"
if [[ -e "$PREVIOUS" ]]; then
  echo "Previous installation: $PREVIOUS"
else
  rmdir "$TX_DIR" 2>/dev/null || true
fi
