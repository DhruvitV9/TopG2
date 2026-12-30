"""Pure trading rules. No network, no clock: everything is passed in."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .config import IST, ORB_END, SESSION_OPEN, SIGNAL_END, SIGNAL_START

FIVE = timedelta(minutes=5)
BULLISH = "BULLISH"
BEARISH = "BEARISH"


@dataclass(frozen=True)
class Candle:
    start: datetime  # candle OPEN time, timezone aware
    open: float
    high: float
    low: float
    close: float

    @property
    def close_time(self) -> datetime:
        return self.start + FIVE

    def is_valid(self) -> bool:
        values = (self.open, self.high, self.low, self.close)
        return (
            all(math.isfinite(v) and v > 0 for v in values)
            and self.high >= max(self.open, self.close)
            and self.low <= min(self.open, self.close)
        )


@dataclass(frozen=True)
class Signal:
    direction: str
    orb_time: datetime  # CLOSE time of the 45 ORB breakout candle
    ext_time: datetime  # CLOSE time of the 10M extension breakout candle


@dataclass(frozen=True)
class Evaluation:
    signals: tuple[Signal, ...]
    range_ok: bool  # opening range and 10M window complete and valid
    complete: bool  # every candle up to the 11:40 close was available


def at(day: date, moment: time) -> datetime:
    return datetime.combine(day, moment, tzinfo=IST)


def completed_candles(candles: list[Candle], day: date, now: datetime) -> dict[datetime, Candle]:
    """Today's valid, fully closed candles keyed by open time."""
    result: dict[datetime, Candle] = {}
    for candle in candles:
        start = candle.start.astimezone(IST)
        if start.date() != day or candle.close_time > now or not candle.is_valid():
            continue
        if start.second or start.microsecond or start.minute % 5:
            continue
        result[start] = candle
    return result


def _window(by_start: dict[datetime, Candle], start: datetime, end: datetime) -> list[Candle] | None:
    """All candles from start (inclusive) to end (exclusive), or None if any is missing."""
    found = []
    while start < end:
        if start not in by_start:
            return None
        found.append(by_start[start])
        start += FIVE
    return found


def evaluate(
    candles: list[Candle], day: date, now: datetime, ten_m_start: time = SESSION_OPEN
) -> Evaluation:
    by_start = completed_candles(candles, day, now)
    ten_start = at(day, ten_m_start)
    ten_end = ten_start + 2 * FIVE

    opening = _window(by_start, at(day, SESSION_OPEN), at(day, ORB_END))
    ten = _window(by_start, ten_start, ten_end)
    if opening is None or ten is None:
        return Evaluation((), range_ok=False, complete=False)

    orb_high = max(c.high for c in opening)
    orb_low = min(c.low for c in opening)
    ten_high = max(c.high for c in ten)
    ten_low = min(c.low for c in ten)
    ten_range = ten_high - ten_low
    # round() removes binary float noise so "equal to the level" is never a breakout
    bull_level = round(ten_high + ten_range, 4)
    bear_level = round(ten_low - ten_range, 4)

    orb_time: dict[str, datetime] = {}
    ext_time: dict[str, datetime] = {}
    cursor = at(day, ORB_END)
    last_start = at(day, SIGNAL_END) - FIVE
    complete = True

    while cursor <= last_start:
        candle = by_start.get(cursor)
        if candle is None:
            # Never look past a gap: the missing candle could change which
            # breakout came first. A later scan retries.
            complete = False
            break
        closed = candle.close_time
        in_window = at(day, SIGNAL_START) <= closed <= at(day, SIGNAL_END)
        for direction, orb_broken, ext_broken in (
            (BULLISH, candle.close > orb_high, candle.close > bull_level),
            (BEARISH, candle.close < orb_low, candle.close < bear_level),
        ):
            if not in_window:
                continue
            if direction not in orb_time:
                if orb_broken:
                    orb_time[direction] = closed
                # the ORB candle itself can never count as the extension candle
                continue
            # the extension level only exists once the 10M window has finished
            if direction not in ext_time and ext_broken and candle.start >= ten_end:
                ext_time[direction] = closed
        cursor += FIVE

    signals = tuple(
        Signal(direction, orb_time[direction], ext_time[direction])
        for direction in (BULLISH, BEARISH)
        if direction in ext_time
    )
    return Evaluation(signals, range_ok=True, complete=complete)


def change_percent(current: float | None, previous_close: float | None) -> float | None:
    if current is None or previous_close is None or previous_close <= 0 or current <= 0:
        return None
    return (current - previous_close) / previous_close * 100


def format_change(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(value, 2)
    if rounded == 0:
        return "0.00%"
    return f"{rounded:+.2f}%"
