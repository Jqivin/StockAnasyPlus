"""预先固定候选的分段研究。选择只读取训练指标，后段只作历史复核。"""
from __future__ import annotations

from dataclasses import asdict
import json
import math

import pandas as pd

from backtest.low_position import run_low_position_backtest
from profiles import PROFILES, WIN_RATE_CANDIDATES
from scanner import market_allowed_map

MIN_TRADES = 30
MIN_STOCKS = 10
MIN_MONTHS = 6
MIN_PROFIT_FACTOR = 1.05
MAX_DRAWDOWN = -.25


def summarize(results):
    trades = pd.concat([r["trades"] for r in results], ignore_index=True)
    n = len(trades)
    wins = trades.loc[trades["pnl"] > 0]
    losses = trades.loc[trades["pnl"] < 0]
    rate = len(wins) / n if n else math.nan
    z = 1.96
    lower = ((rate + z*z/(2*n) - z*math.sqrt(rate*(1-rate)/n + z*z/(4*n*n)))
             / (1+z*z/n)) if n else math.nan
    gains, lost = float(wins["pnl"].sum()), float(-losses["pnl"].sum())
    return {
        "stocks": len(results), "trades": n, "win_rate": rate, "win_rate_lower95": lower,
        "profit_factor": gains / lost if lost else (math.inf if gains else math.nan),
        "mean_trade_return": float(trades["return"].mean()) if n else math.nan,
        "avg_win_return": float(wins["return"].mean()) if len(wins) else math.nan,
        "avg_loss_return": float(losses["return"].mean()) if len(losses) else math.nan,
        "mean_stock_return": sum(r["total_return"] for r in results) / len(results),
        "worst_stock_drawdown": min(r["max_drawdown"] for r in results),
        "open_positions": sum(r["open_shares"] > 0 for r in results),
        "trading_stocks": int(trades["code"].nunique()) if n else 0,
        "entry_months": int(pd.to_datetime(trades["entry_date"]).dt.to_period("M").nunique()) if n else 0,
        "sample_status": "没有交易" if not n else "样本不足" if n < MIN_TRADES else "历史复核，非独立新样本",
    }, trades


def evaluate_profile(frames, benchmark, profile, start, end, costs, overrides=None):
    config = profile.scan_config(**(overrides or {}))
    close = benchmark.loc[benchmark["日期"] <= pd.Timestamp(end)].set_index("日期")["收盘"].sort_index()
    market_map = market_allowed_map(benchmark.loc[benchmark["日期"] <= pd.Timestamp(end)], config.market_mode)
    def run_one(code, frame, entry_allowed=None):
        # 在生成任何指标前截断后段；训练选择不能接触后段价格或财务信息。
        bars = frame[frame["日期"] <= pd.Timestamp(end)]
        result = run_low_position_backtest(
            bars, strategy=config.strategy, lookback=config.lookback,
            position_threshold=config.position_threshold, min_volume_ratio=config.min_volume_ratio,
            min_amount=config.min_amount, max_atr_ratio=config.max_atr_ratio, min_score=config.min_score,
            stop_loss=profile.stop_loss, take_profit=profile.take_profit,
            max_hold_days=profile.max_hold_days, max_entry_gap=profile.max_entry_gap,
            exit_on_recovery=profile.exit_on_recovery,
            trade_start=start, trade_end=end, market_allowed=market_map if config.market_filter else None,
            entry_allowed=entry_allowed,
            limit_pct=.20 if code.startswith(("300", "301", "688", "689")) else .10, **costs,
        )
        result["trades"] = result["trades"].assign(code=code, profile=profile.name)
        return result

    preliminary = {code: run_one(code, frame) for code, frame in sorted(frames.items())}
    entry_maps = None
    if profile.max_entries_per_day is not None:
        candidates = []
        for code, result in preliminary.items():
            signals = result["signals"]
            signals = signals[
                signals["日期"].between(pd.Timestamp(start), pd.Timestamp(end))
                & signals["LP_SIGNAL"].astype(bool)
            ]
            for _, row in signals.iterrows():
                date = row["日期"].strftime("%Y-%m-%d")
                if config.market_filter and not market_map.get(date, False):
                    continue
                candidates.append({"date": date, "code": code,
                                   "score": float(row.get("LP_SCORE", 0)),
                                   "position": float(row.get("LP_POSITION", 1))})
        selected = set()
        if candidates:
            ranked = pd.DataFrame(candidates).sort_values(
                ["date", "score", "position", "code"], ascending=[True, False, True, True]
            )
            chosen = ranked.groupby("date", group_keys=False).head(profile.max_entries_per_day)
            if profile.loss_pause_after is not None and profile.loss_pause_days > 0:
                trade_lookup = {}
                for code, result in preliminary.items():
                    for _, trade in result["trades"].iterrows():
                        if pd.isna(trade.get("signal_date")):
                            continue
                        key = (pd.Timestamp(trade["signal_date"]).strftime("%Y-%m-%d"), code)
                        trade_lookup[key] = float(trade["pnl"])
                pause_until = None
                loss_streak = 0
                kept = []
                for _, candidate in chosen.sort_values(["date", "code"]).iterrows():
                    date = pd.Timestamp(candidate["date"])
                    if pause_until is not None and date <= pause_until:
                        continue
                    key = (candidate["date"], candidate["code"])
                    if key not in trade_lookup:
                        continue
                    kept.append(candidate)
                    if trade_lookup[key] < 0:
                        loss_streak += 1
                    else:
                        loss_streak = 0
                    if loss_streak >= profile.loss_pause_after:
                        pause_until = date + pd.Timedelta(days=profile.loss_pause_days)
                        loss_streak = 0
                chosen = pd.DataFrame(kept)
            selected = set(zip(chosen["date"], chosen["code"])) if not chosen.empty else set()
        entry_maps = {
            code: {date: (date, code) in selected for date, _ in selected}
            for code in frames
        }
    results = [run_one(code, frame, entry_maps.get(code) if entry_maps is not None else None)
               for code, frame in sorted(frames.items())]
    summary, trades = summarize(results)
    summary["max_entries_per_day"] = profile.max_entries_per_day
    summary["loss_pause_after"] = profile.loss_pause_after
    summary["loss_pause_days"] = profile.loss_pause_days
    return {"profile": profile.name, **asdict(profile), **summary}, trades


def select_training_profile(training):
    """样本与收益底线通过后，优先Wilson胜率下限；不接收验证表。"""
    eligible = training[
        (training["trades"] >= MIN_TRADES) & (training["trading_stocks"] >= MIN_STOCKS)
        & (training["entry_months"] >= MIN_MONTHS) & (training["profit_factor"] >= MIN_PROFIT_FACTOR)
        & (training["mean_trade_return"] > 0) & (training["mean_stock_return"] > 0)
        & (training["worst_stock_drawdown"] >= MAX_DRAWDOWN)
    ]
    if eligible.empty:
        return None
    return str(eligible.sort_values(["profit_factor", "mean_trade_return", "win_rate_lower95", "profile"],
                                   ascending=[False, False, False, True]).iloc[0]["profile"])


def compare_win_rate(frames, benchmark, args, out):
    costs = {key: getattr(args, key) for key in ("commission", "stamp_tax", "slippage")}
    # 研究对比固定候选，不把命令行中单个策略的覆盖参数混入。
    train_end = (pd.Timestamp(args.split_date) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    rows, all_trades = [], []
    for name in WIN_RATE_CANDIDATES:
        print(f"训练方案 {name}", flush=True)
        row, trades = evaluate_profile(frames, benchmark, PROFILES[name], args.start, train_end, costs)
        rows.append({**row, "segment": "train"})
        all_trades.append(trades.assign(segment="train"))
    training = pd.DataFrame(rows)
    training.to_csv(out / "training_profiles.csv", index=False, encoding="utf-8-sig")
    selected = select_training_profile(training)
    selection = {
        "selected_profile": selected,
        "selected_rules": asdict(PROFILES[selected]) if selected else None,
        "rules_version": "win_rate_v4.1",
        "scan_defaults": asdict(PROFILES[selected].scan_config()) if selected else None,
        "selection_uses": "train_only", "train_start": args.start, "train_end": train_end,
        "candidates": list(WIN_RATE_CANDIDATES),
        "criteria": {"min_trades": MIN_TRADES, "min_stocks": MIN_STOCKS, "min_months": MIN_MONTHS,
                     "min_profit_factor": MIN_PROFIT_FACTOR, "max_drawdown": MAX_DRAWDOWN,
                     "priority": "profit_factor_then_mean_trade_return_then_win_rate_lower95"},
        "status": "训练段通过研究门槛" if selected else "没有方案通过训练段门槛，不自动推荐",
        "note": "后段已被此前研究查看，候选也经过探索性增补，仅为历史复核；日线交易有相关性，Wilson下限为描述性近似。",
    }
    # 先落盘冻结选择，再计算后段；绝不按后段最优方案更改选择。
    (out / "selection.json").write_text(json.dumps(selection, ensure_ascii=False, indent=2), encoding="utf-8")
    for name in WIN_RATE_CANDIDATES:
        print(f"历史复核方案 {name}", flush=True)
        row, trades = evaluate_profile(frames, benchmark, PROFILES[name], args.split_date, args.date, costs)
        rows.append({**row, "segment": "validation"})
        all_trades.append(trades.assign(segment="validation"))
    table = pd.DataFrame(rows)
    table["selected_on_train"] = table["profile"].eq(selected)
    reviewed = table[(table["profile"] == selected) & (table["segment"] == "validation")]
    if not reviewed.empty:
        review = reviewed.iloc[0]
        passed = bool(review["trades"] >= MIN_TRADES and review["profit_factor"] >= MIN_PROFIT_FACTOR
                      and review["mean_trade_return"] > 0 and review["mean_stock_return"] > 0
                      and review["worst_stock_drawdown"] >= MAX_DRAWDOWN)
        selection["historical_review_passed"] = passed
        selection["review_status"] = "历史复核通过收益底线，仍需新样本检验" if passed else "历史复核未通过收益底线，不作为实盘推荐"
    else:
        selection["historical_review_passed"] = False
        selection["review_status"] = "无训练段合格方案"
    (out / "selection.json").write_text(json.dumps(selection, ensure_ascii=False, indent=2), encoding="utf-8")
    table.to_csv(out / "win_rate_comparison.csv", index=False, encoding="utf-8-sig")
    pd.concat(all_trades, ignore_index=True).to_csv(out / "win_rate_trades.csv", index=False, encoding="utf-8-sig")
    print(table[["profile", "segment", "trades", "win_rate", "profit_factor", "mean_trade_return",
                 "mean_stock_return", "worst_stock_drawdown", "selected_on_train"]].to_string(index=False))
    print(f"训练段选择：{selected or '无合格方案'}；后段是历史复核，不能称全新样本外验证。")
    print(selection["review_status"])
    print("各股票采用独立账户，单股收益均值及最差单股回撤不是共享资金组合指标。基本面仅作扫描排序，不改变这些入场信号。")
    return table
