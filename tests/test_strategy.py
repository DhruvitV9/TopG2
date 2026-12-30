"""Trading-rule tests. Candles here are synthetic test fixtures only; the app never uses them.

Base day: ORB High 110, ORB Low 90. 10M (09:15-09:25) High 104, Low 96,
range 8, so bullish extension 112 and bearish extension 88.
"""

from datetime import date, time, timedelta

import pytest

from scanner.strategy import (BEARISH, BULLISH, Candle, Signal, at, change_percent,
                              evaluate, format_change)

DAY = date(2026, 12, 30)


def t(text):
    return at(DAY, time.fromisoformat(text))


def candle(start, o=100, h=None, low=None, c=100):
    return Candle(t(start), o, h if h is not None else max(o, c), low if low is not None else min(o, c), c)


def day(closes=None, extra=None):
    """Full session 09:15-11:35. `closes` maps candle CLOSE time to close price."""
    closes = closes or {}
    candles = {
        "09:15": candle("09:15", h=104, low=96),
        "09:20": candle("09:20", h=103, low=97),
        "09:30": candle("09:30", h=110),
        "09:35": candle("09:35", low=90),
    }
    cursor = t("09:15")
    while cursor <= t("11:35"):
        key = f"{cursor:%H:%M}"
        close = closes.get(f"{cursor + timedelta(minutes=5):%H:%M}")
        if close is not None:
            candles[key] = candle(key, c=close)
        candles.setdefault(key, candle(key))
        cursor += timedelta(minutes=5)
    candles.update(extra or {})
    return list(candles.values())


def run(candles, now="15:30", **kwargs):
    return evaluate(candles, DAY, t(now), **kwargs)


def signal(direction, orb, ext):
    return Signal(direction, t(orb), t(ext))


# ---- sequences ----

def test_bullish_sequence():
    result = run(day({"10:15": 111, "10:30": 113}))
    assert result.signals == (signal(BULLISH, "10:15", "10:30"),)


def test_bearish_sequence():
    result = run(day({"10:20": 89, "10:45": 87}))
    assert result.signals == (signal(BEARISH, "10:20", "10:45"),)


def test_first_breakout_times_are_kept():
    result = run(day({"10:15": 111, "10:20": 111.5, "10:30": 113, "10:40": 120}))
    assert result.signals == (signal(BULLISH, "10:15", "10:30"),)


def test_both_directions_same_day():
    result = run(day({"10:10": 111, "10:15": 113, "10:30": 89, "10:35": 87}))
    assert [s.direction for s in result.signals] == [BULLISH, BEARISH]


@pytest.mark.parametrize("closes", [{"10:15": 111}, {"10:15": 111, "10:30": 112}, {"10:15": 89, "10:30": 88}])
def test_orb_only_or_close_equal_to_extension_is_not_a_signal(closes):
    assert run(day(closes)).signals == ()


def test_close_equal_to_orb_level_is_not_a_breakout():
    assert run(day({"10:15": 110, "10:30": 90})).signals == ()


# ---- wicks ----

def test_wick_through_orb_does_not_count():
    wick = {"10:10": candle("10:10", h=125, c=105)}
    assert run(day({"10:30": 113}, wick)).signals == ()  # first close above ORB is also the extension candle


def test_wick_through_extension_does_not_count():
    extra = {"10:25": candle("10:25", h=130, c=111)}
    assert run(day({"10:15": 111}, extra)).signals == ()


def test_bearish_wicks_do_not_count():
    extra = {"10:25": candle("10:25", low=70, c=92), "10:35": candle("10:35", low=70, c=89)}
    assert run(day(extra=extra)).signals == ()


# ---- ordering ----

def test_same_candle_cannot_be_both_breakouts():
    assert run(day({"10:15": 120})).signals == ()


def test_later_candle_confirms_after_same_candle_breakout():
    result = run(day({"10:15": 120, "10:20": 121}))
    assert result.signals == (signal(BULLISH, "10:15", "10:20"),)


def test_extension_before_orb_is_ignored():
    # narrow 10M window (101-99, range 2) puts the extension (103) BELOW ORB High
    narrow = {"09:15": candle("09:15", h=101, low=99), "09:20": candle("09:20", h=101, low=99)}
    only_early = day({"10:10": 105, "10:20": 111}, narrow)
    assert run(only_early).signals == ()
    later = day({"10:10": 105, "10:20": 111, "10:40": 105}, narrow)
    assert run(later).signals == (signal(BULLISH, "10:20", "10:40"),)


# ---- time window ----

def test_earliest_and_latest_closes_are_inclusive():
    result = run(day({"10:05": 111, "11:40": 113}))
    assert result.signals == (signal(BULLISH, "10:05", "11:40"),)


def test_extension_after_1140_is_rejected():
    late = {"11:40": candle("11:40", c=113)}  # closes 11:45
    assert run(day({"11:00": 111}, late)).signals == ()


def test_orb_after_1140_is_rejected():
    late = {"11:40": candle("11:40", c=111), "11:45": candle("11:45", c=113)}
    assert run(day(extra=late)).signals == ()


def test_opening_range_candles_cannot_break_out():
    extra = {"09:55": candle("09:55", h=130, c=130)}  # closes 10:00, part of the range
    assert run(day({"10:10": 120}, extra)).signals == ()


def test_forming_candle_is_ignored():
    candles = day({"10:15": 111, "10:30": 113})
    assert run(candles, now="10:29").signals == ()
    assert run(candles, now="10:30").signals == (signal(BULLISH, "10:15", "10:30"),)


# ---- missing / invalid data ----

@pytest.mark.parametrize("missing", ["09:15", "09:20", "09:40", "09:55"])
def test_incomplete_opening_range_gives_no_signal(missing):
    candles = [c for c in day({"10:15": 111, "10:30": 113}) if c.start != t(missing)]
    result = run(candles)
    assert result.signals == () and not result.range_ok


def test_invalid_opening_candle_gives_no_signal():
    bad = {"09:40": Candle(t("09:40"), 100, 95, 99, 100)}  # high below open
    result = run(day({"10:15": 111, "10:30": 113}, bad))
    assert result.signals == () and not result.range_ok


def test_gap_blocks_until_filled():
    full = day({"10:15": 111, "10:30": 113})
    gapped = [c for c in full if c.start != t("10:05")]
    result = run(gapped)
    assert result.signals == () and not result.complete
    assert run(full).signals and run(full).complete


def test_signal_confirmed_before_a_later_gap_survives():
    candles = [c for c in day({"10:15": 111, "10:30": 113}) if c.start != t("11:00")]
    assert run(candles).signals == (signal(BULLISH, "10:15", "10:30"),)


def test_other_days_are_ignored():
    assert not evaluate(day(), date(2026, 12, 31), t("15:30") + timedelta(days=1)).range_ok


def test_configurable_ten_minute_window():
    extra = {"09:45": candle("09:45", h=108, low=107, o=107, c=108), "09:50": candle("09:50", h=108, low=107, o=108, c=107)}
    # window 09:45-09:55: high 108, low 107 -> bullish level 109
    result = run(day({"10:15": 111, "10:20": 110}, extra), ten_m_start=time(9, 45))
    assert result.signals == (signal(BULLISH, "10:15", "10:20"),)


# ---- percentage ----

def test_change_percent():
    assert change_percent(105, 100) == pytest.approx(5)
    assert change_percent(95, 100) == pytest.approx(-5)
    assert change_percent(100, 0) is None and change_percent(None, 100) is None


@pytest.mark.parametrize("value,text", [(1.234, "+1.23%"), (-0.456, "-0.46%"), (0, "0.00%"),
                                        (-0.001, "0.00%"), (12, "+12.00%"), (None, "—")])
def test_format_change(value, text):
    assert format_change(value) == text
