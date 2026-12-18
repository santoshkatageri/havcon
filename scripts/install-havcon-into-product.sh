#!/usr/bin/env bash
set -euo pipefail

# Usage: ./scripts/install-havcon-into-product.sh /path/to/product-repo
TARGET_DIR="${1:?Pass target product repository path}"
HAVCON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

mkdir -p "$TARGET_DIR/.agents" "$TARGET_DIR/.claude" "$TARGET_DIR/.cursor" "$TARGET_DIR/docs"

# Symlink Havcon skills into .agents/skills so Claude Code, Codex, Gemini CLI, and Cursor share them
rm -rf "$TARGET_DIR/.agents/skills"
ln -s "$HAVCON_DIR/skills" "$TARGET_DIR/.agents/skills"
ln -sfn ../.agents/skills "$TARGET_DIR/.claude/skills"
ln -sfn ../.agents/skills "$TARGET_DIR/.cursor/skills"

if [ ! -f "$TARGET_DIR/AGENTS.md" ]; then
  cp "$HAVCON_DIR/AGENTS.md" "$TARGET_DIR/AGENTS.md"
fi

printf "@AGENTS.md\n" > "$TARGET_DIR/CLAUDE.md"
printf "@AGENTS.md\n" > "$TARGET_DIR/GEMINI.md"

echo "Linked Havcon skills and AGENTS.md entrypoints into $TARGET_DIR"
