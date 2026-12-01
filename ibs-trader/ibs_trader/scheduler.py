"""Long-running mode: sleeps until each instrument's pre-close window, then runs.

Uses the exchange calendar, so holidays and early closes (e.g. the US half day after
Thanksgiving) are handled without a cron table.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

import pandas as pd

from .config import Config
from .runner import Runner, next_window_start, session_window

log = logging.getLogger(__name__)


def run_daemon(
    cfg: Config,
    make_runner: Callable[[], Runner],
    clock: Callable[[], pd.Timestamp] = lambda: pd.Timestamp.now(tz="UTC"),
    sleep: Callable[[float], None] = time.sleep,
    max_attempts: int = 3,
    max_loops: int | None = None,
) -> None:
    attempts: dict[tuple[str, pd.Timestamp], int] = {}
    loops = 0
    while max_loops is None or loops < max_loops:
        loops += 1
        now = clock()
        due: dict[str, tuple[str, pd.Timestamp]] = {}
        for inst in cfg.instruments:
            w = session_window(inst, cfg.execution, now)
            if w and w.start <= now <= w.end:
                key = (inst.name, w.session)
                if attempts.get(key, 0) < max_attempts:
                    due[inst.name] = key

        if due:
            for r in make_runner().run(only=set(due)):
                key = due[r.name]
                # errors get retried a couple of times inside the window; anything else is final
                attempts[key] = attempts.get(key, 0) + 1 if r.status == "error" else max_attempts
            sleep(60)
            continue

        nxt = min(next_window_start(i, cfg.execution, now) for i in cfg.instruments)
        wait = (nxt - now).total_seconds()
        log.info("next trading window opens %s UTC (in %.1f h)", nxt.strftime("%Y-%m-%d %H:%M"), wait / 3600)
        sleep(max(1.0, min(wait, 900.0)))
