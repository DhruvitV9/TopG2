"""Background scanner: one per server process, shared by every visitor."""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import config
from .config import IST
from .strategy import BEARISH, BULLISH, Signal, at, change_percent, evaluate
from .upstox import AuthError, UpstoxClient, UpstoxError

log = logging.getLogger("orb")

SCAN_DELAY_SECONDS = 12  # wait after each boundary for the candle to publish
CANDLE_GRACE = timedelta(seconds=8)
FIRST_SCAN = time(10, 5)


def next_run(now: datetime) -> datetime:
    """The next 5-minute boundary plus the publish delay, strictly after now."""
    base = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
    candidate = base + timedelta(seconds=SCAN_DELAY_SECONDS)
    while candidate <= now:
        candidate += timedelta(minutes=5)
    return candidate


@dataclass(frozen=True)
class Row:
    symbol: str
    direction: str
    change: float | None
    orb_time: datetime
    ext_time: datetime


@dataclass(frozen=True)
class Snapshot:
    rows: tuple[Row, ...]
    total: int
    scanned: int
    failed: int
    incomplete: int
    last_update: datetime | None
    market_status: str
    message: str
    scanning: bool


class Engine:
    def __init__(
        self,
        client: UpstoxClient | None,
        ten_m_start: time = time(9, 15),
        state_path: Path | None = None,
        clock=lambda: datetime.now(IST),
        workers: int = 5,
    ):
        self.client = client
        self.ten_m_start = ten_m_start
        self.state_path = state_path
        self.clock = clock
        self.workers = workers
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reset(None)

    # ---- state -----------------------------------------------------------

    def _reset(self, day: date | None) -> None:
        self.day = day
        self.universe: dict[str, str] = {}
        self.signals: dict[tuple[str, str], Signal] = {}
        self.changes: dict[str, float | None] = {}
        self.scanned: set[str] = set()
        self.done: set[str] = set()
        self.failed: set[str] = set()
        self.incomplete: set[str] = set()
        self.late_attempts: dict[str, int] = {}
        self.session: tuple[datetime, datetime] | None = None
        self.session_known = False
        self.token_checked = False
        self.last_update: datetime | None = None
        self.message = ""
        self.scanning = False

    def _load_state(self) -> None:
        """Restore today's signals after a process restart (same 10M setting only)."""
        if not self.state_path or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text())
            if data["day"] != self.day.isoformat() or data["ten_m"] != self.ten_m_start.isoformat():
                return
            for item in data["signals"]:
                self.signals[(item["symbol"], item["direction"])] = Signal(
                    item["direction"],
                    datetime.fromisoformat(item["orb"]),
                    datetime.fromisoformat(item["ext"]),
                )
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("Ignoring unreadable state file")

    def _save_state(self) -> None:
        if not self.state_path:
            return
        data = {
            "day": self.day.isoformat(),
            "ten_m": self.ten_m_start.isoformat(),
            "signals": [
                {"symbol": symbol, "direction": direction,
                 "orb": s.orb_time.isoformat(), "ext": s.ext_time.isoformat()}
                for (symbol, direction), s in self.signals.items()
            ],
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.state_path.with_suffix(".tmp")
            temp.write_text(json.dumps(data))
            temp.replace(self.state_path)
        except OSError:
            log.warning("Could not save scanner state")

    # ---- scanning --------------------------------------------------------

    def run_cycle(self) -> None:
        """One scan. Returns immediately if a scan is already running."""
        if not self._scan_lock.acquire(blocking=False):
            return
        try:
            with self._lock:
                self.scanning = True
            self._cycle(self.clock())
        except AuthError as exc:
            self._say(f"{exc}. Update UPSTOX_ANALYTICS_TOKEN and restart.")
        except UpstoxError as exc:
            self._say(f"Upstox problem: {exc}. Retrying.")
        except Exception as exc:  # keep the thread alive; log type only
            log.error("Scan failed: %s", type(exc).__name__)
            self._say("Scan failed unexpectedly. Retrying.")
        finally:
            with self._lock:
                self.scanning = False
            self._scan_lock.release()

    def _say(self, message: str) -> None:
        log.warning(message)
        with self._lock:
            self.message = message

    def _cycle(self, now: datetime) -> None:
        today = now.date()
        with self._lock:
            if self.day != today:
                self._reset(today)
                self.scanning = True
                self._load_state()
        if self.client is None:
            self._say("Upstox token not configured. Set UPSTOX_ANALYTICS_TOKEN.")
            return

        if not self.session_known:
            session = self.client.nse_session(today)
            with self._lock:
                self.session, self.session_known = session, True
        if not self.universe:
            universe = self.client.universe()
            with self._lock:
                self.universe = universe
        if not self.token_checked:
            # Quotes need authentication, so a bad or expired token shows up at once
            # instead of only when the first signal needs a price.
            self.client.quotes([next(iter(self.universe.values()))])
            self.token_checked = True

        message = ""
        if self.session is None:
            message = "NSE is closed today."
        elif self.session[0] != at(today, config.SESSION_OPEN):
            message = "Special session today: the 09:15 opening range does not apply."
        elif now >= at(today, FIRST_SCAN):
            message = self._scan_candles(today)
            self._refresh_quotes(self.clock())
        with self._lock:
            self.message = message
            self.last_update = self.clock()

    def _scan_candles(self, today: date) -> str:
        pending = [(s, k) for s, k in self.universe.items() if s not in self.done]
        if not pending:
            return self._summary()

        def fetch(key):
            candles = self.client.intraday_candles(key)
            return candles, self.clock()

        errors = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(fetch, key): symbol for symbol, key in pending}
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    candles, fetched_at = future.result()
                except AuthError:
                    for other in futures:
                        other.cancel()
                    raise
                except UpstoxError as exc:
                    errors.append(str(exc))
                    with self._lock:
                        self.failed.add(symbol)
                    self._count_late_attempt(symbol, today)
                    continue
                self._apply(symbol, candles, today, fetched_at)
        self._save_state()
        if errors:
            log.warning("%d candle requests failed, e.g. %s", len(errors), errors[0])
        return self._summary()

    def _summary(self) -> str:
        parts = []
        if self.failed:
            parts.append(f"{len(self.failed)} stocks could not be fetched")
        if self.incomplete:
            parts.append(f"{len(self.incomplete)} skipped: incomplete opening range")
        return ". ".join(parts)

    def _apply(self, symbol: str, candles: list, today: date, fetched_at: datetime) -> None:
        result = evaluate(candles, today, fetched_at - CANDLE_GRACE, self.ten_m_start)
        with self._lock:
            self.failed.discard(symbol)
            if any(c.start.astimezone(IST).date() == today for c in candles):
                self.scanned.add(symbol)
            if result.range_ok:
                self.incomplete.discard(symbol)
            else:
                self.incomplete.add(symbol)
            for signal in result.signals:
                # first record wins: no duplicates, original times preserved
                self.signals.setdefault((symbol, signal.direction), signal)
            both = all((symbol, d) in self.signals for d in (BULLISH, BEARISH))
            if result.complete or both:
                self.done.add(symbol)
        if symbol not in self.done:
            self._count_late_attempt(symbol, today)

    def _count_late_attempt(self, symbol: str, today: date) -> None:
        """Stop re-requesting broken data three scans after the window closes."""
        if self.clock() < at(today, config.SIGNAL_END) + timedelta(minutes=5):
            return
        with self._lock:
            self.late_attempts[symbol] = self.late_attempts.get(symbol, 0) + 1
            if self.late_attempts[symbol] >= 3:
                self.done.add(symbol)

    def _refresh_quotes(self, now: datetime) -> None:
        symbols = sorted({symbol for symbol, _ in self.signals if symbol in self.universe})
        if not symbols:
            return
        after_close = now > at(now.date(), config.SESSION_CLOSE) + timedelta(minutes=15)
        if after_close and all(self.changes.get(s) is not None for s in symbols):
            return
        quotes = self.client.quotes([self.universe[s] for s in symbols])
        with self._lock:
            for symbol in symbols:
                if self.universe[symbol] in quotes:
                    self.changes[symbol] = change_percent(*quotes[self.universe[symbol]])

    # ---- reading ---------------------------------------------------------

    def market_status(self, now: datetime) -> str:
        if not self.session_known or self.day != now.date():
            return "CHECKING"
        if self.session is None:
            return "CLOSED"
        start, end = self.session
        if now < start:
            return "PRE-OPEN"
        return "OPEN" if now < end else "CLOSED"

    def snapshot(self) -> Snapshot:
        now = self.clock()
        with self._lock:
            current = self.day == now.date()
            signals = self.signals if current else {}
            rows = [
                Row(symbol, direction, self.changes.get(symbol), s.orb_time, s.ext_time)
                for (symbol, direction), s in signals.items()
            ]
            rows.sort(key=lambda r: (-r.ext_time.timestamp(), r.symbol))
            snap = Snapshot(
                rows=tuple(rows),
                total=len(self.universe),
                scanned=len(self.scanned),
                failed=len(self.failed),
                incomplete=len(self.incomplete),
                last_update=self.last_update,
                market_status=self.market_status(now),
                message=self.message,
                scanning=self.scanning,
            )
        if not current:
            snap = replace(snap, scanned=0, failed=0, incomplete=0, message="")
        return snap

    # ---- thread ----------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="orb-scanner", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_cycle()
            now = self.clock()
            target = next_run(now)
            if not (self.session_known and self.universe and self.token_checked):
                if self.client is not None:
                    target = min(target, now + timedelta(seconds=60))
            self._stop.wait(max(1.0, (target - now).total_seconds()))


_engine: Engine | None = None
_engine_lock = threading.Lock()


def get_engine() -> Engine:
    """Process-wide singleton, so visitors never trigger extra or overlapping scans."""
    global _engine
    with _engine_lock:
        if _engine is None:
            access_token = config.token()
            _engine = Engine(
                UpstoxClient(access_token) if access_token else None,
                ten_m_start=config.ten_minute_window_start(),
                state_path=config.ROOT / "data" / "state.json",
            )
        _engine.start()
        return _engine
