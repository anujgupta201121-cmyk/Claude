"""One polite HTTP client. A refusal (403/429) means the source is skipped, not worked around."""
from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

import requests

log = logging.getLogger("lookvest.http")


class Http:
    def __init__(self, user_agent: str, timeout: int = 20, pause: float = 0.6):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": user_agent, "Accept": "application/json, text/html;q=0.8"})
        self.timeout = timeout
        self.pause = pause
        self._last: dict[str, float] = {}
        self.host_pause = {"wikimedia.org": 1.2, "api.stocktwits.com": 1.0}
        self.refused: set[str] = set()  # hosts that said no; don't keep knocking

    def get(self, url: str, **kw) -> requests.Response | None:
        host = urlparse(url).netloc
        if host in self.refused:
            return None
        for attempt in (1, 2):
            wait = self.host_pause.get(host, self.pause) - (time.monotonic() - self._last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()
            try:
                r = self.s.get(url, timeout=self.timeout, **kw)
            except requests.RequestException as e:
                log.warning("%s: %s", host, e.__class__.__name__)
                if attempt == 2:
                    return None
                continue
            retry_after = r.headers.get("Retry-After", "")
            if r.status_code == 429 and attempt == 1 and retry_after.isdigit() and int(retry_after) <= 30:
                time.sleep(int(retry_after) + 1)  # the server said when to come back, so do that once
                continue
            if r.status_code in (401, 403, 429):
                log.warning("%s refused the request (HTTP %s); skipping this source", host, r.status_code)
                self.refused.add(host)
                return None
            if r.status_code >= 500 and attempt == 1:
                time.sleep(2)
                continue
            if r.status_code != 200:
                log.warning("%s returned HTTP %s for %s", host, r.status_code, urlparse(url).path)
                return None
            return r
        return None

    def get_json(self, url: str, **kw):
        r = self.get(url, **kw)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            log.warning("%s did not return JSON", urlparse(url).netloc)
            return None
