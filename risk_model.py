# -*- coding: utf-8 -*-
"""六因子双轴规则风险模型 v2.0。

将六个因子拆分为“结构脆弱度 (Fragility)”与“当期压力 (Stress)”双轴：
- 脆弱度：巴菲特指标、席勒 CAPE、趋势过热半轴、情绪贪婪半轴；
- 压力：BAA10Y 信用利差（含 63 日扩阔速度）、美债 10Y-2Y（含 18 个月倒挂记忆）、趋势破位半轴、情绪恐慌半轴。

连续分段线性评分消除阈值悬崖；仅当压力轴有效且核心信用因子在场时触发压力托底；
缺失因子按 50% 阻尼向中性先验收敛，避免单一剩余因子被错误放大。
模型评分不是崩盘概率。
"""

from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path

MODEL_VERSION = "2.0"
WARNING_SCORE = 60
HIGH_RISK_SCORE = 80
RAW_WARNING_SCORE = 45.0
RAW_HIGH_RISK_SCORE = 65.0
NEUTRAL_PRIOR = 35.0
BASELINE_FILE = Path(__file__).with_name("baseline_history.json")
CORE_FACTORS = ("credit",)

# ------------------------------------------------------------------
# 因子元数据: key -> 中文名、输入键、所属轴
# ------------------------------------------------------------------
FACTOR_META = {
    "buffett": {"name": "巴菲特指标", "inputs": ("buffett",), "axis": "fragility"},
    "shiller": {"name": "席勒市盈率", "inputs": ("shiller",), "axis": "fragility"},
    "credit": {"name": "信用利差 (BAA10Y)", "inputs": ("baa10y",), "axis": "stress"},
    "yield": {"name": "美债利差", "inputs": ("us_10y", "us_2y"), "axis": "stress"},
    "technical": {"name": "趋势与乖离", "inputs": ("price", "sma200"), "axis": "both"},
    "sentiment": {"name": "恐慌贪婪", "inputs": ("fear",), "axis": "both"},
}

# 默认权重 (6因子, 均为5%倍数以适配UI滑块; 估值合计25%, 脆弱度40% / 压力60%)
DEFAULT_WEIGHTS = {
    "buffett": 0.10,
    "shiller": 0.15,
    "credit": 0.25,
    "yield": 0.20,
    "technical": 0.20,
    "sentiment": 0.10,
}


def _finite(value, name, minimum=None, maximum=None):
    """拒绝 NaN/无穷值和非法区间，避免坏数据变成低风险分。"""
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} 必须为有限数值")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 不得小于 {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} 不得大于 {maximum}")
    return value


def _piecewise(value, xp, fp):
    """连续分段线性插值，端点外钳制，消除硬阈值跳变。"""
    if value <= xp[0]:
        return float(fp[0])
    if value >= xp[-1]:
        return float(fp[-1])
    for idx in range(len(xp) - 1):
        x0, x1 = xp[idx], xp[idx + 1]
        if value <= x1:
            if x1 == x0:
                return float(fp[idx + 1])
            ratio = (value - x0) / (x1 - x0)
            return float(fp[idx] + ratio * (fp[idx + 1] - fp[idx]))
    return float(fp[-1])


@lru_cache(maxsize=8)
def _load_baseline_cached(resolved_path: str) -> dict:
    return json.loads(Path(resolved_path).read_text(encoding="utf-8"))


def load_baseline(path=None) -> dict:
    """加载仓库内置历史基线文件 baseline_history.json。"""
    target = Path(path) if path is not None else BASELINE_FILE
    return _load_baseline_cached(str(target.resolve()))


def percentile_from_quantiles(value, quantiles_0_to_100) -> float:
    """基于 101 点 (0%..100%) 分位网格做连续分段线性分位反查。"""
    v = _finite(value, "分位数值")
    grid = [_finite(x, "基线分位") for x in quantiles_0_to_100]
    n = len(grid)
    if n < 2:
        raise ValueError("基线分位网格至少需要 2 个点")
    if v < grid[0]:
        return 0.0
    if v > grid[-1]:
        return 1.0

    # 处理平顶/并列分位，采用中位秩保持单调平滑。
    matches = [idx for idx, q in enumerate(grid) if q == v]
    if matches:
        return (matches[0] + matches[-1]) / (2.0 * (n - 1))

    for idx in range(n - 1):
        lo, hi = grid[idx], grid[idx + 1]
        if lo < v < hi:
            frac = (v - lo) / (hi - lo)
            return (idx + frac) / (n - 1)
    return 1.0


def normalize_weights(weights):
    values = {k: _finite(weights.get(k, 0), f"{k} 权重", 0) for k in FACTOR_META}
    total = sum(values.values())
    if total == 0:
        return dict(DEFAULT_WEIGHTS)
    return {k: v / total for k, v in values.items()}


def build_factor_inputs(readings, market):
    """把各指标读数映射为评分输入；演示行情不参与技术评分。app与notifier共用。"""
    is_mock = market.get("is_mock", True)
    return {
        "buffett": readings.get("buffett"),
        "shiller": readings.get("shiller"),
        "baa10y": readings.get("credit"),
        "us_10y": readings.get("us10y"),
        "us_2y": readings.get("us2y"),
        "price": None if is_mock else market.get("price"),
        "sma200": None if is_mock else market.get("sma200"),
        "fear": readings.get("fear_greed"),
    }


def history_context(data, manual_sources=()):
    """calculate_risk 所需的历史上下文；手动校准的指标不使用自动历史。app与notifier共用。"""
    credit = {} if "credit" in manual_sources else data.get("credit", {})
    manual_yield = "us10y" in manual_sources or "us2y" in manual_sources
    return {
        "credit_history": credit.get("history"),
        "credit_change_63d": credit.get("change_63d"),
        "yield_inverted_18m": (
            None if manual_yield else data.get("yield_history", {}).get("inverted_within_18m")
        ),
    }


def credit_method(history):
    """历史样本足够时信用利差按扩展窗口分位评分，否则按基线；写入历史profile。"""
    return "baa10y_expanding" if len(credit_history_values(history)) > 20 else "baa10y_baseline"


def calibrate_score(raw_score: float) -> float:
    """单调分段线性标尺映射：将内部 45/65 校准档位无损映射至 60/80 展示标尺。"""
    val = _finite(raw_score, "原始风险分", 0.0, 100.0)
    return _piecewise(
        val,
        [0.0, RAW_WARNING_SCORE, RAW_HIGH_RISK_SCORE, 100.0],
        [0.0, float(WARNING_SCORE), float(HIGH_RISK_SCORE), 100.0],
    )


def risk_band(score):
    """所有图表与文字共用的风险区间。"""
    if score >= HIGH_RISK_SCORE:
        return "高风险", "#BD4C57"
    if score >= WARNING_SCORE:
        return "风险累积", "#A36B22"
    return "较低评分", "#187C68"


def credit_history_values(history):
    if history is None:
        return []
    values = []
    for value in history:
        try:
            values.append(_finite(value, "信用利差历史", 0))
        except (TypeError, ValueError):
            continue
    return values


def _level_text(score):
    if score >= 80:
        return "极高"
    if score >= HIGH_RISK_SCORE:
        return "偏高"
    if score >= WARNING_SCORE:
        return "中性"
    return "低"


# ------------------------------------------------------------------
# 各因子的风险分计算 (统一输出 0-100, 越高越危险)
# 每个函数返回 (risk_score_0_100, display_value, status_text)
# ------------------------------------------------------------------


def score_buffett(buffett_val):
    """巴菲特指标 (总市值/GDP %)，连续分段线性映射到结构脆弱度。"""
    v = _finite(buffett_val, "巴菲特指标", 0)
    r = _piecewise(v, [60, 100, 120, 150, 180, 220], [10, 30, 48, 70, 88, 100])
    score = round(r, 1)
    return score, f"{v:.1f}%", _level_text(score)


def score_shiller(shiller_val):
    """席勒市盈率 CAPE，连续分段线性映射到结构脆弱度。"""
    v = _finite(shiller_val, "席勒市盈率", 0)
    r = _piecewise(v, [12, 20, 25, 30, 35, 42], [10, 30, 50, 70, 88, 100])
    score = round(r, 1)
    return score, f"{v:.1f}", _level_text(score)


def score_credit(spread_val, history=None, *, change_63d=None, series="baa10y", baseline=None):
    """信用利差 (%)：40年扩展历史分位（或基线锚点）+ 63日扩阔速度融合。"""
    v = _finite(spread_val, "信用利差", 0)
    hist = credit_history_values(history)
    if len(hist) > 20:
        pct = (sum(h < v for h in hist) + 0.5 * sum(h == v for h in hist)) / len(hist)
        status = f"全历史{pct * 100:.0f}%分位 ({len(hist)}条)"
    else:
        base = baseline if baseline is not None else load_baseline()
        if series == "hy_oas":
            quantiles = base["hy_oas_reference"]["quantiles_0_to_100"]
            pct = percentile_from_quantiles(v, quantiles)
            status = f"基线{pct * 100:.0f}%分位 (HY锚点)"
        else:
            quantiles = base["baa10y"]["quantiles_0_to_100"]
            pct = percentile_from_quantiles(v, quantiles)
            status = f"基线{pct * 100:.0f}%分位 (40年锚点)"

    level_risk = 100.0 * (max(0.0, min(1.0, pct)) ** 1.2)
    risk = level_risk
    if change_63d is not None:
        try:
            delta = float(change_63d)
        except (TypeError, ValueError):
            delta = float("nan")
        if math.isfinite(delta):
            vel_risk = _piecewise(delta, [-0.3, 0.0, 0.25, 0.5, 1.0, 1.5], [10, 25, 50, 72, 92, 100])
            risk = 0.65 * level_risk + 0.35 * vel_risk

    return round(risk, 1), f"{v:.2f}%", status


def score_yield(us_10y, us_2y, inverted_within_18m=None):
    """美债 10Y-2Y 利差：区分倒挂、倒挂后解挂、无倒挂平坦曲线与正常陡峭。"""
    spread = _finite(us_10y, "10Y收益率") - _finite(us_2y, "2Y收益率")
    if spread < 0:
        r = _piecewise(-spread, [0.0, 0.25, 0.75, 1.5], [60, 72, 88, 98])
        status = "深度倒挂" if spread < -0.5 else "轻度倒挂"
    elif spread < 0.75:
        if inverted_within_18m is True:
            r = _piecewise(spread, [0.0, 0.25, 0.5, 0.75], [88, 92, 82, 55])
            status = "倒挂后解挂"
        elif inverted_within_18m is False:
            r = _piecewise(spread, [0.0, 0.5, 0.75], [38, 25, 22])
            status = "平坦曲线(无倒挂)"
        else:
            r = _piecewise(spread, [0.0, 0.5, 0.75], [48, 28, 22])
            status = "平坦曲线(历史未知)"
    else:
        r = _piecewise(spread, [0.75, 1.5], [22, 15])
        status = "正常陡峭"
    return round(r, 1), f"{spread:.2f}%", status


def score_technical_axes(current_price, sma_200):
    """趋势与乖离双轴拆解，返回 (overheat, breakdown, dev_pct, status)。"""
    price = _finite(current_price, "价格", 0)
    sma = _finite(sma_200, "200日均线", 0)
    if price == 0 or sma == 0:
        raise ValueError("价格和200日均线必须大于0")
    dev = (price - sma) / sma * 100.0
    overheat = _piecewise(dev, [-10, 0, 8, 15, 22, 30], [10, 22, 42, 68, 88, 100])
    breakdown = _piecewise(-dev, [-10, 0, 3, 8, 15, 25], [10, 28, 50, 74, 90, 100])
    if dev >= 15:
        status = "高位过热"
    elif dev <= -3:
        status = "趋势破位"
    elif dev >= 5:
        status = "偏强运行"
    else:
        status = "正常区间"
    return overheat, breakdown, dev, status


def score_technical(current_price, sma_200):
    """200日均线趋势与乖离展示分（过热半轴与破位半轴均值）。"""
    overheat, breakdown, dev, status = score_technical_axes(current_price, sma_200)
    return round(0.5 * overheat + 0.5 * breakdown, 1), f"{dev:.1f}%", status


def score_sentiment_axes(fear_val):
    """CNN 恐慌贪婪指数双轴拆解，返回 (greed_risk, fear_risk, value, status)。"""
    v = _finite(fear_val, "恐慌贪婪指数", 0, 100)
    greed_risk = _piecewise(v, [15, 40, 60, 75, 90], [15, 32, 55, 76, 96])
    fear_risk = _piecewise(100.0 - v, [20, 50, 75, 85, 95], [15, 30, 60, 78, 95])
    if v < 25:
        status = "极度恐慌"
    elif v < 45:
        status = "恐慌"
    elif v <= 55:
        status = "中性"
    elif v < 75:
        status = "贪婪"
    else:
        status = "极度贪婪"
    return greed_risk, fear_risk, v, status


def score_sentiment(fear_val):
    """CNN 恐慌贪婪指数展示分（贪婪半轴与恐慌半轴均值）。"""
    greed_risk, fear_risk, v, status = score_sentiment_axes(fear_val)
    return round(0.5 * greed_risk + 0.5 * fear_risk, 1), f"{int(round(v))}", status


# ------------------------------------------------------------------
# 主评分函数 (双轴聚合 + 缺失阻尼保护 + 仅压力轴托底)
# ------------------------------------------------------------------
def _axis_aggregate(enabled_weights, observed_scores):
    """对单轴做 50% 中性先验阻尼聚合，返回 (score, coverage, obs_denom, missing_w)。"""
    total_w = sum(enabled_weights.values())
    if total_w <= 0:
        return None, 0.0, 0.0, 0.0
    obs_w = sum(w for k, w in enabled_weights.items() if k in observed_scores)
    missing_w = total_w - obs_w
    coverage = obs_w / total_w
    if obs_w <= 0:
        return None, 0.0, 0.0, missing_w
    denom = obs_w + 0.5 * missing_w
    numerator = (
        sum(enabled_weights[k] * observed_scores[k] for k in observed_scores)
        + 0.5 * missing_w * NEUTRAL_PRIOR
    )
    return numerator / denom, coverage, denom, missing_w


def calculate_risk(
    factor_inputs,
    weights,
    credit_history=None,
    *,
    hy_history=None,
    credit_change_63d=None,
    yield_inverted_18m=None,
    credit_series=None,
):
    """综合风险评分 v2.0。

    参数:
      factor_inputs: dict, 含各因子原始值:
          buffett(%)  shiller  baa10y(%)(兼容 legacy hy_oas)  us_10y  us_2y
          price  sma200  fear(0-100)
          可选内嵌字段: credit_change_63d, yield_inverted_18m
      weights: dict, key->0~1 权重 (会自动归一化)
      credit_history: 信用利差完整扩展历史 list (用于分位数, 可None)
      hy_history: 兼容别名，当 credit_history 为 None 时生效
      credit_change_63d: 信用利差 63 个交易日变化 (百分点, 可None)
      yield_inverted_18m: 近 18 个月 10Y-2Y 是否发生倒挂 (bool/None)
      credit_series: "baa10y" 或 "hy_oas" (默认按输入键自动路由)

    返回:
      (final_score, detail_dict)
    """
    wn = normalize_weights(weights)
    history = credit_history if credit_history is not None else hy_history
    resolved_change_63d = (
        credit_change_63d
        if credit_change_63d is not None
        else factor_inputs.get("credit_change_63d")
    )
    resolved_inverted_18m = (
        yield_inverted_18m
        if yield_inverted_18m is not None
        else factor_inputs.get("yield_inverted_18m")
    )

    if factor_inputs.get("baa10y") is not None:
        credit_val = factor_inputs["baa10y"]
        resolved_series = credit_series or "baa10y"
    elif factor_inputs.get("hy_oas") is not None:
        credit_val = factor_inputs["hy_oas"]
        resolved_series = credit_series or "hy_oas"
    else:
        credit_val = None
        resolved_series = credit_series or "baa10y"

    details = {}
    factor_scores = {}
    frag_scores = {}
    stress_scores = {}
    missing = []

    for key in FACTOR_META:
        if wn[key] == 0:
            details[key] = (None, "—", "已禁用")
            continue

        if key == "buffett":
            val = factor_inputs.get("buffett")
            if val is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            details[key] = score_buffett(val)
            factor_scores[key] = details[key][0]
            frag_scores[key] = details[key][0]
        elif key == "shiller":
            val = factor_inputs.get("shiller")
            if val is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            details[key] = score_shiller(val)
            factor_scores[key] = details[key][0]
            frag_scores[key] = details[key][0]
        elif key == "credit":
            if credit_val is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            details[key] = score_credit(
                credit_val,
                history,
                change_63d=resolved_change_63d,
                series=resolved_series,
            )
            factor_scores[key] = details[key][0]
            stress_scores[key] = details[key][0]
        elif key == "yield":
            v10, v2 = factor_inputs.get("us_10y"), factor_inputs.get("us_2y")
            if v10 is None or v2 is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            details[key] = score_yield(v10, v2, inverted_within_18m=resolved_inverted_18m)
            factor_scores[key] = details[key][0]
            stress_scores[key] = details[key][0]
        elif key == "technical":
            price, sma = factor_inputs.get("price"), factor_inputs.get("sma200")
            if price is None or sma is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            overheat, breakdown, dev, status = score_technical_axes(price, sma)
            disp_score = round(0.5 * overheat + 0.5 * breakdown, 1)
            details[key] = (disp_score, f"{dev:.1f}%", status)
            factor_scores[key] = disp_score
            frag_scores[key] = overheat
            stress_scores[key] = breakdown
        elif key == "sentiment":
            val = factor_inputs.get("fear")
            if val is None:
                details[key] = (None, "—", "数据缺失")
                missing.append(key)
                continue
            greed_risk, fear_risk, v, status = score_sentiment_axes(val)
            disp_score = round(0.5 * greed_risk + 0.5 * fear_risk, 1)
            details[key] = (disp_score, f"{int(round(v))}", status)
            factor_scores[key] = disp_score
            frag_scores[key] = greed_risk
            stress_scores[key] = fear_risk

    core_missing = [k for k in CORE_FACTORS if k in missing]
    coverage = sum(wn[k] for k in factor_scores)

    if not factor_scores:
        details["_meta"] = {
            "coverage": 0.0,
            "missing_factors": missing,
            "normalized_weights": wn,
            "effective_weights": dict.fromkeys(FACTOR_META, 0.0),
            "contributions": {},
            "weighted": 0.0,
            "raw_score": 0.0,
            "fragility_score": None,
            "stress_score": None,
            "fragility_coverage": 0.0,
            "stress_coverage": 0.0,
            "core_missing": core_missing,
            "stress_floor": 0.0,
            "stress_floor_adjustment": 0.0,
            "missing_anchor_adjustment": 0.0,
            "cap_adjustment": 0.0,
            "calibration_adjustment": 0.0,
            "max_factor": None,
            "max_score": 0.0,
            "max_factor_key": None,
            "credit_series": None,
        }
        return None, details

    frag_enabled_w = {
        "buffett": wn["buffett"],
        "shiller": wn["shiller"],
        "technical": 0.5 * wn["technical"],
        "sentiment": 0.5 * wn["sentiment"],
    }
    stress_enabled_w = {
        "credit": wn["credit"],
        "yield": wn["yield"],
        "technical": 0.5 * wn["technical"],
        "sentiment": 0.5 * wn["sentiment"],
    }

    frag_score, frag_cov, frag_denom, frag_missing_w = _axis_aggregate(frag_enabled_w, frag_scores)
    stress_score, stress_cov, stress_denom, stress_missing_w = _axis_aggregate(
        stress_enabled_w, stress_scores
    )

    frag_total_w = sum(frag_enabled_w.values())
    stress_total_w = sum(stress_enabled_w.values())
    if frag_score is not None and stress_score is not None:
        axis_sum = frag_total_w + stress_total_w
        frag_share = frag_total_w / axis_sum
        stress_share = stress_total_w / axis_sum
        weighted = frag_share * frag_score + stress_share * stress_score
    elif frag_score is not None:
        frag_share, stress_share = 1.0, 0.0
        weighted = frag_score
    else:
        frag_share, stress_share = 0.0, 1.0
        weighted = stress_score

    # 精确分解各因子生效权重、贡献分与缺失阻尼先验调整，保证可加性恒等式。
    effective = dict.fromkeys(FACTOR_META, 0.0)
    contributions = {}
    if frag_score is not None and frag_denom > 0:
        for k, sc in frag_scores.items():
            w_eff = frag_share * (frag_enabled_w[k] / frag_denom)
            effective[k] += w_eff
            contributions[k] = contributions.get(k, 0.0) + w_eff * sc
    if stress_score is not None and stress_denom > 0:
        for k, sc in stress_scores.items():
            w_eff = stress_share * (stress_enabled_w[k] / stress_denom)
            effective[k] += w_eff
            contributions[k] = contributions.get(k, 0.0) + w_eff * sc

    anchor_w = 0.0
    if frag_score is not None and frag_denom > 0:
        anchor_w += frag_share * (0.5 * frag_missing_w / frag_denom)
    if stress_score is not None and stress_denom > 0:
        anchor_w += stress_share * (0.5 * stress_missing_w / stress_denom)
    missing_anchor_adjustment = anchor_w * NEUTRAL_PRIOR

    # 仅压力轴托底：估值或情绪绝不触发托底；信用缺失时禁用托底防误报。
    credit_ok_for_floor = wn["credit"] == 0 or "credit" in factor_scores
    if stress_score is not None and stress_cov >= 0.5 and credit_ok_for_floor:
        stress_floor = 0.90 * stress_score
    else:
        stress_floor = 0.0

    raw_final = max(weighted, stress_floor)
    stress_floor_adjustment = max(0.0, stress_floor - weighted)
    cap_adjustment = max(0.0, raw_final - 100.0)
    raw_clamped = min(100.0, raw_final)
    calibrated = calibrate_score(raw_clamped)
    calibration_adjustment = calibrated - raw_clamped

    max_factor_key = max(factor_scores, key=factor_scores.get)
    max_score = factor_scores[max_factor_key]

    details["_meta"] = {
        "coverage": round(coverage, 6),
        "missing_factors": missing,
        "normalized_weights": wn,
        "effective_weights": effective,
        "contributions": contributions,
        "weighted": round(weighted, 1),
        "raw_score": round(raw_clamped, 1),
        "fragility_score": round(frag_score, 1) if frag_score is not None else None,
        "stress_score": round(stress_score, 1) if stress_score is not None else None,
        "fragility_coverage": round(frag_cov, 6),
        "stress_coverage": round(stress_cov, 6),
        "core_missing": core_missing,
        "stress_floor": round(stress_floor, 1),
        "stress_floor_adjustment": stress_floor_adjustment,
        "missing_anchor_adjustment": missing_anchor_adjustment,
        "cap_adjustment": cap_adjustment,
        "calibration_adjustment": calibration_adjustment,
        "max_factor": FACTOR_META[max_factor_key]["name"],
        "max_score": max_score,
        "max_factor_key": max_factor_key,
        "credit_series": resolved_series if "credit" in factor_scores else None,
    }
    return round(calibrated, 1), details


# 近似情景参数，含构造价格和情绪值；用于压力对比，不是历史回测数据。
HISTORICAL_SCENARIOS = {
    "2000 互联网泡沫 (情景)": {
        "buffett": 145.0,
        "shiller": 44.2,
        "baa10y": 2.35,
        "credit_change_63d": 0.35,
        "hy_oas": 4.5,
        "us_10y": 6.2,
        "us_2y": 6.6,
        "yield_inverted_18m": True,
        "fear": 90,
        "price": 115,
        "sma200": 100,
    },
    "2008 次贷危机 (情景)": {
        "buffett": 110.0,
        "shiller": 27.5,
        "baa10y": 3.20,
        "credit_change_63d": 0.65,
        "hy_oas": 3.0,
        "us_10y": 4.6,
        "us_2y": 4.2,
        "yield_inverted_18m": True,
        "fear": 75,
        "price": 108,
        "sma200": 100,
    },
    "2022 加息熊市 (情景)": {
        "buffett": 195.0,
        "shiller": 38.3,
        "baa10y": 2.15,
        "credit_change_63d": 0.25,
        "hy_oas": 3.1,
        "us_10y": 1.6,
        "us_2y": 0.8,
        "yield_inverted_18m": False,
        "fear": 75,
        "price": 112,
        "sma200": 100,
    },
}
