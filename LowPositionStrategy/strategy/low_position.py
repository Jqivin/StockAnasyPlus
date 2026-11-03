"""低位反转策略。

信号只使用当前及历史数据，默认在下一交易日开盘执行，避免把当日收盘价
直接当作可成交价格造成回测过于乐观。
"""
from __future__ import annotations

import pandas as pd
import numpy as np


def add_low_position_features(
    data: pd.DataFrame,
    lookback: int = 60,
    ma_period: int = 20,
    volume_period: int = 20,
    position_threshold: float = 0.45,
    min_volume_ratio: float = 1.05,
    max_ma_slope: float = -0.01,
    strategy: str = "legacy",
    min_amount: float = 0,
    max_atr_ratio: float = 0.06,
) -> pd.DataFrame:
    """添加低位、趋势反转和量能特征。"""
    required = {"日期", "开盘", "最高", "最低", "收盘", "成交量"}
    missing = required.difference(data.columns)
    if missing:
        raise ValueError(f"缺少行情字段: {', '.join(sorted(missing))}")

    if strategy not in ("legacy", "confirmed_reversal", "oversold_rebound", "trend_pullback", "pullback_rebound", "mean_reversion"):
        raise ValueError(f"未知策略: {strategy}")
    if lookback < 20 or not 0 < position_threshold < 1 or min_volume_ratio <= 0:
        raise ValueError("观察窗口、价格位置或成交量阈值无效")
    df = data.copy()
    df["日期"] = pd.to_datetime(df["日期"])
    df = df.sort_values("日期").drop_duplicates("日期", keep="last").reset_index(drop=True)
    for col in required - {"日期"}:
        df[col] = pd.to_numeric(df[col], errors="raise")
    close = df["收盘"].astype(float)
    volume = df["成交量"].astype(float)

    df["LP_MA20"] = close.rolling(ma_period, min_periods=ma_period).mean()
    df["LP_MA20_SLOPE"] = df["LP_MA20"] / df["LP_MA20"].shift(5) - 1
    df["LP_LOW_120"] = close.rolling(lookback, min_periods=lookback).min()
    df["LP_HIGH_120"] = close.rolling(lookback, min_periods=lookback).max()
    span = (df["LP_HIGH_120"] - df["LP_LOW_120"]).replace(0, np.nan)
    df["LP_POSITION"] = (close - df["LP_LOW_120"]) / span
    df["LP_VOLUME_RATIO"] = volume / volume.rolling(volume_period, min_periods=volume_period).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).rolling(14, min_periods=14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["LP_RSI"] = (100 - 100 / (1 + rs)).mask((loss == 0) & (gain > 0), 100).mask((loss == 0) & (gain == 0), 50)
    df["LP_RETURN_5D"] = close.pct_change(5)
    df["LP_RETURN_20D"] = close.pct_change(20)

    # 只用当前收盘及其以前的数据判定信号；下一根K线才执行。
    rebound = (
        (close > df["LP_MA20"])
        & (df["LP_MA20_SLOPE"] > max_ma_slope)
        & (df["LP_RSI"] > df["LP_RSI"].shift(1))
        & (df["LP_RSI"] >= 35)
        & (df["LP_RSI"] <= 68)
    )
    volume_confirm = df["LP_VOLUME_RATIO"] >= min_volume_ratio
    avoid_falling_knife = df["LP_RETURN_20D"] > -0.35
    low_position = df["LP_POSITION"] <= position_threshold
    df["LP_SIGNAL"] = (low_position & rebound & volume_confirm & avoid_falling_knife).fillna(False)

    # 便于解释每个信号满足了哪些条件。
    df["LP_SCORE"] = (
        low_position.astype(int)
        + rebound.astype(int)
        + volume_confirm.astype(int)
        + avoid_falling_knife.astype(int)
    )
    if strategy != "legacy":
        return _add_confirmed_signals(df, strategy, lookback, position_threshold,
                                      min_volume_ratio, min_amount, max_atr_ratio)
    return df


def _add_confirmed_signals(df, strategy, lookback, position_threshold,
                           min_volume_ratio, min_amount, max_atr_ratio):
    """候选策略：先确认低位与风险，再确认止跌形态。所有窗口只向后看。"""
    c, v = df["收盘"], df["成交量"]
    high, low = df["最高"], df["最低"]
    for period in (5, 10, 60, 120):
        df[f"LP_MA{period}"] = c.rolling(period).mean()
    previous_volume = v.shift(1).rolling(20).mean().replace(0, np.nan)
    df["LP_VOLUME_RATIO"] = v / previous_volume
    true_range = pd.concat([high - low, (high - c.shift()).abs(), (low - c.shift()).abs()], axis=1).max(axis=1)
    df["LP_ATR"] = true_range.rolling(14).mean()
    df["LP_ATR_RATIO"] = df["LP_ATR"] / c
    amount = df["成交额"] if "成交额" in df else c * v
    df["LP_AMOUNT20"] = amount.rolling(20).mean()
    df["LP_LOW"] = (df["LP_POSITION"] <= position_threshold).fillna(False)
    df["LP_DRAWDOWN"] = c / df["LP_HIGH_120"] - 1
    # 拒绝明显的持续急跌、高波动和无成交量标的。
    risk_ok = ((df["LP_RETURN_20D"] > -0.25) & (df["LP_RETURN_5D"] > -0.12)
               & (df["LP_ATR_RATIO"] <= max_atr_ratio)
               & (df["LP_AMOUNT20"] >= min_amount) & (v > 0)
               & (c / c.shift() - 1 < 0.095))
    rsi = df["LP_RSI"]
    candle = (c > df["开盘"]) & ((c - low) / (high - low).replace(0, np.nan) >= 0.65)
    if strategy == "confirmed_reversal":
        # 低位不等于买点：均线趋平，放量收复MA20，且突破前5日收盘。
        trend = (c > df["LP_MA20"]) & (df["LP_MA20_SLOPE"] > -0.01) & (c <= df["LP_MA20"] * 1.08)
        trigger = (c > c.shift().rolling(5).max()) & candle & rsi.between(40, 65) & (rsi > rsi.shift())
        volume_ok = df["LP_VOLUME_RATIO"].between(min_volume_ratio, 3.0)
        reason = "低位放量转强：均线趋平，放量收复MA20，突破前5日收盘"
    elif strategy == "oversold_rebound":
        # RSI曾超卖且收盘曾跌破布林下轨，随后收复MA5和下轨；不直接接下跌。
        lower_band = df["LP_MA20"] - 2 * c.rolling(20).std(ddof=0)
        oversold = ((rsi.shift().rolling(5).min() < 30)
                    & (c < lower_band).shift(1).rolling(5).max().eq(1))
        trend = (c > df["LP_MA5"]) & (c > lower_band) & (c <= df["LP_MA20"] * 1.05)
        trigger = oversold & candle & (rsi > rsi.shift()) & rsi.between(30, 55)
        volume_ok = df["LP_VOLUME_RATIO"].between(1.0, 2.5)
        reason = "超跌止跌反弹：近期RSI超卖，收复布林下轨和MA5"
    elif strategy == "trend_pullback":
        # 上升趋势中的低位回踩，避免把长期下降趋势当成便宜。
        trend = ((df["LP_MA20"] > df["LP_MA60"])
                 & (df["LP_MA60"] >= df["LP_MA60"].shift(5)) & (c > df["LP_MA60"]))
        pullback = (df["最低"].shift().rolling(5).min() <= df["LP_MA20"] * 1.03)
        dry_volume = v.shift().rolling(3).mean() < previous_volume
        trigger = (pullback & dry_volume & (c > df["LP_MA10"])
                   & (c.shift() <= df["LP_MA10"].shift()) & candle & rsi.between(40, 65))
        volume_ok = df["LP_VOLUME_RATIO"].between(1.0, 2.5)
        reason = "趋势回踩转强：MA60向上，缩量回踩后收复MA10"
    elif strategy == "pullback_rebound":
        # 只在中期趋势稳定时参与短线回撤后的恢复，不要求先突破前5日高点。
        delta = c.diff()
        gain5 = delta.clip(lower=0).rolling(5).mean()
        loss5 = (-delta.clip(upper=0)).rolling(5).mean()
        rsi5 = (100 - 100 / (1 + gain5 / loss5.replace(0, np.nan)))
        rsi5 = rsi5.mask((loss5 == 0) & (gain5 > 0), 100).mask((loss5 == 0) & (gain5 == 0), 50)
        df["LP_RSI5"] = rsi5
        df["LP_LOW"] &= df["LP_DRAWDOWN"] <= -.03
        trend = ((df["LP_MA60"] >= df["LP_MA60"].shift(5))
                 & (c >= df["LP_MA60"] * .97) & (df["LP_MA20"] >= df["LP_MA60"] * .98))
        pulled_back = ((rsi5.shift().rolling(5).min() <= 40)
                       & (low.shift().rolling(5).min() <= df["LP_MA10"].shift() * .995))
        trigger = (pulled_back & candle & (c > c.shift()) & (c > df["LP_MA5"])
                   & (c <= df["LP_MA20"] * 1.04) & rsi.between(35, 65))
        volume_ok = df["LP_VOLUME_RATIO"].between(min_volume_ratio, 2.5)
        reason = "趋势回撤修复：MA60稳定，近期短线超卖，阳线收复MA5且不追高"
    else:
        # 另一种独立逻辑：中长期向上时买短线超卖，短均线修复后主动退出。
        delta = c.diff()
        gain2 = delta.clip(lower=0).ewm(alpha=.5, adjust=False, min_periods=2).mean()
        loss2 = (-delta.clip(upper=0)).ewm(alpha=.5, adjust=False, min_periods=2).mean()
        rsi2 = 100 - 100 / (1 + gain2 / loss2.replace(0, np.nan))
        df["LP_RSI2"] = rsi2.mask((loss2 == 0) & (gain2 > 0), 100).mask((loss2 == 0) & (gain2 == 0), 50)
        low20, high20 = c.rolling(20).min(), c.rolling(20).max()
        df["LP_SHORT_POSITION"] = (c - low20) / (high20 - low20).replace(0, np.nan)
        df["LP_LOW"] &= df["LP_SHORT_POSITION"] <= .35
        trend = (c > df["LP_MA120"]) & (df["LP_MA120"] >= df["LP_MA120"].shift(5))
        trigger = (df["LP_RSI2"] <= 15) & (c <= df["LP_MA20"] * 1.02)
        volume_ok = df["LP_VOLUME_RATIO"].between(min_volume_ratio, 2.5)
        df["LP_EXIT_SIGNAL"] = (c >= df["LP_MA5"]).fillna(False)
        reason = "趋势内短线超卖：MA120向上，RSI2低于15且处20日低位；修复MA5后退出"
    df["LP_RISK_OK"] = risk_ok.fillna(False)
    df["LP_SETUP"] = (df["LP_LOW"] & risk_ok).fillna(False)
    df["LP_SIGNAL"] = (df["LP_SETUP"] & trend & trigger & volume_ok).fillna(False)
    # 规则分数只用于排序，不是历史胜率或未来上涨概率。
    df["LP_SCORE"] = (30 * df["LP_LOW"].astype(int) + 20 * risk_ok.fillna(False).astype(int)
                      + 15 * trend.fillna(False).astype(int) + 20 * trigger.fillna(False).astype(int)
                      + 10 * volume_ok.fillna(False).astype(int)
                      + 5 * ((rsi >= 40) & (rsi <= 60)).astype(int))
    df["LP_REASON"] = np.where(df["LP_SIGNAL"], reason, "低位观察：尚未满足全部转强条件")
    df["LP_STRATEGY"] = strategy
    return df

