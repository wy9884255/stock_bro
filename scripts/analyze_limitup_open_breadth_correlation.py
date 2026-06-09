#!/usr/bin/env python
"""
Analyze correlation between next-day opening premium of recognition limit-up names
and same-day market breadth.

Definition:
- Recognition limit-up names: rows in candidate_leaders_YYYYMMDD.csv whose source
  contains "涨停池" or "连板高度".
- Opening premium: next trading day's open / recognition day's close - 1.
- Market breadth date: the same next trading day.
"""

from __future__ import annotations

import argparse
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
CANDIDATE_DIR = DATA_DIR / "candidate-leaders"
BREADTH_DIR = DATA_DIR / "market-breadth"
OUTPUT_DIR = DATA_DIR / "correlation-analysis"
CACHE_DIR = DATA_DIR / "cache"


def ymd(value: str) -> str:
    return value.replace("-", "")


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def plus_days(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y%m%d") + timedelta(days=days)).strftime("%Y%m%d")


def minus_days(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y%m%d") - timedelta(days=days)).strftime("%Y%m%d")


def ensure_dirs() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def symbol(code: str) -> str:
    if code.startswith(("60", "68", "69", "90")):
        return f"sh{code}"
    if code.startswith(("00", "20", "30", "12", "15")):
        return f"sz{code}"
    if code.startswith(("43", "83", "87", "88", "92")):
        return f"bj{code}"
    return code


def cache_path(code: str, start_date: str, end_date: str) -> Path:
    return CACHE_DIR / f"limitup_open_corr_{code}_{start_date}_{end_date}.csv"


def fetch_daily(code: str, start_date: str, end_date: str) -> pd.DataFrame | None:
    path = cache_path(code, start_date, end_date)
    if path.exists():
        try:
            return pd.read_csv(path, dtype={"code": str})
        except Exception:
            path.unlink(missing_ok=True)

    try:
        df = ak.stock_zh_a_hist_tx(symbol=symbol(code), start_date=start_date, end_date=end_date, adjust="")
    except Exception:
        try:
            df = ak.stock_zh_a_daily(symbol=symbol(code), start_date=start_date, end_date=end_date)
        except Exception:
            return None

    if df is None or df.empty:
        return None
    df = df[["date", "open", "close", "high", "low", "amount"]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d")
    df["code"] = code
    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return df


def trade_date_map(end_date: str) -> dict[str, str]:
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    dates = [d for d in dates if d <= end_date]
    return {d: dates[i + 1] for i, d in enumerate(dates[:-1])}


def load_inputs(end_date: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = pd.read_csv(CANDIDATE_DIR / f"candidate_leaders_{end_date}.csv", dtype={"date": str, "code": str})
    breadth = pd.read_csv(BREADTH_DIR / f"market_breadth_{end_date}.csv", dtype={"date": str})
    candidates["date"] = candidates["date"].astype(str)
    candidates["code"] = candidates["code"].astype(str).str.zfill(6)
    breadth["date"] = breadth["date"].astype(str)
    return candidates, breadth


def fetch_histories(limitup: pd.DataFrame, end_date: str, workers: int) -> pd.DataFrame:
    start_date = minus_days(limitup["date"].min(), 10)
    fetch_end = plus_days(end_date, 1)
    codes = sorted(limitup["code"].unique())

    frames = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_daily, code, start_date, fetch_end): code for code in codes}
        for idx, future in enumerate(as_completed(futures), start=1):
            if idx % 40 == 0:
                print(f"  limit-up open history progress {idx}/{len(codes)}")
            df = future.result()
            if df is not None and not df.empty:
                frames.append(df)
    if not frames:
        return pd.DataFrame()

    hist = pd.concat(frames, ignore_index=True)
    hist["date"] = pd.to_datetime(hist["date"]).dt.strftime("%Y%m%d")
    hist["open"] = pd.to_numeric(hist["open"], errors="coerce")
    hist["close"] = pd.to_numeric(hist["close"], errors="coerce")
    return hist[["date", "code", "open", "close"]]


def positive_rate(s: pd.Series) -> float:
    valid = s.dropna()
    if valid.empty:
        return math.nan
    return float((valid > 0).mean() * 100)


def compute(end_date: str, workers: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    candidates, breadth = load_inputs(end_date)
    limitup = candidates[
        candidates["source"].astype(str).str.contains("涨停池|连板高度", regex=True, na=False)
    ].copy()

    if limitup.empty:
        raise RuntimeError("No limit-up recognition candidates found.")

    nmap = trade_date_map(end_date)
    limitup["next_date"] = limitup["date"].map(nmap)
    limitup = limitup[limitup["next_date"].notna()].copy()
    hist = fetch_histories(limitup, end_date, workers)
    if hist.empty:
        raise RuntimeError("No history data fetched.")

    day0 = hist.rename(columns={"date": "date", "close": "signal_close"})
    next_day = hist.rename(columns={"date": "next_date", "open": "next_open"})

    detail = limitup.merge(day0[["date", "code", "signal_close"]], on=["date", "code"], how="left")
    detail = detail.merge(next_day[["next_date", "code", "next_open"]], on=["next_date", "code"], how="left")
    detail["next_open_premium_pct"] = (detail["next_open"] / detail["signal_close"] - 1) * 100

    daily = (
        detail.dropna(subset=["next_open_premium_pct"])
        .groupby("next_date")
        .agg(
            limitup_count=("code", "count"),
            avg_next_open_premium_pct=("next_open_premium_pct", "mean"),
            median_next_open_premium_pct=("next_open_premium_pct", "median"),
            positive_open_rate=("next_open_premium_pct", positive_rate),
            max_next_open_premium_pct=("next_open_premium_pct", "max"),
            min_next_open_premium_pct=("next_open_premium_pct", "min"),
        )
        .reset_index()
        .rename(columns={"next_date": "date"})
    )
    merged = daily.merge(breadth, on="date", how="left")

    corr_rows = []
    for x in ["avg_next_open_premium_pct", "median_next_open_premium_pct", "positive_open_rate"]:
        for y in ["advance_decline_ratio", "up_pct", "median_pct_chg"]:
            valid = merged[[x, y]].dropna()
            corr_rows.append(
                {
                    "x": x,
                    "y": y,
                    "n": len(valid),
                    "pearson": valid[x].corr(valid[y], method="pearson") if len(valid) >= 3 else math.nan,
                    "spearman": valid[x].corr(valid[y], method="spearman") if len(valid) >= 3 else math.nan,
                }
            )
    corr = pd.DataFrame(corr_rows)
    return detail, merged, corr


def fmt_pct(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}%"


def fmt_num(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}"


def write_markdown(daily: pd.DataFrame, corr: pd.DataFrame, end_date: str) -> Path:
    path = OUTPUT_DIR / f"limitup_open_breadth_correlation_{end_date}.md"
    lines = [
        f"# 涨停辨识度股次日开盘溢价与市场涨跌比：截至 {end_date}",
        "",
        "口径：只取每日辨识度个股中来自涨停池/连板高度的部分；计算其第二天开盘价相对涨停日收盘价的溢价，并与第二天沪深 A 股涨跌比做相关性。",
        "",
        "## 相关性",
        "",
        "| 开盘指标 | 市场指标 | 样本数 | Pearson | Spearman |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for row in corr.itertuples(index=False):
        lines.append(f"| {row.x} | {row.y} | {row.n} | {fmt_num(row.pearson)} | {fmt_num(row.spearman)} |")

    lines.extend(
        [
            "",
            "## 每日明细",
            "",
            "| 日期 | 涨停辨识度股数 | 平均次日开盘溢价 | 中位开盘溢价 | 开盘正反馈率 | 全市场涨跌比 | 上涨占比 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in daily.sort_values("date").itertuples(index=False):
        lines.append(
            f"| {row.date} | {row.limitup_count} | {fmt_pct(row.avg_next_open_premium_pct)} | "
            f"{fmt_pct(row.median_next_open_premium_pct)} | {fmt_pct(row.positive_open_rate)} | "
            f"{fmt_num(row.advance_decline_ratio)} | {fmt_pct(row.up_pct)} |"
        )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze limit-up recognition open premium vs breadth.")
    parser.add_argument("--end-date", default=today_ymd(), help="YYYYMMDD")
    parser.add_argument("--workers", type=int, default=16)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    end_date = ymd(args.end_date)
    ensure_dirs()
    detail, daily, corr = compute(end_date, args.workers)

    detail_path = OUTPUT_DIR / f"limitup_open_detail_{end_date}.csv"
    daily_path = OUTPUT_DIR / f"limitup_open_daily_{end_date}.csv"
    corr_path = OUTPUT_DIR / f"limitup_open_breadth_correlation_{end_date}.csv"
    md_path = write_markdown(daily, corr, end_date)

    detail.to_csv(detail_path, index=False, encoding="utf-8-sig")
    daily.to_csv(daily_path, index=False, encoding="utf-8-sig")
    corr.to_csv(corr_path, index=False, encoding="utf-8-sig")

    print(f"Detail CSV: {detail_path}")
    print(f"Daily CSV:  {daily_path}")
    print(f"Corr CSV:   {corr_path}")
    print(f"Markdown:   {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

