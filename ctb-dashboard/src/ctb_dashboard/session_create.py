"""Create a Claude session from the dashboard: pick a project, or make one.

The machine already has a launcher -- ``~/bin/cs`` -- and everything here
mirrors its conventions rather than inventing new ones, because the sessions it
makes have to be indistinguishable from the ones already on screen:

  plain session    ``claude_<project>``     in ``<root>/<project>``
  worktree session ``claude_<project>_wt_<name>``
                   in ``<root>/<project>/.claude/worktrees/<name>``
                   on branch ``worktree-<name>``

The tmux invocation matches cs too: a login shell wrapper (so PATH and profile
are the ones a human would get), ``remain-on-exit`` so a crashed Claude leaves
a pane to read instead of vanishing, and ``--continue`` when this directory has
prior Claude history.
"""

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .session_input import is_shell_session
from .sessions import get_sessions_activity

logger = logging.getLogger(__name__)

# Same character set the rest of the dashboard accepts in a session name, minus
# the separators we compose with. Leading dot excluded: a project directory is
# never hidden, and ".." must not survive validation.
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# cs restricts worktree names to this set; '.' is left out on purpose since the
# name also becomes a branch name. A leading '-' is the one thing cs allows and
# this does not: such a name reads as a flag wherever it is passed to git.
WORKTREE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")

_GIT_TIMEOUT = 30
_TMUX_TIMEOUT = 10

_DEFAULT_ROOT = "~/projects"


class CreateError(Exception):
    """A create request that cannot be satisfied. `code` is machine-readable."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def projects_root() -> Path:
    """Root directory holding project folders (same env var the review gate uses)."""
    return Path(os.environ.get("CTB_PROJECTS_ROOT") or _DEFAULT_ROOT).expanduser()


def _run(argv: list[str], timeout: int = _GIT_TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _git(cwd: Path, *args: str, timeout: int = _GIT_TIMEOUT) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(cwd), *args], timeout=timeout)


def _is_git_repo(path: Path) -> bool:
    try:
        r = _git(path, "rev-parse", "--is-inside-work-tree", timeout=5)
        return r.returncode == 0 and r.stdout.strip() == "true"
    except Exception:
        return False


def _live_sessions() -> set:
    """Every tmux session name that exists right now (one tmux call)."""
    return set(get_sessions_activity().keys())


AGENTS = ("claude", "codex")


def session_name_for(project: str, worktree: Optional[str] = None, shell: bool = False,
                     agent: str = "claude") -> str:
    base = f"{agent}_{project}_wt_{worktree}" if worktree else f"{agent}_{project}"
    return f"{base}_sh" if shell else base


def session_workspace(name: str) -> Path:
    """Match an exact, live, non-shell pane to its project or worktree.

    A name alone is ambiguous (a project may itself contain '_wt_'). Check
    the name against the directory tmux reports, even when inside a subdir.
    """
    if not re.fullmatch(r"(?:claude|codex)_[A-Za-z0-9_.-]+", name):
        raise CreateError("bad_request", "프로젝트 세션을 선택하세요")
    try:
        result = _run(["tmux", "display-message", "-p", "-t", f"={name}:",
                       "#{session_name}\t#{@ctb_shell}\t#{pane_current_path}"],
                      timeout=_TMUX_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CreateError("tmux_failed", "세션을 확인할 수 없습니다") from exc
    parts = result.stdout.rstrip("\n").split("\t", 2)
    if result.returncode or len(parts) != 3 or parts[0] != name:
        raise CreateError("no_session", "세션을 찾을 수 없습니다")
    if parts[1] == "1":
        raise CreateError("shell", "bash 전용 세션에서는 사용할 수 없습니다")
    try:
        root = projects_root().resolve(strict=True)
        cwd = Path(parts[2])
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError
        rel = cwd.resolve(strict=True).relative_to(root).parts
        if not rel or not PROJECT_NAME_RE.fullmatch(rel[0]):
            raise ValueError
        wt = None
        if len(rel) > 1 and rel[1] == ".claude":
            if len(rel) < 4 or rel[2] != "worktrees" or not WORKTREE_NAME_RE.fullmatch(rel[3]):
                raise ValueError
            wt = rel[3]
        if session_name_for(rel[0], wt, agent=name.split("_", 1)[0]) != name:
            raise ValueError
        return root.joinpath(*rel[:4 if wt else 1])
    except (OSError, ValueError, RuntimeError) as exc:
        raise CreateError("wrong_workspace", "세션의 프로젝트 또는 워크트리를 확인할 수 없습니다") from exc


def open_peer(name: str) -> dict:
    """Open the other agent without creating directories or changing the first pane."""
    path = session_workspace(name)
    agent, suffix = name.split("_", 1)
    peer = ("claude_" if agent == "codex" else "codex_") + suffix
    try:
        peer_path = session_workspace(peer)
    except CreateError as exc:
        if exc.code != "no_session":
            raise
        try:
            launch_session(peer, path)
            return {"session": peer, "status": "created"}
        except CreateError as launch_error:
            # A simultaneous click may have won the name. Recheck its path.
            try:
                peer_path = session_workspace(peer)
            except CreateError:
                raise launch_error
    if peer_path != path:
        raise CreateError("wrong_workspace", "다른 작업 폴더에서 사용 중인 세션입니다")
    return {"session": peer, "status": "exists"}


def _validate_project_name(name: str) -> str:
    name = (name or "").strip()
    if not PROJECT_NAME_RE.match(name):
        raise CreateError(
            "invalid_project",
            "프로젝트 이름은 영문자/숫자로 시작하고 영문자, 숫자, '.', '_', '-'만 쓸 수 있습니다",
        )
    if name in (".", "..") or "/" in name:
        raise CreateError("invalid_project", "잘못된 프로젝트 이름입니다")
    return name


def _validate_worktree_name(name: str) -> str:
    name = (name or "").strip()
    if not WORKTREE_NAME_RE.match(name):
        raise CreateError(
            "invalid_worktree",
            "워크트리 이름은 '-'로 시작할 수 없고 영문자, 숫자, '_', '-'만 쓸 수 있습니다",
        )
    return name


def _project_dir(name: str) -> Path:
    """Resolve a validated project name under the root, refusing any escape.

    The name is already restricted to a single path segment, so this is belt
    and braces -- but a symlinked project directory would otherwise put the
    worktree we create, and the files git later deletes, outside the root.
    """
    root = projects_root()
    candidate = (root / name).resolve()
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise CreateError("invalid_project", "프로젝트 경로가 프로젝트 루트를 벗어납니다")
    return candidate


# --- listing ---------------------------------------------------------------


def list_projects() -> dict:
    """Every project directory under the root, with its session status."""
    root = projects_root()
    live = _live_sessions()
    projects = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: -p.stat().st_mtime)
    except OSError as e:
        logger.warning("projects root unreadable (%s): %s", root, e)
        return {"root": str(root), "projects": []}

    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        if not PROJECT_NAME_RE.match(entry.name):
            continue
        name = session_name_for(entry.name)
        codex_name = session_name_for(entry.name, agent="codex")
        projects.append({
            "name": entry.name,
            "path": str(entry),
            "is_git": (entry / ".git").exists(),
            "session": name,
            "session_exists": name in live,
            "codex_session": codex_name,
            "codex_session_exists": codex_name in live,
        })
    return {"root": str(root), "projects": projects}


def list_worktrees(project: str) -> dict:
    """Worktrees of one project, in the ``.claude/worktrees/<name>`` convention.

    Only that directory is reported: those are the ones this endpoint can also
    create, and a worktree parked somewhere else has no session-name mapping.
    """
    project = _validate_project_name(project)
    path = _project_dir(project)
    out: dict = {"project": project, "path": str(path), "is_git": False, "worktrees": []}
    if not path.is_dir():
        raise CreateError("no_project", f"프로젝트 '{project}'를 찾을 수 없습니다")
    if not _is_git_repo(path):
        return out
    out["is_git"] = True

    live = _live_sessions()
    wt_root = path / ".claude" / "worktrees"
    branches = _worktree_branches(path)
    for entry in sorted(wt_root.iterdir(), key=lambda p: p.name.lower()) if wt_root.is_dir() else []:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        name = session_name_for(project, entry.name)
        codex_name = session_name_for(project, entry.name, agent="codex")
        out["worktrees"].append({
            "name": entry.name,
            "path": str(entry),
            "branch": branches.get(str(entry.resolve())),
            "session": name,
            "session_exists": name in live,
            "codex_session": codex_name,
            "codex_session_exists": codex_name in live,
        })
    return out


def _worktree_branches(repo: Path) -> dict:
    """{absolute worktree path: branch name} from `git worktree list`."""
    result: dict = {}
    try:
        r = _git(repo, "worktree", "list", "--porcelain", timeout=10)
    except Exception:
        return result
    if r.returncode != 0:
        return result
    current = None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            current = os.path.realpath(line[len("worktree "):].strip())
        elif line.startswith("branch ") and current:
            result[current] = line[len("branch "):].strip().replace("refs/heads/", "")
    return result


# --- creation --------------------------------------------------------------


_GITIGNORE = """# Python
__pycache__/
*.py[cod]
.venv/
venv/
.env

# Node
node_modules/

# OS
.DS_Store

# Claude
.claude/worktrees/
.claude/trash/
.omc/
"""


def _init_project(path: Path, git_init: bool) -> None:
    """Create the project directory and, unless told not to, its git repo.

    Any failure after the directory exists takes the directory with it. The
    alternative was worse in both directions: a half-made project is left on
    disk, and because ``create_session`` refuses a name that already exists,
    every retry then answers "이미 있습니다" -- a lie that never clears itself.
    ``mkdir(exist_ok=False)`` above is what makes the cleanup safe: nothing was
    there a moment ago, so nothing of the user's can be inside it.
    """
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise CreateError("project_exists", f"'{path.name}' 프로젝트가 이미 있습니다")
    except OSError as e:
        raise CreateError("mkdir_failed", f"디렉토리 생성 실패: {e}")

    if not git_init:
        return

    try:
        r = _run(["git", "init", "-b", "main", str(path)])
        if r.returncode != 0:
            raise CreateError("git_init_failed", (r.stderr or r.stdout).strip()[:300])

        (path / ".gitignore").write_text(_GITIGNORE, encoding="utf-8")
        a = _git(path, "add", ".gitignore")
        if a.returncode != 0:
            raise CreateError("git_init_failed", (a.stderr or a.stdout).strip()[:300])

        # The initial commit is load-bearing, not decoration, and its failure
        # must not pass quietly. `git worktree add -b` on a repo with no commit
        # does not fail -- it infers --orphan and produces a branch with no
        # relationship to the project's history, which is not the worktree this
        # module promises and is not visible until someone reads git log.
        c = _git(path, "commit", "-m", "Initial commit")
        if c.returncode != 0:
            raise CreateError(
                "git_init_failed",
                "최초 커밋 실패 (git user.name/user.email 설정을 확인하세요): "
                + (c.stderr or c.stdout).strip()[:200],
            )
    except Exception:
        shutil.rmtree(path, ignore_errors=True)
        raise


def _ensure_worktree(project_dir: Path, worktree: str) -> tuple[Path, bool]:
    """Return (worktree path, created). Reuses an existing directory as-is."""
    wt_dir = project_dir / ".claude" / "worktrees" / worktree
    if wt_dir.is_dir():
        return wt_dir, False

    if not _is_git_repo(project_dir):
        raise CreateError(
            "not_git", f"'{project_dir.name}'는 git 저장소가 아니라 워크트리를 만들 수 없습니다"
        )

    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    branch = f"worktree-{worktree}"
    r = _git(project_dir, "worktree", "add", str(wt_dir), "-b", branch)
    if r.returncode != 0:
        # The branch may already exist from a worktree that was removed; check
        # it out instead of failing, which is what cs does.
        r2 = _git(project_dir, "worktree", "add", str(wt_dir), branch)
        if r2.returncode != 0:
            # A force-deleted worktree keeps its branch checked out in the
            # trash (session_delete), and git will not check a branch out
            # twice. Its own message names a path; this names the way out.
            # Not resolved automatically: which of the two is wanted is the
            # user's call.
            # realpath: `_worktree_branches` keys are realpaths. The path goes
            # in the message because the restore history may no longer hold
            # this entry (capped, one per session name).
            trash = os.path.realpath(project_dir / ".claude" / "trash") + os.sep
            parked = [p for p, b in _worktree_branches(project_dir).items()
                      if p.startswith(trash) and b == branch]
            if parked:
                raise CreateError(
                    "worktree_in_trash",
                    f"같은 이름의 워크트리 '{worktree}'가 휴지통({parked[0]})에 있습니다 — "
                    "Alt(Option)+Shift+Q로 복원하거나 보관 기간(7일)이 지난 뒤 다시 만드세요",
                )
            # r2's message, not r's: the fallback is the attempt that decided
            # the outcome, and r's "branch already exists" is exactly the thing
            # the fallback was trying to accommodate.
            raise CreateError(
                "worktree_failed",
                (r2.stderr or r2.stdout).strip()[:300] or "워크트리 생성에 실패했습니다",
            )
    return wt_dir, True


def _claude_history_exists(path: Path) -> bool:
    """Has Claude ever run in this directory? (its transcript dir naming)."""
    encoded = str(path).replace("/", "-")
    hist = Path.home() / ".claude" / "projects" / encoded
    try:
        return any(hist.glob("*.jsonl"))
    except OSError:
        return False


def _agents_json() -> list[dict]:
    """What Claude Code's daemon is holding: ``claude agents --json``."""
    claude_bin = os.environ.get("CTB_CLAUDE_BIN", "claude")
    r = _run([claude_bin, "agents", "--json"], timeout=_TMUX_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200])
    return json.loads(r.stdout)


def _background_holder(path: Path) -> Optional[str]:
    """Id of the newest live background session started in ``path``, if any.

    Claude Code 2.1.x can move a conversation into its daemon (a slash command
    forked one that way). Once it has, ``claude --continue`` in that directory
    refuses -- "Your most recent conversation is running in the background" --
    and the only way back into it from a pane is ``claude attach <id>``. An
    entry without a pid is a finished or stale record, not a holder.
    """
    try:
        rows = _agents_json()
    except Exception as e:  # noqa: BLE001 -- no daemon, no CLI: launch as before
        logger.warning("claude agents --json unavailable, relaunching with --continue: %s", e)
        return None
    live = [r for r in rows
            if r.get("kind") == "background" and r.get("pid") and r.get("id")
            and r.get("cwd") == str(path)]
    if not live:
        return None
    return max(live, key=lambda r: r.get("startedAt", 0))["id"]


def claude_command(path: Path) -> str:
    """The command that brings Claude up in ``path``: attach, continue, or fresh."""
    claude_bin = os.environ.get("CTB_CLAUDE_BIN", "claude")
    holder = _background_holder(path)
    if holder:
        return f"{claude_bin} attach {holder}"
    flags = "--continue --dangerously-skip-permissions" if _claude_history_exists(path) \
        else "--dangerously-skip-permissions"
    return f"{claude_bin} {flags}"


_CODEX_WRAPPER = Path("~/bin/codex").expanduser()
# --no-alt-screen: in the alternate screen tmux keeps no history, so the
# console could show only the visible screen and never scroll back.
_CODEX_FLAGS = "--dangerously-bypass-approvals-and-sandbox --no-alt-screen"
_CODEX_CWD_RE = re.compile(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"')


_CODEX_INTERACTIVE_RE = re.compile(r'"source"\s*:\s*"(?:cli|vscode)"')


def _codex_history_exists(path: Path) -> bool:
    """Has Codex ever run in this directory? (its rollout files record the cwd).

    ``codex resume --last`` already filters to the cwd, but with nothing to
    resume it is not a launch we want to depend on, so ask first. The cwd sits
    at the head of the first line, ahead of the long instructions text.
    """
    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()
    want = str(path)
    try:
        for f in (home / "sessions").glob("*/*/*/rollout-*.jsonl"):
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(2048)
            # `codex resume --last` skips non-interactive (exec) sessions.
            if not _CODEX_INTERACTIVE_RE.search(head):
                continue
            m = _CODEX_CWD_RE.search(head)
            if m and json.loads(f'"{m.group(1)}"') == want:
                return True
    except (OSError, ValueError):
        return False
    return False


def codex_command(path: Path) -> str:
    """The command that brings Codex up in ``path``: resume the last, or fresh."""
    codex_bin = os.environ.get("CTB_CODEX_BIN") or (
        str(_CODEX_WRAPPER) if _CODEX_WRAPPER.is_file() else "codex")
    if _codex_history_exists(path):
        return f"{codex_bin} resume --last {_CODEX_FLAGS}"
    return f"{codex_bin} {_CODEX_FLAGS}"


def launch_session(session: str, path: Path) -> None:
    """Start a detached tmux session running the agent its name says, the way
    ``cs`` does: ``codex_*`` runs Codex, anything else Claude."""
    window = re.sub(r"^(?:claude|codex)_", "", session)
    agent_cmd = codex_command(path) if session.startswith("codex_") else claude_command(path)
    inner = f"{agent_cmd}; exec bash --login"

    r = _run(
        ["tmux", "new-session", "-d", "-s", session, "-n", window, "-c", str(path),
         f"bash --login -c {_shquote(inner)}"],
        timeout=_TMUX_TIMEOUT,
    )
    if r.returncode != 0:
        raise CreateError("tmux_failed", (r.stderr or r.stdout).strip()[:300])

    # A Claude that exits (crash, /exit) leaves a readable dead pane rather than
    # taking the session -- and its card -- off the dashboard with it.
    _run(["tmux", "set-window-option", "-t", f"={session}", "remain-on-exit", "on"],
         timeout=_TMUX_TIMEOUT)


def _shquote(s: str) -> str:
    import shlex
    return shlex.quote(s)


def launch_shell_session(session: str, path: Path) -> None:
    """Start a detached tmux session with a plain login shell -- no Claude.

    For working with secrets (passwords, API keys) from the dashboard without
    them ever reaching a Claude session, a push notification, or the SSE
    snapshot. ``HISTFILE=/dev/null`` so nothing typed here is written to disk
    by bash itself; the dashboard's own send path (session_input.send_shell_line)
    is the other half of that promise -- it types through tmux rather than a
    buffer, and the poller never screen-scrapes this session at all (see
    session_input.shell_sessions / server._poll_sessions).

    No ``remain-on-exit``: unlike a Claude pane, there is nothing worth
    reading in a dead shell, so the session is left to simply disappear when
    bash exits -- the same thing exiting a shell with a keyboard does.

    Marked with the ``@ctb_shell`` tmux user option in the SAME tmux
    invocation as the create -- a ';' argv element chains `set-option` onto
    `new-session` -- so there is no window in which the session exists but
    is not yet marked, for a poller or a Telegram poll that happens to land
    in between to read as an ordinary (screen-scraped) session. A ';' here
    is a tmux command separator, which is exactly the behaviour that bit
    send_shell_line (see its _TRAILING_SEMICOLONS comment) -- wanted there,
    not there.

    tmux's own chaining is not transactional, though: a live tmux 3.6a still
    creates the session even when the trailing set-option fails (verified:
    `new-session ... ; set-option -t =wrong-name: ...` returns non-zero but
    `has-session` on the new name still succeeds). So a non-zero result here
    means "session exists, not necessarily marked" and the session is killed
    before raising -- callers (create_session) must never treat an unmarked
    session left behind by a failed create as success.
    """
    window = session[len("claude_"):] if session.startswith("claude_") else session
    r = _run(
        ["tmux", "new-session", "-d", "-s", session, "-n", window, "-c", str(path),
         "env HISTFILE=/dev/null bash --login",
         ";", "set-option", "-t", f"={session}:", "@ctb_shell", "1"],
        timeout=_TMUX_TIMEOUT,
    )
    if r.returncode != 0:
        _run(["tmux", "kill-session", "-t", session], timeout=_TMUX_TIMEOUT)
        raise CreateError("tmux_failed", (r.stderr or r.stdout).strip()[:300])


def create_session(
    project: Optional[str] = None,
    new_project: Optional[str] = None,
    worktree: Optional[str] = None,
    git_init: bool = True,
    shell: bool = False,
    agent: str = "claude",
) -> dict:
    """Create (or reuse) a project/worktree and start a Claude (or Codex)
    session in it.

    Exactly one of `project` / `new_project` must be given. Returns a dict with
    `status` in {"created", "exists"}; every refusal raises CreateError.

    `shell=True` starts a bash-only session instead (see launch_shell_session):
    same project/worktree resolution, different launch and a `_sh`-suffixed
    name, so it never collides with the Claude session for the same project.

    `agent="codex"` names the session ``codex_<project>[_wt_<name>]`` and
    launches Codex. A Claude and a Codex session for the same directory are
    two sessions: each is looked up by its own name. There is no bash-only
    Codex.
    """
    if agent not in AGENTS:
        raise CreateError("bad_request", f"알 수 없는 에이전트입니다: {agent}")
    if shell and agent != "claude":
        raise CreateError("bad_request", "bash 전용 세션에는 에이전트를 고를 수 없습니다")
    if bool(project) == bool(new_project):
        raise CreateError(
            "bad_request", "기존 프로젝트 또는 새 프로젝트 중 하나만 지정해야 합니다"
        )

    name = _validate_project_name(project or new_project)
    wt = _validate_worktree_name(worktree) if worktree else None
    project_dir = _project_dir(name)

    project_created = False
    if new_project:
        if project_dir.exists():
            raise CreateError("project_exists", f"'{name}' 프로젝트가 이미 있습니다")
        _init_project(project_dir, git_init)
        project_created = True
    elif not project_dir.is_dir():
        raise CreateError("no_project", f"프로젝트 '{name}'를 찾을 수 없습니다")

    worktree_created = False
    work_dir = project_dir
    if wt:
        work_dir, worktree_created = _ensure_worktree(project_dir, wt)

    session = session_name_for(name, wt, shell=shell, agent=agent)
    result = {
        "status": "created",
        "session": session,
        "project": name,
        "worktree": wt,
        "path": str(work_dir),
        "project_created": project_created,
        "worktree_created": worktree_created,
    }

    if session in _live_sessions():
        if shell and not is_shell_session(session):
            # The name is taken by something that is not a shell session --
            # reusing it would hand this "bash only" request someone else's
            # live Claude pane (or vice versa on the next create).
            raise CreateError(
                "name_taken", f"'{session}'는 이미 다른 세션이 쓰고 있습니다"
            )
        # Nothing was started; say so plainly instead of reporting a create the
        # user would then look for in the log of a session that predates it.
        result["status"] = "exists"
        return result

    try:
        if shell:
            launch_shell_session(session, work_dir)
        else:
            launch_session(session, work_dir)
    except CreateError as e:
        # Two taps on the button -- or a `cs` in a terminal -- race between the
        # check above and this launch, and tmux settles it by refusing the
        # second. Ask tmux what exists rather than reading its error text: the
        # loser's session is there, which is what was asked for, not a 502.
        if e.code == "tmux_failed" and session in _live_sessions():
            result["status"] = "exists"
            return result
        raise
    return result
