#!/usr/bin/env bash
# Install the Claude Code approval hook: copy claude_permission_hook.py out of
# the git checkout and register it for PermissionRequest in settings.json.
#
#   deploy/install-claude-permission-hook.sh            print what would change
#   deploy/install-claude-permission-hook.sh --write    change it (keeps a backup)
#   deploy/install-claude-permission-hook.sh --remove   take the entry out again
#
# The hook only passes a request on. Without an answer from the dashboard the
# dialog in the terminal behaves exactly as before.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source_py="$here/../ctb-dashboard/src/ctb_dashboard/claude_permission_hook.py"
dest_dir="$HOME/.claude-ops/bin"
dest="$dest_dir/claude_permission_hook.py"
settings="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json"
mode="${1:-}"
case "$mode" in ""|--write|--remove) ;; *) echo "unknown option: $mode" >&2; exit 2 ;; esac

if [ "$mode" = --write ]; then
    mkdir -p "$dest_dir"
    # Copy then rename, so a hook firing mid-install never runs half a file.
    tmp_py="$(mktemp "$dest_dir/.claude_permission_hook.XXXXXX")"
    cp "$source_py" "$tmp_py"
    chmod 0755 "$tmp_py"
    /usr/bin/python3 -I -S -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$tmp_py" \
        || { rm -f "$tmp_py"; exit 1; }
    mv -f "$tmp_py" "$dest"
fi

/usr/bin/python3 -I -S - "$settings" "$dest" "$mode" <<'PY'
import difflib, json, os, sys, time
path, dest, mode = sys.argv[1:]
path = os.path.realpath(path)
try:
    with open(path) as f:
        before = f.read()
except FileNotFoundError:
    before = "{}\n"
data = json.loads(before)          # a broken file stops here, untouched
hooks = data.setdefault("hooks", {})
groups = hooks.get("PermissionRequest", [])
for group in groups:
    group["hooks"] = [h for h in group.get("hooks", []) if dest not in h.get("command", "")]
groups = [g for g in groups if g["hooks"]]
if mode != "--remove":
    # Longer than the hook itself waits (12 h); Claude's default is ten minutes.
    groups.append({"hooks": [{"type": "command", "timeout": 43500,
                              "command": f"/usr/bin/python3 -I -S {dest} 2>/dev/null || true"}]})
if groups:
    hooks["PermissionRequest"] = groups
else:
    hooks.pop("PermissionRequest", None)
after = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
print("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), "before", "after")) or "no change")
if mode and json.loads(before) != data:
    if os.path.exists(path):
        backup = path + time.strftime(".bak-%Y%m%d-%H%M%S")
        with open(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(before)
        print("backup:", backup)
    tmp = path + ".ctb-tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(after)
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
elif not mode:
    print("\nNothing was changed. Run with --write to apply.")
PY
echo "Running sessions pick the change up by themselves (seen with Claude Code 2.1.354)."
