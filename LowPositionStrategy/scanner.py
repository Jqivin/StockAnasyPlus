"""批量扫描：统一交易日、风险过滤、观察名单、信号与失败报告。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd

from config import ScanConfig
from data import symbol_for
from strategy.low_position import add_low_position_features
from fundamentals import advisory_score, decision, row_on

RESULT_FIELDS = ["code", "name", "date", "strategy", "stage", "score", "close", "position",
                 "rsi", "volume_ratio", "amount20", "atr_pct", "reason", "technical_score",
                 "fundamental_score", "fundamental_data_status"]
FINANCIAL_FIELDS = ["industry", "report_date", "financial_available_date", "pe_ttm", "pb",
                    "valuation_metric", "industry_percentile", "history_percentile", "peer_count",
                    "roe_min_2y", "cash_coverage", "debt_ratio", "core_profit_yoy", "financial_reason"]
RESULT_FIELDS += FINANCIAL_FIELDS


def market_allowed_map(benchmark, mode="base"):
    close = benchmark.set_index("日期")["收盘"].astype(float).sort_index()
    ma20, ma60 = close.rolling(20).mean(), close.rolling(60).mean()
    if mode == "base":
        allowed = (close >= ma20) & (close.pct_change(20) > -.08)
    elif mode == "uptrend":
        allowed = (close >= ma20) & (ma20 >= ma60) & (close.pct_change(20) > -.08)
    elif mode == "positive20":
        allowed = (close >= ma20) & (close.pct_change(20) > 0)
    else:
        raise ValueError(f"未知市场过滤模式: {mode}")
    return {date.strftime("%Y-%m-%d"): bool(value) for date, value in allowed.items()}


def market_state(benchmark, end, mode="base"):
    df = benchmark[benchmark["日期"] <= pd.Timestamp(end)].sort_values("日期")
    if len(df) < 60:
        raise ValueError("基准指数少于60根日线，无法判断交易日和市场环境")
    close = df["收盘"].astype(float)
    allowed = market_allowed_map(df, mode).get(df["日期"].iloc[-1].strftime("%Y-%m-%d"), False)
    mode_reason = {"base": "MA20环境", "uptrend": "MA20在MA60上方", "positive20": "20日涨幅为正"}[mode]
    return {"date": df["日期"].iloc[-1].strftime("%Y-%m-%d"), "allowed": allowed,
            "close": float(close.iloc[-1]), "ma20": float(close.rolling(20).mean().iloc[-1]),
            "reason": f"基准满足{mode_reason}" if allowed else f"基准不满足{mode_reason}，转强信号降级为观察"}


def evaluate_stock(frame, code, name, asof, config: ScanConfig, market_allowed=True, financial=None):
    # 必须先截断，再计算全部指标，防止历史扫描读取未来行。
    df = frame[frame["日期"] <= pd.Timestamp(asof)].copy()
    if len(df) < max(config.lookback, 65):
        return None, "历史不足/上市时间较短"
    if df["日期"].max() != pd.Timestamp(asof):
        return None, "行情落后于扫描交易日/停牌"
    if not name or any(x in name.upper() for x in ("ST", "退", "PT")):
        return None, "证券名称缺失或属于风险警示/退市股票"
    if (df["成交量"].tail(5) <= 0).any():
        return None, "近期无成交/停牌"
    features = add_low_position_features(
        df, lookback=config.lookback, position_threshold=config.position_threshold,
        min_volume_ratio=config.min_volume_ratio, strategy=config.strategy,
        min_amount=config.min_amount, max_atr_ratio=config.max_atr_ratio,
    )
    row = features.iloc[-1]
    low = bool(row.get("LP_SETUP", row["LP_POSITION"] <= config.position_threshold))
    if not low:
        return None, "不满足低位或流动性/风险条件"
    financial_ok, financial_reason = decision(financial, config.fundamentals)
    if not financial_ok:
        return None, "基本面过滤：" + financial_reason
    triggered = bool(row["LP_SIGNAL"]) and (market_allowed or not config.market_filter)
    score = float(row["LP_SCORE"])
    if config.strategy == "legacy":
        score *= 25
    if triggered and score < config.min_score:
        triggered = False
    reason = str(row.get("LP_REASON", "原始低位反转条件"))
    if config.market_filter and not market_allowed:
        reason += "；基准弱势，仅观察"
    if bool(row["LP_SIGNAL"]) and score < config.min_score:
        reason += "；评分低于阈值，仅观察"
    if config.fundamentals != "off":
        reason += "；" + financial_reason
    fundamental_score, data_status, _ = advisory_score(financial)
    ranking_score = .9 * score + .1 * fundamental_score if config.fundamentals == "advisory" else score
    output = {"code": code, "name": name, "date": asof, "strategy": config.strategy,
            "stage": "signal" if triggered else "watch", "score": ranking_score,
            "technical_score": score, "fundamental_score": fundamental_score,
            "fundamental_data_status": data_status,
            "close": float(row["收盘"]), "position": float(row["LP_POSITION"]),
            "rsi": float(row["LP_RSI"]), "volume_ratio": float(row["LP_VOLUME_RATIO"]),
            "amount20": float(row.get("LP_AMOUNT20", 0)),
            "atr_pct": float(row.get("LP_ATR_RATIO", 0)) * 100, "reason": reason}
    if financial is not None:
        output.update({field: financial.get(field) for field in FINANCIAL_FIELDS})
    return output, None


def scan_pool(provider, stocks, start, end, config, workers=4, progress=print, fundamental_panels=None, frames=None):
    benchmark = provider.history("sh000001", start, end)
    state = market_state(benchmark, end, config.market_mode)
    rows, issues, fetched = [], [], 0

    def work(stock):
        frame = frames[stock["code"]] if frames is not None else provider.history(symbol_for(stock["code"]), start, end)
        name = frame.attrs.get("name") or stock["name"]
        financial = row_on((fundamental_panels or {}).get(stock["code"]), state["date"])
        row, reason = evaluate_stock(frame, stock["code"], name, state["date"], config, state["allowed"], financial)
        return row, reason

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(work, stock): stock for stock in stocks}
        for i, future in enumerate(as_completed(futures), 1):
            stock = futures[future]
            try:
                row, reason = future.result()
                fetched += 1
                if row:
                    rows.append(row)
                else:
                    issues.append({"code": stock["code"], "status": "excluded", "reason": reason})
            except Exception as exc:
                issues.append({"code": stock["code"], "status": "error", "reason": str(exc)})
            if i % 50 == 0 or i == len(stocks):
                progress(f"扫描 {i}/{len(stocks)}，行情成功 {fetched}，低位候选 {len(rows)}")
    result = pd.DataFrame(rows, columns=RESULT_FIELDS)
    if not result.empty:
        result = result.sort_values(["stage", "score", "code"], ascending=[True, False, True]).reset_index(drop=True)
    failures = pd.DataFrame(issues, columns=["code", "status", "reason"])
    summary = {"market": state, "pool_count": len(stocks), "fetched_count": fetched,
               "error_count": int((failures["status"] == "error").sum()),
               "signal_count": int((result["stage"] == "signal").sum()),
               "watch_count": int((result["stage"] == "watch").sum())}
    summary["fundamental_rejected_count"] = int(failures["reason"].fillna("").str.startswith("基本面过滤").sum())
    return result, failures, summary
