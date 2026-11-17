#!/usr/bin/env bash
# Install the Claude Code state hook (#28): copy claude_state_hook.py out of the
# git checkout, then print the settings.json entries to add by hand.
#
# The copy matters: `python3 <missing file>` exits 2, and a Stop hook that exits
# 2 BLOCKS the stop -- Claude would keep going. A hook living in a checkout
# breaks whenever the branch is switched or the tree is moved. The command
# also ends in `|| true` for the same reason.
#
# This script does not edit ~/.claude/settings.json.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source_py="$here/../claude_ctb/hooks/claude_state_hook.py"
dest_dir="$HOME/.claude-ops/bin"
dest="$dest_dir/claude_state_hook.py"

mkdir -p "$dest_dir"
# Copy then rename, so a hook firing mid-install never runs half a file.
tmp_py="$(mktemp "$dest_dir/.claude_state_hook.XXXXXX")"
cp "$source_py" "$tmp_py"
chmod 0755 "$tmp_py"
# Refuse to install a file the interpreter cannot parse (it would exit 1 on every turn).
/usr/bin/python3 -I -S -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$tmp_py" \
    || { rm -f "$tmp_py"; exit 1; }
mv -f "$tmp_py" "$dest"

cmd="/usr/bin/python3 -I -S $dest 2>/dev/null || true"
entry="{ \"type\": \"command\", \"command\": \"$cmd\", \"async\": true, \"timeout\": 5 }"

cat <<EOF
installed $dest

Add to ~/.claude/settings.json under "hooks" (append the entry to an existing
event's "hooks" list rather than replacing it -- UserPromptSubmit already has
clear_notification_state.sh):

    "Stop": [
      { "hooks": [ $entry ] }
    ],
    "UserPromptSubmit": [
      { "hooks": [ <existing entries>, $entry ] }
    ]

Claude Code sessions pick it up when they start (or via /hooks). Sessions
started before that keep the screen-based completion alerts.
EOF
