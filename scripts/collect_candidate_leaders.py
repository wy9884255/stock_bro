#!/usr/bin/env python
"""
Collect daily A-share candidate leaders for the "leader / catch-up / switch" framework.

Data sources are fetched through AkShare:
- Eastmoney limit-up pool by date: stock_zt_pool_em
- Eastmoney strong stock pool by date: stock_zt_pool_strong_em
- A-share historical bars for rolling gain: stock_zh_a_hist

Hot-stock lists from Tonghuashun and Cailianshe generally do not provide a stable
historical public API. This script therefore keeps historical replay strictly to
date-addressable sources, and writes a separate section for sources that need
manual or future adapter integration.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
OUTPUT_DIR = DATA_DIR / "candidate-leaders"


@dataclass
class Candidate:
    date: str
    code: str
    name: str
    source: str
    rank: int | None = None
    board_count: int | None = None
    pct_chg: float | None = None
    rolling_gain: float | None = None
    amount: float | None = None
    industry: str | None = None
    reason: str | None = None
    note: str | None = None


def ymd(value: str) -> str:
    return value.replace("-", "")


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def ensure_dirs() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def read_trade_dates(end_date: str, trade_days: int, lookback_days: int) -> tuple[list[str], list[str]]:
    """Return target dates and a wider calendar used for rolling lookback."""
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    dates = [d for d in dates if d <= end_date]
    if not dates:
        raise RuntimeError(f"No trading dates found before or on {end_date}")

    target_dates = dates[-trade_days:]
    needed_count = trade_days + lookback_days + 10
    wide_dates = dates[-needed_count:]
    return target_dates, wide_dates


def safe_float(value) -> float | None:
    try:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        return float(value)
    except Exception:
        return None


def safe_int(value) -> int | None:
    try:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        return int(float(value))
    except Exception:
        return None


def fetch_limit_up_candidates(date: str, top_n: int) -> list[Candidate]:
    """Candidates from daily limit-up pool, emphasizing board height."""
    try:
        df = ak.stock_zt_pool_em(date=date)
    except Exception as exc:
        return [
            Candidate(
                date=date,
                code="",
                name="",
                source="limit_up_pool_error",
                note=f"{type(exc).__name__}: {exc}",
            )
        ]
    if df.empty:
        return []

    df = df.copy()
    df["连板数"] = pd.to_numeric(df.get("连板数"), errors="coerce").fillna(0).astype(int)
    df["成交额"] = pd.to_numeric(df.get("成交额"), errors="coerce")
    df = df.sort_values(["连板数", "成交额"], ascending=[False, False])

    # Keep top board-height names plus a few high-amount names for capacity leaders.
    selected = df.head(top_n)
    max_board = int(df["连板数"].max()) if not df.empty else 0
    high_board = df[df["连板数"] >= max(max_board - 1, 1)].head(top_n)
    selected = pd.concat([selected, high_board]).drop_duplicates(subset=["代码"]).head(top_n * 2)

    out: list[Candidate] = []
    for idx, row in selected.reset_index(drop=True).iterrows():
        out.append(
            Candidate(
                date=date,
                code=str(row.get("代码", "")).zfill(6),
                name=str(row.get("名称", "")),
                source="连板高度/涨停池",
                rank=idx + 1,
                board_count=safe_int(row.get("连板数")),
                pct_chg=safe_float(row.get("涨跌幅")),
                amount=safe_float(row.get("成交额")),
                industry=str(row.get("所属行业", "")),
                reason=str(row.get("涨停统计", "")),
            )
        )
    return out


def fetch_strong_pool_candidates(date: str, top_n: int) -> list[Candidate]:
    """Candidates from strong stock pool, useful for trend/20cm/new-high names."""
    try:
        df = ak.stock_zt_pool_strong_em(date=date)
    except Exception as exc:
        return [
            Candidate(
                date=date,
                code="",
                name="",
                source="strong_pool_error",
                note=f"{type(exc).__name__}: {exc}",
            )
        ]
    if df.empty:
        return []

    df = df.copy()
    df["成交额"] = pd.to_numeric(df.get("成交额"), errors="coerce")
    df["涨跌幅"] = pd.to_numeric(df.get("涨跌幅"), errors="coerce")
    df = df.sort_values(["涨跌幅", "成交额"], ascending=[False, False]).head(top_n)

    out: list[Candidate] = []
    for idx, row in df.reset_index(drop=True).iterrows():
        out.append(
            Candidate(
                date=date,
                code=str(row.get("代码", "")).zfill(6),
                name=str(row.get("名称", "")),
                source="强势股池/趋势与弹性",
                rank=idx + 1,
                pct_chg=safe_float(row.get("涨跌幅")),
                amount=safe_float(row.get("成交额")),
                industry=str(row.get("所属行业", "")),
                reason=str(row.get("入选理由", "")),
            )
        )
    return out


def stock_code_name(fallback: pd.DataFrame | None = None) -> pd.DataFrame:
    try:
        df = ak.stock_info_a_code_name()
    except Exception as exc:
        print(
            f"stock_info_a_code_name failed, fallback to stock_zh_a_spot_em: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        try:
            df = ak.stock_zh_a_spot_em()
        except Exception as second_exc:
            if fallback is not None and not fallback.empty:
                print(
                    "stock_zh_a_spot_em also failed; fallback to symbols already found in daily pools: "
                    f"{type(second_exc).__name__}: {second_exc}",
                    file=sys.stderr,
                )
                df = fallback.copy()
            else:
                raise

    code_col = "code" if "code" in df.columns else "代码"
    name_col = "name" if "name" in df.columns else "名称"
    if code_col not in df.columns or name_col not in df.columns:
        raise RuntimeError(f"Cannot locate code/name columns in stock list: {df.columns.tolist()}")

    out = df[[code_col, name_col]].copy()
    out.columns = ["code", "name"]
    out["code"] = out["code"].astype(str).str.zfill(6)
    return out


def history_cache_path(code: str, start_date: str, end_date: str) -> Path:
    return CACHE_DIR / f"hist_{code}_{start_date}_{end_date}.csv"


def fetch_one_history(code: str, start_date: str, end_date: str, adjust: str) -> pd.DataFrame | None:
    path = history_cache_path(code, start_date, end_date)
    if path.exists():
        try:
            return pd.read_csv(path, dtype={"股票代码": str, "代码": str})
        except Exception:
            path.unlink(missing_ok=True)

    try:
        df = ak.stock_zh_a_hist(
            symbol=code,
            period="daily",
            start_date=start_date,
            end_date=end_date,
            adjust=adjust,
        )
    except Exception:
        return None

    if df is None or df.empty:
        return None

    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.03)
    return df


def rolling_gain_candidates(
    target_dates: list[str],
    wide_dates: list[str],
    top_n: int,
    lookback_days: int,
    adjust: str,
    max_workers: int,
    universe_limit: int | None,
    fallback_universe: pd.DataFrame | None,
) -> list[Candidate]:
    """Compute top rolling gain names for each target date.

    This scans all A-share symbols by default. It is network-heavy, but cached.
    """
    codes = stock_code_name(fallback=fallback_universe)
    if universe_limit:
        codes = codes.head(universe_limit)

    start_date = wide_dates[0]
    end_date = target_dates[-1]
    frames: list[pd.DataFrame] = []

    print(f"Fetching historical bars for {len(codes)} symbols: {start_date} -> {end_date}", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(fetch_one_history, row.code, start_date, end_date, adjust): (row.code, row.name)
            for row in codes.itertuples(index=False)
        }
        done = 0
        for future in as_completed(futures):
            code, name = futures[future]
            done += 1
            if done % 200 == 0:
                print(f"  history progress: {done}/{len(codes)}", file=sys.stderr)
            df = future.result()
            if df is None or df.empty or "日期" not in df.columns or "收盘" not in df.columns:
                continue
            tmp = df[["日期", "收盘", "成交额"]].copy()
            tmp["code"] = code
            tmp["name"] = name
            tmp["date"] = pd.to_datetime(tmp["日期"]).dt.strftime("%Y%m%d")
            tmp["close"] = pd.to_numeric(tmp["收盘"], errors="coerce")
            tmp["amount"] = pd.to_numeric(tmp["成交额"], errors="coerce")
            frames.append(tmp[["date", "code", "name", "close", "amount"]])

    if not frames:
        return []

    all_hist = pd.concat(frames, ignore_index=True)
    all_hist = all_hist.sort_values(["code", "date"])
    all_hist["base_close"] = all_hist.groupby("code")["close"].shift(lookback_days)
    all_hist["rolling_gain"] = (all_hist["close"] / all_hist["base_close"] - 1) * 100
    all_hist = all_hist[all_hist["date"].isin(target_dates)]

    out: list[Candidate] = []
    for date in target_dates:
        daily = all_hist[all_hist["date"] == date].dropna(subset=["rolling_gain"])
        daily = daily.sort_values(["rolling_gain", "amount"], ascending=[False, False]).head(top_n)
        for idx, row in daily.reset_index(drop=True).iterrows():
            out.append(
                Candidate(
                    date=date,
                    code=str(row["code"]).zfill(6),
                    name=str(row["name"]),
                    source=f"近{lookback_days}交易日涨幅榜",
                    rank=idx + 1,
                    rolling_gain=safe_float(row["rolling_gain"]),
                    amount=safe_float(row["amount"]),
                    reason=f"rolling_gain_rank_{idx + 1}",
                )
            )
    return out


def dedupe_candidates(items: Iterable[Candidate]) -> pd.DataFrame:
    rows = [asdict(item) for item in items]
    df = pd.DataFrame(rows)
    if df.empty:
        return df

    error_mask = df["source"].astype(str).str.endswith("_error")
    normal = df[~error_mask].copy()
    errors = df[error_mask].copy()

    if not normal.empty:
        grouped = (
            normal.groupby(["date", "code", "name"], dropna=False)
            .agg(
                source=("source", lambda s: "；".join(sorted(set(map(str, s))))),
                rank=("rank", "min"),
                board_count=("board_count", "max"),
                pct_chg=("pct_chg", "max"),
                rolling_gain=("rolling_gain", "max"),
                amount=("amount", "max"),
                industry=("industry", lambda s: next((x for x in s if isinstance(x, str) and x), "")),
                reason=("reason", lambda s: "；".join(sorted(set(str(x) for x in s if pd.notna(x) and str(x))))),
                note=("note", lambda s: "；".join(sorted(set(str(x) for x in s if pd.notna(x) and str(x))))),
            )
            .reset_index()
        )
    else:
        grouped = normal

    out = pd.concat([grouped, errors], ignore_index=True)
    out = out.sort_values(
        ["date", "board_count", "rolling_gain", "pct_chg", "amount"],
        ascending=[True, False, False, False, False],
        na_position="last",
    )
    return out


def md_cell(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_outputs(df: pd.DataFrame, end_date: str, target_dates: list[str]) -> tuple[Path, Path, Path]:
    csv_path = OUTPUT_DIR / f"candidate_leaders_{end_date}.csv"
    json_path = OUTPUT_DIR / f"candidate_leaders_{end_date}.json"
    md_path = OUTPUT_DIR / f"candidate_leaders_{end_date}.md"

    df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    df.to_json(json_path, orient="records", force_ascii=False, indent=2)

    lines: list[str] = []
    lines.append(f"# 候选龙头回看：截至 {end_date}")
    lines.append("")
    lines.append("> 来源：涨停池、强势股池、滚动涨幅榜。热股历史榜如同花顺/财联社需稳定历史接口或手工补录。")
    lines.append("")
    if df.empty:
        lines.append("无数据。")
    else:
        for date in target_dates:
            daily = df[df["date"] == date] if "date" in df.columns else pd.DataFrame()
            if not daily.empty:
                daily = daily[daily["code"].astype(str) != ""]
            lines.append(f"## {date}")
            if daily.empty:
                lines.append("")
                lines.append("接口无数据或无候选。")
                lines.append("")
                continue
            show = daily.head(12)
            lines.append("")
            lines.append("| 标的 | 来源 | 连板 | 涨跌幅 | 近30日涨幅 | 行业 | 理由 |")
            lines.append("| --- | --- | ---: | ---: | ---: | --- | --- |")
            for row in show.itertuples(index=False):
                board = "" if pd.isna(row.board_count) else int(row.board_count)
                pct = "" if pd.isna(row.pct_chg) else f"{row.pct_chg:.2f}%"
                gain = "" if pd.isna(row.rolling_gain) else f"{row.rolling_gain:.2f}%"
                lines.append(
                    f"| {md_cell(row.code)} {md_cell(row.name)} | {md_cell(row.source)} | {board} | {pct} | {gain} | "
                    f"{md_cell(row.industry)} | {md_cell(row.reason)} |"
                )
            lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return csv_path, json_path, md_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect daily candidate A-share leaders.")
    parser.add_argument("--end-date", default=today_ymd(), help="End trading date, YYYYMMDD. Default: today.")
    parser.add_argument("--trade-days", type=int, default=30, help="Number of recent trading days to scan.")
    parser.add_argument("--top-n", type=int, default=8, help="Top candidates per source per day.")
    parser.add_argument("--lookback-days", type=int, default=30, help="Rolling trading-day window for gain ranking.")
    parser.add_argument("--adjust", default="qfq", choices=["", "qfq", "hfq"], help="Historical price adjustment.")
    parser.add_argument("--skip-rolling-gain", action="store_true", help="Skip all-A rolling gain ranking.")
    parser.add_argument("--workers", type=int, default=12, help="Workers for historical-bar fetching.")
    parser.add_argument(
        "--universe-limit",
        type=int,
        default=None,
        help="Debug only: limit number of A-share symbols for rolling gain.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ensure_dirs()
    end_date = ymd(args.end_date)
    target_dates, wide_dates = read_trade_dates(end_date, args.trade_days, args.lookback_days)

    items: list[Candidate] = []
    for idx, date in enumerate(target_dates, start=1):
        print(f"[{idx}/{len(target_dates)}] fetching daily pools {date}", file=sys.stderr)
        items.extend(fetch_limit_up_candidates(date, args.top_n))
        items.extend(fetch_strong_pool_candidates(date, args.top_n))

    fallback_universe = pd.DataFrame(
        [
            {"code": item.code, "name": item.name}
            for item in items
            if item.code and item.name and not item.source.endswith("_error")
        ]
    ).drop_duplicates()

    if not args.skip_rolling_gain:
        items.extend(
            rolling_gain_candidates(
                target_dates=target_dates,
                wide_dates=wide_dates,
                top_n=args.top_n,
                lookback_days=args.lookback_days,
                adjust=args.adjust,
                max_workers=args.workers,
                universe_limit=args.universe_limit,
                fallback_universe=fallback_universe,
            )
        )

    df = dedupe_candidates(items)
    csv_path, json_path, md_path = write_outputs(df, end_date, target_dates)

    print(f"CSV:  {csv_path}")
    print(f"JSON: {json_path}")
    print(f"MD:   {md_path}")
    print(f"Rows: {len(df)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
