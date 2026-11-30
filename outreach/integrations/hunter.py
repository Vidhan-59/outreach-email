"""Hunter.io domain search, used only as a backup when a company's own website can't be read or shows no email.

Free plan only (₹0): the app never spends more than `monthly_cap` searches a month and always leaves
`keep_in_reserve` credits for the procurement agent, which shares the same account. Domain search returns emails
Hunter found published on the web (with the pages it saw them on); it never returns guessed patterns.
The API key comes from the HUNTER_API_KEY environment variable or secrets.json beside the data folder.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os

import requests

from .. import paths

log = logging.getLogger(__name__)
API = "https://api.hunter.io/v2"


class HunterError(Exception):
    pass


def api_key() -> str | None:
    if os.environ.get("HUNTER_API_KEY"):
        return os.environ["HUNTER_API_KEY"]
    try:
        return json.loads(paths.SECRETS_FILE.read_text(encoding="utf-8")).get("hunter_api_key") or None
    except (FileNotFoundError, json.JSONDecodeError):
        return None


class Hunter:
    def __init__(self, key: str, timeout: int = 20):
        self.key, self.timeout = key, timeout

    def _get(self, path: str, **params) -> dict:
        try:
            r = requests.get(f"{API}/{path}", params={**params, "api_key": self.key}, timeout=self.timeout)
        except requests.RequestException as e:
            raise HunterError(f"Hunter unreachable: {type(e).__name__}") from None
        if r.status_code == 429:
            raise HunterError("Hunter rate limit or monthly quota reached")
        if r.status_code in (401, 403):
            raise HunterError("Hunter refused the API key")
        if r.status_code >= 400:
            raise HunterError(f"Hunter error {r.status_code}")
        try:
            data = r.json().get("data")
        except (ValueError, AttributeError):
            raise HunterError("Hunter sent an unreadable reply") from None
        return data if isinstance(data, dict) else {}

    def searches_left(self) -> int:
        """Domain searches left on the account this month (no credit used)."""
        s = (self._get("account").get("requests") or {}).get("searches") or {}
        try:
            return int(s.get("available") or 0) - int(s.get("used") or 0)
        except (TypeError, ValueError):
            raise HunterError("Hunter account reply without a search count") from None

    def domain_search(self, domain: str, limit: int = 10) -> list[dict]:
        """[{email, type, confidence, sources:[uri], verification}] Hunter has seen published for this domain."""
        data = self._get("domain-search", domain=domain, limit=limit)
        out = []
        for e in data.get("emails") or []:
            if not e.get("value"):
                continue
            out.append({"email": str(e["value"]).strip().lower(), "type": e.get("type"),
                        "confidence": e.get("confidence") or 0,
                        "sources": [s.get("uri") for s in e.get("sources") or [] if s.get("uri") and not s.get("removed")],
                        "verification": (e.get("verification") or {}).get("status")})
        return out


def month_key(day: dt.date | None = None) -> str:
    return (day or dt.date.today()).strftime("%Y-%m")
