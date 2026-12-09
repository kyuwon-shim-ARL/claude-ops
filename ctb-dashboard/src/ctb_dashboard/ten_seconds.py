"""10초만: records of how long a 10-second try lasted, and a free-text note.

Private and append-only. A run is written when it ends and again if a note is
saved afterwards, both lines under the same run id; the reader keeps the last
line of each run. Nothing here counts, scores or suggests.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import List

_lock = threading.Lock()


def path() -> str:
    return os.path.expanduser(
        os.environ.get("CTB_TEN_SECONDS_PATH", "~/.claude-ops/ten-seconds.jsonl"))


def append(record: dict) -> None:
    row = {"ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), **record}
    p = path()
    with _lock:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def recent(limit: int) -> List[dict]:
    """Newest run first; each run is its last line."""
    try:
        with open(path(), encoding="utf-8") as fh:
            raw = fh.readlines()
    except OSError:
        return []
    runs: dict = {}
    for ln in raw:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("run"):
            first = runs.get(row["run"])
            # Dict order is first appearance, so a late note does not move the run.
            runs[row["run"]] = {**row, "ts": first["ts"]} if first else row
    return list(reversed(list(runs.values())))[:max(0, limit)]
