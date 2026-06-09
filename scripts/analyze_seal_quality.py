#!/usr/bin/env python
"""
Measure previous-day limit-up seal quality for recognition names.

Inputs:
- data/candidate-leaders/candidate_leaders_YYYYMMDD.csv
- data/market-breadth/market_breadth_YYYYMMDD.csv

Outputs:
- data/correlation-analysis/seal_quality_detail_YYYYMMDD.csv
- data/correlation-analysis/seal_quality_daily_YYYYMMDD.csv
- data/correlation-analysis/seal_quality_correlation_YYYYMMDD.csv
- data/correlation-analysis/seal_quality_report_YYYYMMDD.md

Seal-quality definition:
- Earlier first seal time is better.
- Earlier final seal time is better.
- Fewer board breaks are better.
- Higher seal cash / float market cap is better.
- Higher seal cash / traded amount is better.
- Higher board count is better.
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


def to_minutes(value) -> float:
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return math.nan
    text = text.zfill(6)
    try:
        hour = int(text[:2])
        minute = int(text[2:4])
        second = int(text[4:6])
    except ValueError:
        return math.nan
    return (hour * 60 + minute + second / 60) - (9 * 60 + 25)


def safe_numeric(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    for col in columns:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def normalize_yyyymmdd(series: pd.Series) -> pd.Series:
    text = series.astype(str).str.extract(r"(\d{8})", expand=False)
    return pd.to_datetime(text, format="%Y%m%d", errors="coerce").dt.strftime("%Y%m%d")


def fetch_zt_pool(date: str) -> pd.DataFrame:
    path = CACHE_DIR / f"zt_pool_{date}.csv"
    if path.exists():
        try:
            return pd.read_csv(path, dtype={"代码": str})
        except Exception:
            path.unlink(missing_ok=True)

    df = ak.stock_zt_pool_em(date=date)
    if df is None or df.empty:
        return pd.DataFrame()
    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.05)
    return df


def fetch_zt_pools(dates: list[str], workers: int) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_zt_pool, date): date for date in dates}
        for future in as_completed(futures):
            date = futures[future]
            try:
                df = future.result()
            except Exception as exc:
                print(f"zt pool failed {date}: {type(exc).__name__}: {exc}")
                continue
            if df is not None and not df.empty:
                df = df.copy()
                df["date"] = date
                frames.append(df)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out["代码"] = out["代码"].astype(str).str.zfill(6)
    return out


def trade_date_map(end_date: str) -> dict[str, str]:
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    dates = [d for d in dates if d <= end_date]
    return {d: dates[i + 1] for i, d in enumerate(dates[:-1])}


def history_cache_path(code: str, start_date: str, end_date: str) -> Path:
    return CACHE_DIR / f"seal_quality_hist_{code}_{start_date}_{end_date}.csv"


def fetch_daily(code: str, start_date: str, end_date: str) -> pd.DataFrame | None:
    path = history_cache_path(code, start_date, end_date)
    if path.exists():
        try:
            cached = pd.read_csv(path, dtype={"date": str, "code": str})
            cached["date"] = normalize_yyyymmdd(cached["date"])
            cached["code"] = cached["code"].astype(str).str.zfill(6)
            return cached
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

    df = df[["date", "open", "close"]].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d")
    df["code"] = code
    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return df


def fetch_histories(codes: list[str], start_date: str, end_date: str, workers: int) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_daily, code, start_date, end_date): code for code in codes}
        for idx, future in enumerate(as_completed(futures), start=1):
            if idx % 40 == 0:
                print(f"  daily history progress {idx}/{len(codes)}")
            df = future.result()
            if df is not None and not df.empty:
                frames.append(df)
    if not frames:
        return pd.DataFrame()
    hist = pd.concat(frames, ignore_index=True)
    hist["date"] = normalize_yyyymmdd(hist["date"])
    hist["code"] = hist["code"].astype(str).str.zfill(6)
    hist["open"] = pd.to_numeric(hist["open"], errors="coerce")
    hist["close"] = pd.to_numeric(hist["close"], errors="coerce")
    return hist


def percentile_score(series: pd.Series, ascending: bool) -> pd.Series:
    valid = pd.to_numeric(series, errors="coerce")
    if valid.notna().sum() <= 1:
        return pd.Series(50.0, index=series.index)
    return valid.rank(pct=True, ascending=ascending) * 100


def add_quality_scores(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["first_seal_minutes"] = df["首次封板时间"].apply(to_minutes)
    df["last_seal_minutes"] = df["最后封板时间"].apply(to_minutes)
    df = safe_numeric(df, ["封板资金", "流通市值", "成交额", "炸板次数", "连板数", "换手率"])
    df["seal_cash_to_float_mcap"] = df["封板资金"] / df["流通市值"] * 100
    df["seal_cash_to_amount"] = df["封板资金"] / df["成交额"] * 100

    scored: list[pd.DataFrame] = []
    for _, day in df.groupby("date", sort=False):
        day = day.copy()
        day["score_first_seal"] = percentile_score(day["first_seal_minutes"], ascending=False)
        day["score_last_seal"] = percentile_score(day["last_seal_minutes"], ascending=False)
        day["score_no_break"] = percentile_score(day["炸板次数"], ascending=False)
        day["score_order_float"] = percentile_score(day["seal_cash_to_float_mcap"], ascending=True)
        day["score_order_amount"] = percentile_score(day["seal_cash_to_amount"], ascending=True)
        day["score_board_count"] = percentile_score(day["连板数"], ascending=True)
        day["seal_quality_score"] = (
            day["score_first_seal"] * 0.25
            + day["score_no_break"] * 0.25
            + day["score_order_float"] * 0.20
            + day["score_order_amount"] * 0.15
            + day["score_board_count"] * 0.10
            + day["score_last_seal"] * 0.05
        )
        scored.append(day)
    return pd.concat(scored, ignore_index=True)


def load_inputs(end_date: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = pd.read_csv(CANDIDATE_DIR / f"candidate_leaders_{end_date}.csv", dtype={"date": str, "code": str})
    breadth = pd.read_csv(BREADTH_DIR / f"market_breadth_{end_date}.csv", dtype={"date": str})
    candidates["date"] = candidates["date"].astype(str)
    candidates["code"] = candidates["code"].astype(str).str.zfill(6)
    breadth["date"] = breadth["date"].astype(str)
    return candidates, breadth


def positive_rate(s: pd.Series) -> float:
    valid = s.dropna()
    if valid.empty:
        return math.nan
    return float((valid > 0).mean() * 100)


def compute(end_date: str, workers: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    candidates, breadth = load_inputs(end_date)
    limitup = candidates[
        candidates["source"].astype(str).str.contains("涨停池|连板高度", regex=True, na=False)
        & candidates["code"].astype(str).str.match(r"^\d{6}$", na=False)
    ].copy()
    if limitup.empty:
        raise RuntimeError("No limit-up recognition candidates found.")

    zt = fetch_zt_pools(sorted(limitup["date"].unique()), workers)
    if zt.empty:
        raise RuntimeError("No zt pool data fetched.")
    zt = add_quality_scores(zt)

    quality_cols = [
        "date",
        "代码",
        "封板资金",
        "流通市值",
        "换手率",
        "首次封板时间",
        "最后封板时间",
        "炸板次数",
        "涨停统计",
        "连板数",
        "first_seal_minutes",
        "last_seal_minutes",
        "seal_cash_to_float_mcap",
        "seal_cash_to_amount",
        "seal_quality_score",
        "score_first_seal",
        "score_no_break",
        "score_order_float",
        "score_order_amount",
        "score_board_count",
        "score_last_seal",
    ]
    detail = limitup.merge(
        zt[quality_cols].rename(columns={"代码": "code"}),
        on=["date", "code"],
        how="left",
        suffixes=("", "_zt"),
    )

    nmap = trade_date_map(end_date)
    detail["next_date"] = detail["date"].map(nmap)
    start_date = minus_days(detail["date"].min(), 5)
    fetch_end = plus_days(end_date, 1)
    hist = fetch_histories(sorted(detail["code"].unique()), start_date, fetch_end, workers)
    if hist.empty:
        raise RuntimeError("No daily history fetched.")

    day0 = hist.rename(columns={"close": "signal_close"})
    next_day = hist.rename(columns={"date": "next_date", "open": "next_open"})
    detail = detail.merge(day0[["date", "code", "signal_close"]], on=["date", "code"], how="left")
    detail = detail.merge(next_day[["next_date", "code", "next_open"]], on=["next_date", "code"], how="left")
    detail["next_open_premium_pct"] = (detail["next_open"] / detail["signal_close"] - 1) * 100

    daily = (
        detail.dropna(subset=["seal_quality_score", "next_open_premium_pct"])
        .groupby("next_date")
        .agg(
            prev_date=("date", "first"),
            sample_size=("code", "count"),
            avg_seal_quality_score=("seal_quality_score", "mean"),
            median_seal_quality_score=("seal_quality_score", "median"),
            avg_first_seal_minutes=("first_seal_minutes", "mean"),
            avg_break_count=("炸板次数", "mean"),
            avg_seal_cash_to_float_mcap=("seal_cash_to_float_mcap", "mean"),
            avg_seal_cash_to_amount=("seal_cash_to_amount", "mean"),
            avg_next_open_premium_pct=("next_open_premium_pct", "mean"),
            median_next_open_premium_pct=("next_open_premium_pct", "median"),
            positive_open_rate=("next_open_premium_pct", positive_rate),
        )
        .reset_index()
        .rename(columns={"next_date": "date"})
    )
    daily = daily.merge(breadth, on="date", how="left")

    corr_rows: list[dict[str, object]] = []
    daily_pairs = [
        ("avg_seal_quality_score", "avg_next_open_premium_pct"),
        ("avg_seal_quality_score", "positive_open_rate"),
        ("avg_seal_quality_score", "advance_decline_ratio"),
        ("avg_seal_quality_score", "up_pct"),
        ("avg_first_seal_minutes", "avg_next_open_premium_pct"),
        ("avg_break_count", "avg_next_open_premium_pct"),
        ("avg_seal_cash_to_float_mcap", "avg_next_open_premium_pct"),
        ("avg_seal_cash_to_amount", "avg_next_open_premium_pct"),
    ]
    for x, y in daily_pairs:
        valid = daily[[x, y]].dropna()
        corr_rows.append(
            {
                "level": "daily",
                "x": x,
                "y": y,
                "n": len(valid),
                "pearson": valid[x].corr(valid[y], method="pearson") if len(valid) >= 3 else math.nan,
                "spearman": valid[x].corr(valid[y], method="spearman") if len(valid) >= 3 else math.nan,
            }
        )

    stock_pairs = [
        ("seal_quality_score", "next_open_premium_pct"),
        ("first_seal_minutes", "next_open_premium_pct"),
        ("炸板次数", "next_open_premium_pct"),
        ("seal_cash_to_float_mcap", "next_open_premium_pct"),
        ("seal_cash_to_amount", "next_open_premium_pct"),
        ("连板数", "next_open_premium_pct"),
    ]
    for x, y in stock_pairs:
        valid = detail[[x, y]].dropna()
        corr_rows.append(
            {
                "level": "stock",
                "x": x,
                "y": y,
                "n": len(valid),
                "pearson": valid[x].corr(valid[y], method="pearson") if len(valid) >= 3 else math.nan,
                "spearman": valid[x].corr(valid[y], method="spearman") if len(valid) >= 3 else math.nan,
            }
        )
    corr = pd.DataFrame(corr_rows)
    return detail, daily, corr


def fmt_pct(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}%"


def fmt_num(value) -> str:
    if pd.isna(value):
        return ""
    return f"{float(value):.2f}"


def write_markdown(detail: pd.DataFrame, daily: pd.DataFrame, corr: pd.DataFrame, end_date: str) -> Path:
    path = OUTPUT_DIR / f"seal_quality_report_{end_date}.md"
    lines = [
        f"# 前一日涨停辨识度股封板质量分析：截至 {end_date}",
        "",
        "口径：只取每日辨识度个股中来自涨停池/连板高度的部分，补充东方财富涨停池的封板资金、首次封板时间、最后封板时间、炸板次数、连板数等字段。",
        "",
        "封板质量得分：首次封板越早、炸板越少、封板资金/流通市值越高、封板资金/成交额越高、连板数越高、最后封板越早，得分越高。得分按当日涨停池内分位数计算，范围约 0-100。",
        "",
        "## 相关性",
        "",
        "| 层级 | X | Y | 样本数 | Pearson | Spearman |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    for row in corr.itertuples(index=False):
        lines.append(f"| {row.level} | {row.x} | {row.y} | {row.n} | {fmt_num(row.pearson)} | {fmt_num(row.spearman)} |")

    lines.extend(
        [
            "",
            "## 每日聚合",
            "",
            "| 次日 | 前一日 | 样本数 | 平均封板质量 | 平均首次封板分钟 | 平均炸板次数 | 封单/流通市值 | 次日平均开盘溢价 | 次日涨跌比 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for row in daily.sort_values("date").itertuples(index=False):
        lines.append(
            f"| {row.date} | {row.prev_date} | {row.sample_size} | {fmt_num(row.avg_seal_quality_score)} | "
            f"{fmt_num(row.avg_first_seal_minutes)} | {fmt_num(row.avg_break_count)} | "
            f"{fmt_pct(row.avg_seal_cash_to_float_mcap)} | {fmt_pct(row.avg_next_open_premium_pct)} | "
            f"{fmt_num(row.advance_decline_ratio)} |"
        )

    top = detail.dropna(subset=["seal_quality_score"]).sort_values(["date", "seal_quality_score"], ascending=[False, False]).head(20)
    lines.extend(
        [
            "",
            "## 最近高封板质量样本",
            "",
            "| 日期 | 代码 | 名称 | 连板 | 封板质量 | 首封 | 末封 | 炸板 | 封单/流通市值 | 次日开盘溢价 |",
            "| --- | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: |",
        ]
    )
    for row in top.itertuples(index=False):
        lines.append(
            f"| {row.date} | {row.code} | {row.name} | {fmt_num(row.连板数)} | {fmt_num(row.seal_quality_score)} | "
            f"{row.首次封板时间} | {row.最后封板时间} | {fmt_num(row.炸板次数)} | "
            f"{fmt_pct(row.seal_cash_to_float_mcap)} | {fmt_pct(row.next_open_premium_pct)} |"
        )

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze previous-day limit-up seal quality.")
    parser.add_argument("--end-date", default=today_ymd(), help="YYYYMMDD")
    parser.add_argument("--workers", type=int, default=16)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    end_date = ymd(args.end_date)
    ensure_dirs()
    detail, daily, corr = compute(end_date, args.workers)

    detail_path = OUTPUT_DIR / f"seal_quality_detail_{end_date}.csv"
    daily_path = OUTPUT_DIR / f"seal_quality_daily_{end_date}.csv"
    corr_path = OUTPUT_DIR / f"seal_quality_correlation_{end_date}.csv"
    md_path = write_markdown(detail, daily, corr, end_date)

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
