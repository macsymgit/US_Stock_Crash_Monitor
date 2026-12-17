from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import ssl
from threading import Barrier
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd
import pytest

import data_fetcher as fetcher


def fail(*args, **kwargs):
    raise ValueError("offline")


def test_10y_fallback_runs_when_2y_succeeds(monkeypatch):
    monkeypatch.setattr(fetcher, "get_yf_us10y", fail)
    monkeypatch.setattr(fetcher, "get_cnbc_us2y", lambda: (4, "CNBC US2Y"))
    monkeypatch.setattr(fetcher, "get_cnbc_yield", fail)
    backup = Mock(return_value=(3.9, 4.3, 0.4, "2026-12-10 (东方财富)"))
    monkeypatch.setattr(fetcher, "get_eastmoney_treasury", backup)
    result = fetcher._fetch_treasury(None)
    assert result["us10y"]["value"] == 4.3
    assert result["us10y"]["as_of"] == "2026-12-10"
    assert result["us2y"]["value"] == 4
    assert result["us2y"]["as_of"] is not None
    assert result["yield_history"]["ok"] and result["yield_history"]["is_fallback"]
    backup.assert_called_once()


def test_treasury_failure_returns_missing_not_demo_yield(monkeypatch):
    for name in (
        "get_yf_us10y",
        "get_cnbc_us2y",
        "get_cnbc_yield",
        "get_eastmoney_treasury",
        "get_fred_dgs",
        "get_fred_t10y2y_memory",
    ):
        monkeypatch.setattr(fetcher, name, fail)
    result = fetcher._fetch_treasury("key")
    for key in ("us10y", "us2y"):
        assert result[key]["value"] is None
        assert not result[key]["ok"]
        assert result[key]["as_of"] is None
    assert result["yield_history"]["ok"] and result["yield_history"]["is_fallback"]


def test_fred_dgs_backup_extracts_per_tenor_as_of(monkeypatch):
    for name in ("get_yf_us10y", "get_cnbc_us2y", "get_cnbc_yield", "get_eastmoney_treasury"):
        monkeypatch.setattr(fetcher, name, fail)
    monkeypatch.setattr(
        fetcher,
        "get_fred_dgs",
        lambda key: (4.1, 4.4, "2Y 2026-12-11 / 10Y 2026-12-12 (FRED)"),
    )
    monkeypatch.setattr(
        fetcher,
        "get_fred_t10y2y_memory",
        lambda key: {
            "ok": True,
            "inverted_within_18m": True,
            "last_inverted_date": "2026-06-01",
            "as_of": "2026-12-12",
            "source": "FRED T10Y2Y (近18个月)",
            "is_fallback": False,
        },
    )
    result = fetcher._fetch_treasury("key")
    assert result["us2y"]["as_of"] == "2026-12-11"
    assert result["us10y"]["as_of"] == "2026-12-12"
    assert result["yield_history"]["inverted_within_18m"] is True
    assert not result["yield_history"]["is_fallback"]


def test_fred_baa10y_fetches_expanding_history_and_63d_change(monkeypatch):
    dates = pd.bdate_range("2026-08-01", periods=70)
    observations = [
        {"date": d.date().isoformat(), "value": f"{2.0 + i * 0.01:.2f}"}
        for i, d in enumerate(dates)
    ]
    observations.append({"date": "2026-12-15", "value": "."})
    request = Mock(return_value=json.dumps({"observations": observations}).encode())
    monkeypatch.setattr(fetcher, "_http_get", request)

    current, history, change_63d, as_of, source = fetcher.get_fred_baa10y("secret_key")
    params = parse_qs(urlsplit(request.call_args.args[0]).query)
    assert params["series_id"] == ["BAA10Y"]
    assert params["observation_start"] == ["1986-01-01"]
    assert "limit" not in params
    assert current == pytest.approx(2.69)
    assert len(history) == 70
    assert change_63d == pytest.approx(0.63)
    assert as_of == dates[-1].date().isoformat()
    assert "FRED BAA10Y" in source


def test_fetch_credit_primary_baa10y_and_optional_hy_reference(monkeypatch):
    no_key = fetcher._fetch_credit(None)
    assert not no_key["credit"]["ok"]
    assert no_key["credit"]["as_of"] is None

    monkeypatch.setattr(
        fetcher,
        "get_fred_baa10y",
        lambda key: (2.15, [2.0] * 30, 0.15, "2026-12-11", "2026-12-11 (FRED BAA10Y)"),
    )
    monkeypatch.setattr(
        fetcher,
        "get_fred_hy_spread",
        lambda key, hist_years=3: (3.25, [3.25], "2026-12-11 (FRED)"),
    )
    res = fetcher._fetch_credit("key")
    assert res["credit"]["ok"]
    assert res["credit"]["value"] == 2.15
    assert res["credit"]["change_63d"] == 0.15
    assert res["credit"]["series"] == "baa10y"
    assert res["credit"]["as_of"] == "2026-12-11"
    assert res["hy_oas_ref"]["ok"]
    assert res["hy_oas_ref"]["reference_only"] is True
    assert res["hy_oas_ref"]["as_of"] == "2026-12-11"


def test_buffett_falls_back_to_w5000_gdp_when_gurufocus_403s(monkeypatch):
    monkeypatch.setattr(fetcher, "get_buffett_indicator", fail)
    monkeypatch.setattr(fetcher, "_get_yf_latest_close", lambda sym: (66000.0, "2026-12-14"))
    monkeypatch.setattr(fetcher, "get_fred_gdp", lambda key: (30.0, "2026-07-01 (FRED)"))

    result = fetcher._fetch_buffett("key")
    assert result["buffett"]["ok"]
    assert result["buffett"]["value"] == pytest.approx(220.0)
    assert result["buffett"]["is_fallback"] is True
    assert result["buffett"]["as_of"] == "2026-07-01"
    assert "Wilshire 5000 / FRED GDP" in result["buffett"]["source"]
    assert "buffett_proxy" not in result


def test_fred_proxy_is_used_only_when_w5000_also_fails(monkeypatch):
    monkeypatch.setattr(fetcher, "get_buffett_indicator", fail)
    monkeypatch.setattr(fetcher, "get_buffett_w5000_gdp", fail)
    monkeypatch.setattr(fetcher, "get_fred_gdp", lambda *args: (30, "2026-04-01 (FRED)"))
    monkeypatch.setattr(fetcher, "get_fred_market_cap", lambda *args: (75, "2026-04-01 (FRED)"))
    result = fetcher._fetch_buffett("key")
    assert not result["buffett"]["ok"] and result["buffett"]["value"] is None
    assert result["buffett_proxy"]["value"] == 250
    assert result["buffett_proxy"]["as_of"] == "2026-04-01"


def test_fred_proxy_rejects_mismatched_quarters(monkeypatch):
    monkeypatch.setattr(fetcher, "get_buffett_indicator", fail)
    monkeypatch.setattr(fetcher, "get_buffett_w5000_gdp", fail)
    monkeypatch.setattr(fetcher, "get_fred_gdp", lambda *args: (30, "2026-04-01 (FRED)"))
    monkeypatch.setattr(fetcher, "get_fred_market_cap", lambda *args: (75, "2026-01-01 (FRED)"))
    assert "buffett_proxy" not in fetcher._fetch_buffett("key")


def test_shiller_falls_back_to_baseline_scaled_when_multpl_fails(monkeypatch):
    monkeypatch.setattr(fetcher, "get_shiller_pe", fail)
    monkeypatch.setattr(fetcher, "get_gurufocus_shiller_pe", fail)
    monkeypatch.setattr(fetcher, "_get_yf_latest_close", lambda sym: (6072.077, "2026-12-14"))
    result = fetcher._fetch_shiller()
    assert result["shiller"]["ok"]
    assert result["shiller"]["is_fallback"] is True
    assert result["shiller"]["as_of"] == "2024-09-01"
    # Baseline CAPE 35.23 * (6072.077 / 5520.07) = 38.753 -> 38.75
    assert result["shiller"]["value"] == pytest.approx(38.75, abs=0.02)
    assert "Shiller基线价格估算" in result["shiller"]["source"]


def test_fred_t10y2y_memory_detects_trailing_18m_inversion(monkeypatch):
    dates = pd.bdate_range("2025-01-01", periods=400)
    # Inverted only in the first 10 rows (outside trailing 378 days) -> False
    obs_old = [
        {"date": d.date().isoformat(), "value": "-0.30" if i < 10 else "0.25"}
        for i, d in enumerate(dates)
    ]
    monkeypatch.setattr(
        fetcher, "_http_get", lambda *a, **kw: json.dumps({"observations": obs_old}).encode()
    )
    mem_old = fetcher.get_fred_t10y2y_memory("key")
    assert mem_old["ok"] and mem_old["inverted_within_18m"] is False
    assert mem_old["last_inverted_date"] == dates[9].date().isoformat()
    assert mem_old["as_of"] == dates[-1].date().isoformat()

    # Inverted inside trailing 378 days -> True
    obs_recent = [
        {"date": d.date().isoformat(), "value": "-0.25" if i == 300 else "0.25"}
        for i, d in enumerate(dates)
    ]
    monkeypatch.setattr(
        fetcher, "_http_get", lambda *a, **kw: json.dumps({"observations": obs_recent}).encode()
    )
    mem_recent = fetcher.get_fred_t10y2y_memory("key")
    assert mem_recent["ok"] and mem_recent["inverted_within_18m"] is True
    assert mem_recent["last_inverted_date"] == dates[300].date().isoformat()


def test_check_staleness_and_thresholds():
    today = date(2026, 12, 15)
    assert fetcher.STALENESS_DAYS["credit"] == 7
    assert fetcher.STALENESS_DAYS["shiller"] == 65
    assert fetcher.STALENESS_DAYS["buffett"] == 180

    assert fetcher.check_staleness({"as_of": "2026-12-10"}, 7, today=today) == (False, 5)
    assert fetcher.check_staleness({"as_of": "2026-12-01"}, 7, today=today) == (True, 14)
    assert fetcher.check_staleness(
        {"as_of": "2026-12-14T15:30:00+00:00"}, 7, today=today
    ) == (False, 1)
    assert fetcher.check_staleness({"as_of": None}, 7, today=today) == (False, None)


def test_disabled_macro_fetch_does_not_request_sources(monkeypatch):
    macro = Mock(side_effect=AssertionError("must not fetch macro"))
    monkeypatch.setattr(fetcher, "fetch_macro_data", macro)
    monkeypatch.setattr(fetcher, "fetch_market_data", lambda *args: {"ok": True})
    assert fetcher.fetch_all(include_macro=False) == {"market": {"ok": True}}
    macro.assert_not_called()


def test_proxy_context_is_isolated_and_can_be_cleared():
    barrier = Barrier(2)

    def task(proxy):
        fetcher.set_proxy(proxy)
        barrier.wait(timeout=5)
        current = fetcher._PROXY.get()
        fetcher.set_proxy(None)
        return current, fetcher._PROXY.get()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(task, ["http://127.0.0.1:7890", "http://127.0.0.1:7891"]))
    assert results == [("http://127.0.0.1:7890", None), ("http://127.0.0.1:7891", None)]
    assert fetcher._SSL_CTX.verify_mode == ssl.CERT_REQUIRED
    assert fetcher._SSL_CTX.check_hostname


def test_macro_jobs_receive_their_proxy_context(monkeypatch):
    barrier = Barrier(5)

    def job(*args):
        barrier.wait(timeout=5)
        return {str(__import__("threading").get_ident()): {"proxy": fetcher._PROXY.get()}}

    for name in (
        "_fetch_treasury",
        "_fetch_buffett",
        "_fetch_credit",
        "_fetch_shiller",
        "_fetch_sentiment",
    ):
        monkeypatch.setattr(fetcher, name, job)
    results = fetcher.fetch_macro_data(proxy="http://127.0.0.1:7890")
    values = [item["proxy"] for item in results.values() if isinstance(item, dict)]
    assert values == ["http://127.0.0.1:7890"] * 5


def test_mock_candles_are_consistent_and_reproducible():
    frame, price, sma, _ = fetcher.generate_mock_market()
    pd.testing.assert_frame_equal(frame, fetcher.generate_mock_market()[0])
    assert (frame["High"] >= frame[["Open", "Close"]].max(axis=1)).all()
    assert (frame["Low"] <= frame[["Open", "Close"]].min(axis=1)).all()
    assert (frame["Volume"] > 0).all()
    assert price > 0 and sma > 0


def test_short_yahoo_history_falls_back(monkeypatch):
    import yfinance as yf

    frame = fetcher.generate_mock_market()[0].tail(100)
    monkeypatch.setattr(yf, "Ticker", lambda *args: Mock(history=Mock(return_value=frame)))
    monkeypatch.setattr(yf, "set_config", Mock())
    with pytest.raises(ValueError, match="200"):
        fetcher.get_market_data_yf()
    assert fetcher.fetch_market_data()["is_mock"]


def test_yahoo_proxy_is_reset_and_nonfinite_rows_removed(monkeypatch):
    import yfinance as yf

    frame = fetcher.generate_mock_market()[0]
    frame.loc[frame.index[-1], "Close"] = np.inf
    ticker = Mock(history=Mock(return_value=frame))
    monkeypatch.setattr(yf, "Ticker", Mock(return_value=ticker))
    config = Mock()
    monkeypatch.setattr(yf, "set_config", config)
    item = fetcher.fetch_market_data(proxy=None)
    assert item["ok"] and len(item["df"]) == 499
    config.assert_called_with(proxy=None)


def test_fred_credit_uses_latest_valid_observation_date(monkeypatch):
    data = {
        "observations": [
            {"date": "2026-10-09", "value": "."},
            {"date": "2026-10-08", "value": "3.2"},
        ]
    }
    monkeypatch.setattr(fetcher, "_http_get", lambda *a, **kw: json.dumps(data).encode())
    current, history, source = fetcher.get_fred_hy_spread("key")
    assert current == 3.2 and history == [3.2]
    assert source == "2026-10-08 (FRED)"


def test_fred_query_encodes_key_and_errors_hide_secrets(monkeypatch):
    request = Mock(return_value=b'{"observations": [{"date": "2026-07-01", "value": "30"}]}')
    monkeypatch.setattr(fetcher, "_http_get", request)
    fetcher._fred_latest("GDP", "a&b")
    assert parse_qs(urlsplit(request.call_args.args[0]).query)["api_key"] == ["a&b"]
    message = fetcher._safe_error(
        "https://fred.test?api_key=secret&other=1 http://name:pwd@localhost:7890"
    )
    assert "secret" not in message and "pwd" not in message


def test_unrelated_percentages_do_not_become_buffett_indicator(monkeypatch):
    monkeypatch.setattr(
        fetcher, "_http_get", lambda *a, **kw: b"<h1>Stock returns</h1><td>125.5%</td>"
    )
    with pytest.raises(ValueError):
        fetcher.get_buffett_indicator()


def test_html_values_with_tags_are_parsed(monkeypatch):
    monkeypatch.setattr(
        fetcher,
        "_http_get",
        lambda *a, **kw: b"Current<span>\nShiller PE Ratio</span>: <b>40.2</b>",
    )
    assert fetcher.get_shiller_pe()[0] == 40.2
    monkeypatch.setattr(
        fetcher, "_http_get", lambda *a, **kw: b"Total Market Cap is <b>232.90%</b> of GDP"
    )
    assert fetcher.get_buffett_indicator()[0] == 232.9


def test_shiller_falls_back_to_gurufocus(monkeypatch):
    def fake_get(url, **kw):
        if "multpl" in url:
            raise TimeoutError("timed out")
        assert kw["impersonate"] == "chrome"
        return b"Shiller PE: How to Know ... Shiller PE: <b>36.9</b> ( -1.21%)"

    monkeypatch.setattr(fetcher, "_http_get", fake_get)
    result = fetcher._fetch_shiller()["shiller"]
    assert result["ok"] and result["value"] == 36.9 and result["source"] == "gurufocus.com"

    monkeypatch.setattr(fetcher, "get_gurufocus_shiller_pe", fail)
    monkeypatch.setattr(fetcher, "get_shiller_baseline_scaled", fail)
    result = fetcher._fetch_shiller()["shiller"]
    assert not result["ok"] and "timed out" in result["error"]


def test_buffett_fetch_uses_browser_fingerprint(monkeypatch):
    request = Mock(return_value=b"Total Market Cap is 232.9% of GDP")
    monkeypatch.setattr(fetcher, "_http_get", request)
    fetcher.get_buffett_indicator()
    assert request.call_args.kwargs["impersonate"] == "chrome"


def test_eastmoney_fetches_only_recent_valid_data(monkeypatch):
    rows = [
        {"SOLAR_DATE": "2026-10-09", "EMG00001306": None, "EMG00001310": None},
        {"SOLAR_DATE": "2026-10-08", "EMG00001306": "4.1", "EMG00001310": "4.5"},
    ]
    request = Mock(return_value=json.dumps({"result": {"data": rows}}).encode())
    monkeypatch.setattr(fetcher, "_http_get", request)
    v2, v10, _, source = fetcher.get_eastmoney_treasury()
    assert (v2, v10) == (4.1, 4.5) and "2026-10-08" in source
    assert parse_qs(urlsplit(request.call_args.args[0]).query)["ps"] == ["20"]
