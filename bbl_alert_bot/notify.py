"""Where alerts go.

Alerts always print to the screen and are saved to alerts.log. They also go
to your Telegram when TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path


class Notifier:
    def send(self, title: str, body: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class _CardMixin:
    def live_card(self, key: str, text: str) -> None:
        """Show a scoreboard that updates in place. Default: do nothing."""


Notifier.live_card = _CardMixin.live_card  # every notifier accepts live cards


class ConsoleNotifier(Notifier):
    def send(self, title: str, body: str) -> None:
        print(f"\n🔔 {title}\n{body}", flush=True)


class FileNotifier(Notifier):
    def __init__(self, path: Path = Path("alerts.log")):
        self.path = Path(path)

    def send(self, title: str, body: str) -> None:
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        with self.path.open("a") as f:
            f.write(f"[{stamp}] {title}\n{body}\n\n")


class MultiNotifier(Notifier):
    def __init__(self, *targets: Notifier):
        self.targets = targets

    def send(self, title: str, body: str) -> None:
        for t in self.targets:
            t.send(title, body)

    def live_card(self, key: str, text: str) -> None:
        for t in self.targets:
            t.live_card(key, text)


class ListNotifier(Notifier):
    """Keeps alerts in memory; used by tests and replays."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, body: str) -> None:
        self.sent.append((title, body))


class TelegramNotifier(Notifier):
    """Sends alerts to your own Telegram chat through your bot.

    Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from environment variables
    (or GitHub repo secrets). Never put the token in code, config or chat.
    """

    API = "https://api.telegram.org/bot{token}/{method}"

    def __init__(self, token: str | None = None, chat_id: str | None = None, timeout: int = 15,
                 raise_errors: bool = False):
        import os

        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
        if not self.token or not self.chat_id:
            raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to send Telegram alerts.")
        self.timeout = timeout
        self.raise_errors = raise_errors
        self._cards: dict[str, tuple[int, str]] = {}  # key -> (message id, last text)

    def _call(self, method: str, payload: dict | None = None) -> dict:
        import json
        import urllib.error
        import urllib.request

        url = self.API.format(token=self.token, method=method)
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            # never print the URL: it holds the token
            raise RuntimeError(f"Telegram returned HTTP {exc.code} for {method}") from None

    def send(self, title: str, body: str) -> None:
        try:
            self._call("sendMessage", {"chat_id": self.chat_id, "text": f"🔔 {title}\n{body}",
                                       "disable_web_page_preview": True})
        except (RuntimeError, OSError) as exc:  # keep watching even if Telegram is down
            if self.raise_errors:
                raise
            print(f"[telegram] not sent: {exc}")


    def live_card(self, key: str, text: str) -> None:
        """One scoreboard message per match, edited as the score changes."""
        old = self._cards.get(key)
        if old and old[1] == text:
            return
        try:
            if old:
                self._call("editMessageText", {"chat_id": self.chat_id, "message_id": old[0], "text": text,
                                                "disable_web_page_preview": True})
                self._cards[key] = (old[0], text)
            else:
                res = self._call("sendMessage", {"chat_id": self.chat_id, "text": text,
                                                 "disable_notification": True})
                self._cards[key] = (res["result"]["message_id"], text)
        except (RuntimeError, OSError, KeyError) as exc:
            print(f"[telegram] scoreboard not updated: {exc}")


def telegram_chat_ids(token: str | None = None) -> list[tuple[str, str]]:
    """Chats that have messaged your bot recently: (chat id, name)."""
    import os

    n = TelegramNotifier(token=token or os.environ.get("TELEGRAM_BOT_TOKEN"), chat_id="-")
    out = []
    for upd in n._call("getUpdates").get("result", []):
        chat = (upd.get("message") or upd.get("my_chat_member") or {}).get("chat") or {}
        if chat.get("id") is not None:
            name = chat.get("first_name") or chat.get("title") or chat.get("username") or ""
            item = (str(chat["id"]), name)
            if item not in out:
                out.append(item)
    return out


def make_notifier(cfg: dict) -> Notifier:
    """Screen + alerts.log always; Telegram too when its secrets are set."""
    import os

    targets: list[Notifier] = [ConsoleNotifier(), FileNotifier(Path(cfg.get("live", {}).get("log", "alerts.log")))]
    tg = cfg.get("telegram", {})
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or tg.get("chat_id")
    if not chat_id and os.environ.get("TELEGRAM_BOT_TOKEN"):
        try:  # works if you messaged the bot in the last day
            chats = telegram_chat_ids()
            chat_id = chats[0][0] if chats else None
        except (RuntimeError, OSError):
            chat_id = None
    if tg.get("enabled", True) and os.environ.get("TELEGRAM_BOT_TOKEN") and chat_id:
        targets.append(TelegramNotifier(chat_id=str(chat_id)))
    return MultiNotifier(*targets)
