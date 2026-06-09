#!/usr/bin/env python
"""
Collect market breadth for recent A-share trading days.

Current implementation uses SH + SZ A-share symbols because the local network
cannot access the BSE code-list endpoint reliably. The output labels this as
"沪深 A 股口径".
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
OUTPUT_DIR = DATA_DIR / "market-breadth"


def ymd(value: str) -> str:
    return value.replace("-", "")


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def plus_days(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y%m%d") + timedelta(days=days)).strftime("%Y%m%d")


def minus_days(date: str, days: int) -> str:
    return (datetime.strptime(date, "%Y%m%d") - timedelta(days=days)).strftime("%Y%m%d")


def ensure_dirs() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_sh_sz_codes() -> pd.DataFrame:
    sh = ak.stock_info_sh_name_code()[["证券代码", "证券简称"]].copy()
    sh.columns = ["code", "name"]

    sz = ak.stock_info_sz_name_code()[["A股代码", "A股简称"]].copy()
    sz.columns = ["code", "name"]

    out = pd.concat([sh, sz], ignore_index=True)
    out["code"] = out["code"].astype(str).str.zfill(6)
    out["name"] = out["name"].astype(str)
    out = out.drop_duplicates("code")
    return out


def symbol(code: str) -> str:
    if code.startswith(("60", "68", "69", "90")):
        return f"sh{code}"
    if code.startswith(("00", "20", "30", "12", "15")):
        return f"sz{code}"
    return code


def cache_path(code: str, start_date: str, end_date: str) -> Path:
    return CACHE_DIR / f"breadth_tx_daily_{code}_{start_date}_{end_date}.csv"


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

    df = df[["date", "open", "high", "low", "close", "amount"]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d")
    df["code"] = code
    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return df


def compute_breadth(frames: list[pd.DataFrame], start_keep: str, end_keep: str) -> pd.DataFrame:
    all_daily = pd.concat(frames, ignore_index=True)
    all_daily["date"] = (
        all_daily["date"].astype(str).str.replace("-", "", regex=False).str.extract(r"(\d{8})", expand=False)
    )
    all_daily = all_daily[all_daily["date"].notna()].copy()
    all_daily = all_daily.sort_values(["code", "date"])
    all_daily["close"] = pd.to_numeric(all_daily["close"], errors="coerce")
    all_daily["prev_close"] = all_daily.groupby("code")["close"].shift(1)
    all_daily["pct_chg"] = (all_daily["close"] / all_daily["prev_close"] - 1) * 100
    all_daily = all_daily[(all_daily["date"] >= start_keep) & (all_daily["date"] <= end_keep)].copy()
    all_daily = all_daily.dropna(subset=["pct_chg"])

    rows = []
    for date, day in all_daily.groupby("date"):
        up = int((day["pct_chg"] > 0).sum())
        down = int((day["pct_chg"] < 0).sum())
        flat = int((day["pct_chg"] == 0).sum())
        traded = int(len(day))
        rows.append(
            {
                "date": date,
                "scope": "沪深A股",
                "up_count": up,
                "down_count": down,
                "flat_count": flat,
                "traded_count": traded,
                "advance_decline_ratio": None if down == 0 else up / down,
                "up_pct": None if traded == 0 else up / traded * 100,
                "down_pct": None if traded == 0 else down / traded * 100,
                "median_pct_chg": float(day["pct_chg"].median()),
                "avg_pct_chg": float(day["pct_chg"].mean()),
            }
        )
    return pd.DataFrame(rows).sort_values("date")


def write_markdown(df: pd.DataFrame, end_date: str, calendar_days: int) -> Path:
    path = OUTPUT_DIR / f"market_breadth_{end_date}.md"
    lines = [
        f"# 过去 {calendar_days} 天每日涨跌比：截至 {end_date}",
        "",
        "口径：沪深 A 股。北交所代码表接口当前被代理阻断，暂未纳入。",
        "",
        "| 日期 | 上涨家数 | 下跌家数 | 平盘家数 | 涨跌比 | 上涨占比 | 中位涨跌幅 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in df.itertuples(index=False):
        ratio = "" if pd.isna(row.advance_decline_ratio) else f"{row.advance_decline_ratio:.2f}"
        up_pct = "" if pd.isna(row.up_pct) else f"{row.up_pct:.2f}%"
        median = "" if pd.isna(row.median_pct_chg) else f"{row.median_pct_chg:.2f}%"
        lines.append(
            f"| {row.date} | {row.up_count} | {row.down_count} | {row.flat_count} | "
            f"{ratio} | {up_pct} | {median} |"
        )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect SH/SZ A-share daily advance/decline ratio.")
    parser.add_argument("--end-date", default=today_ymd(), help="YYYYMMDD")
    parser.add_argument("--calendar-days", type=int, default=30)
    parser.add_argument("--workers", type=int, default=24)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ensure_dirs()
    end_date = ymd(args.end_date)
    start_keep = minus_days(end_date, args.calendar_days - 1)
    # Fetch earlier data so first kept day has previous close.
    fetch_start = minus_days(start_keep, 14)
    fetch_end = plus_days(end_date, 1)

    codes = load_sh_sz_codes()
    print(f"Fetching SH/SZ daily data for {len(codes)} symbols: {fetch_start} -> {fetch_end}", file=sys.stderr)

    frames: list[pd.DataFrame] = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(fetch_daily, row.code, fetch_start, fetch_end): row.code for row in codes.itertuples(index=False)}
        for idx, future in enumerate(as_completed(futures), start=1):
            if idx % 200 == 0:
                print(f"  progress {idx}/{len(codes)}", file=sys.stderr)
            df = future.result()
            if df is not None and not df.empty:
                frames.append(df)

    if not frames:
        raise RuntimeError("No daily data fetched.")

    breadth = compute_breadth(frames, start_keep, end_date)
    csv_path = OUTPUT_DIR / f"market_breadth_{end_date}.csv"
    json_path = OUTPUT_DIR / f"market_breadth_{end_date}.json"
    md_path = write_markdown(breadth, end_date, args.calendar_days)

    breadth.to_csv(csv_path, index=False, encoding="utf-8-sig")
    breadth.to_json(json_path, orient="records", force_ascii=False, indent=2)

    print(f"CSV:  {csv_path}")
    print(f"JSON: {json_path}")
    print(f"MD:   {md_path}")
    print(f"Rows: {len(breadth)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
