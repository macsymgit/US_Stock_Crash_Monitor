import numpy as np
import pandas as pd
import pytest

import risk_model as model


@pytest.fixture
def baseline_inputs():
    return {
        "buffett": 180.0,
        "shiller": 35.0,
        "baa10y": 2.13,
        "us_10y": 4.5,
        "us_2y": 4.0,
        "price": 108.0,
        "sma200": 100.0,
        "fear": 60.0,
    }


@pytest.mark.parametrize(
    "score,band,color",
    [
        (0.0, "较低评分", "#187C68"),
        (59.9, "较低评分", "#187C68"),
        (60.0, "风险累积", "#A36B22"),
        (79.9, "风险累积", "#A36B22"),
        (80.0, "高风险", "#BD4C57"),
        (100.0, "高风险", "#BD4C57"),
    ],
)
def test_v2_risk_band_boundaries(score, band, color):
    assert model.risk_band(score) == (band, color)


def test_default_weights_and_model_constants():
    assert model.MODEL_VERSION == "2.0"
    assert model.WARNING_SCORE == 60
    assert model.HIGH_RISK_SCORE == 80
    assert sum(model.DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)
    assert all(round(w * 100) % 5 == 0 for w in model.DEFAULT_WEIGHTS.values())
    assert model.DEFAULT_WEIGHTS["buffett"] + model.DEFAULT_WEIGHTS["shiller"] == pytest.approx(0.25)


def test_monotonic_score_calibration_maps_45_65_to_60_80():
    assert model.calibrate_score(0.0) == pytest.approx(0.0)
    assert model.calibrate_score(45.0) == pytest.approx(60.0)
    assert model.calibrate_score(65.0) == pytest.approx(80.0)
    assert model.calibrate_score(100.0) == pytest.approx(100.0)
    grid = [model.calibrate_score(float(x)) for x in range(101)]
    assert all(a < b for a, b in zip(grid, grid[1:]))


def test_continuous_boundary_smoothness_eliminates_cliffs(baseline_inputs):
    # Legacy v1.4 boundaries used to jump 15-40 pts; continuous piecewise scoring keeps jumps < 1.0 pt.
    boundary_probes = [
        (lambda x: model.score_buffett(x)[0], [100.0, 120.0, 150.0, 180.0, 200.0]),
        (lambda x: model.score_shiller(x)[0], [20.0, 25.0, 30.0, 35.0, 40.0]),
        (lambda x: model.score_credit(x)[0], [1.6, 2.0, 2.5, 3.0]),
        (lambda x: model.score_yield(4.0 + x, 4.0, inverted_within_18m=False)[0], [-0.5, 0.5, 0.75]),
        (lambda x: model.score_technical(100.0 * (1.0 + x / 100.0), 100.0)[0], [-10.0, 5.0, 15.0, 20.0]),
        (lambda x: model.score_sentiment(x)[0], [20.0, 25.0, 60.0, 75.0, 80.0]),
    ]
    for scorer, points in boundary_probes:
        for point in points:
            eps = max(abs(point) * 0.002, 0.005)
            assert abs(scorer(point + eps) - scorer(point - eps)) < 1.0

    # +-1% single-factor perturbation on the composite score stays < 1.0 pt.
    base_score, _ = model.calculate_risk(baseline_inputs, model.DEFAULT_WEIGHTS, yield_inverted_18m=False)
    for key in ("buffett", "shiller", "baa10y", "us_10y", "us_2y", "price", "fear"):
        up = dict(baseline_inputs)
        down = dict(baseline_inputs)
        up[key] = baseline_inputs[key] * 1.01
        down[key] = baseline_inputs[key] * 0.99
        s_up, _ = model.calculate_risk(up, model.DEFAULT_WEIGHTS, yield_inverted_18m=False)
        s_down, _ = model.calculate_risk(down, model.DEFAULT_WEIGHTS, yield_inverted_18m=False)
        assert abs(s_up - base_score) < 1.0
        assert abs(s_down - base_score) < 1.0


@pytest.mark.parametrize("container", [list, np.array, pd.Series])
def test_credit_expanding_percentile_ties_and_containers(container):
    score, disp, status = model.score_credit(2.5, container([2.5] * 30))
    assert score == pytest.approx(100.0 * (0.5**1.2), abs=0.1)
    assert disp == "2.50%"
    assert "全历史50%分位" in status
    assert "(30条)" in status


def test_credit_history_filters_invalid_samples():
    clean = [1.5 + i * 0.05 for i in range(30)]
    dirty = [float("nan"), None, "bad", -1.0, float("inf")] + clean
    assert model.score_credit(2.2, dirty) == model.score_credit(2.2, clean)


def test_credit_baseline_anchors_and_63d_velocity():
    # Without history, BAA10Y routes to the 40-year BAA10Y quantile grid (median ~2.13).
    baa_score, _, baa_status = model.score_credit(2.13, history=None, series="baa10y")
    hy_score, _, hy_status = model.score_credit(2.13, history=None, series="hy_oas")
    assert "40年锚点" in baa_status
    assert "HY锚点" in hy_status
    assert 38.0 <= baa_score <= 48.0
    assert hy_score == 0.0  # 2.13 is below HY OAS 0th percentile (2.50)

    # Widening 63-day velocity increases credit risk; tightening lowers it; NaN is ignored.
    tight, _, _ = model.score_credit(2.13, change_63d=-0.3)
    flat, _, _ = model.score_credit(2.13, change_63d=0.0)
    wide, _, _ = model.score_credit(2.13, change_63d=1.0)
    nan_vel, _, _ = model.score_credit(2.13, change_63d=float("nan"))
    assert tight < flat < wide
    assert nan_vel == baa_score

    for bad in (-0.1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            model.score_credit(bad)


def test_yield_inversion_memory_branches():
    deep, disp_deep, st_deep = model.score_yield(4.0, 4.75)
    assert deep == 88.0 and disp_deep == "-0.75%" and st_deep == "深度倒挂"

    mild, _, st_mild = model.score_yield(4.0, 4.25)
    assert mild == 72.0 and st_mild == "轻度倒挂"

    uninv, _, st_uninv = model.score_yield(4.25, 4.0, inverted_within_18m=True)
    benign, _, st_benign = model.score_yield(4.25, 4.0, inverted_within_18m=False)
    unknown, _, st_unknown = model.score_yield(4.25, 4.0, inverted_within_18m=None)
    assert st_uninv == "倒挂后解挂"
    assert st_benign == "平坦曲线(无倒挂)"
    assert st_unknown == "平坦曲线(历史未知)"
    assert benign < unknown < uninv
    assert uninv == 92.0

    steep, _, st_steep = model.score_yield(5.5, 4.0, inverted_within_18m=True)
    assert steep == 15.0 and st_steep == "正常陡峭"


def test_technical_and_sentiment_two_sided_axes_and_validation():
    overheat, breakdown, dev, status = model.score_technical_axes(122.0, 100.0)
    assert dev == pytest.approx(22.0)
    assert status == "高位过热"
    assert overheat == pytest.approx(88.0)
    assert breakdown == pytest.approx(10.0)

    overheat_dn, breakdown_dn, dev_dn, status_dn = model.score_technical_axes(85.0, 100.0)
    assert dev_dn == pytest.approx(-15.0)
    assert status_dn == "趋势破位"
    assert overheat_dn == pytest.approx(10.0)
    assert breakdown_dn == pytest.approx(90.0)

    for bad in (0, -10, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            model.score_technical(100.0, bad)

    for value, expected_status in [
        (15, "极度恐慌"),
        (35, "恐慌"),
        (50, "中性"),
        (65, "贪婪"),
        (85, "极度贪婪"),
    ]:
        _, disp, st = model.score_sentiment(value)
        assert disp == str(value)
        assert st == expected_status

    greed_hi, fear_lo, _, _ = model.score_sentiment_axes(90)
    greed_lo, fear_hi, _, _ = model.score_sentiment_axes(10)
    assert greed_hi > 90 and fear_lo < 20
    assert fear_hi > 80 and greed_lo < 20

    for bad in (-1, 101, float("nan")):
        with pytest.raises(ValueError):
            model.score_sentiment(bad)


def test_valuation_and_greed_cannot_trigger_stress_floor():
    # Extreme fragility (valuation + greed + overheat), benign stress (tight credit, steep curve).
    overheated_benign = {
        "buffett": 240.0,
        "shiller": 44.0,
        "baa10y": 1.45,
        "credit_change_63d": -0.2,
        "us_10y": 5.2,
        "us_2y": 3.8,
        "yield_inverted_18m": False,
        "price": 128.0,
        "sma200": 100.0,
        "fear": 92.0,
    }
    score, details = model.calculate_risk(overheated_benign, model.DEFAULT_WEIGHTS)
    meta = details["_meta"]
    assert meta["fragility_score"] > 90.0
    assert meta["stress_score"] < 20.0
    assert meta["stress_floor_adjustment"] == 0.0
    assert score < model.HIGH_RISK_SCORE


def test_crisis_stress_triggers_stress_only_floor():
    # Benign valuation, severe credit/yield/breakdown/fear stress (2008 Lehman-like profile).
    crisis = {
        "buffett": 90.0,
        "shiller": 18.0,
        "baa10y": 5.34,
        "credit_change_63d": 1.3,
        "us_10y": 4.25,
        "us_2y": 4.0,
        "yield_inverted_18m": True,
        "price": 80.0,
        "sma200": 100.0,
        "fear": 10.0,
    }
    score, details = model.calculate_risk(crisis, model.DEFAULT_WEIGHTS)
    meta = details["_meta"]
    assert meta["fragility_score"] < 30.0
    assert meta["stress_score"] > 85.0
    assert meta["stress_floor"] == pytest.approx(round(0.90 * meta["stress_score"], 1), abs=0.1)
    assert meta["stress_floor_adjustment"] > 0.0
    assert score >= model.HIGH_RISK_SCORE


def test_damped_missing_credit_disables_floor_and_reports_core_missing(baseline_inputs):
    missing_credit = dict(baseline_inputs)
    missing_credit["baa10y"] = None
    missing_credit["us_10y"] = 3.5
    missing_credit["us_2y"] = 4.5  # Deeply inverted (-1.0%)
    missing_credit["price"] = 85.0  # -15% breakdown
    missing_credit["fear"] = 10.0  # Extreme fear

    score, details = model.calculate_risk(missing_credit, model.DEFAULT_WEIGHTS)
    meta = details["_meta"]
    assert score is not None
    assert details["credit"][0] is None
    assert meta["missing_factors"] == ["credit"]
    assert meta["core_missing"] == ["credit"]
    assert meta["coverage"] == pytest.approx(0.75)
    assert meta["stress_floor"] == 0.0
    assert meta["stress_floor_adjustment"] == 0.0
    assert meta["missing_anchor_adjustment"] > 0.0

    # Damped stress score must be strictly lower than naive undamped average of observed stress signals.
    yield_s = details["yield"][0]
    _, tech_breakdown, _, _ = model.score_technical_axes(85.0, 100.0)
    _, fear_stress, _, _ = model.score_sentiment_axes(10.0)
    undamped_stress = (0.20 * yield_s + 0.10 * tech_breakdown + 0.05 * fear_stress) / 0.35
    assert meta["stress_score"] < undamped_stress
    assert meta["stress_score"] > model.NEUTRAL_PRIOR


def test_contribution_arithmetic_invariant_and_legacy_hy_oas(baseline_inputs):
    cases = [
        (baseline_inputs, model.DEFAULT_WEIGHTS, {}),
        (baseline_inputs, dict.fromkeys(model.FACTOR_META, 0), {}),
        ({**baseline_inputs, "baa10y": None}, model.DEFAULT_WEIGHTS, {}),
        (
            {
                "buffett": 90.0,
                "shiller": 18.0,
                "baa10y": 5.34,
                "us_10y": 4.25,
                "us_2y": 4.0,
                "price": 80.0,
                "sma200": 100.0,
                "fear": 10.0,
            },
            model.DEFAULT_WEIGHTS,
            {"credit_change_63d": 1.2, "yield_inverted_18m": True},
        ),
        (
            {k: v for k, v in baseline_inputs.items() if k != "baa10y"} | {"hy_oas": 5.5},
            model.DEFAULT_WEIGHTS,
            {},
        ),
    ]
    for inp, w, kwargs in cases:
        score, details = model.calculate_risk(inp, w, **kwargs)
        meta = details["_meta"]
        reconstructed_raw = (
            sum(meta["contributions"].values())
            + meta["missing_anchor_adjustment"]
            + meta["stress_floor_adjustment"]
            - meta["cap_adjustment"]
        )
        assert reconstructed_raw == pytest.approx(meta["raw_score"], abs=0.1)
        assert reconstructed_raw + meta["calibration_adjustment"] == pytest.approx(score, abs=0.1)

    # Legacy hy_oas input routes to HY OAS anchor cleanly.
    legacy = {k: v for k, v in baseline_inputs.items() if k != "baa10y"} | {"hy_oas": 5.7}
    _, legacy_details = model.calculate_risk(legacy, model.DEFAULT_WEIGHTS)
    assert legacy_details["_meta"]["credit_series"] == "hy_oas"
    assert "HY锚点" in legacy_details["credit"][2]


def test_disabled_factors_empty_inputs_and_invalid_weights(baseline_inputs):
    score, details = model.calculate_risk(baseline_inputs, {"buffett": 1.0})
    meta = details["_meta"]
    assert meta["raw_score"] == details["buffett"][0]
    assert score == pytest.approx(round(model.calibrate_score(details["buffett"][0]), 1), abs=0.1)
    assert meta["fragility_score"] == details["buffett"][0]
    assert meta["stress_score"] is None
    assert meta["stress_floor"] == 0.0

    empty_score, empty_details = model.calculate_risk({}, model.DEFAULT_WEIGHTS)
    assert empty_score is None
    assert empty_details["_meta"]["coverage"] == 0.0
    assert empty_details["_meta"]["core_missing"] == ["credit"]

    for invalid in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            model.calculate_risk(baseline_inputs, {"credit": invalid})


def test_historical_scenarios_v2_fields_and_ordering():
    results = {}
    for name, scenario in model.HISTORICAL_SCENARIOS.items():
        assert "baa10y" in scenario
        assert "credit_change_63d" in scenario
        assert "yield_inverted_18m" in scenario
        score, details = model.calculate_risk(scenario, model.DEFAULT_WEIGHTS)
        assert score is not None
        assert 60.0 <= score <= 95.0
        results[name] = (score, details["_meta"])

    s2000 = results["2000 互联网泡沫 (情景)"]
    s2008 = results["2008 次贷危机 (情景)"]
    s2022 = results["2022 加息熊市 (情景)"]
    assert s2000[1]["stress_score"] > s2022[1]["stress_score"]
    assert s2008[1]["stress_score"] > s2022[1]["stress_score"]
