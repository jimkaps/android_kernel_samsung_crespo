"""Small JSON state file: entry date per instrument and the last session processed.

`last_session` makes runs idempotent, so cron can fire every few minutes and orders still
go out at most once per day.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class StateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data: dict[str, dict[str, Any]] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, name: str) -> dict[str, Any]:
        return dict(self.data.get(name, {}))

    def update(self, name: str, **fields: Any) -> None:
        entry = self.data.setdefault(name, {})
        for k, v in fields.items():
            if v is None:
                entry.pop(k, None)
            else:
                entry[k] = v
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        os.replace(tmp, self.path)
