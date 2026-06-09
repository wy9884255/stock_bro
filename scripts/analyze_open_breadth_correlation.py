#!/usr/bin/env python
"""
Analyze whether recognition-stock opening returns correlate with same-day market breadth.

Two views:
1. same_day: recognition candidates dated T, opening return on T vs market breadth on T.
2. prev_to_today: recognition candidates dated T-1, opening return on T vs market breadth on T.

The second view is closer to a practical morning signal.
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
    return CACHE_DIR / f"open_corr_tx_{code}_{start_date}_{end_date}.csv"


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


def build_stock_open_returns(candidates: pd.DataFrame, end_date: str, workers: int) -> pd.DataFrame:
    start_date = minus_days(candidates["date"].min(), 14)
    fetch_end = plus_days(end_date, 1)
    codes = sorted(candidates["code"].dropna().unique())

    frames = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_daily, code, start_date, fetch_end): code for code in codes}
        for idx, future in enumerate(as_completed(futures), start=1):
            if idx % 50 == 0:
                print(f"  open-return history progress {idx}/{len(codes)}")
            df = future.result()
            if df is not None and not df.empty:
                frames.append(df)

    if not frames:
        return pd.DataFrame()

    hist = pd.concat(frames, ignore_index=True)
    hist["date"] = pd.to_datetime(hist["date"]).dt.strftime("%Y%m%d")
    hist["open"] = pd.to_numeric(hist["open"], errors="coerce")
    hist["close"] = pd.to_numeric(hist["close"], errors="coerce")
    hist = hist.sort_values(["code", "date"])
    hist["prev_close"] = hist.groupby("code")["close"].shift(1)
    hist["open_return_pct"] = (hist["open"] / hist["prev_close"] - 1) * 100
    return hist[["date", "code", "open", "prev_close", "open_return_pct"]]


def aggregate_open_signal(rows: pd.DataFrame, label: str) -> pd.DataFrame:
    if rows.empty:
        return pd.DataFrame()

    def positive_rate(s: pd.Series) -> float:
        valid = s.dropna()
        if valid.empty:
            return math.nan
        return float((valid > 0).mean() * 100)

    out = (
        rows.groupby("signal_date")
        .agg(
            signal_count=("code", "count"),
            avg_open_return_pct=("open_return_pct", "mean"),
            median_open_return_pct=("open_return_pct", "median"),
            positive_open_rate=("open_return_pct", positive_rate),
            max_open_return_pct=("open_return_pct", "max"),
            min_open_return_pct=("open_return_pct", "min"),
        )
        .reset_index()
        .rename(columns={"signal_date": "date"})
    )
    out["view"] = label
    return out


def corr_table(merged: pd.DataFrame, view: str) -> pd.DataFrame:
    rows = []
    sub = merged[merged["view"] == view].copy()
    metrics_x = ["avg_open_return_pct", "median_open_return_pct", "positive_open_rate"]
    metrics_y = ["advance_decline_ratio", "up_pct", "median_pct_chg"]
    for x in metrics_x:
        for y in metrics_y:
            valid = sub[[x, y]].dropna()
            rows.append(
                {
                    "view": view,
                    "x": x,
                    "y": y,
                    "n": len(valid),
                    "pearson": valid[x].corr(valid[y], method="pearson") if len(valid) >= 3 else math.nan,
                    "spearman": valid[x].corr(valid[y], method="spearman") if len(valid) >= 3 else math.nan,
                }
            )
    return pd.DataFrame(rows)


def fmt_pct(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}%"


def fmt_num(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}"


def write_markdown(merged: pd.DataFrame, corr: pd.DataFrame, end_date: str) -> Path:
    path = OUTPUT_DIR / f"open_breadth_correlation_{end_date}.md"
    lines = [
        f"# 辨识度股开盘收益与全市场涨跌比相关性：截至 {end_date}",
        "",
        "口径：辨识度股来自候选龙头池；市场宽度来自沪深 A 股涨跌比。北交所暂未纳入市场宽度。",
        "",
        "## 相关性结论",
        "",
        "| 口径 | 开盘指标 | 市场指标 | 样本数 | Pearson | Spearman |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    label_map = {
        "same_day": "当日辨识度股当日开盘",
        "prev_to_today": "前日辨识度股今日开盘",
    }
    for row in corr.itertuples(index=False):
        lines.append(
            f"| {label_map.get(row.view, row.view)} | {row.x} | {row.y} | {row.n} | "
            f"{fmt_num(row.pearson)} | {fmt_num(row.spearman)} |"
        )

    lines.extend(
        [
            "",
            "## 每日明细",
            "",
            "| 日期 | 口径 | 辨识度股数 | 平均开盘收益 | 开盘正反馈率 | 全市场涨跌比 | 全市场上涨占比 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in merged.sort_values(["date", "view"]).itertuples(index=False):
        lines.append(
            f"| {row.date} | {label_map.get(row.view, row.view)} | {row.signal_count} | "
            f"{fmt_pct(row.avg_open_return_pct)} | {fmt_pct(row.positive_open_rate)} | "
            f"{fmt_num(row.advance_decline_ratio)} | {fmt_pct(row.up_pct)} |"
        )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze open-return vs market-breadth correlation.")
    parser.add_argument("--end-date", default=today_ymd(), help="YYYYMMDD")
    parser.add_argument("--workers", type=int, default=16)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    end_date = ymd(args.end_date)
    ensure_dirs()

    candidates, breadth = load_inputs(end_date)
    open_returns = build_stock_open_returns(candidates, end_date, args.workers)
    if open_returns.empty:
        raise RuntimeError("No opening-return data fetched.")

    same = candidates[["date", "code"]].merge(open_returns, on=["date", "code"], how="left")
    same["signal_date"] = same["date"]
    same_agg = aggregate_open_signal(same.dropna(subset=["open_return_pct"]), "same_day")

    nmap = trade_date_map(end_date)
    prev = candidates[["date", "code"]].copy()
    prev["signal_date"] = prev["date"].map(nmap)
    prev = prev[prev["signal_date"].notna()].merge(
        open_returns.rename(columns={"date": "signal_date"}),
        on=["signal_date", "code"],
        how="left",
    )
    prev_agg = aggregate_open_signal(prev.dropna(subset=["open_return_pct"]), "prev_to_today")

    signals = pd.concat([same_agg, prev_agg], ignore_index=True)
    merged = signals.merge(breadth, on="date", how="left")
    corr = pd.concat([corr_table(merged, "same_day"), corr_table(merged, "prev_to_today")], ignore_index=True)

    detail_path = OUTPUT_DIR / f"open_breadth_daily_{end_date}.csv"
    corr_path = OUTPUT_DIR / f"open_breadth_correlation_{end_date}.csv"
    md_path = write_markdown(merged, corr, end_date)

    merged.to_csv(detail_path, index=False, encoding="utf-8-sig")
    corr.to_csv(corr_path, index=False, encoding="utf-8-sig")
    print(f"Detail CSV: {detail_path}")
    print(f"Corr CSV:   {corr_path}")
    print(f"Markdown:   {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

