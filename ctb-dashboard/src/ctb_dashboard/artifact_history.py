"""Recent file versions observed by the viewer, plus the checkout's Git history."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from .answer_source import AnswerError

logger = logging.getLogger(__name__)
MAX_FILE = 16 * 1024 * 1024
MAX_STORED = 128 * 1024 * 1024
KEEP = 12


def _blob_id(data: bytes) -> str:
    # Same identifier as 'git hash-object', so Git and observed versions
    # (including the current file) need only appear once in the selector.
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def _database(state_dir: str):
    folder = Path(state_dir) / "artifacts"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "versions.sqlite3", timeout=2)
    db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
        item TEXT, blob TEXT, modified REAL, data BLOB, PRIMARY KEY(item, blob))""")
    return db


def remember(state_dir: str, item: str, modified: float, data: bytes) -> bool:
    """Bound the cache globally and per file. Never write into a checkout."""
    blob = _blob_id(data)
    try:
        with closing(_database(state_dir)) as db, db:
            last = db.execute("SELECT blob FROM snapshots WHERE item=? ORDER BY rowid DESC LIMIT 1",
                              (item,)).fetchone()
            if last == (blob,):
                return True
            db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)", (item, blob, modified, data))
            db.execute("""DELETE FROM snapshots WHERE rowid IN (
                SELECT rowid FROM snapshots WHERE item=? ORDER BY rowid DESC LIMIT -1 OFFSET ?
            )""", (item, KEEP))
            db.execute("""DELETE FROM snapshots WHERE rowid IN (
                SELECT id FROM (SELECT rowid AS id,
                    SUM(length(data)) OVER (ORDER BY rowid DESC) AS total FROM snapshots)
                WHERE total > ?)""", (MAX_STORED,))
        return True
    except (OSError, sqlite3.Error):
        logger.warning("Artifact snapshot unavailable", exc_info=True)
        return False


def _git(root: Path, *args) -> bytes:
    return subprocess.run(
        ["git", "--no-pager", "--literal-pathspecs", "-C", str(root), *args],
        check=True, capture_output=True, timeout=4,
    ).stdout


def _commits(root: Path, path: str):
    """Only regular blobs this path had on the current branch, without renames."""
    if not (root / ".git").exists():
        return
    try:
        raw = _git(root, "log", "-n", "30", "--format=%H %ct", "--no-renames", "--no-abbrev",
                   "--raw", "--diff-filter=AMT", "--", path)
    except (OSError, subprocess.SubprocessError):
        return
    commit = None
    for line in raw.splitlines():
        if not line:
            continue
        if not line.startswith(b":"):
            commit, stamp = line.decode("ascii").split()
        elif commit:
            fields = line.split(b"\t", 1)[0].split()
            if fields[1] in (b"100644", b"100755"):
                yield commit, int(stamp), fields[3].decode("ascii")


def versions(root: Path, state_dir: str, item: str, path: str, current: bytes) -> list:
    seen = {_blob_id(current)}
    out = []
    for commit, stamp, blob in _commits(root, path):
        if blob not in seen:
            seen.add(blob)
            out.append({"id": "git-" + commit, "source": "git", "modified": stamp})
    try:
        with closing(_database(state_dir)) as db:
            for blob, stamp in db.execute("SELECT blob, modified FROM snapshots WHERE item=?", (item,)):
                if blob not in seen:
                    out.append({"id": "saved-" + blob, "source": "snapshot", "modified": stamp})
    except (OSError, sqlite3.Error):
        logger.warning("Artifact snapshot list unavailable", exc_info=True)
    return sorted(out, key=lambda v: v["modified"], reverse=True)


def read_revision(root: Path, state_dir: str, item: str, path: str, revision: str) -> bytes:
    """Never interpolate a client-supplied revision into a Git object name."""
    if revision.startswith("saved-"):
        try:
            with closing(_database(state_dir)) as db:
                row = db.execute("SELECT data FROM snapshots WHERE item=? AND blob=?",
                                 (item, revision[6:])).fetchone()
            if row:
                return row[0]
        except (OSError, sqlite3.Error) as exc:
            raise AnswerError(503, "저장된 버전을 읽지 못했습니다") from exc
    elif revision.startswith("git-"):
        for commit, _, blob in _commits(root, path):
            if "git-" + commit != revision:
                continue
            try:
                if int(_git(root, "cat-file", "-s", blob)) > MAX_FILE:
                    raise AnswerError(413, "이 버전은 미리보기 용량을 초과합니다")
                return _git(root, "cat-file", "blob", blob)
            except (OSError, subprocess.SubprocessError) as exc:
                raise AnswerError(404, "커밋에서 파일을 읽지 못했습니다") from exc
    raise AnswerError(404, "이 파일의 버전을 찾을 수 없습니다")
