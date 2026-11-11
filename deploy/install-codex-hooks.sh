#!/usr/bin/env bash
# Install the Codex state hook: copy codex_hook.py out of the git checkout and
# point ~/.codex/hooks.json at the copy.
#
# The copy matters. Codex treats exit code 2 from a hook as "block", and
# `python3 <missing file>` exits 2 -- so a hook that lives in a checkout can
# stall Codex whenever the branch is switched or the tree is moved. The
# command in codex-hooks.json also ends in `|| true` for the same reason.
#
#   deploy/install-codex-hooks.sh           refuses to replace a different hooks.json
#   deploy/install-codex-hooks.sh --force   replaces it
set -euo pipefail

force=0
[ "${1:-}" = "--force" ] && force=1

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source_py="$here/../ctb-dashboard/src/ctb_dashboard/codex_hook.py"
dest_dir="$HOME/.claude-ops/bin"
target="$HOME/.codex/hooks.json"

# codex-hooks.json is written for /home/kyuwon; follow $HOME instead.
wanted="$(mktemp)"
trap 'rm -f "$wanted"' EXIT
sed "s|/home/kyuwon|$HOME|g" "$here/codex-hooks.json" > "$wanted"

if [ -e "$target" ] && ! cmp -s "$wanted" "$target" && [ "$force" -eq 0 ]; then
    echo "refusing to overwrite $target (it differs); re-run with --force" >&2
    exit 1
fi

mkdir -p "$dest_dir" "$(dirname "$target")"
# Copy then rename, so a Codex starting mid-install never runs half a file.
tmp_py="$(mktemp "$dest_dir/.codex_hook.XXXXXX")"
cp "$source_py" "$tmp_py"
chmod 0755 "$tmp_py"
mv -f "$tmp_py" "$dest_dir/codex_hook.py"

tmp_json="$(mktemp "$(dirname "$target")/.hooks.XXXXXX")"
cp "$wanted" "$tmp_json"
mv -f "$tmp_json" "$target"

echo "installed $dest_dir/codex_hook.py and $target"
echo "Codex ignores a new hook until it is trusted: start Codex and choose"
echo "'Trust all and continue', or open /hooks and press t."
