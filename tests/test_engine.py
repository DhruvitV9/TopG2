"""Scanner, client and dashboard tests with a fake Upstox (no network)."""

from datetime import time, timedelta
from pathlib import Path

import pytest

from scanner.config import ten_minute_window_start
from scanner.engine import Engine, next_run
from scanner.upstox import (AuthError, RateLimiter, UpstoxClient, UpstoxError,
                            parse_candles, parse_universe)
from tests.test_strategy import DAY, day, t

SECRET = "secret-token-value"


class FakeClient:
    def __init__(self, candles):
        self.candles = candles
        self.candle_calls = 0
        self.quote_calls = 0
        self.session = (t("09:15"), t("15:30"))

    def nse_session(self, _day):
        return self.session

    def universe(self):
        return {"AAA": "NSE_EQ|1", "BBB": "NSE_EQ|2"}

    def intraday_candles(self, key):
        self.candle_calls += 1
        value = self.candles[key]
        if isinstance(value, Exception):
            raise value
        return value

    def quotes(self, keys):
        self.quote_calls += 1
        return {k: (102.0, 100.0) for k in keys}


class Clock:
    def __init__(self, text):
        self.now = t(text)

    def __call__(self):
        return self.now


def make(tmp_path, now="10:31", **candles):
    client = FakeClient({"NSE_EQ|1": candles.get("a", day({"10:15": 111, "10:30": 113})),
                         "NSE_EQ|2": candles.get("b", day({"10:20": 89, "10:30": 87}))})
    clock = Clock(now)
    return Engine(client, state_path=tmp_path / "state.json", clock=clock), client, clock


def test_scan_produces_signals_and_change(tmp_path):
    engine, _, _ = make(tmp_path)
    engine.run_cycle()
    snap = engine.snapshot()
    assert {(r.symbol, r.direction) for r in snap.rows} == {("AAA", "BULLISH"), ("BBB", "BEARISH")}
    assert snap.scanned == snap.total == 2 and snap.market_status == "OPEN"
    assert all(r.change == pytest.approx(2) for r in snap.rows)


def test_duplicate_scans_keep_original_times(tmp_path):
    engine, client, clock = make(tmp_path)
    engine.run_cycle()
    first = engine.snapshot().rows
    client.candles["NSE_EQ|1"] = day({"10:35": 111, "10:40": 113})  # "revised" history
    clock.now = t("10:41")
    engine.run_cycle()
    engine.run_cycle()
    assert engine.snapshot().rows == first


def test_state_survives_restart(tmp_path):
    engine, _, clock = make(tmp_path)
    engine.run_cycle()
    again = Engine(FakeClient({"NSE_EQ|1": [], "NSE_EQ|2": []}), state_path=tmp_path / "state.json", clock=clock)
    again.run_cycle()
    assert [(r.symbol, r.ext_time) for r in again.snapshot().rows] == [("AAA", t("10:30")), ("BBB", t("10:30"))]


def test_no_candle_calls_after_window_is_fully_evaluated(tmp_path):
    engine, client, clock = make(tmp_path, now="11:41")
    engine.run_cycle()
    assert client.candle_calls == 2
    clock.now = t("11:46")
    engine.run_cycle()
    assert client.candle_calls == 2 and client.quote_calls == 3  # token check + 2 price refreshes


def test_broken_data_stops_being_requested(tmp_path):
    engine, client, clock = make(tmp_path, now="11:46", a=[], b=[])
    for _ in range(6):
        engine.run_cycle()
        clock.now += timedelta(minutes=5)
    assert client.candle_calls == 6  # 2 stocks x 3 attempts


@pytest.mark.parametrize("now", ["08:00", "09:40", "10:04"])
def test_nothing_fetched_before_first_possible_breakout(tmp_path, now):
    engine, client, _ = make(tmp_path, now=now)
    engine.run_cycle()
    assert client.candle_calls == 0


def test_holiday_and_special_session(tmp_path):
    engine, client, _ = make(tmp_path)
    client.session = None
    engine.run_cycle()
    assert client.candle_calls == 0 and engine.snapshot().market_status == "CLOSED"
    engine, client, _ = make(tmp_path)
    client.session = (t("18:00"), t("19:00"))
    engine.run_cycle()
    assert client.candle_calls == 0 and "Special" in engine.snapshot().message


def test_one_failure_does_not_stop_others(tmp_path):
    engine, _, _ = make(tmp_path, b=UpstoxError("HTTP 500"))
    engine.run_cycle()
    snap = engine.snapshot()
    assert snap.failed == 1 and [r.symbol for r in snap.rows] == ["AAA"]


def test_auth_error_is_reported(tmp_path):
    engine, _, _ = make(tmp_path, a=AuthError("Upstox rejected the token (HTTP 401)"))
    engine.run_cycle()
    assert "rejected" in engine.snapshot().message


def test_bad_token_stops_before_any_candle_request(tmp_path):
    engine, client, _ = make(tmp_path)

    def reject(_keys):
        raise AuthError("Upstox rejected the token (HTTP 401)")

    client.quotes = reject
    engine.run_cycle()
    assert client.candle_calls == 0 and "rejected" in engine.snapshot().message


def test_overlapping_scan_is_skipped(tmp_path):
    engine, client, _ = make(tmp_path)
    with engine._scan_lock:
        engine.run_cycle()
    assert client.candle_calls == 0


def test_new_day_clears_signals(tmp_path):
    engine, _, clock = make(tmp_path)
    engine.run_cycle()
    clock.now += timedelta(days=1)
    assert engine.snapshot().rows == ()


def test_missing_token():
    engine = Engine(None, clock=Clock("10:31"))
    engine.run_cycle()
    assert "not configured" in engine.snapshot().message


def test_next_run_aligns_to_boundaries():
    assert next_run(t("10:02")) == t("10:05") + timedelta(seconds=12)
    assert next_run(t("10:05")) == t("10:05") + timedelta(seconds=12)
    assert next_run(t("10:05") + timedelta(seconds=12)) == t("10:10") + timedelta(seconds=12)


def test_rate_limiter_respects_windows():
    now = [0.0]
    limiter = RateLimiter(((1.0, 2), (10.0, 3)), clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    stamps = []
    for _ in range(5):
        limiter.acquire()
        stamps.append(now[0])
    assert stamps == [0, 0, 1, 10, 10]


class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, response):
        self.response, self.urls = response, []

    def get(self, url, **_):
        self.urls.append(url)
        return self.response


def test_token_never_appears_in_errors_or_repr(caplog):
    for status in (401, 400):
        client = UpstoxClient(SECRET, session=FakeSession(FakeResponse(status)))
        with pytest.raises(UpstoxError) as error:
            client.intraday_candles("NSE_EQ|1")
        assert SECRET not in str(error.value) + repr(client) + caplog.text


def test_quotes_parsing_and_key_encoding():
    body = {"status": "success", "data": {"NSE_EQ:AAA": {"instrument_token": "NSE_EQ|1", "last_price": 99, "cp": 100}}}
    assert UpstoxClient("x", session=FakeSession(FakeResponse(200, body))).quotes(["NSE_EQ|1"]) == {"NSE_EQ|1": (99.0, 100.0)}
    session = FakeSession(FakeResponse(200, {"status": "success", "data": {"candles": []}}))
    UpstoxClient("x", session=session).intraday_candles("NSE_EQ|1")
    assert session.urls[0].endswith("/intraday/NSE_EQ%7C1/minutes/5")


def test_parse_candles_and_universe():
    rows = [["2026-12-30T09:20:00+05:30", 1, 2, 1, 2, 0, 0], ["bad"], ["2026-12-30T09:15:00+05:30", 1, 2, 1, 2, 0, 0]]
    assert [c.start for c in parse_candles({"data": {"candles": rows}})] == [t("09:15"), t("09:20")]
    future = {"segment": "NSE_FO", "instrument_type": "FUT", "underlying_type": "EQUITY",
              "underlying_symbol": "AAA", "underlying_key": "NSE_EQ|1"}
    index = dict(future, underlying_type="INDEX", underlying_symbol="NIFTY")
    items = [{"segment": "NSE_EQ", "instrument_key": "NSE_EQ|1"}, future, future, index]
    assert parse_universe(items) == {"AAA": "NSE_EQ|1"}


@pytest.mark.parametrize("raw", ["09:17", "09:00", "11:30", "abc"])
def test_bad_ten_minute_setting_is_rejected(monkeypatch, raw):
    monkeypatch.setenv("TEN_M_START", raw)
    with pytest.raises(ValueError):
        ten_minute_window_start()


def test_dashboard_renders_five_columns(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    import scanner.engine as module

    engine, _, _ = make(tmp_path)
    engine.run_cycle()
    monkeypatch.setattr(module, "get_engine", lambda: engine)
    app = AppTest.from_file(str(Path(__file__).parent.parent / "app.py"), default_timeout=30).run()
    assert not app.exception
    page = "".join(element.proto.body for element in app.get("html"))
    assert page.count("<th>") == 5
    for text in ("<th>Stock</th><th>Direction</th><th>Change %</th><th>45 ORB</th><th>10M</th>",
                 '<td class="up">BULLISH</td><td class="up">+2.00%</td><td>10:15</td><td>10:30</td>',
                 "Bearish signals", "2 / 2", "MARKET"):
        assert text in page
