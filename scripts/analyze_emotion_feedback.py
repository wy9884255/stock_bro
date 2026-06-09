#!/usr/bin/env python
"""
Analyze next-day emotion feedback for candidate A-share leaders.

Input:
- data/candidate-leaders/candidate_leaders_YYYYMMDD.csv

Output:
- data/emotion-analysis/emotion_feedback_YYYYMMDD.csv
- data/emotion-analysis/emotion_summary_YYYYMMDD.csv
- data/emotion-analysis/emotion_feedback_YYYYMMDD.md
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
CANDIDATE_DIR = DATA_DIR / "candidate-leaders"
OUTPUT_DIR = DATA_DIR / "emotion-analysis"
CACHE_DIR = DATA_DIR / "cache"


def ymd(value: str) -> str:
    return value.replace("-", "")


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def ensure_dirs() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def read_trade_dates(end_date: str, extra_days: int = 10) -> list[str]:
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    dates = [d for d in dates if d <= end_date]
    return dates[-extra_days:] if extra_days else dates


def next_trade_date_map(dates: list[str]) -> dict[str, str]:
    return {date: dates[idx + 1] for idx, date in enumerate(dates[:-1])}


def history_cache_path(code: str, start_date: str, end_date: str, adjust: str) -> Path:
    suffix = adjust if adjust else "raw"
    return CACHE_DIR / f"emotion_hist_{code}_{start_date}_{end_date}_{suffix}.csv"


def code_to_daily_symbol(code: str) -> str:
    if code.startswith(("60", "68", "69", "90")):
        return f"sh{code}"
    if code.startswith(("00", "20", "30", "12", "15")):
        return f"sz{code}"
    if code.startswith(("43", "83", "87", "88", "92")):
        return f"bj{code}"
    return code


def fetch_history(code: str, start_date: str, end_date: str, adjust: str) -> pd.DataFrame | None:
    path = history_cache_path(code, start_date, end_date, adjust)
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
    except Exception as exc:
        print(f"eastmoney history failed {code}, trying stock_zh_a_daily: {type(exc).__name__}: {exc}", file=sys.stderr)
        try:
            df = ak.stock_zh_a_daily(
                symbol=code_to_daily_symbol(code),
                start_date=start_date,
                end_date=end_date,
                adjust=adjust or "",
            )
        except Exception as second_exc:
            print(f"daily history failed {code}: {type(second_exc).__name__}: {second_exc}", file=sys.stderr)
            return None

    if df is None or df.empty:
        return None

    df.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return df


def normalize_history(df: pd.DataFrame, code: str) -> pd.DataFrame:
    if "日期" in df.columns:
        rename = {"日期": "date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low", "成交额": "amount"}
    else:
        rename = {"date": "date", "open": "open", "close": "close", "high": "high", "low": "low", "amount": "amount"}

    missing = [col for col in rename if col not in df.columns]
    if missing:
        raise RuntimeError(f"{code} missing history columns: {missing}")

    out = df[list(rename.keys())].rename(columns=rename).copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y%m%d")
    out["code"] = code
    out["open"] = pd.to_numeric(out["open"], errors="coerce")
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out["high"] = pd.to_numeric(out["high"], errors="coerce")
    out["low"] = pd.to_numeric(out["low"], errors="coerce")
    out["amount_hist"] = pd.to_numeric(out["amount"], errors="coerce")
    return out[["date", "code", "open", "close", "high", "low", "amount_hist"]]


def pct(a, b) -> float | None:
    try:
        if a is None or b is None or pd.isna(a) or pd.isna(b) or float(b) == 0:
            return None
        return (float(a) / float(b) - 1) * 100
    except Exception:
        return None


def bucket_open_gap(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "无数据"
    if value >= 7:
        return "大幅高开"
    if value >= 3:
        return "明显高开"
    if value >= 0:
        return "小幅高开"
    if value >= -3:
        return "小幅低开"
    if value >= -7:
        return "明显低开"
    return "大幅低开"


def bucket_close_feedback(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "无数据"
    if value >= 7:
        return "强反馈"
    if value >= 3:
        return "正反馈"
    if value >= 0:
        return "弱正反馈"
    if value >= -3:
        return "弱负反馈"
    if value >= -7:
        return "负反馈"
    return "强负反馈"


def bucket_intraday(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "无数据"
    if value >= 3:
        return "高开后继续走强"
    if value >= 0:
        return "日内承接尚可"
    if value >= -3:
        return "日内偏弱"
    return "高开低走/承接差"


def classify_role(row) -> str:
    source = str(row.get("source", ""))
    board = row.get("board_count")
    rolling_gain = row.get("rolling_gain")
    if pd.notna(board) and float(board) >= 3:
        return "连板高标"
    if "连板高度" in source:
        return "连板候选"
    if pd.notna(rolling_gain):
        return "涨幅榜候选"
    if "强势股池" in source:
        return "趋势/弹性候选"
    return "其他候选"


def load_candidates(end_date: str) -> pd.DataFrame:
    path = CANDIDATE_DIR / f"candidate_leaders_{end_date}.csv"
    if not path.exists():
        raise FileNotFoundError(f"Candidate file not found: {path}")
    df = pd.read_csv(path, dtype={"date": str, "code": str})
    df["date"] = df["date"].astype(str)
    df["code"] = df["code"].astype(str).str.zfill(6)
    return df


def build_feedback(df: pd.DataFrame, end_date: str, adjust: str, workers: int) -> pd.DataFrame:
    start_date = df["date"].min()
    # Need the next trading day after the latest candidate date.
    trade_df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in trade_df.columns else trade_df.columns[0]
    all_dates = pd.to_datetime(trade_df[col]).dt.strftime("%Y%m%d").tolist()
    all_dates = [d for d in all_dates if d <= end_date]
    nmap = next_trade_date_map(all_dates)

    df = df.copy()
    df["next_date"] = df["date"].map(nmap)
    df = df[df["next_date"].notna()].copy()
    if df.empty:
        return df

    hist_end = df["next_date"].max()
    codes = sorted(df["code"].dropna().unique().tolist())

    frames: list[pd.DataFrame] = []
    print(f"Fetching emotion histories for {len(codes)} symbols: {start_date} -> {hist_end}", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_history, code, start_date, hist_end, adjust): code for code in codes}
        for idx, future in enumerate(as_completed(futures), start=1):
            code = futures[future]
            if idx % 50 == 0:
                print(f"  history progress: {idx}/{len(codes)}", file=sys.stderr)
            hist = future.result()
            if hist is None or hist.empty:
                continue
            try:
                frames.append(normalize_history(hist, code))
            except Exception as exc:
                print(f"normalize failed {code}: {exc}", file=sys.stderr)

    if not frames:
        for col in [
            "signal_open",
            "signal_close",
            "next_open",
            "next_close",
            "next_high",
            "next_low",
            "next_open_gap_pct",
            "next_close_feedback_pct",
            "next_high_feedback_pct",
            "next_low_feedback_pct",
            "next_intraday_pct",
            "open_gap_bucket",
            "close_feedback_bucket",
            "intraday_bucket",
            "role",
        ]:
            df[col] = pd.NA
        return df

    hist_all = pd.concat(frames, ignore_index=True)
    day0 = hist_all.rename(
        columns={
            "date": "date",
            "open": "signal_open",
            "close": "signal_close",
            "high": "signal_high",
            "low": "signal_low",
            "amount_hist": "signal_amount_hist",
        }
    )
    next_day = hist_all.rename(
        columns={
            "date": "next_date",
            "open": "next_open",
            "close": "next_close",
            "high": "next_high",
            "low": "next_low",
            "amount_hist": "next_amount_hist",
        }
    )

    out = df.merge(
        day0[["date", "code", "signal_open", "signal_close", "signal_high", "signal_low", "signal_amount_hist"]],
        on=["date", "code"],
        how="left",
    )
    out = out.merge(
        next_day[["next_date", "code", "next_open", "next_close", "next_high", "next_low", "next_amount_hist"]],
        on=["next_date", "code"],
        how="left",
    )

    out["next_open_gap_pct"] = out.apply(lambda r: pct(r["next_open"], r["signal_close"]), axis=1)
    out["next_close_feedback_pct"] = out.apply(lambda r: pct(r["next_close"], r["signal_close"]), axis=1)
    out["next_high_feedback_pct"] = out.apply(lambda r: pct(r["next_high"], r["signal_close"]), axis=1)
    out["next_low_feedback_pct"] = out.apply(lambda r: pct(r["next_low"], r["signal_close"]), axis=1)
    out["next_intraday_pct"] = out.apply(lambda r: pct(r["next_close"], r["next_open"]), axis=1)

    out["open_gap_bucket"] = out["next_open_gap_pct"].apply(bucket_open_gap)
    out["close_feedback_bucket"] = out["next_close_feedback_pct"].apply(bucket_close_feedback)
    out["intraday_bucket"] = out["next_intraday_pct"].apply(bucket_intraday)
    out["role"] = out.apply(classify_role, axis=1)
    return out


def summarize(feedback: pd.DataFrame) -> pd.DataFrame:
    if feedback.empty:
        return feedback

    def positive_rate(s: pd.Series) -> float:
        valid = s.dropna()
        if valid.empty:
            return math.nan
        return float((valid > 0).mean() * 100)

    summary = (
        feedback.groupby("date")
        .agg(
            candidates=("code", "count"),
            avg_open_gap_pct=("next_open_gap_pct", "mean"),
            avg_close_feedback_pct=("next_close_feedback_pct", "mean"),
            avg_intraday_pct=("next_intraday_pct", "mean"),
            open_positive_rate=("next_open_gap_pct", positive_rate),
            close_positive_rate=("next_close_feedback_pct", positive_rate),
            strong_close_count=("next_close_feedback_pct", lambda s: int((s >= 3).sum())),
            weak_close_count=("next_close_feedback_pct", lambda s: int((s <= -3).sum())),
            max_close_feedback_pct=("next_close_feedback_pct", "max"),
            min_close_feedback_pct=("next_close_feedback_pct", "min"),
        )
        .reset_index()
    )

    def emotion_phase(row) -> str:
        close_avg = row["avg_close_feedback_pct"]
        close_rate = row["close_positive_rate"]
        weak = row["weak_close_count"]
        strong = row["strong_close_count"]
        if pd.isna(close_avg):
            return "无次日数据"
        if close_avg >= 3 and close_rate >= 60:
            return "情绪加强"
        if close_avg >= 0 and close_rate >= 50:
            return "情绪修复/延续"
        if weak > strong and close_avg < -2:
            return "亏钱效应扩散"
        if close_avg < 0:
            return "情绪分歧"
        return "震荡"

    summary["emotion_phase"] = summary.apply(emotion_phase, axis=1)
    return summary


def fmt_pct(value) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"{float(value):.2f}%"


def build_insights(summary: pd.DataFrame) -> list[str]:
    if summary.empty:
        return ["暂无可分析数据。"]

    valid = summary.dropna(subset=["avg_close_feedback_pct"]).copy()
    if valid.empty:
        return ["暂无完整次日反馈数据。"]

    strongest = valid.sort_values("avg_close_feedback_pct", ascending=False).iloc[0]
    weakest = valid.sort_values("avg_close_feedback_pct", ascending=True).iloc[0]

    divergence = valid[
        (valid["avg_open_gap_pct"] >= 3)
        & (valid["avg_close_feedback_pct"] <= 1)
        & (valid["avg_intraday_pct"] < 0)
    ]

    latest = valid.iloc[-1]
    lines = [
        f"最强情绪日是 {strongest['date']}：候选标的次日收盘反馈均值 {fmt_pct(strongest['avg_close_feedback_pct'])}，收盘正反馈率 {fmt_pct(strongest['close_positive_rate'])}。",
        f"最弱情绪日是 {weakest['date']}：候选标的次日收盘反馈均值 {fmt_pct(weakest['avg_close_feedback_pct'])}，阶段判断为 {weakest['emotion_phase']}。",
        f"最近一个有完整次日反馈的交易日是 {latest['date']}：次日开盘均值 {fmt_pct(latest['avg_open_gap_pct'])}，次日收盘均值 {fmt_pct(latest['avg_close_feedback_pct'])}，阶段判断为 {latest['emotion_phase']}。",
    ]

    if not divergence.empty:
        dates = "、".join(divergence["date"].astype(str).tolist())
        lines.append(f"高开后承接走弱的分歧日包括：{dates}。这些日期的共同特征是开盘溢价不低，但收盘反馈明显回落。")

    phase_counts = valid["emotion_phase"].value_counts().to_dict()
    phase_text = "，".join(f"{k} {v} 天" for k, v in phase_counts.items())
    lines.append(f"阶段分布：{phase_text}。")
    return lines


def write_markdown(feedback: pd.DataFrame, summary: pd.DataFrame, end_date: str) -> Path:
    path = OUTPUT_DIR / f"emotion_feedback_{end_date}.md"
    lines: list[str] = []
    lines.append(f"# 情绪反馈分析：截至 {end_date}")
    lines.append("")
    lines.append("指标口径：以候选日收盘价为基准，计算次日开盘溢价、次日收盘反馈、次日日内承接。")
    lines.append("")

    lines.append("## 核心观察")
    lines.append("")
    for item in build_insights(summary):
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## 每日情绪概览")
    lines.append("")
    lines.append("| 日期 | 候选数 | 次日开盘均值 | 次日收盘均值 | 收盘正反馈率 | 强反馈数 | 弱反馈数 | 阶段判断 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in summary.itertuples(index=False):
        lines.append(
            f"| {row.date} | {row.candidates} | {fmt_pct(row.avg_open_gap_pct)} | "
            f"{fmt_pct(row.avg_close_feedback_pct)} | {fmt_pct(row.close_positive_rate)} | "
            f"{row.strong_close_count} | {row.weak_close_count} | {row.emotion_phase} |"
        )

    lines.append("")
    lines.append("## 辨识度标的次日反馈")
    lines.append("")
    lines.append("| 日期 | 标的 | 角色 | 来源 | 次日 | 开盘溢价 | 收盘反馈 | 日内承接 | 反馈标签 |")
    lines.append("| --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |")

    if not feedback.empty:
        show = feedback.sort_values(
            ["date", "board_count", "next_close_feedback_pct", "next_open_gap_pct"],
            ascending=[True, False, False, False],
            na_position="last",
        )
        for row in show.itertuples(index=False):
            lines.append(
                f"| {row.date} | {row.code} {row.name} | {row.role} | {str(row.source).replace('|', '；')} | "
                f"{row.next_date} | {fmt_pct(row.next_open_gap_pct)} | {fmt_pct(row.next_close_feedback_pct)} | "
                f"{fmt_pct(row.next_intraday_pct)} | {row.open_gap_bucket}/{row.close_feedback_bucket}/{row.intraday_bucket} |"
            )

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze next-day feedback for candidate leaders.")
    parser.add_argument("--end-date", default=today_ymd(), help="Candidate file date, YYYYMMDD.")
    parser.add_argument("--adjust", default="", choices=["", "qfq", "hfq"], help="Use raw prices by default.")
    parser.add_argument("--workers", type=int, default=12)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    end_date = ymd(args.end_date)
    ensure_dirs()

    candidates = load_candidates(end_date)
    feedback = build_feedback(candidates, end_date=end_date, adjust=args.adjust, workers=args.workers)
    summary = summarize(feedback)

    detail_path = OUTPUT_DIR / f"emotion_feedback_{end_date}.csv"
    summary_path = OUTPUT_DIR / f"emotion_summary_{end_date}.csv"
    md_path = write_markdown(feedback, summary, end_date)

    feedback.to_csv(detail_path, index=False, encoding="utf-8-sig")
    summary.to_csv(summary_path, index=False, encoding="utf-8-sig")

    print(f"Detail CSV:  {detail_path}")
    print(f"Summary CSV: {summary_path}")
    print(f"Markdown:    {md_path}")
    print(f"Rows:        {len(feedback)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
