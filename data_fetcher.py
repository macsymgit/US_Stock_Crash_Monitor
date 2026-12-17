# -*- coding: utf-8 -*-
"""外部数据获取：带超时、TLS验证、代理隔离、结构化观测日期与多级降级链。

ETF与宏观数据分开缓存（由app.py管理），独立宏观数据源并发请求。
失败项value=None，演示行情明确标记；所有返回项均携带结构化 ISO as_of 与过期检测支持。
历史持久化由risk_history.py负责。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from datetime import date, datetime, timezone
from html import unescape
import json
from pathlib import Path
import re
import ssl
from threading import RLock
from urllib.parse import urlencode, urlsplit
import urllib.request

import numpy as np
import pandas as pd

BASELINE_FILE = Path(__file__).with_name("baseline_history.json")

STALENESS_DAYS = {
    "market": 7,
    "credit": 7,
    "us10y": 7,
    "us2y": 7,
    "fear_greed": 7,
    "shiller": 65,
    "buffett": 180,
}


def generate_mock_market(ticker="VOO", seed=42):
    """
    生成逼真的模拟行情, 用于网络完全断开时的演示模式。
    返回 (df, price, sma200, us10y)。
    """
    rng = np.random.default_rng(seed)
    dates = pd.date_range(end=datetime.now(timezone.utc).date(), periods=500, freq="B")
    base_price = 450
    trend = np.linspace(0, 50, 500)
    noise = rng.normal(0, 2, 500).cumsum()
    prices = base_price + trend + noise

    df = pd.DataFrame(index=dates)
    df["Open"] = prices + rng.uniform(-2, 2, 500)
    df["High"] = np.maximum(df["Open"], prices) + rng.uniform(0, 5, 500)
    df["Low"] = np.minimum(df["Open"], prices) - rng.uniform(0, 5, 500)
    df["Close"] = prices
    df["Volume"] = rng.integers(1_000_000, 8_000_000, 500)
    df["SMA_200"] = df["Close"].rolling(window=200).mean()

    return (df, float(df["Close"].iloc[-1]), float(df["SMA_200"].iloc[-1]), 4.15)


# ----------------------------------------------------------------------------
# 全局网络配置与边界解析工具
# ----------------------------------------------------------------------------
_SSL_CTX = ssl.create_default_context()

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# 网络代理 (由 app.py 注入, 例如 http://127.0.0.1:7890)
_PROXY = ContextVar("market_data_proxy", default=None)
# yfinance内部共享YfData单例，串行设置代理并请求，避免不同会话相互覆盖。
_YF_LOCK = RLock()


def set_proxy(proxy_url):
    """仅设置当前调用上下文的代理，空值明确恢复直连。"""
    proxy_url = (proxy_url or "").strip()
    if proxy_url:
        parsed = urlsplit(proxy_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("代理地址需为 http:// 或 https:// 开头的完整地址")
        parsed.port  # 校验端口格式。
    _PROXY.set(proxy_url or None)


def _today_iso() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _iso_date(raw) -> str | None:
    """将各类外部日期/时间戳规范为 ISO YYYY-MM-DD 字符串，不可解析时返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, (int, float)) and np.isfinite(raw):
        ts = float(raw)
        if ts > 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        except (OSError, OverflowError, ValueError):
            return None
    text = str(raw).strip()
    if not text:
        return None
    match = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if match:
        try:
            return date.fromisoformat(match.group(1)).isoformat()
        except ValueError:
            return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return _iso_date(float(text))
    return None


def check_staleness(item, max_age_days, today=None) -> tuple[bool, int | None]:
    """检查数据项是否超过最大允许天数，返回 (is_stale, age_days)。"""
    if not isinstance(item, dict):
        return False, None
    as_of = _iso_date(item.get("as_of"))
    if as_of is None:
        return False, None
    obs_day = date.fromisoformat(as_of)
    if today is None:
        ref_day = datetime.now(timezone.utc).date()
    elif isinstance(today, datetime):
        ref_day = today.date()
    elif isinstance(today, date):
        ref_day = today
    else:
        parsed = _iso_date(today)
        ref_day = date.fromisoformat(parsed) if parsed else datetime.now(timezone.utc).date()
    age_days = (ref_day - obs_day).days
    return age_days > max_age_days, age_days


def _load_baseline_file(path=None) -> dict:
    target = Path(path) if path is not None else BASELINE_FILE
    return json.loads(target.read_text(encoding="utf-8"))


def _safe_error(error):
    text = re.sub(r"(?i)(api_key=)[^&\s'\"]+", r"\1[已隐藏]", str(error))
    return re.sub(r"(https?://)[^/\s@]+@", r"\1[已隐藏]@", text)


def _value(value, minimum=None, maximum=None):
    value = float(value)
    if not np.isfinite(value):
        raise ValueError("数据源返回了非有限数值")
    if minimum is not None and value < minimum:
        raise ValueError("数据源返回值低于有效范围")
    if maximum is not None and value > maximum:
        raise ValueError("数据源返回值超出有效范围")
    return value


def _page_text(html):
    html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", html)))


def _http_get(url, headers=None, timeout=15, impersonate=None):
    """
    统一的 HTTP GET, 自动应用代理与 UA, 返回原始 bytes。失败抛异常。
    impersonate: 浏览器名(如 "chrome"), 用于按TLS指纹拦截urllib的站点。
    """
    if impersonate:
        from curl_cffi import requests

        # UA等请求头由curl_cffi按指纹生成，自带UA会与TLS指纹不一致。
        # 空字符串代理让libcurl忽略环境变量代理，与下方urllib直连行为一致。
        resp = requests.get(
            url,
            headers=headers,
            impersonate=impersonate,
            proxies={"all": _PROXY.get() or ""},
            timeout=timeout,
        )
        resp.raise_for_status()
        if len(resp.content) > 5_000_000:
            raise ValueError("数据源响应过大")
        return resp.content

    h = {
        "User-Agent": _UA,
        "Accept": "application/json,text/html,application/xhtml+xml,*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)

    handlers = [urllib.request.HTTPSHandler(context=_SSL_CTX)]
    proxy = _PROXY.get()
    handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
    opener = urllib.request.build_opener(*handlers)

    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("数据源响应过大")
        return raw


# ============================================================================
# 1. FRED (美联储圣路易斯分行) —— BAA10Y / T10Y2Y / GDP / 备选国债收益率
# ============================================================================
_FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"


def _fred_latest(series_id, api_key, limit=8):
    """
    取 FRED 某序列最近若干条观测, 返回最新非空 (float, date_iso)。
    GDP 等低频序列最新点可能是 '.', 故取最近 limit 条找最新有效值。
    """
    url = (
        _FRED_BASE
        + "?"
        + urlencode(
            {
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": limit,
            }
        )
    )
    raw = _http_get(url)
    data = json.loads(raw)
    for obs in data.get("observations", []):
        v = obs.get("value", ".")
        if v not in (".", "", None):
            return _value(v), obs.get("date")
    raise ValueError(f"FRED {series_id} 无有效观测值")


def get_fred_gdp(api_key):
    """
    美国名义 GDP (FRED 序列 GDP, 单位: 十亿美元, 季度, 已年化)。
    返回 (gdp_trillion, '2025-Q2 (FRED)')
    """
    val, obs_date = _fred_latest("GDP", api_key)
    return val / 1000.0, f"{obs_date} (FRED)"  # 十亿 -> 万亿


def get_fred_baa10y(api_key, start_date="1986-01-01"):
    """
    Moody's Baa 企业债与 10Y 美债信用利差 (FRED 序列 BAA10Y, 单位: %, 日频)。
    拉取自 1986 年起的完整扩展历史，不做短期窗口截断。
    返回 (current_val, history_list, change_63d, as_of_iso, source_str)。
    """
    url = (
        _FRED_BASE
        + "?"
        + urlencode(
            {
                "series_id": "BAA10Y",
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "asc",
                "observation_start": start_date,
            }
        )
    )
    raw = _http_get(url, timeout=25)
    data = json.loads(raw)
    rows = []
    for obs in data.get("observations", []):
        v = obs.get("value", ".")
        if v not in (".", "", None):
            rows.append((_iso_date(obs.get("date")), _value(v, 0)))
    if not rows:
        raise ValueError("FRED BAA10Y 信用利差无数据")
    as_of, current = rows[-1]
    history = [val for _, val in rows]
    change_63d = round(current - rows[-64][1], 4) if len(rows) > 63 else None
    return current, history, change_63d, as_of, f"{as_of} (FRED BAA10Y)"


def get_fred_hy_spread(api_key, hist_years=3):
    """
    高收益债信用利差 (FRED 序列 BAMLH0A0HYM2, 单位: %, 日频)。
    v2.0 起仅作为参考展示，不再以短期分位进入主模型评分。
    返回 (current_value, history_list, source)。
    """
    limit = hist_years * 260 + 20
    url = (
        _FRED_BASE
        + "?"
        + urlencode(
            {
                "series_id": "BAMLH0A0HYM2",
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": limit,
                "observation_start": (pd.Timestamp.now(tz="UTC") - pd.DateOffset(years=hist_years))
                .date()
                .isoformat(),
            }
        )
    )
    raw = _http_get(url)
    data = json.loads(raw)
    vals = []
    for obs in data.get("observations", []):
        v = obs.get("value", ".")
        if v not in (".", "", None):
            vals.append((_value(v, 0), obs.get("date", "")))
    if not vals:
        raise ValueError("FRED 高收益债利差无数据")
    current, obs_date = vals[0]
    return current, [value for value, _ in vals], f"{obs_date} (FRED)"


def get_fred_t10y2y_memory(api_key):
    """
    拉取近 24 个月 FRED T10Y2Y，检测近 18 个月 (378 个交易日) 内是否出现深度倒挂 (< -0.1%)。
    返回结构化 dict，含 inverted_within_18m / last_inverted_date / as_of / source。
    """
    start = (pd.Timestamp.now(tz="UTC") - pd.DateOffset(months=24)).date().isoformat()
    url = (
        _FRED_BASE
        + "?"
        + urlencode(
            {
                "series_id": "T10Y2Y",
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "asc",
                "observation_start": start,
            }
        )
    )
    raw = _http_get(url)
    data = json.loads(raw)
    rows = []
    for obs in data.get("observations", []):
        v = obs.get("value", ".")
        if v not in (".", "", None):
            rows.append((_iso_date(obs.get("date")), _value(v)))
    if not rows:
        raise ValueError("FRED T10Y2Y 无有效观测值")
    trailing = rows[-378:]
    inverted_dates = [d for d, val in trailing if val < -0.1]
    all_inverted = [d for d, val in rows if val < -0.1]
    as_of = rows[-1][0]
    return {
        "ok": True,
        "inverted_within_18m": bool(inverted_dates),
        "last_inverted_date": all_inverted[-1] if all_inverted else None,
        "as_of": as_of,
        "source": "FRED T10Y2Y (近18个月)",
        "is_fallback": False,
    }


def get_fred_market_cap(api_key):
    """
    FRED 美国公司权益市值 (序列 NCBEILQ027S, 单位: 百万美元, 季度)。
    此序列仅覆盖非金融公司权益，不能视为全部上市公司总市值。
    返回 (marketcap_trillion, date)，仅用于显式标注的代理指标。
    """
    val, obs_date = _fred_latest("NCBEILQ027S", api_key)
    return val / 1e6, f"{obs_date} (FRED)"  # 百万 -> 万亿


def get_fred_dgs(api_key):
    """
    FRED 国债收益率 DGS2 / DGS10 (日度, %)。
    返回 (dgs2, dgs10, source)。用作 CNBC/yfinance 的备用。
    """
    v2, d2 = _fred_latest("DGS2", api_key)
    v10, d10 = _fred_latest("DGS10", api_key)
    return v2, v10, f"2Y {d2} / 10Y {d10} (FRED)"


# ============================================================================
# 2. CNBC —— 2年期美债收益率 (国内直连, 无需key, 实时)
# ============================================================================
def get_cnbc_yield(symbol="US2Y"):
    """
    CNBC 实时美债收益率 (%)。国内直连稳定。
    返回 (yield_float, 'CNBC US2Y')
    """
    url = (
        "https://quote.cnbc.com/quote-html-webservice/restQuote/"
        f"symbolType/symbol?symbols={symbol}&requestMethod=itv&noform=1"
        "&partnerId=2&fund=1&exthrs=1&output=json"
    )
    raw = _http_get(url)
    data = json.loads(raw)
    q = data["FormattedQuoteResult"]["FormattedQuote"][0]
    last = str(q.get("last", "")).replace("%", "").strip()
    return _value(last, -5, 30), f"CNBC {symbol}"


def get_cnbc_us2y():
    return get_cnbc_yield("US2Y")


# ============================================================================
# 3. 东方财富 —— 美债收益率备用，仅下载最近20条。
# ============================================================================
def get_eastmoney_treasury():
    """直接取东方财富最新20条美债数据，避免AkShare下载多年完整历史。"""
    params = {
        "type": "RPTA_WEB_TREASURYYIELD",
        "sty": "ALL",
        "st": "SOLAR_DATE",
        "sr": "-1",
        "p": "1",
        "ps": "20",
        "token": "894050c76af8597a853f5b408b759f5d",
    }
    raw = _http_get("https://datacenter.eastmoney.com/api/data/get?" + urlencode(params))
    observations = json.loads(raw).get("result") or {}
    for row in sorted(
        observations.get("data", []), key=lambda item: item.get("SOLAR_DATE", ""), reverse=True
    ):
        try:
            us2y = _value(row.get("EMG00001306"), -5, 30)
            us10y = _value(row.get("EMG00001310"), -5, 30)
            return us2y, us10y, us10y - us2y, f"{row['SOLAR_DATE'][:10]} (东方财富)"
        except (TypeError, ValueError):
            continue
    raise ValueError("东方财富最近20条中无有效美债数据")


# ============================================================================
# 4. Multpl —— 席勒市盈率 Shiller PE (CAPE) 及基线价格缩放备用
# ============================================================================
def get_shiller_pe():
    """
    从 multpl.com 抓取最新 Shiller PE。
    页面顶部有 "Current Shiller PE Ratio: XX.XX" 字样。
    返回 (pe_float, 'multpl.com')
    """
    raw = _http_get("https://www.multpl.com/shiller-pe")
    html = raw.decode("utf-8", errors="ignore")
    text = _page_text(html)

    m = re.search(r"Current Shiller PE Ratio[^0-9]*?(\d+\.?\d*)", text, re.I)
    if m:
        return _value(m.group(1), 1, 150), "multpl.com"

    raise ValueError("multpl Shiller PE 解析失败")


def get_gurufocus_shiller_pe():
    """
    备用源: gurufocus.com 席勒市盈率, 页面含 "Shiller PE: 36.9 ( -1.21%)"。
    与巴菲特指标同站, 同样需浏览器TLS指纹。返回 (pe_float, 'gurufocus.com')。
    """
    raw = _http_get("https://www.gurufocus.com/shiller-PE.php", timeout=20, impersonate="chrome")
    text = _page_text(raw.decode("utf-8", errors="ignore"))
    m = re.search(r"Shiller PE:\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if not m:
        raise ValueError("gurufocus Shiller PE 解析失败")
    return _value(m.group(1), 1, 150), "gurufocus.com"


def get_shiller_baseline_scaled(baseline=None):
    """
    Multpl 不可用时，使用 baseline_history.json 中的 Shiller CAPE 基线按最新 S&P 500 (^GSPC)
    收盘价等比缩放估算当期 CAPE。返回 (est_cape, base_as_of, source)。
    """
    base = baseline if baseline is not None else _load_baseline_file()
    cfg = base.get("shiller_cape") or {}
    base_cape = _value(cfg.get("cape"), 1, 150)
    base_price = _value(cfg.get("sp500_price"), 1)
    base_as_of = _iso_date(cfg.get("as_of"))
    sp500_close, _ = _get_yf_latest_close("^GSPC")
    est_cape = _value(base_cape * (sp500_close / base_price), 1, 150)
    label = base_as_of or "基线"
    return round(est_cape, 2), base_as_of, f"Shiller基线价格估算 ({label}基准)"


# ============================================================================
# 4.5 GuruFocus —— 巴菲特指标 (Buffett Indicator, 总市值/GDP) 及 W5000/GDP 备用
# ============================================================================
def get_buffett_indicator():
    """
    从 gurufocus.com 抓取最新巴菲特指标 (%)。
    返回 (buffett_pct, total_market_cap_trillion_or_None, source)。
    """
    url = "https://www.gurufocus.com/stock-market-valuations.php"
    raw = _http_get(url, timeout=20, impersonate="chrome")
    html = _page_text(raw.decode("utf-8", errors="ignore"))

    m = re.search(
        r"(?:total\s+market\s+cap(?:italization)?|ratio\s+of\s+(?:the\s+)?total\s+market)[^%]{0,200}?(\d+(?:\.\d+)?)\s*%",
        html,
        re.I,
    )
    if not m:
        raise ValueError("gurufocus 巴菲特指标解析失败")

    buffett_pct = _value(m.group(1), 1, 1000)
    return buffett_pct, None, "gurufocus.com"


def get_buffett_w5000_gdp(fred_api_key):
    """
    巴菲特指标自动评分备用：Wilshire 5000 (^W5000, 点数≈十亿美元市值) / FRED 名义 GDP (十亿美元) × 100%。
    返回 (buffett_pct, as_of_iso, source_str)。
    """
    if not fred_api_key:
        raise ValueError("缺少 FRED_API_KEY，无法计算 Wilshire 5000 / GDP")
    w5000_close, w5000_date = _get_yf_latest_close("^W5000")
    gdp_trillion, gdp_source = get_fred_gdp(fred_api_key)
    gdp_date = _iso_date(gdp_source)
    gdp_billion = _value(gdp_trillion, 0.01) * 1000.0
    ratio = _value(w5000_close / gdp_billion * 100.0, 1, 1000)
    dates = [d for d in (w5000_date, gdp_date) if d]
    as_of = min(dates) if dates else None
    source_date = gdp_date or gdp_source
    return round(ratio, 2), as_of, f"Wilshire 5000 / FRED GDP ({source_date})"


# ============================================================================
# 5. CNN —— 恐慌与贪婪指数 Fear & Greed Index
# ============================================================================
def get_fear_greed():
    """
    CNN Fear & Greed Index (0-100)。
    非官方 dataviz 端点, 需完整浏览器 UA 否则返回 418。
    返回 (score_int, rating_str, timestamp_str)
    """
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    raw = _http_get(url, headers={"Referer": "https://www.cnn.com/"})
    data = json.loads(raw)
    fg = data["fear_and_greed"]
    score = int(round(_value(fg["score"], 0, 100)))
    rating = fg.get("rating", "")
    ts = fg.get("timestamp", "")
    return score, rating, str(ts)


# ============================================================================
# 6. yfinance —— 股价 / 200日均线 / 10Y美债收益率 / 指数收盘价
# ============================================================================
def _get_yf_latest_close(symbol):
    """通过 yfinance 获取指数/标的最近一个有效交易日收盘价及 ISO 日期。"""
    import yfinance as yf

    with _YF_LOCK:
        yf.set_config(proxy=_PROXY.get())
        frame = yf.Ticker(symbol).history(period="10d", timeout=12)
    if frame.empty or "Close" not in frame:
        raise ValueError(f"yfinance {symbol} 行情为空")
    closes = frame["Close"].replace([np.inf, -np.inf], np.nan).dropna()
    if closes.empty:
        raise ValueError(f"yfinance {symbol} 无有效收盘价")
    return _value(closes.iloc[-1], 0.01), closes.index[-1].date().isoformat()


def get_market_data_yf(ticker="VOO", include_treasury=True):
    """
    获取 ETF 历史行情 + 200日均线 + 10Y美债收益率(^TNX)。
    返回 (df, current_price, sma_200, us_10y_yield)。失败抛异常由上层降级。
    """
    import yfinance as yf

    with _YF_LOCK:
        yf.set_config(proxy=_PROXY.get())
        df = yf.Ticker(ticker).history(period="2y", auto_adjust=True, timeout=12)
    if df.empty:
        raise ValueError(f"{ticker} 行情为空")

    required = ["Open", "High", "Low", "Close"]
    df = df.replace([np.inf, -np.inf], np.nan).dropna(subset=required).sort_index().copy()
    df = df.loc[~df.index.duplicated(keep="last")]
    if len(df) < 200:
        raise ValueError(f"{ticker} 有效行情少于200个交易日，无法计算均线")
    current_price = _value(df["Close"].iloc[-1], 0.01)
    df["SMA_200"] = df["Close"].rolling(window=200).mean()
    sma_200 = _value(df["SMA_200"].iloc[-1], 0.01)

    us_10y = None
    if include_treasury:
        try:
            us_10y, _ = get_yf_us10y()
        except Exception:
            pass

    return df, current_price, sma_200, us_10y


# ============================================================================
# 聚合: 一键获取全部自动数据 (带降级与结构化 as_of)
# ============================================================================
def get_yf_us10y():
    import yfinance as yf

    with _YF_LOCK:
        yf.set_config(proxy=_PROXY.get())
        frame = yf.Ticker("^TNX").history(period="5d", timeout=12)
    values = frame["Close"].dropna()
    if values.empty:
        raise ValueError("yfinance 10Y为空")
    return _value(values.iloc[-1], -5, 30), f"{values.index[-1].date()} (yfinance ^TNX)"


def _failed(error):
    return {"ok": False, "value": None, "as_of": None, "error": _safe_error(error)}


def _extract_treasury_as_of(key, source):
    if key == "us2y":
        match = re.search(r"2Y\s+(\d{4}-\d{2}-\d{2})", str(source))
        if match:
            return match.group(1)
    elif key == "us10y":
        match = re.search(r"10Y\s+(\d{4}-\d{2}-\d{2})", str(source))
        if match:
            return match.group(1)
    return _iso_date(source)


def _yield_history_from_baseline(baseline=None):
    base = baseline if baseline is not None else _load_baseline_file()
    yc = base.get("yield_curve") or {}
    if "inverted_within_18m" not in yc:
        raise ValueError("baseline_history.json 缺少 yield_curve.inverted_within_18m")
    return {
        "ok": True,
        "inverted_within_18m": bool(yc["inverted_within_18m"]),
        "last_inverted_date": _iso_date(yc.get("last_inverted_date")),
        "as_of": _iso_date(yc.get("as_of")),
        "source": f"内置基线 ({yc.get('source', 'FRED T10Y2Y')})",
        "is_fallback": True,
    }


def fetch_market_data(ticker="VOO", proxy=None):
    """只请求所选ETF；断网时返回明确标记的、可复现的演示行情。"""
    token = _PROXY.set(None)
    try:
        set_proxy(proxy)
        try:
            frame, price, sma, _ = get_market_data_yf(ticker, include_treasury=False)
            return {
                "ok": True,
                "df": frame,
                "price": price,
                "sma200": sma,
                "is_mock": False,
                "source": "yfinance (复权日线)",
                "as_of": frame.index[-1].date().isoformat(),
            }
        except Exception as error:
            frame, price, sma, _ = generate_mock_market(ticker)
            return {
                "ok": False,
                "df": frame,
                "price": price,
                "sma200": sma,
                "is_mock": True,
                "source": "模拟数据",
                "as_of": None,
                "error": _safe_error(error),
            }
    finally:
        _PROXY.reset(token)


def _fetch_treasury(fred_api_key):
    """两个期限独立检查，任一期限缺失都执行备用链；同时返回 18 个月倒挂记忆。"""
    results = {}
    try:
        value, source = get_yf_us10y()
        results["us10y"] = {
            "ok": True,
            "value": _value(value, -5, 30),
            "source": source,
            "as_of": _iso_date(source),
        }
    except Exception as error:
        results["us10y"] = _failed(error)

    try:
        value, source = get_cnbc_us2y()
        results["us2y"] = {
            "ok": True,
            "value": _value(value, -5, 30),
            "source": source,
            "as_of": _today_iso(),
        }
    except Exception as error:
        results["us2y"] = _failed(error)

    if not results["us10y"]["ok"]:
        try:
            value, source = get_cnbc_yield("US10Y")
            results["us10y"] = {
                "ok": True,
                "value": _value(value, -5, 30),
                "source": source,
                "as_of": _today_iso(),
            }
        except Exception as error:
            results["us10y"] = _failed(error)

    if not all(results[k]["ok"] for k in ("us10y", "us2y")):
        backups = [get_eastmoney_treasury]
        if fred_api_key:
            backups.append(lambda: get_fred_dgs(fred_api_key))
        for getter in backups:
            try:
                values = getter()
                v2, v10, source = values[0], values[1], values[-1]
                for key, value in (("us2y", v2), ("us10y", v10)):
                    if not results[key]["ok"]:
                        results[key] = {
                            "ok": True,
                            "value": _value(value, -5, 30),
                            "source": source,
                            "as_of": _extract_treasury_as_of(key, source),
                        }
                if all(results[k]["ok"] for k in ("us10y", "us2y")):
                    break
            except Exception as error:
                for key in ("us10y", "us2y"):
                    if not results[key]["ok"]:
                        results[key]["error"] += "; " + _safe_error(error)

    # 18 个月倒挂记忆：优先 FRED T10Y2Y，无 key 或失败时回退内置基线。
    yield_history = None
    if fred_api_key:
        try:
            yield_history = get_fred_t10y2y_memory(fred_api_key)
        except Exception:
            yield_history = None
    if yield_history is None:
        try:
            yield_history = _yield_history_from_baseline()
        except Exception as error:
            yield_history = _failed(error)
            yield_history["inverted_within_18m"] = None
    results["yield_history"] = yield_history
    return results


def _fetch_buffett(fred_api_key):
    try:
        value, _, source = get_buffett_indicator()
        return {
            "buffett": {
                "ok": True,
                "value": _value(value, 1),
                "source": source,
                "as_of": _today_iso(),
                "is_fallback": False,
            }
        }
    except Exception as primary_error:
        result = {"buffett": _failed(primary_error)}

    if fred_api_key:
        try:
            value, as_of, source = get_buffett_w5000_gdp(fred_api_key)
            return {
                "buffett": {
                    "ok": True,
                    "value": _value(value, 1),
                    "source": source,
                    "as_of": as_of,
                    "is_fallback": True,
                }
            }
        except Exception as w5000_error:
            result["buffett"]["error"] += "; " + _safe_error(w5000_error)

        # 仅当 Wilshire 5000 / GDP 备用也失败时，保留非金融企业权益/GDP 作为非评分参考。
        try:
            gdp, gdp_source = get_fred_gdp(fred_api_key)
            cap, cap_source = get_fred_market_cap(fred_api_key)
            if gdp_source.split()[0] != cap_source.split()[0]:
                raise ValueError("FRED权益和GDP季度不一致，不能计算代理比值")
            result["buffett_proxy"] = {
                "ok": True,
                "value": cap / _value(gdp, 0.01) * 100,
                "as_of": _iso_date(cap_source),
                "source": f"非金融公司权益/GDP ({cap_source})",
                "reference_only": True,
            }
        except Exception as proxy_error:
            result["buffett"]["error"] += "; " + _safe_error(proxy_error)

    return result


def _fetch_credit(fred_api_key):
    if not fred_api_key:
        return {"credit": _failed("未提供 FRED_API_KEY（完整模式必需）")}

    result = {}
    try:
        current, history, change_63d, as_of, source = get_fred_baa10y(fred_api_key)
        result["credit"] = {
            "ok": True,
            "value": _value(current, 0),
            "history": history,
            "change_63d": change_63d,
            "series": "baa10y",
            "as_of": as_of,
            "source": source,
        }
    except Exception as error:
        result["credit"] = _failed(error)

    # 可选参考项：高收益债 OAS 仅用于展示对比，不送入主模型短期分位评分。
    try:
        hy_val, _, hy_source = get_fred_hy_spread(fred_api_key, hist_years=3)
        result["hy_oas_ref"] = {
            "ok": True,
            "value": _value(hy_val, 0),
            "as_of": _iso_date(hy_source),
            "source": f"{hy_source} (仅供参考，不参与评分)",
            "reference_only": True,
        }
    except Exception:
        pass

    return result


def _fetch_shiller():
    """multpl → gurufocus 实时读数 → 基线价格估算。"""
    errors = []
    for getter in (get_shiller_pe, get_gurufocus_shiller_pe):
        try:
            value, source = getter()
            return {
                "shiller": {
                    "ok": True,
                    "value": _value(value, 1, 150),
                    "source": source,
                    "as_of": _today_iso(),
                    "is_fallback": False,
                }
            }
        except Exception as error:
            errors.append(_safe_error(error))
    try:
        est_cape, base_as_of, source = get_shiller_baseline_scaled()
        return {
            "shiller": {
                "ok": True,
                "value": _value(est_cape, 1, 150),
                "source": source,
                "as_of": base_as_of,
                "is_fallback": True,
            }
        }
    except Exception as fallback_error:
        errors.append(_safe_error(fallback_error))
        return {"shiller": _failed("; ".join(errors))}


def _fetch_sentiment():
    try:
        score, rating, timestamp = get_fear_greed()
        return {
            "fear_greed": {
                "ok": True,
                "value": score,
                "rating": rating,
                "source": f"CNN ({rating})",
                "as_of": _iso_date(timestamp),
            }
        }
    except Exception as error:
        return {"fear_greed": _failed(error)}


def fetch_macro_data(fred_api_key=None, proxy=None):
    """独立数据源并发获取，供VOO风险面板缓存复用。"""
    token = _PROXY.set(None)
    try:
        set_proxy(proxy)
        key = (fred_api_key or "").strip() or None
        jobs = [
            lambda: _fetch_treasury(key),
            lambda: _fetch_buffett(key),
            lambda: _fetch_credit(key),
            _fetch_shiller,
            _fetch_sentiment,
        ]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = [pool.submit(copy_context().run, job) for job in jobs]
            result = {}
            for future in futures:
                result.update(future.result())
        result["_fetched_at"] = datetime.now(timezone.utc).isoformat()
        return result
    finally:
        _PROXY.reset(token)


def fetch_all(ticker="VOO", fred_api_key=None, proxy=None, include_macro=True):
    """命令行/外部调用的统一入口，关闭宏观获取时不发出宏观请求。"""
    with ThreadPoolExecutor(max_workers=2) as pool:
        market = pool.submit(fetch_market_data, ticker, proxy)
        macro = pool.submit(fetch_macro_data, fred_api_key, proxy) if include_macro else None
        result = macro.result() if macro else {}
        result["market"] = market.result()
    return result


if __name__ == "__main__":
    import os
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).with_name(".env"))
    print("数据源连通性自测")
    for name, item in fetch_all(fred_api_key=os.environ.get("FRED_API_KEY")).items():
        if not isinstance(item, dict):
            continue
        if item.get("ok"):
            value = item.get("price", item.get("value", item.get("inverted_within_18m")))
            print(f"[OK] {name}: {value} | as_of={item.get('as_of')} ({item.get('source', '')})")
        else:
            print(f"[--] {name}: {item.get('error', '')}")
