"""生成或更新仓库内置轻量历史基线文件 baseline_history.json。

用于：
1. 免 FRED_API_KEY 或离线/手动情景下，提供 40 年 BAA10Y 历史分位锚点（101 个分位点）；
2. Multpl 不可用时，提供 Shiller CAPE 基线及对应 S&P 500 基准价用于价格缩放估算；
3. 无 FRED key 时，提供最近一次美债 10Y-2Y 18 个月倒挂状态基线。

用法：
    python scripts/update_baseline.py
"""

from __future__ import annotations

import argparse
import io
import json
import os
import ssl
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
import pandas as pd
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = ROOT / "baseline_history.json"
SSL_CTX = ssl.create_default_context()
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=timeout) as resp:
        return resp.read()


def _fetch_fred(series_id: str, api_key: str, start: str = "1986-01-01") -> pd.Series:
    url = "https://api.stlouisfed.org/fred/series/observations?" + urlencode(
        {
            "series_id": series_id,
            "api_key": api_key,
            "file_type": "json",
            "observation_start": start,
            "sort_order": "asc",
        }
    )
    data = json.loads(_http_get(url))
    rows = []
    for obs in data.get("observations", []):
        val = obs.get("value", ".")
        if val not in (".", "", None):
            rows.append((pd.Timestamp(obs["date"]), float(val)))
    if not rows:
        raise ValueError(f"FRED {series_id} returned no observations")
    idx, vals = zip(*rows)
    return pd.Series(vals, index=pd.DatetimeIndex(idx), name=series_id).sort_index()


def _quantile_grid(series: pd.Series) -> list[float]:
    values = series.dropna().to_numpy(dtype=float)
    probs = np.linspace(0.0, 1.0, 101)
    return [round(float(x), 4) for x in np.quantile(values, probs)]


def _parse_shiller_xls(raw: bytes) -> dict:
    df = pd.read_excel(io.BytesIO(raw), sheet_name="Data", skiprows=7)
    valid = []
    for _, row in df.iterrows():
        d, cape, price = row.get("Date"), row.get("CAPE"), row.get("P")
        if pd.isna(d) or pd.isna(cape) or pd.isna(price):
            continue
        try:
            yr, mo = f"{float(d):.2f}".split(".")
            dt = f"{int(yr):04d}-{int(mo):02d}-01"
            c_val, p_val = float(cape), float(price)
            if np.isfinite(c_val) and np.isfinite(p_val) and c_val > 0 and p_val > 0:
                valid.append((dt, c_val, p_val))
        except Exception:
            continue
    if not valid:
        raise ValueError("Shiller ie_data.xls parsed no valid CAPE rows")
    dt, cape, price = valid[-1]
    return {
        "cape": round(cape, 2),
        "sp500_price": round(price, 2),
        "as_of": dt,
        "source": "Yale Shiller ie_data.xls",
    }


def _fetch_shiller_baseline(local_xls: Path | None = None, existing: dict | None = None) -> dict:
    """从本地或 Yale Shiller 官方 ie_data.xls 提取最新有效 CAPE 及对应 S&P 500 价格。"""
    if local_xls is not None:
        return _parse_shiller_xls(local_xls.read_bytes())
    try:
        raw = _http_get(
            "https://img1.wsimg.com/blobby/go/e5e77e0b-59d1-44d9-ab25-4763ac982e53/downloads/ie_data.xls",
            timeout=60,
        )
        return _parse_shiller_xls(raw)
    except Exception as exc:
        if existing and isinstance(existing.get("shiller_cape"), dict):
            print(f"[WARN] Shiller 下载失败 ({exc})，保留现有基线。")
            return existing["shiller_cape"]
        raise


def build_baseline(
    api_key: str, *, local_xls: Path | None = None, existing: dict | None = None
) -> dict:
    baa = _fetch_fred("BAA10Y", api_key, start="1986-01-01")
    t10y2y = _fetch_fred("T10Y2Y", api_key, start="2020-01-01")
    trailing = t10y2y.tail(378)
    inverted_dates = trailing.index[trailing < -0.1]
    last_inv_all = t10y2y.index[t10y2y < -0.1]
    shiller = _fetch_shiller_baseline(local_xls=local_xls, existing=existing)

    return {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).date().isoformat(),
        "baa10y": {
            "source": "FRED BAA10Y",
            "start_date": baa.index.min().date().isoformat(),
            "end_date": baa.index.max().date().isoformat(),
            "sample_count": int(len(baa)),
            "quantiles_0_to_100": _quantile_grid(baa),
        },
        "hy_oas_reference": {
            "source": "Historical ICE BofA US High Yield OAS anchor (1997-2025)",
            "quantiles_0_to_100": [
                2.50, 2.75, 2.90, 3.00, 3.10, 3.18, 3.25, 3.31, 3.37, 3.43,
                3.49, 3.54, 3.60, 3.65, 3.70, 3.75, 3.80, 3.85, 3.90, 3.95,
                4.00, 4.05, 4.10, 4.15, 4.20, 4.25, 4.30, 4.35, 4.40, 4.45,
                4.50, 4.55, 4.60, 4.66, 4.72, 4.78, 4.84, 4.90, 4.96, 5.02,
                5.08, 5.14, 5.20, 5.27, 5.34, 5.41, 5.48, 5.55, 5.62, 5.70,
                5.78, 5.86, 5.94, 6.02, 6.10, 6.19, 6.28, 6.37, 6.46, 6.56,
                6.66, 6.76, 6.87, 6.98, 7.10, 7.22, 7.35, 7.48, 7.62, 7.77,
                7.92, 8.08, 8.25, 8.43, 8.62, 8.82, 9.03, 9.25, 9.50, 9.75,
                10.02, 10.30, 10.60, 10.95, 11.35, 11.80, 12.30, 12.85, 13.45, 14.10,
                14.80, 15.60, 16.50, 17.50, 18.60, 19.80, 20.50, 21.00, 21.40, 21.70,
                21.82,
            ],
        },
        "shiller_cape": shiller,
        "yield_curve": {
            "inverted_within_18m": bool(len(inverted_dates) > 0),
            "last_inverted_date": (
                last_inv_all.max().date().isoformat() if len(last_inv_all) > 0 else None
            ),
            "as_of": t10y2y.index.max().date().isoformat(),
            "source": "FRED T10Y2Y",
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="更新 baseline_history.json 轻量历史基线")
    parser.add_argument("--shiller-xls", type=Path, default=None, help="本地 Yale ie_data.xls 路径")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    api_key = (os.environ.get("FRED_API_KEY") or "").strip()
    if not api_key:
        raise SystemExit("缺少 FRED_API_KEY，请在 .env 或环境变量中配置后再运行。")
    existing = json.loads(BASELINE_PATH.read_text(encoding="utf-8")) if BASELINE_PATH.exists() else None
    payload = build_baseline(api_key, local_xls=args.shiller_xls, existing=existing)
    BASELINE_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"Updated {BASELINE_PATH.name}: BAA10Y {payload['baa10y']['sample_count']} rows "
        f"({payload['baa10y']['start_date']}..{payload['baa10y']['end_date']}), "
        f"Shiller CAPE={payload['shiller_cape']['cape']} ({payload['shiller_cape']['as_of']}), "
        f"Yield inverted_18m={payload['yield_curve']['inverted_within_18m']}"
    )


if __name__ == "__main__":
    main()
