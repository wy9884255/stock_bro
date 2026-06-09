#!/usr/bin/env python
"""
Classify recognition stocks into emotion-board names and institution-trend names.

Inputs under data/recognition-ranking:
- today_recognition_YYYYMMDD.csv
- leader_recognition_last5_YYYYMMDD.csv

Outputs under data/recognition-ranking:
- recognition_style_today_YYYYMMDD.csv/.md
- recognition_style_last5_YYYYMMDD.csv/.md
"""

from __future__ import annotations

import argparse
import math
import time
from datetime import datetime
from pathlib import Path

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
RECOGNITION_DIR = DATA_DIR / "recognition-ranking"
CORRELATION_DIR = DATA_DIR / "correlation-analysis"
CACHE_DIR = DATA_DIR / "cache"


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def ymd(value: str) -> str:
    return value.replace("-", "")


def safe_float(value, default: float = 0.0) -> float:
    try:
        if value is None or value == "" or (isinstance(value, float) and math.isnan(value)):
            return default
        return float(value)
    except Exception:
        return default


def safe_text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value)


def market_style(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("300", "301")):
        return "20cm创业板"
    if code.startswith(("688", "689")):
        return "20cm科创板"
    if code.startswith(("920", "430", "830", "831", "832", "833", "834", "835", "836", "837", "838", "839", "870", "871", "872", "873")):
        return "北交所"
    if code.startswith(("60", "00")):
        return "10cm主板"
    return "其他"


def amount_level(amount: float) -> str:
    if amount >= 5_000_000_000:
        return "超大成交"
    if amount >= 2_000_000_000:
        return "大成交"
    if amount >= 800_000_000:
        return "中高成交"
    return "普通成交"


def read_trade_dates(end_date: str, lookback_days: int = 45) -> list[str]:
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    dates = [d for d in dates if d <= end_date]
    return dates[-lookback_days:]


def fetch_zt_pool(date: str) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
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
    time.sleep(0.03)
    return df


def symbol(code: str) -> str:
    if code.startswith(("60", "68", "69", "90")):
        return f"sh{code}"
    if code.startswith(("00", "20", "30", "12", "15")):
        return f"sz{code}"
    if code.startswith(("43", "83", "87", "88", "92")):
        return f"bj{code}"
    return code


def limitup_threshold(code: str) -> float:
    code = str(code).zfill(6)
    if code.startswith(("300", "301", "688", "689")):
        return 19.4
    if code.startswith(("920", "430", "83", "87")):
        return 29.0
    return 9.65


def find_history_cache(code: str) -> Path | None:
    patterns = [
        f"breadth_daily_{code}_*.csv",
        f"seal_quality_hist_{code}_*.csv",
        f"limitup_open_corr_{code}_*.csv",
    ]
    matches: list[Path] = []
    for pattern in patterns:
        matches.extend(CACHE_DIR.glob(pattern))
    if not matches:
        return None
    return sorted(matches, key=lambda p: p.stat().st_mtime, reverse=True)[0]


def fetch_price_history(code: str, start_date: str, end_date: str) -> pd.DataFrame:
    path = find_history_cache(code)
    if path is not None:
        try:
            df = pd.read_csv(path, dtype={"code": str})
            if {"date", "close"}.issubset(df.columns):
                out = df.copy()
                out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y%m%d")
                out = out[(out["date"] >= start_date) & (out["date"] <= end_date)]
                if not out.empty:
                    return out[["date", "close"]].copy()
        except Exception:
            pass

    cache_path = CACHE_DIR / f"style_hist_{code}_{start_date}_{end_date}.csv"
    if cache_path.exists():
        try:
            return pd.read_csv(cache_path, dtype={"date": str})
        except Exception:
            cache_path.unlink(missing_ok=True)

    try:
        df = ak.stock_zh_a_hist_tx(symbol=symbol(code), start_date=start_date, end_date=end_date, adjust="")
    except Exception:
        return pd.DataFrame(columns=["date", "close"])
    if df is None or df.empty:
        return pd.DataFrame(columns=["date", "close"])
    out = df[["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y%m%d")
    out.to_csv(cache_path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return out


def build_limitup_history(end_date: str, recognition_dates: list[str]) -> tuple[dict[str, set[str]], dict[str, int]]:
    trade_dates = read_trade_dates(end_date)
    needed = [d for d in trade_dates if d <= max(recognition_dates)]
    date_to_codes: dict[str, set[str]] = {}
    for date in needed:
        try:
            df = fetch_zt_pool(date)
        except Exception as exc:
            print(f"zt pool failed {date}: {type(exc).__name__}: {exc}")
            continue
        if df is None or df.empty or "代码" not in df.columns:
            date_to_codes[date] = set()
            continue
        codes = set(df["代码"].astype(str).str.zfill(6).tolist())
        date_to_codes[date] = codes
    date_index = {date: idx for idx, date in enumerate(trade_dates)}
    return date_to_codes, date_index


def add_kline_limitup_history(
    code_to_indices: dict[str, list[int]],
    codes: list[str],
    date_index: dict[str, int],
    start_date: str,
    end_date: str,
) -> dict[str, list[int]]:
    for code in codes:
        hist = fetch_price_history(code, start_date, end_date)
        if hist.empty:
            continue
        hist = hist.sort_values("date").copy()
        hist["close"] = pd.to_numeric(hist["close"], errors="coerce")
        hist["prev_close"] = hist["close"].shift(1)
        hist["pct_chg"] = (hist["close"] / hist["prev_close"] - 1) * 100
        threshold = limitup_threshold(code)
        hit_dates = hist.loc[hist["pct_chg"] >= threshold, "date"].astype(str).tolist()
        for date in hit_dates:
            idx = date_index.get(date)
            if idx is not None:
                code_to_indices.setdefault(code, []).append(idx)
    return {code: sorted(set(indices)) for code, indices in code_to_indices.items()}


def consecutive_runs(indices: list[int]) -> list[list[int]]:
    if not indices:
        return []
    runs = [[indices[0]]]
    for idx in indices[1:]:
        if idx == runs[-1][-1] + 1:
            runs[-1].append(idx)
        else:
            runs.append([idx])
    return runs


def add_multi_wave_flags(df: pd.DataFrame, end_date: str) -> pd.DataFrame:
    if df.empty:
        return df

    out = df.copy()
    date_to_codes, date_index = build_limitup_history(end_date, sorted(out["date"].unique()))
    code_to_indices: dict[str, list[int]] = {}
    for date, codes in date_to_codes.items():
        if date not in date_index:
            continue
        idx = date_index[date]
        for code in codes:
            code_to_indices.setdefault(code, []).append(idx)
    code_to_indices = {code: sorted(set(indices)) for code, indices in code_to_indices.items()}
    code_to_indices = add_kline_limitup_history(
        code_to_indices,
        sorted(out["code"].astype(str).str.zfill(6).unique()),
        date_index,
        min(date_index.keys()),
        end_date,
    )

    flags = []
    for row in out.itertuples(index=False):
        date = str(row.date)
        code = str(row.code).zfill(6)
        board_count = max(int(safe_float(getattr(row, "board_count", 0), 0)), 1)
        current_idx = date_index.get(date)
        indices = code_to_indices.get(code, [])
        if current_idx is None or not indices:
            flags.append(
                {
                    "multi_wave_board": False,
                    "prior_limitup_count": 0,
                    "prior_wave_count": 0,
                    "prior_max_wave_len": 0,
                    "days_since_prior_wave": math.nan,
                }
            )
            continue

        current_wave_start = current_idx - board_count + 1
        prior = [idx for idx in indices if idx <= current_wave_start - 3]
        prior_runs = consecutive_runs(prior)
        prior_wave_count = len(prior_runs)
        prior_max_wave_len = max((len(run) for run in prior_runs), default=0)
        prior_end = max((run[-1] for run in prior_runs), default=math.nan)
        days_since = current_wave_start - prior_end if not math.isnan(prior_end) else math.nan
        multi_wave = prior_max_wave_len >= 2 and not math.isnan(days_since) and days_since >= 3

        flags.append(
            {
                "multi_wave_board": bool(multi_wave),
                "prior_limitup_count": len(prior),
                "prior_wave_count": prior_wave_count,
                "prior_max_wave_len": prior_max_wave_len,
                "days_since_prior_wave": days_since,
            }
        )

    return pd.concat([out, pd.DataFrame(flags)], axis=1)


def classify_row(row: pd.Series) -> pd.Series:
    code = safe_text(row.get("code")).zfill(6)
    source = safe_text(row.get("candidate_source") if "candidate_source" in row else row.get("source"))
    board_count = safe_float(row.get("board_count"), 0.0)
    rolling_gain = safe_float(row.get("rolling_30d_gain"), safe_float(row.get("rolling_gain"), 0.0))
    amount = safe_float(row.get("amount"), 0.0)
    pct_chg = safe_float(row.get("pct_chg"), 0.0)
    ths_signals = safe_text(row.get("ths_signals"))
    reason = safe_text(row.get("reason"))
    seal_quality = safe_float(row.get("seal_quality_score"), math.nan)
    multi_wave_board = bool(row.get("multi_wave_board", False))
    mstyle = market_style(code)

    has_limitup_source = "涨停池" in source or "连板高度" in source
    has_strong_source = "强势股池" in source or "趋势" in source
    has_hot_signal = bool(ths_signals.strip())
    is_20cm_or_bse = mstyle in {"20cm创业板", "20cm科创板", "北交所"}

    emotion_score = 0.0
    if has_limitup_source:
        emotion_score += 25
    if board_count >= 2:
        emotion_score += board_count * 22
    elif board_count == 1:
        emotion_score += 16
    if pct_chg >= 9.7:
        emotion_score += 8
    if not math.isnan(seal_quality):
        emotion_score += min(max(seal_quality, 0), 100) * 0.25

    trend_score = 0.0
    trend_score += max(rolling_gain, 0) * 0.70
    if has_strong_source:
        trend_score += 20
    if amount >= 5_000_000_000:
        trend_score += 22
    elif amount >= 2_000_000_000:
        trend_score += 14
    elif amount >= 800_000_000:
        trend_score += 8
    if is_20cm_or_bse:
        trend_score += 10
    if has_hot_signal:
        trend_score += 8
    if board_count <= 1 and rolling_gain >= 45:
        trend_score += 16

    if multi_wave_board:
        primary_type = "连板情绪票"
        subtype = "多波连板"
        emotion_score += 35
    elif board_count >= 2 and trend_score >= 65:
        primary_type = "混合辨识度票"
        subtype = "连板趋势混合"
    elif board_count >= 2 or (has_limitup_source and pct_chg >= 9.7 and rolling_gain < 45):
        primary_type = "连板情绪票"
        if board_count >= 4:
            subtype = "连板高标"
        elif board_count >= 2:
            subtype = "连板补涨/梯队"
        else:
            subtype = "首板情绪"
    else:
        primary_type = "机构趋势票"
        if mstyle == "20cm科创板":
            subtype = "科创趋势"
        elif mstyle == "20cm创业板":
            subtype = "20cm趋势"
        elif mstyle == "北交所":
            subtype = "北交趋势"
        elif amount >= 2_000_000_000:
            subtype = "容量趋势"
        else:
            subtype = "30日涨幅趋势"

    tags = []
    if board_count >= 2:
        tags.append(f"{int(board_count)}板")
    if rolling_gain:
        tags.append(f"30日涨幅{rolling_gain:.1f}%")
    if amount:
        tags.append(amount_level(amount))
    if mstyle != "其他":
        tags.append(mstyle)
    if has_strong_source:
        tags.append("强势池")
    if has_limitup_source:
        tags.append("涨停池")
    if multi_wave_board:
        tags.append("多波连板")

    return pd.Series(
        {
            "primary_type": primary_type,
            "subtype": subtype,
            "emotion_score": round(emotion_score, 2),
            "trend_score": round(trend_score, 2),
            "market_style": mstyle,
            "style_tags": "；".join(tags),
        }
    )


def load_seal_quality(end_date: str) -> pd.DataFrame:
    path = CORRELATION_DIR / f"seal_quality_detail_{end_date}.csv"
    if not path.exists():
        return pd.DataFrame(columns=["date", "code", "seal_quality_score"])
    df = pd.read_csv(path, dtype={"date": str, "code": str})
    if not {"date", "code", "seal_quality_score"}.issubset(df.columns):
        return pd.DataFrame(columns=["date", "code", "seal_quality_score"])
    df["date"] = df["date"].astype(str)
    df["code"] = df["code"].astype(str).str.zfill(6)
    return df[["date", "code", "seal_quality_score"]]


def classify_file(input_path: Path, output_stem: str, end_date: str) -> tuple[Path, Path, pd.DataFrame]:
    df = pd.read_csv(input_path, dtype={"date": str, "code": str})
    df["date"] = df["date"].astype(str)
    df["code"] = df["code"].astype(str).str.zfill(6)

    seal = load_seal_quality(end_date)
    if not seal.empty and "seal_quality_score" not in df.columns:
        df = df.merge(seal, on=["date", "code"], how="left")
    df = add_multi_wave_flags(df, end_date)

    styles = df.apply(classify_row, axis=1)
    out = pd.concat([df, styles], axis=1)

    type_order = {"连板情绪票": 0, "混合辨识度票": 1, "机构趋势票": 2}
    out["_type_order"] = out["primary_type"].map(type_order).fillna(9)
    sort_cols = ["date", "_type_order"]
    ascending = [True, True]
    if "recognition_score" in out.columns:
        sort_cols.append("recognition_score")
        ascending.append(False)
    elif "rolling_30d_gain" in out.columns:
        sort_cols.append("rolling_30d_gain")
        ascending.append(False)
    out = out.sort_values(sort_cols, ascending=ascending).drop(columns=["_type_order"])

    csv_path = RECOGNITION_DIR / f"{output_stem}_{end_date}.csv"
    md_path = RECOGNITION_DIR / f"{output_stem}_{end_date}.md"
    out.to_csv(csv_path, index=False, encoding="utf-8-sig")
    write_markdown(out, md_path, input_path.name)
    return csv_path, md_path, out


def fmt(value, digits: int = 2) -> str:
    if value is None or value == "":
        return ""
    try:
        if pd.isna(value):
            return ""
        return f"{float(value):.{digits}f}"
    except Exception:
        return str(value)


def write_markdown(df: pd.DataFrame, path: Path, source_name: str) -> None:
    counts = df.groupby(["date", "primary_type"]).size().reset_index(name="count")
    lines = [
        f"# 辨识度个股风格分类：{source_name}",
        "",
        "主分类：连板情绪票、机构趋势票、混合辨识度票。混合票通常同时具备连板高度和较强 30 日涨幅/成交容量。",
        "",
        "## 数量分布",
        "",
        "| 日期 | 类型 | 数量 |",
        "| --- | --- | ---: |",
    ]
    for row in counts.itertuples(index=False):
        lines.append(f"| {row.date} | {row.primary_type} | {row.count} |")

    lines.extend(
        [
            "",
            "## 明细",
            "",
            "| 日期 | 类型 | 子类型 | 代码 | 名称 | 30日涨幅 | 连板 | 成交额 | 风格标签 |",
            "| --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |",
        ]
    )
    show = df.copy()
    if "recognition_score" in show.columns:
        show = show.sort_values(["date", "primary_type", "recognition_score"], ascending=[True, True, False])
    for row in show.itertuples(index=False):
        rolling = getattr(row, "rolling_30d_gain", "")
        board = getattr(row, "board_count", "")
        amount = getattr(row, "amount", "")
        lines.append(
            f"| {row.date} | {row.primary_type} | {row.subtype} | {row.code} | {row.name} | "
            f"{fmt(rolling)} | {fmt(board, 0)} | {fmt(amount, 0)} | {row.style_tags} |"
        )

    path.write_text("\n".join(lines), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Classify recognition-stock style.")
    parser.add_argument("--end-date", default=today_ymd(), help="YYYYMMDD")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    end_date = ymd(args.end_date)
    inputs = [
        (RECOGNITION_DIR / f"today_recognition_{end_date}.csv", "recognition_style_today"),
        (RECOGNITION_DIR / f"leader_recognition_last5_{end_date}.csv", "recognition_style_last5"),
    ]

    for path, stem in inputs:
        if not path.exists():
            print(f"Skip missing input: {path}")
            continue
        csv_path, md_path, out = classify_file(path, stem, end_date)
        print(f"{stem}: {len(out)} rows")
        print(f"  CSV: {csv_path}")
        print(f"  MD:  {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
