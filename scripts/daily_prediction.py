#!/usr/bin/env python
"""
Daily analysis/prediction module with next-day feedback evaluation.

Workflow:
1. predict: use today's candidate leaders plus optional narrative-anchor scores
   to produce next-day expectations.
2. feedback: after the next trading day, fetch actual open/close feedback,
   compare it with predictions, and write performance reports.

Inputs:
- data/candidate-leaders/candidate_leaders_YYYYMMDD.csv
- fallback: data/candidate-leaders/candidate_leaders_YYYYMMDD_eastmoney.csv
- optional: data/narrative-anchors/narrative_anchors_YYYYMMDD.csv

Outputs:
- data/daily-predictions/daily_prediction_YYYYMMDD.csv/.md
- data/daily-predictions/daily_prediction_feedback_YYYYMMDD.csv/.md
- data/daily-predictions/prediction_performance_YYYYMMDD.csv
"""

from __future__ import annotations

import argparse
import math
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import akshare as ak
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
CANDIDATE_DIR = DATA_DIR / "candidate-leaders"
NARRATIVE_DIR = DATA_DIR / "narrative-anchors"
OUTPUT_DIR = DATA_DIR / "daily-predictions"
CACHE_DIR = DATA_DIR / "cache"


@dataclass
class WeightConfig:
    board: float = 24.0
    source_resonance: float = 12.0
    seal_quality: float = 12.0
    amount: float = 16.0
    market_style: float = 8.0
    pct_strength: float = 8.0
    narrative: float = 20.0


def today_ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def ymd(value: str) -> str:
    return value.replace("-", "")


def ensure_dirs() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    NARRATIVE_DIR.mkdir(parents=True, exist_ok=True)


def safe_float(value, default: float = 0.0) -> float:
    try:
        if value is None or value == "" or (isinstance(value, float) and math.isnan(value)):
            return default
        if pd.isna(value):
            return default
        return float(value)
    except Exception:
        return default


def safe_text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except Exception:
        pass
    return str(value)


def pct(a, b) -> float | None:
    try:
        if a is None or b is None or pd.isna(a) or pd.isna(b) or float(b) == 0:
            return None
        return (float(a) / float(b) - 1) * 100
    except Exception:
        return None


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


def amount_score(amount: float) -> float:
    if amount <= 0:
        return 0.0
    # 50 亿以上按满分处理；避免超大成交无限放大。
    return min(math.log10(amount / 100_000_000 + 1) / math.log10(51), 1.0) * 100


def board_score(board_count: float) -> float:
    if board_count >= 5:
        return 100
    if board_count >= 4:
        return 92
    if board_count >= 3:
        return 80
    if board_count >= 2:
        return 62
    if board_count >= 1:
        return 35
    return 0


def pct_strength_score(code: str, pct_chg: float) -> float:
    style = market_style(code)
    if style in {"20cm创业板", "20cm科创板"}:
        return min(max(pct_chg, 0) / 20 * 100, 100)
    if style == "北交所":
        return min(max(pct_chg, 0) / 30 * 100, 100)
    return min(max(pct_chg, 0) / 10 * 100, 100)


def source_resonance_score(source: str) -> float:
    source = source or ""
    score = 0.0
    if "涨停池" in source or "连板高度" in source:
        score += 45
    if "强势股池" in source or "趋势" in source or "弹性" in source:
        score += 35
    if "近30" in source or "涨幅榜" in source:
        score += 20
    return min(score, 100)


def style_score(code: str, amount: float) -> float:
    style = market_style(code)
    score = 0.0
    if style in {"20cm创业板", "20cm科创板"}:
        score += 70
    elif style == "北交所":
        score += 55
    else:
        score += 35
    if amount >= 5_000_000_000:
        score += 30
    elif amount >= 2_000_000_000:
        score += 20
    return min(score, 100)


def load_candidates(date: str, candidate_file: str | None = None) -> pd.DataFrame:
    if candidate_file:
        path = Path(candidate_file)
    else:
        paths = [
            CANDIDATE_DIR / f"candidate_leaders_{date}.csv",
            CANDIDATE_DIR / f"candidate_leaders_{date}_eastmoney.csv",
            CANDIDATE_DIR / f"candidate_leaders_recent_month_{date}.csv",
        ]
        path = next((p for p in paths if p.exists()), paths[0])
    if not path.exists():
        raise FileNotFoundError(f"Candidate file not found: {path}")

    df = pd.read_csv(path, dtype={"date": str, "code": str})
    if "date" not in df.columns:
        df["date"] = date
    df["date"] = df["date"].astype(str)
    df["code"] = df["code"].astype(str).str.zfill(6)
    if "source" not in df.columns and "candidate_source" in df.columns:
        df["source"] = df["candidate_source"]
    return df


def load_narrative(date: str, narrative_file: str | None = None) -> pd.DataFrame:
    path = Path(narrative_file) if narrative_file else NARRATIVE_DIR / f"narrative_anchors_{date}.csv"
    if not path.exists():
        return pd.DataFrame(
            columns=[
                "date",
                "code",
                "name",
                "keyword",
                "anchor_level",
                "heat_score",
                "strength_score",
                "source_note",
            ]
        )
    df = pd.read_csv(path, dtype={"date": str, "code": str})
    if "date" not in df.columns:
        df["date"] = date
    if "code" in df.columns:
        df["code"] = df["code"].astype(str).str.zfill(6)
    for col in ["keyword", "anchor_level", "source_note"]:
        if col not in df.columns:
            df[col] = ""
    for col in ["heat_score", "strength_score"]:
        if col not in df.columns:
            df[col] = 0
    return df


def aggregate_narrative(narrative: pd.DataFrame) -> pd.DataFrame:
    if narrative.empty or "code" not in narrative.columns:
        return pd.DataFrame(columns=["code", "narrative_heat_score", "narrative_strength_score", "narrative_keywords", "narrative_level"])

    df = narrative.copy()
    df["heat_score"] = pd.to_numeric(df["heat_score"], errors="coerce").fillna(0)
    df["strength_score"] = pd.to_numeric(df["strength_score"], errors="coerce").fillna(0)
    level_rank = {"S": 4, "A": 3, "B": 2, "C": 1}

    def best_level(values: pd.Series) -> str:
        levels = [safe_text(v).upper() for v in values if safe_text(v)]
        if not levels:
            return ""
        return sorted(levels, key=lambda x: level_rank.get(x, 0), reverse=True)[0]

    out = (
        df.groupby("code", dropna=False)
        .agg(
            narrative_heat_score=("heat_score", "max"),
            narrative_strength_score=("strength_score", "max"),
            narrative_keywords=("keyword", lambda s: "；".join(sorted(set(safe_text(x) for x in s if safe_text(x))))),
            narrative_level=("anchor_level", best_level),
        )
        .reset_index()
    )
    return out


def normalize_candidates(candidates: pd.DataFrame) -> pd.DataFrame:
    df = candidates.copy()
    numeric_cols = [
        "board_count",
        "pct_chg",
        "rolling_gain",
        "rolling_30d_gain",
        "amount",
        "seal_quality_score",
        "break_count",
        "turnover_rate",
    ]
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    for col in ["board_count", "pct_chg", "amount", "seal_quality_score", "break_count"]:
        if col not in df.columns:
            df[col] = math.nan
    if "source" not in df.columns:
        df["source"] = ""
    if "name" not in df.columns:
        df["name"] = ""
    df["source"] = df["source"].fillna("").astype(str)
    df["name"] = df["name"].fillna("").astype(str)

    # Merge duplicate sources for the same stock.
    grouped = (
        df.groupby(["date", "code", "name"], dropna=False)
        .agg(
            source=("source", lambda s: "；".join(sorted(set(safe_text(x) for x in s if safe_text(x))))),
            board_count=("board_count", "max"),
            pct_chg=("pct_chg", "max"),
            rolling_gain=("rolling_gain", "max") if "rolling_gain" in df.columns else ("pct_chg", lambda _: math.nan),
            rolling_30d_gain=("rolling_30d_gain", "max") if "rolling_30d_gain" in df.columns else ("pct_chg", lambda _: math.nan),
            amount=("amount", "max"),
            seal_quality_score=("seal_quality_score", "max"),
            break_count=("break_count", "max"),
            industry=("industry", lambda s: next((safe_text(x) for x in s if safe_text(x)), "")) if "industry" in df.columns else ("source", lambda _: ""),
            reason=("reason", lambda s: "；".join(sorted(set(safe_text(x) for x in s if safe_text(x))))) if "reason" in df.columns else ("source", lambda _: ""),
        )
        .reset_index()
    )
    return grouped


def expectation_bucket(score: float, board_count: float, break_count: float, narrative_strength: float) -> str:
    if score >= 82 and board_count >= 3:
        return "龙头延续"
    if score >= 76 and narrative_strength >= 70:
        return "语料强化"
    if score >= 68 and board_count <= 2:
        return "补涨扩散"
    if score >= 58:
        return "分歧观察"
    return "低优先级"


def predicted_feedback(score: float, break_count: float) -> str:
    penalty = 8 if break_count >= 3 else 0
    adjusted = score - penalty
    if adjusted >= 82:
        return "强正反馈"
    if adjusted >= 70:
        return "正反馈"
    if adjusted >= 58:
        return "弱正反馈/分歧"
    if adjusted >= 45:
        return "弱反馈"
    return "负反馈风险"


def confidence(score: float, components: list[float]) -> str:
    spread = max(components) - min(components) if components else 100
    if score >= 75 and spread <= 65:
        return "高"
    if score >= 60:
        return "中"
    return "低"


def build_predictions(date: str, candidate_file: str | None, narrative_file: str | None) -> pd.DataFrame:
    weights = WeightConfig()
    candidates = normalize_candidates(load_candidates(date, candidate_file))
    narrative = aggregate_narrative(load_narrative(date, narrative_file))
    df = candidates.merge(narrative, on="code", how="left")

    for col in ["narrative_heat_score", "narrative_strength_score"]:
        if col not in df.columns:
            df[col] = 0.0
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    for col in ["narrative_keywords", "narrative_level"]:
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].fillna("").astype(str)

    rows = []
    for row in df.itertuples(index=False):
        code = str(row.code).zfill(6)
        board = safe_float(getattr(row, "board_count", 0))
        pct_chg = safe_float(getattr(row, "pct_chg", 0))
        amount = safe_float(getattr(row, "amount", 0))
        seal = safe_float(getattr(row, "seal_quality_score", 0))
        breaks = safe_float(getattr(row, "break_count", 0))
        source = safe_text(getattr(row, "source", ""))
        narrative_heat = safe_float(getattr(row, "narrative_heat_score", 0))
        narrative_strength = safe_float(getattr(row, "narrative_strength_score", 0))
        narrative_component = max(narrative_heat * 0.4 + narrative_strength * 0.6, 0)

        components = {
            "board_component": board_score(board),
            "source_component": source_resonance_score(source),
            "seal_component": min(max(seal, 0), 100),
            "amount_component": amount_score(amount),
            "style_component": style_score(code, amount),
            "pct_component": pct_strength_score(code, pct_chg),
            "narrative_component": min(narrative_component, 100),
        }
        total = (
            components["board_component"] * weights.board
            + components["source_component"] * weights.source_resonance
            + components["seal_component"] * weights.seal_quality
            + components["amount_component"] * weights.amount
            + components["style_component"] * weights.market_style
            + components["pct_component"] * weights.pct_strength
            + components["narrative_component"] * weights.narrative
        ) / sum(weights.__dict__.values())
        if breaks >= 3:
            total -= min(breaks * 1.5, 10)
        total = max(min(total, 100), 0)
        comp_values = list(components.values())

        rows.append(
            {
                "date": date,
                "code": code,
                "name": row.name,
                "source": source,
                "industry": safe_text(getattr(row, "industry", "")),
                "board_count": board,
                "pct_chg": pct_chg,
                "amount": amount,
                "seal_quality_score": seal,
                "break_count": breaks,
                "market_style": market_style(code),
                "narrative_level": safe_text(getattr(row, "narrative_level", "")),
                "narrative_keywords": safe_text(getattr(row, "narrative_keywords", "")),
                "narrative_heat_score": narrative_heat,
                "narrative_strength_score": narrative_strength,
                **{k: round(v, 2) for k, v in components.items()},
                "prediction_score": round(total, 2),
                "expectation_bucket": expectation_bucket(total, board, breaks, narrative_strength),
                "predicted_feedback": predicted_feedback(total, breaks),
                "confidence": confidence(total, comp_values),
            }
        )

    out = pd.DataFrame(rows)
    out = out.sort_values(["prediction_score", "amount"], ascending=[False, False])
    return out


def write_prediction_markdown(predictions: pd.DataFrame, date: str) -> Path:
    path = OUTPUT_DIR / f"daily_prediction_{date}.md"
    lines = [
        f"# 每日分析与预测：{date}",
        "",
        "口径：候选池强度 + 连板/成交/封板/交易制度 + 可选语料锚定分数。预测不是买卖建议，只用于次日反馈校准。",
        "",
        "## 次日观察优先级",
        "",
        "| 排名 | 标的 | 预测分 | 预期 | 反馈预测 | 置信度 | 连板 | 成交额 | 语料锚点 |",
        "| ---: | --- | ---: | --- | --- | --- | ---: | ---: | --- |",
    ]
    for idx, row in enumerate(predictions.head(30).itertuples(index=False), start=1):
        amount = "" if pd.isna(row.amount) else f"{row.amount / 100000000:.1f}亿"
        lines.append(
            f"| {idx} | {row.code} {row.name} | {row.prediction_score:.2f} | {row.expectation_bucket} | "
            f"{row.predicted_feedback} | {row.confidence} | {row.board_count:.0f} | {amount} | {row.narrative_keywords} |"
        )

    lines.extend(
        [
            "",
            "## 使用方法",
            "",
            "第二个交易日收盘后运行 `feedback`，用真实开盘溢价、收盘反馈和日内承接校准预测表现。",
            "",
            "重点看三类错误：高分低反馈、低分高反馈、语料热但盘面不认。",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def run_predict(args: argparse.Namespace) -> int:
    ensure_dirs()
    date = ymd(args.date)
    predictions = build_predictions(date, args.candidate_file, args.narrative_file)
    csv_path = OUTPUT_DIR / f"daily_prediction_{date}.csv"
    md_path = write_prediction_markdown(predictions, date)
    predictions.to_csv(csv_path, index=False, encoding="utf-8-sig")
    print(f"Prediction CSV: {csv_path}")
    print(f"Prediction MD:  {md_path}")
    print(f"Rows:           {len(predictions)}")
    return 0


def read_trade_dates(end_date: str) -> list[str]:
    df = ak.tool_trade_date_hist_sina()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    dates = pd.to_datetime(df[col]).dt.strftime("%Y%m%d").tolist()
    return [d for d in dates if d <= end_date]


def next_trade_date(date: str, end_date: str | None = None) -> str:
    dates = read_trade_dates(end_date or today_ymd())
    dates = [d for d in dates if d >= date]
    if len(dates) < 2:
        raise RuntimeError(f"Cannot find next trading date after {date}")
    return dates[1]


def symbol(code: str) -> str:
    if code.startswith(("60", "68", "69", "90")):
        return f"sh{code}"
    if code.startswith(("00", "20", "30", "12", "15")):
        return f"sz{code}"
    if code.startswith(("43", "83", "87", "88", "92")):
        return f"bj{code}"
    return code


def history_cache_path(code: str, start_date: str, end_date: str) -> Path:
    return CACHE_DIR / f"daily_prediction_hist_{code}_{start_date}_{end_date}.csv"


def fetch_history(code: str, start_date: str, end_date: str) -> pd.DataFrame | None:
    path = history_cache_path(code, start_date, end_date)
    if path.exists():
        try:
            return pd.read_csv(path, dtype={"date": str})
        except Exception:
            path.unlink(missing_ok=True)
    try:
        df = ak.stock_zh_a_hist(symbol=code, period="daily", start_date=start_date, end_date=end_date, adjust="")
    except Exception:
        try:
            df = ak.stock_zh_a_daily(symbol=symbol(code), start_date=start_date, end_date=end_date, adjust="")
        except Exception:
            return None
    if df is None or df.empty:
        return None
    if "日期" in df.columns:
        df = df.rename(columns={"日期": "date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low", "成交额": "amount"})
    out = df[["date", "open", "close", "high", "low", "amount"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y%m%d")
    out.to_csv(path, index=False, encoding="utf-8-sig")
    time.sleep(0.02)
    return out


def actual_feedback_bucket(value: float | None) -> str:
    if value is None or pd.isna(value):
        return "无数据"
    if value >= 7:
        return "强正反馈"
    if value >= 3:
        return "正反馈"
    if value >= 0:
        return "弱正反馈/分歧"
    if value >= -3:
        return "弱反馈"
    return "负反馈风险"


def prediction_direction(bucket: str) -> int:
    if bucket in {"强正反馈", "正反馈", "弱正反馈/分歧"}:
        return 1
    return -1


def build_feedback(date: str, end_date: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    prediction_path = OUTPUT_DIR / f"daily_prediction_{date}.csv"
    if not prediction_path.exists():
        raise FileNotFoundError(f"Prediction file not found: {prediction_path}")
    predictions = pd.read_csv(prediction_path, dtype={"date": str, "code": str})
    predictions["code"] = predictions["code"].astype(str).str.zfill(6)
    next_date = next_trade_date(date, end_date)

    rows = []
    for row in predictions.itertuples(index=False):
        hist = fetch_history(row.code, date, next_date)
        if hist is None or hist.empty:
            signal = pd.Series(dtype=object)
            nxt = pd.Series(dtype=object)
        else:
            signal_df = hist[hist["date"] == date]
            next_df = hist[hist["date"] == next_date]
            signal = signal_df.iloc[0] if not signal_df.empty else pd.Series(dtype=object)
            nxt = next_df.iloc[0] if not next_df.empty else pd.Series(dtype=object)

        signal_close = safe_float(signal.get("close", math.nan), math.nan)
        open_gap = pct(nxt.get("open", math.nan), signal_close)
        close_feedback = pct(nxt.get("close", math.nan), signal_close)
        intraday = pct(nxt.get("close", math.nan), nxt.get("open", math.nan))
        actual_bucket = actual_feedback_bucket(close_feedback)
        pred_dir = prediction_direction(row.predicted_feedback)
        actual_dir = 1 if close_feedback is not None and not pd.isna(close_feedback) and close_feedback >= 0 else -1

        rows.append(
            {
                **row._asdict(),
                "next_date": next_date,
                "signal_close": signal_close,
                "next_open": safe_float(nxt.get("open", math.nan), math.nan),
                "next_close": safe_float(nxt.get("close", math.nan), math.nan),
                "next_open_gap_pct": open_gap,
                "next_close_feedback_pct": close_feedback,
                "next_intraday_pct": intraday,
                "actual_feedback": actual_bucket,
                "direction_hit": int(pred_dir == actual_dir),
                "strong_miss": int(row.prediction_score >= 75 and actual_dir < 0),
                "underestimated": int(row.prediction_score < 55 and actual_dir > 0),
            }
        )

    feedback = pd.DataFrame(rows)
    performance = summarize_performance(feedback)
    return feedback, performance


def summarize_performance(feedback: pd.DataFrame) -> pd.DataFrame:
    if feedback.empty:
        return pd.DataFrame()

    def hit_rate(s: pd.Series) -> float:
        valid = s.dropna()
        if valid.empty:
            return math.nan
        return float(valid.mean() * 100)

    bins = [
        ("高分80+", feedback["prediction_score"] >= 80),
        ("中高分70-80", (feedback["prediction_score"] >= 70) & (feedback["prediction_score"] < 80)),
        ("中分60-70", (feedback["prediction_score"] >= 60) & (feedback["prediction_score"] < 70)),
        ("低分<60", feedback["prediction_score"] < 60),
    ]
    rows = []
    for name, mask in bins:
        part = feedback[mask]
        if part.empty:
            continue
        rows.append(
            {
                "bucket": name,
                "count": len(part),
                "avg_prediction_score": part["prediction_score"].mean(),
                "avg_next_open_gap_pct": part["next_open_gap_pct"].mean(),
                "avg_next_close_feedback_pct": part["next_close_feedback_pct"].mean(),
                "direction_hit_rate": hit_rate(part["direction_hit"]),
                "strong_miss_count": int(part["strong_miss"].sum()),
                "underestimated_count": int(part["underestimated"].sum()),
            }
        )
    return pd.DataFrame(rows)


def write_feedback_markdown(feedback: pd.DataFrame, performance: pd.DataFrame, date: str) -> Path:
    path = OUTPUT_DIR / f"daily_prediction_feedback_{date}.md"
    lines = [
        f"# 预测反馈复盘：{date}",
        "",
        "目标：用第二天真实开盘和收盘反馈，校准每日预测模块。",
        "",
        "## 分数段表现",
        "",
        "| 分数段 | 数量 | 平均预测分 | 次日开盘均值 | 次日收盘均值 | 方向命中率 | 高分误判 | 低分低估 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in performance.itertuples(index=False):
        lines.append(
            f"| {row.bucket} | {row.count} | {row.avg_prediction_score:.2f} | "
            f"{row.avg_next_open_gap_pct:.2f}% | {row.avg_next_close_feedback_pct:.2f}% | "
            f"{row.direction_hit_rate:.2f}% | {row.strong_miss_count} | {row.underestimated_count} |"
        )

    lines.extend(
        [
            "",
            "## 个股反馈",
            "",
            "| 标的 | 预测分 | 预测反馈 | 实际反馈 | 次日开盘 | 次日收盘 | 命中 | 语料锚点 |",
            "| --- | ---: | --- | --- | ---: | ---: | ---: | --- |",
        ]
    )
    for row in feedback.sort_values("prediction_score", ascending=False).head(50).itertuples(index=False):
        open_gap = "" if pd.isna(row.next_open_gap_pct) else f"{row.next_open_gap_pct:.2f}%"
        close_fb = "" if pd.isna(row.next_close_feedback_pct) else f"{row.next_close_feedback_pct:.2f}%"
        lines.append(
            f"| {row.code} {row.name} | {row.prediction_score:.2f} | {row.predicted_feedback} | "
            f"{row.actual_feedback} | {open_gap} | {close_fb} | {row.direction_hit} | {safe_text(row.narrative_keywords)} |"
        )

    lines.extend(
        [
            "",
            "## 优化规则",
            "",
            "- 如果高分段平均收盘反馈连续为负，降低对应权重，优先检查封板质量、炸板次数和市场宽度。",
            "- 如果低分段反复出现强正反馈，提高语料锚定、20cm/科创弹性或成交额权重。",
            "- 如果语料热但实际反馈弱，降低该关键词下一轮语料强度评级。",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def run_feedback(args: argparse.Namespace) -> int:
    ensure_dirs()
    date = ymd(args.date)
    feedback, performance = build_feedback(date, ymd(args.end_date) if args.end_date else None)
    feedback_path = OUTPUT_DIR / f"daily_prediction_feedback_{date}.csv"
    perf_path = OUTPUT_DIR / f"prediction_performance_{date}.csv"
    md_path = write_feedback_markdown(feedback, performance, date)
    feedback.to_csv(feedback_path, index=False, encoding="utf-8-sig")
    performance.to_csv(perf_path, index=False, encoding="utf-8-sig")
    print(f"Feedback CSV:    {feedback_path}")
    print(f"Performance CSV: {perf_path}")
    print(f"Feedback MD:     {md_path}")
    print(f"Rows:            {len(feedback)}")
    return 0


def write_narrative_template(args: argparse.Namespace) -> int:
    ensure_dirs()
    date = ymd(args.date)
    path = NARRATIVE_DIR / f"narrative_anchors_{date}.csv"
    if path.exists() and not args.force:
        print(f"Exists: {path}")
        return 0
    df = pd.DataFrame(
        [
            {
                "date": date,
                "code": "",
                "name": "",
                "keyword": "",
                "anchor_level": "A",
                "heat_score": 70,
                "strength_score": 70,
                "source_note": "政策/公告/研报/新闻/社交平台/海外映射",
            }
        ]
    )
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"Narrative template: {path}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Daily prediction and next-day feedback optimization.")
    sub = parser.add_subparsers(dest="command", required=True)

    predict = sub.add_parser("predict", help="Generate daily predictions.")
    predict.add_argument("--date", default=today_ymd(), help="YYYYMMDD")
    predict.add_argument("--candidate-file", default=None)
    predict.add_argument("--narrative-file", default=None)
    predict.set_defaults(func=run_predict)

    feedback = sub.add_parser("feedback", help="Evaluate predictions with next-day feedback.")
    feedback.add_argument("--date", required=True, help="Prediction date YYYYMMDD")
    feedback.add_argument("--end-date", default=None, help="Optional latest date for trade calendar lookup.")
    feedback.set_defaults(func=run_feedback)

    tmpl = sub.add_parser("narrative-template", help="Create narrative-anchor CSV template.")
    tmpl.add_argument("--date", default=today_ymd(), help="YYYYMMDD")
    tmpl.add_argument("--force", action="store_true")
    tmpl.set_defaults(func=write_narrative_template)

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
