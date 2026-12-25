#!/usr/bin/env bash
set -euo pipefail

# Usage: ./scripts/install-havcon-into-product.sh /path/to/product-repo
TARGET_DIR="$(cd "${1:?Pass target product repository path}" && pwd)"
HAVCON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILLS_DIR="$TARGET_DIR/.agents/skills"

mkdir -p "$TARGET_DIR/.claude" "$TARGET_DIR/.cursor" "$TARGET_DIR/docs"

# Older installs linked the whole skills directory; replace that link with a real directory.
[ -L "$SKILLS_DIR" ] && rm "$SKILLS_DIR"
mkdir -p "$SKILLS_DIR"
# Drop links left dangling by renamed or removed skills.
find "$SKILLS_DIR" -maxdepth 1 -type l ! -exec test -e {} \; -delete

# Link each Havcon skill (00-14) individually so product-specific skills can sit alongside them.
count=0
for skill in "$HAVCON_DIR"/skills/[0-9][0-9]-*/; do
  name="$(basename "$skill")"
  ln -sfn "$HAVCON_DIR/skills/$name" "$SKILLS_DIR/$name"
  count=$((count + 1))
done
if [ "$count" -ne 15 ]; then
  echo "error: expected 15 Havcon skills, found $count" >&2
  exit 1
fi

ln -sfn ../.agents/skills "$TARGET_DIR/.claude/skills"
ln -sfn ../.agents/skills "$TARGET_DIR/.cursor/skills"

if [ ! -f "$TARGET_DIR/AGENTS.md" ]; then
  product="$(basename "$TARGET_DIR")"
  cat > "$TARGET_DIR/AGENTS.md" <<AGENTS
# $product — Agent Rules

This repo uses the Havcon 7-stage pipeline. Skills live in \`.agents/skills/\` (00–14).

## Axiom 0: GitOps
- Git is the source of truth. No direct cluster, VM, or database mutations; changes ship as PRs.
- Use infrastructure as code for all cloud resources. Default to Terraform. When the user chooses OpenTofu or Pulumi, record that choice explicitly. Use one tool per state and review any migration separately. Never mutate resources with cloud CLIs. Administrators may apply a reviewed saved plan, including state bootstrap. Run operations through \`ship-boring-ops\` or an approved equivalent. The static scan only flags; it never authorizes an apply. External GitOps release policy must verify a protected merge and environment, a scoped runtime identity, pinned and independently reviewed wrappers and actions, and the exact reviewed plan. Any execution it cannot verify is a release hold pending independent ops review.
- Pin images by digest or semver tag and actions by SHA. Never \`@main\` or \`:latest\`.

## Commands
- Lint: \`TODO\`
- Typecheck: \`TODO\`
- Test: \`TODO\`

## Pipeline
0. Align: \`/00-brownfield-recon\` (existing code), then \`docs/01\`–\`04\` via \`/01\`–\`/04\`. Merge docs to \`main\` first.
1. Isolate: \`/05-isolate-worktree\`; claim \`owned_paths\` in \`.havcon-worktrees/$product/registry.json\`.
2. Build: \`/06-build-service\` against \`docs/03-program-design.md\`.
3. Prove: \`/07-prove-evidence\`.
4. Enforce: \`/08-red-team-integrity\` on a different harness than the builder.
5. Ship: \`/09-ship-pr\` only with a PASS verdict matching \`HEAD\`. No auto-merge to \`main\`.
6. Operate: \`/10-incident-triage\`, \`/11-self-heal-pr\`, \`/12-finops-rightsize\`.
7. Learn: \`/13-token-hygiene\` throughout; \`/14-rl-feedback-loop\` after merge or incident close.
AGENTS
fi

for entry in CLAUDE.md GEMINI.md; do
  [ -f "$TARGET_DIR/$entry" ] || printf "@AGENTS.md\n" > "$TARGET_DIR/$entry"
done

if [ -d "$TARGET_DIR/.git" ] && ! grep -qx '.havcon-worktrees/' "$TARGET_DIR/.gitignore" 2>/dev/null; then
  printf ".havcon-worktrees/\n" >> "$TARGET_DIR/.gitignore"
fi

echo "Linked $count Havcon skills and agent entrypoints into $TARGET_DIR"
