import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import data_fetcher
import risk_history
import risk_model

APP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture
def sources(monkeypatch, tmp_path):
    st.cache_data.clear()
    today = datetime.now(timezone.utc).date().isoformat()
    frame, price, sma, _ = data_fetcher.generate_mock_market()
    market = {
        "ok": True,
        "df": frame,
        "price": price,
        "sma200": sma,
        "is_mock": False,
        "source": "fixture",
        "as_of": today,
    }
    macro = {
        key: {"ok": True, "value": value, "source": "fixture", "as_of": today}
        for key, value in {
            "buffett": 180.0,
            "shiller": 35.0,
            "credit": 2.15,
            "us2y": 4.0,
            "us10y": 4.5,
            "fear_greed": 45,
        }.items()
    }
    macro["credit"]["history"] = [1.5 + i * 0.05 for i in range(30)]
    macro["credit"]["change_63d"] = 0.05
    macro["credit"]["series"] = "baa10y"
    macro["yield_history"] = {
        "ok": True,
        "inverted_within_18m": False,
        "last_inverted_date": "2024-08-22",
        "as_of": today,
        "source": "FRED T10Y2Y (近18个月)",
        "is_fallback": False,
    }
    fetch_market = Mock(side_effect=lambda *args: copy.deepcopy(market))
    fetch_macro = Mock(side_effect=lambda *args: copy.deepcopy(macro))
    monkeypatch.setattr(data_fetcher, "fetch_market_data", fetch_market)
    monkeypatch.setattr(data_fetcher, "fetch_macro_data", fetch_macro)
    monkeypatch.setattr(risk_history, "HISTORY_FILE", tmp_path / "history.csv")
    record = Mock(wraps=risk_history.record_risk_score)
    monkeypatch.setattr(risk_history, "record_risk_score", record)
    yield market, macro, fetch_market, fetch_macro, record
    st.cache_data.clear()


def run_app():
    app = AppTest.from_file(str(APP), default_timeout=15).run()
    assert not app.exception
    return app


def test_voo_dashboard_rerun_reuses_both_caches_and_shows_v2_axes(sources):
    market_data, _, market, macro, record = sources
    app = run_app()
    assert len(app.get("plotly_chart")) == 2
    assert record.call_args.kwargs["observation_date"] == market_data["as_of"]
    assert not app.sidebar.selectbox
    assert not any("QQQ" in item.value for item in app.title)
    captions = [item.value for item in app.caption]
    assert any("脆弱度（过热）" in text and "危机压力" in text for text in captions)
    assert any("18个月倒挂记忆" in text for text in captions)
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert "当前 · 40年基线锚点" in charts[1]["data"][0]["y"]
    app.run()
    assert not app.exception
    assert macro.call_count == 1
    assert market.call_count == 1
    assert market.call_args.args[0] == "VOO"


def test_missing_credit_warns_core_missing_and_is_not_saved(sources):
    _, macro, _, _, record = sources
    macro["credit"] = {"ok": False, "value": None, "as_of": None, "error": "offline"}
    app = run_app()
    record.assert_not_called()
    warnings = [item.value for item in app.warning]
    assert any("指标不完整" in text for text in warnings)
    assert any("核心压力因子缺失" in text and "信用利差 (BAA10Y)" in text and "35" in text for text in warnings)
    table = app.dataframe[0].value
    assert table.loc[table["因子"] == "信用利差 (BAA10Y)", "读数"].item() == "—"
    app.checkbox(key="ov_credit").check().run()
    assert not app.exception
    record.assert_not_called()
    assert any("手动情景评分" in item.value for item in app.info)


def test_manual_override_does_not_overwrite_automatic_history(sources):
    *_, record = sources
    app = run_app()
    record.reset_mock()
    app.checkbox(key="ov_shiller").check().run()
    assert not app.exception
    record.assert_not_called()


def test_macro_toggle_off_sends_no_macro_requests(sources):
    _, _, _, macro, record = sources
    app = run_app()
    st.cache_data.clear()
    macro.reset_mock()
    record.reset_mock()
    app.toggle[0].set_value(False).run()
    assert not app.exception
    macro.assert_not_called()
    record.assert_not_called()
    assert any("20%" in item.value for item in app.warning)


def test_all_zero_weights_show_v2_default_contributions(sources):
    app = run_app()
    for slider in app.slider:
        slider.set_value(0)
    app.run()
    assert not app.exception
    assert any("默认权重" in item.value for item in app.info)
    table = app.dataframe[0].value
    assert table.loc[table["因子"] == "巴菲特指标", "生效权重"].item() == "10%"
    assert table.loc[table["因子"] == "趋势与乖离", "生效权重"].item() == "20%"
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert sum(charts[1]["data"][0]["x"]) > 0


def test_total_network_failure_still_displays_demo_chart(sources):
    market, macro, _, _, record = sources
    market["ok"] = False
    market["is_mock"] = True
    market["as_of"] = None
    for key in list(macro):
        macro[key] = {"ok": False, "value": None, "as_of": None, "error": "offline"}
    app = run_app()
    record.assert_not_called()
    assert len(app.get("plotly_chart")) == 1
    assert any("暂无可用" in item.value for item in app.info)


def test_automatic_recovery_uses_new_value_without_stuck_override(sources):
    market, macro, _, _, record = sources
    macro["credit"] = {"ok": False, "value": None, "as_of": None, "error": "offline"}
    app = run_app()
    assert not app.checkbox(key="ov_credit").value
    macro["credit"] = {
        "ok": True,
        "value": 2.2,
        "source": "recovered",
        "as_of": market["as_of"],
    }
    st.cache_data.clear()
    app.run()
    assert not app.exception
    assert not app.checkbox(key="ov_credit").value
    record.assert_called_once()


def test_history_failure_is_reported_without_breaking_dashboard(sources):
    *_, record = sources
    record.side_effect = OSError("disk unavailable")
    app = run_app()
    assert any("保存失败" in item.value for item in app.warning)
    assert len(app.get("plotly_chart")) == 2


def test_light_charts_and_source_navigation(sources):
    market, _, _, _, _ = sources
    app = run_app()
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert all(chart["layout"]["font"]["color"] == "#192D3E" for chart in charts)
    assert all(chart["layout"]["paper_bgcolor"] == "rgba(0,0,0,0)" for chart in charts)
    app.sidebar.radio[0].set_value("数据来源").run()
    assert not app.exception
    table = app.dataframe[0].value
    assert len(table) == 7
    assert table.iloc[0]["指标"] == "VOO行情"
    assert table.iloc[0]["观测时间"] == market["as_of"]


def test_factor_navigation_preserves_missing_readings(sources):
    _, macro, _, _, _ = sources
    macro["credit"] = {"ok": False, "value": None, "as_of": None, "error": "offline"}
    app = run_app()
    app.sidebar.radio[0].set_value("因子拆解").run()
    assert not app.exception
    table = app.dataframe[0].value
    assert len(table) == 6
    assert table.loc[table["因子"] == "信用利差 (BAA10Y)", "读数"].item() == "—"


def test_trend_chart_draws_v2_45_and_65_reference_lines(sources):
    profile = risk_history.scoring_profile(risk_model.DEFAULT_WEIGHTS, "baa10y_expanding")
    risk_history.record_risk_score("VOO", 42.0, observation_date="2026-10-07", profile=profile)
    risk_history.record_risk_score("VOO", 51.5, observation_date="2026-10-08", profile=profile)
    app = run_app()
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert len(charts) == 3
    trend_chart = charts[1]
    hlines = {shape["y0"] for shape in trend_chart["layout"]["shapes"] if shape["y0"] == shape["y1"]}
    assert hlines == {45, 65}


def test_crisis_stress_displays_stress_floor_info(sources):
    market, macro, _, _, _ = sources
    market["price"] = 400.0
    market["sma200"] = 500.0
    macro["buffett"]["value"] = 90.0
    macro["shiller"]["value"] = 18.0
    macro["credit"]["value"] = 5.34
    macro["credit"]["history"] = None
    macro["credit"]["change_63d"] = 1.3
    macro["us10y"]["value"] = 4.25
    macro["us2y"]["value"] = 4.0
    macro["fear_greed"]["value"] = 10
    macro["yield_history"]["inverted_within_18m"] = True
    app = run_app()
    assert any("危机压力托底" in item.value and "估值与情绪不触发托底" in item.value for item in app.info)


def test_staleness_fallback_and_hy_oas_reference_display(sources):
    market, macro, _, _, record = sources
    macro["shiller"]["as_of"] = "2020-01-01"
    macro["buffett"]["is_fallback"] = True
    macro["buffett"]["source"] = "Wilshire 5000 / FRED GDP (2026-07-01)"
    macro["hy_oas_ref"] = {
        "ok": True,
        "value": 3.85,
        "as_of": market["as_of"],
        "source": f"{market['as_of']} (FRED) (仅供参考，不参与评分)",
        "reference_only": True,
    }
    app = run_app()
    record.assert_called_once()
    assert any("超期" in item.value for item in app.warning)

    app.sidebar.radio[0].set_value("数据来源").run()
    assert not app.exception
    table = app.dataframe[0].value
    shiller_row = table.loc[table["指标"] == "席勒市盈率"].iloc[0]
    buffett_row = table.loc[table["指标"] == "巴菲特指标"].iloc[0]
    assert "超期" in shiller_row["状态"]
    assert "备用" in buffett_row["状态"]
    captions = [item.value for item in app.caption]
    assert any("3年 HY OAS" in text and "3.85%" in text and "不参与评分" in text for text in captions)
    assert any("美债10Y-2Y倒挂记忆" in text for text in captions)
