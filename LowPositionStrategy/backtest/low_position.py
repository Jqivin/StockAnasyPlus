"""按日推进的单标的回测：收盘确认信号、下一交易日开盘买入。"""
from __future__ import annotations
import math
import pandas as pd
from strategy.low_position import add_low_position_features


def run_low_position_backtest(
    data: pd.DataFrame, initial_capital=100_000, lookback=60,
    position_threshold=0.45, min_volume_ratio=1.05, max_ma_slope=-0.01,
    position_size=0.95, commission=0.0003, stamp_tax=0.0005,
    slippage=0.001, stop_loss=0.08, take_profit=0.16, max_hold_days=20,
    strategy="legacy", min_amount=0, max_atr_ratio=0.06,
    market_allowed=None, trade_start=None, trade_end=None, min_score=0,
    lot_size=100, min_commission=5.0, limit_pct=0.10,
    entry_allowed=None, max_entry_gap=None, exit_on_recovery=None,
):
    """日线回测，T+1，100股一手，扣除费用；一字板不可成交。

    止盈/止损同时触及时按止损。无法期末平仓则保留未实现盈亏。
    费用均为可调模拟参数。market_allowed仅读取信号日的已知环境。
    """
    if exit_on_recovery is None:
        exit_on_recovery = strategy == "mean_reversion"
    if (initial_capital <= 0 or not 0 < position_size <= 1 or lot_size < 1
            or max_hold_days < 1 or not 0 < stop_loss < 1 or take_profit <= 0
            or commission < 0 or stamp_tax < 0 or not 0 <= slippage < 1
            or min_commission < 0 or not 0 < limit_pct < 1
            or (max_entry_gap is not None and not 0 < max_entry_gap < 1)):
        raise ValueError("无效的资金、仓位、费用或退出参数")
    df = add_low_position_features(
        data, lookback=lookback, position_threshold=position_threshold,
        min_volume_ratio=min_volume_ratio, max_ma_slope=max_ma_slope,
        strategy=strategy, min_amount=min_amount, max_atr_ratio=max_atr_ratio,
    )
    if trade_end:
        df = df[df["日期"] <= pd.Timestamp(trade_end)].reset_index(drop=True)
    cash, shares, entry_price, entry_cost, entry_index = float(initial_capital), 0, 0., 0., -1
    entry_date = None
    entry_signal_date = None
    trades, equity = [], []

    def fee(value):
        return max(value * commission, min_commission) if commission > 0 else 0.

    def locked(row, prev_close, up):
        if row["成交量"] <= 0:
            return True
        one_price = abs(row["最高"] - row["最低"]) < 1e-6
        change = row["开盘"] / prev_close - 1
        return one_price and (change >= limit_pct - .005 if up else change <= -limit_pct + .005)

    def sell(row, price, reason, i):
        nonlocal cash, shares
        net_price = price * (1 - slippage)
        proceeds = shares * net_price
        revenue = proceeds - fee(proceeds) - proceeds * stamp_tax
        pnl = revenue - entry_cost
        cash += revenue
        trades.append({"signal_date": entry_signal_date, "entry_date": entry_date, "exit_date": row["日期"],
                       "entry_price": entry_price, "exit_price": net_price, "shares": shares,
                       "hold_days": i - entry_index, "pnl": pnl,
                       "return": pnl / entry_cost, "reason": reason})
        shares = 0

    for i, row in df.iterrows():
        if trade_start and row["日期"] < pd.Timestamp(trade_start):
            continue
        prev = df.iloc[i - 1] if i > 0 else None
        if shares == 0 and prev is not None:
            signal_date = prev["日期"].strftime("%Y-%m-%d")
            allowed = market_allowed is None or bool(market_allowed.get(signal_date, False))
            allowed = allowed and (entry_allowed is None or bool(entry_allowed.get(signal_date, False)))
            score = float(prev["LP_SCORE"]) * (25 if strategy == "legacy" else 1)
            in_window = not trade_start or prev["日期"] >= pd.Timestamp(trade_start)
            gap_ok = max_entry_gap is None or abs(float(row["开盘"]) / float(prev["收盘"]) - 1) <= max_entry_gap + 1e-12
            if (bool(prev["LP_SIGNAL"]) and allowed and in_window and score >= min_score
                    and gap_ok and not locked(row, prev["收盘"], True)):
                buy_price = float(row["开盘"]) * (1 + slippage)
                budget = cash * position_size
                size = int(budget / buy_price / lot_size) * lot_size
                while size > 0 and size * buy_price + fee(size * buy_price) > budget:
                    size -= lot_size
                if size > 0:
                    shares, entry_price = size, buy_price
                    entry_cost = size * buy_price + fee(size * buy_price)
                    cash -= entry_cost
                    entry_date, entry_index = row["日期"], i
                    entry_signal_date = prev["日期"]
        if shares > 0 and i > entry_index and not locked(row, prev["收盘"], False):
            stop, target = entry_price * (1 - stop_loss), entry_price * (1 + take_profit)
            price, reason = None, None
            if row["开盘"] <= stop:
                price, reason = row["开盘"], "stop_loss_gap"
            elif row["开盘"] >= target:
                price, reason = row["开盘"], "take_profit_gap"
            elif exit_on_recovery and bool(prev.get("LP_EXIT_SIGNAL", False)):
                price, reason = row["开盘"], "recovery_exit"
            elif row["最低"] <= stop:
                price, reason = stop, "stop_loss"
            elif row["最高"] >= target:
                price, reason = target, "take_profit"
            elif i - entry_index >= max_hold_days:
                price, reason = row["收盘"], "time_exit"
            if price is not None:
                sell(row, float(price), reason, i)
        equity.append({"date": row["日期"], "equity": cash + shares * float(row["收盘"])})
    if shares > 0 and len(df) - 1 > entry_index:
        last, previous = df.iloc[-1], df.iloc[-2]
        if not locked(last, previous["收盘"], False):
            sell(last, float(last["收盘"]), "end_of_data", len(df) - 1)
            equity[-1]["equity"] = cash
    equity_df = pd.DataFrame(equity, columns=["date", "equity"])
    trades_df = pd.DataFrame(trades, columns=["signal_date", "entry_date", "exit_date", "entry_price", "exit_price",
                                             "shares", "hold_days", "pnl", "return", "reason"])
    values = pd.Series([initial_capital] + equity_df["equity"].tolist(), dtype=float)
    final = float(values.iloc[-1])
    total_return = final / initial_capital - 1
    years = max(len(equity_df) / 252, 1 / 252)
    annual_return = (1 + total_return) ** (1 / years) - 1 if total_return > -1 else -1
    daily = values.pct_change().dropna()
    volatility = float(daily.std(ddof=0) * math.sqrt(252)) if len(daily) else 0.
    sharpe = float(daily.mean() / daily.std(ddof=0) * math.sqrt(252)) if volatility > 0 else 0.
    drawdown = float((values / values.cummax() - 1).min())
    wins = float(trades_df.loc[trades_df["pnl"] > 0, "pnl"].sum())
    losses = float(-trades_df.loc[trades_df["pnl"] < 0, "pnl"].sum())
    n = len(trades_df)
    win_rate = float((trades_df["pnl"] > 0).mean()) if n else math.nan
    z = 1.96
    lower = ((win_rate + z*z/(2*n) - z*math.sqrt(win_rate*(1-win_rate)/n + z*z/(4*n*n)))
             / (1 + z*z/n)) if n else math.nan
    return {"initial_capital": initial_capital, "final_capital": final, "cash": cash,
            "open_shares": shares, "total_return": total_return, "annual_return": annual_return,
            "volatility": volatility, "sharpe_ratio": sharpe, "max_drawdown": drawdown,
            "win_rate": win_rate, "win_rate_lower95": lower,
            "profit_factor": wins / losses if losses else (float("inf") if wins else 0.),
            "total_trades": n, "equity_curve": equity_df, "trades": trades_df, "signals": df}
