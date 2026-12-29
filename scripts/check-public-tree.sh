#!/usr/bin/env bash
# Refuse to publish personal or machine identifiers from this tree.
#
# This repository is public. Internal design and run documents keep leaking the
# operator's account, home path, host names and internal service names into it.
# A review catches that only if somebody remembers; this catches it every time.
#
# The identifiers themselves are NOT stored in this file. Publishing a denylist of
# private names would leak the very thing it guards, so the list lives in a local,
# untracked file:
#
#   scripts/public-tree-denylist.local     (git-ignored; copy the .example to start)
#
# Point PUBLIC_TREE_DENYLIST at another file to override.
#
# Usage:
#   scripts/check-public-tree.sh          # scan the working tree
#   scripts/check-public-tree.sh --staged # scan what is about to be committed
#
# Exit 0 clean, 1 with the offending lines printed.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
denylist=${PUBLIC_TREE_DENYLIST:-$here/public-tree-denylist.local}

# Patterns that are safe to publish because they name nothing private. Anything
# that identifies a person, account, host or internal service belongs in the
# untracked denylist instead.
PATTERNS=(
  'sudoers\.d/[a-z0-9-]+'  # specific privilege-grant filenames
  # No generic /home/ rule: tests legitimately use placeholders such as
  # /home/user and /home/example.
)

if [[ -f "$denylist" ]]; then
  while IFS= read -r line; do
    [[ -z "$line" || "$line" == \#* ]] && continue
    PATTERNS+=("$line")
  done < "$denylist"
else
  cat >&2 <<EOF
  warning: no denylist at $denylist
           This scan is running with generic patterns only; personal and host
           identifiers will NOT be caught. Copy scripts/public-tree-denylist.example
           into place and fill it in.
EOF
fi

# Deliberate exceptions: author attribution in licence/package metadata is
# correct and is not an operational leak.
ALLOW=(
  'LICENSE'
  'pyproject.toml'
  'package.json'
  'Cargo.toml'
)

if [[ "${1:-}" == "--staged" ]]; then
  files=$(git diff --cached --name-only --diff-filter=ACM)
else
  files=$(git ls-files)
fi

status=0
for f in $files; do
  [[ -f "$f" ]] || continue
  for allowed in "${ALLOW[@]}"; do
    [[ "$f" == *"$allowed" ]] && continue 2
  done
  for pat in "${PATTERNS[@]}"; do
    while IFS= read -r hit; do
      [[ -z "$hit" ]] && continue
      printf '  %s:%s\n' "$f" "$hit"
      status=1
    done < <(grep -EnI "$pat" "$f" 2>/dev/null || true)
  done
done

if [[ $status -ne 0 ]]; then
  cat >&2 <<'EOF'

  Refusing: the lines above carry personal or machine identifiers into a public
  repository. Replace them with roles, labels or $HOME, then run this again.
EOF
fi

exit $status
