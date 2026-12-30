"""Read-only Upstox REST client.

Only GET endpoints covered by the Analytics Token are used. Error messages are
built here and never include request headers, so the token cannot reach logs.
"""

from __future__ import annotations

import gzip
import json
import threading
import time
from collections import deque
from datetime import date, datetime
from urllib.parse import quote

import requests

from .config import IST
from .strategy import Candle

API = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


class UpstoxError(Exception):
    pass


class AuthError(UpstoxError):
    pass


class RateLimiter:
    """Sliding windows kept below Upstox's 50/s, 500/min, 2000/30min."""

    def __init__(self, windows=((1.0, 8), (60.0, 450), (1800.0, 1900)), clock=time.monotonic, sleep=time.sleep):
        self.windows = windows
        self.clock = clock
        self.sleep = sleep
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = self.clock()
                longest = max(span for span, _ in self.windows)
                while self.calls and now - self.calls[0] >= longest:
                    self.calls.popleft()
                wait = 0.0
                for span, limit in self.windows:
                    if len(self.calls) >= limit:
                        # the limit-th most recent call must leave the window
                        wait = max(wait, self.calls[-limit] + span - now)
                if wait <= 0:
                    self.calls.append(now)
                    return
            self.sleep(wait)


def parse_candles(payload: dict) -> list[Candle]:
    """Upstox rows are [timestamp(open), open, high, low, close, volume, oi]."""
    candles = []
    for row in (payload.get("data") or {}).get("candles") or []:
        try:
            start = datetime.fromisoformat(row[0])
            if start.tzinfo is None:
                start = start.replace(tzinfo=IST)
            candles.append(Candle(start, float(row[1]), float(row[2]), float(row[3]), float(row[4])))
        except (ValueError, TypeError, IndexError):
            continue  # a bad row becomes a "missing candle", which blocks signals
    return sorted(candles, key=lambda c: c.start)


def parse_universe(instruments: list[dict]) -> dict[str, str]:
    """{symbol: NSE_EQ instrument key} for every stock that has NSE futures."""
    equities = {i.get("instrument_key") for i in instruments if i.get("segment") == "NSE_EQ"}
    universe = {}
    for item in instruments:
        if (
            item.get("segment") == "NSE_FO"
            and item.get("instrument_type") == "FUT"
            and item.get("underlying_type") == "EQUITY"
        ):
            symbol = item.get("underlying_symbol", "")
            key = item.get("underlying_key")
            if symbol and key in equities and "NSETEST" not in symbol:
                universe[symbol] = key
    return dict(sorted(universe.items()))


class UpstoxClient:
    def __init__(self, access_token: str, limiter: RateLimiter | None = None, session=None):
        self._token = access_token
        self.limiter = limiter or RateLimiter()
        self._session = session
        self._local = threading.local()

    @property
    def session(self):
        if self._session is not None:
            return self._session
        if not hasattr(self._local, "session"):
            self._local.session = requests.Session()
        return self._local.session

    def _get(self, path: str, params: dict | None = None, attempts: int = 3) -> dict:
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._token}"}
        problem = "request failed"
        for attempt in range(attempts):
            self.limiter.acquire()
            try:
                response = self.session.get(API + path, params=params, headers=headers, timeout=15)
            except requests.RequestException as exc:
                problem = f"network error ({type(exc).__name__})"
            else:
                if response.status_code in (401, 403):
                    raise AuthError(f"Upstox rejected the token (HTTP {response.status_code})")
                if response.status_code == 200:
                    try:
                        body = response.json()
                    except ValueError:
                        problem = "invalid JSON"
                    else:
                        if body.get("status") == "success":
                            return body
                        problem = "unsuccessful response"
                else:
                    problem = f"HTTP {response.status_code}"
                    if response.status_code < 500 and response.status_code != 429:
                        break
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
        raise UpstoxError(f"{path.split('?')[0]}: {problem}")

    def universe(self) -> dict[str, str]:
        # public file, no token needed or sent
        try:
            response = requests.get(INSTRUMENTS_URL, timeout=60)
            response.raise_for_status()
            instruments = json.loads(gzip.decompress(response.content))
        except (requests.RequestException, OSError, ValueError) as exc:
            raise UpstoxError(f"instrument list download failed ({type(exc).__name__})") from None
        result = parse_universe(instruments)
        if not result:
            raise UpstoxError("instrument list contained no F&O stocks")
        return result

    def intraday_candles(self, instrument_key: str) -> list[Candle]:
        key = quote(instrument_key, safe="")
        return parse_candles(self._get(f"/v3/historical-candle/intraday/{key}/minutes/5"))

    def quotes(self, instrument_keys: list[str]) -> dict[str, tuple[float, float]]:
        """{instrument_key: (last price, previous trading day close)}."""
        result = {}
        for i in range(0, len(instrument_keys), 500):
            body = self._get(
                "/v3/market-quote/ltp", {"instrument_key": ",".join(instrument_keys[i : i + 500])}
            )
            for item in (body.get("data") or {}).values():
                key, last, previous = item.get("instrument_token"), item.get("last_price"), item.get("cp")
                if key and last is not None and previous is not None:
                    result[key] = (float(last), float(previous))
        return result

    def nse_session(self, day: date) -> tuple[datetime, datetime] | None:
        """NSE cash open/close for a date, or None when the exchange is closed."""
        body = self._get(f"/v2/market/timings/{day.isoformat()}")
        for item in body.get("data") or []:
            if item.get("exchange") == "NSE":
                return (
                    datetime.fromtimestamp(item["start_time"] / 1000, IST),
                    datetime.fromtimestamp(item["end_time"] / 1000, IST),
                )
        return None
