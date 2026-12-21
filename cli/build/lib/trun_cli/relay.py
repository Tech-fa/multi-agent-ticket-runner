"""How `trun report|release|propose …`, run by the agent inside a `trun work` job, reaches the trun that runs the
job: a request file in the workspace's relay/ folder, answered by the job's relay thread. That trun adds the
usage it measured, sends the call with its own client (and its secret scrubbing), and learns that the job was
reported. Outside `trun work` (or when that trun is gone) the call goes straight to the server."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any

from .client import ApiError
from .jobrun import read_json, write_json

WAIT_SECONDS = 600.0


def parent_alive(ws_root: Path) -> bool:
    info = read_json(ws_root / "trun.json")
    if not isinstance(info, dict) or info.get("mode") != "work":
        return False
    pid = int(info.get("pid") or 0)
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return (ws_root / "relay").is_dir()


class RelayApi:
    """The Api methods trun's commands use, sent through the running `trun work`."""

    def __init__(self, ws_root: Path, server: str = "") -> None:
        self.root = ws_root
        self.server = server

    def scrub(self, text: str) -> str:
        return text

    def _call(self, op: str, *args: Any, **kwargs: Any) -> Any:
        rid = uuid.uuid4().hex
        write_json(self.root / "relay" / f"req-{rid}.json", {"id": rid, "op": op, "args": list(args), "kwargs": kwargs})
        reply_path = self.root / "relay" / f"resp-{rid}.json"
        deadline = time.time() + WAIT_SECONDS
        while time.time() < deadline:
            reply = read_json(reply_path)
            if isinstance(reply, dict):
                try:
                    reply_path.unlink()
                except OSError:
                    pass
                if reply.get("ok"):
                    return reply.get("result")
                raise ApiError(int(reply.get("status") or 0), str(reply.get("message") or "failed"), reply.get("data"))
            if not parent_alive(self.root):
                raise ApiError(0, "The trun that runs this job has stopped.")
            time.sleep(0.1)
        raise ApiError(0, "The trun that runs this job did not answer in time.")

    def __getattr__(self, op: str) -> Any:
        if op.startswith("_"):
            raise AttributeError(op)
        return lambda *args, **kwargs: self._call(op, *args, **kwargs)
