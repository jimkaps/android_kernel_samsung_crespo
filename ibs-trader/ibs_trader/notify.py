"""Notifications: always logged; optionally pushed to Telegram and/or ntfy.

A failing notification never stops trading.
"""
from __future__ import annotations

import logging
import os

import requests

from .config import NotifyConfig

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, cfg: NotifyConfig, session: requests.Session | None = None, enabled: bool = True):
        self.cfg = cfg
        self.session = session or requests.Session()
        self.enabled = enabled
        self.sent: list[str] = []  # handy for tests / CLI output

    def send(self, text: str, important: bool = False) -> None:
        (log.warning if important else log.info)("notify: %s", text.replace("\n", " | "))
        self.sent.append(text)
        if not self.enabled:
            return
        if self.cfg.telegram:
            token = os.environ.get(self.cfg.telegram_bot_token_env)
            chat = os.environ.get(self.cfg.telegram_chat_id_env)
            if token and chat:
                self._post(f"https://api.telegram.org/bot{token}/sendMessage",
                           json={"chat_id": chat, "text": text, "disable_web_page_preview": True})
            else:
                log.warning("telegram enabled but %s / %s not set",
                            self.cfg.telegram_bot_token_env, self.cfg.telegram_chat_id_env)
        if self.cfg.ntfy_topic_url:
            self._post(self.cfg.ntfy_topic_url, data=text.encode("utf-8"),
                       headers={"Title": "IBS trader", "Priority": "high" if important else "default"})

    def _post(self, url: str, **kw) -> None:
        try:
            r = self.session.post(url, timeout=10, **kw)
            if r.status_code >= 400:
                log.warning("notification to %s failed: HTTP %s", url.split("/bot")[0], r.status_code)
        except requests.RequestException as e:
            log.warning("notification failed: %s", e)
