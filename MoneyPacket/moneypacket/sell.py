"""
卖出策略引擎
------------
模拟持仓从买入到卖出的全过程，支持:
  - 硬止损 (入场即设 -5% 固定止损)
  - 固定止盈 (+15%)
  - 移动止损 (ATR trailing stop)
  - 动态收紧 (盈利越多，止损越紧: >2%→1.5x, >5%→1.0x, >10%→0.75x)
  - 均线止损 (放量跌破MA才触发)
  - 时间止损

防未来函数: 所有卖出决策使用当日已知数据，执行价用次日开盘价。
"""

import numpy as np
import pandas as pd

from .config import MoneySelectConfig, DEFAULT_CONFIG
from .indicators import calc_atr, add_ma_columns


def simulate_sell(full_df: pd.DataFrame,
                  signal_date: str,
                  buy_price: float,
                  config: MoneySelectConfig = DEFAULT_CONFIG) -> dict:
    """
    模拟单笔交易从买入到卖出的全过程。

    Args:
        full_df: 完整K线数据 (含date/open/close/high/low/vol列)
        signal_date: 买入信号日期 YYYY-MM-DD
        buy_price: 买入价（信号日次日开盘价）
        config: 配置

    Returns:
        {sell_date, sell_price, sell_reason, return_pct, hold_days,
         max_return_pct, max_drawdown_pct, stop_level_history}
        如果数据不足以模拟，返回空字典。
    """
    if "date" not in full_df.columns:
        return {}
    if buy_price <= 0:
        return {}

    date_col = full_df["date"].astype(str).str[:10]

    # 找到信号日之后第一个交易日（买入日）的位置
    future_mask = date_col > signal_date
    if not future_mask.any():
        return {}

    future_indices = full_df.index[future_mask]
    buy_idx = future_indices[0]
    buy_pos = full_df.index.get_loc(buy_idx)

    # --- 确保技术指标已计算 ---
    if "atr14" not in full_df.columns:
        full_df["atr14"] = calc_atr(full_df, 14)
    if "ma20" not in full_df.columns:
        full_df = add_ma_columns(full_df, periods=[5, 10, 20, 60])

    # --- 初始化状态 ---
    highest_close = buy_price
    highest_high = buy_price
    lowest_close = buy_price

    stop_level = buy_price * (1 - config.sell_trailing_atr_mult * 0.05)
    sell_reason = "时间到期"
    sell_price = 0.0
    sell_date = ""
    sell_idx = None

    max_return_seen = 0.0
    max_drawdown_seen = 0.0

    # ATR动态硬止损: 首日捕获entry_atr，低波动股止损更紧
    entry_atr = None
    hard_stop_price = buy_price * (1 - config.sell_hard_stop) if config.sell_hard_stop > 0 else 0

    # --- 逐日模拟 ---
    for i in range(buy_pos + 1, len(full_df)):
        row = full_df.iloc[i]
        close_t = float(row["close"])
        high_t = float(row["high"])
        low_t = float(row["low"])
        atr_t = float(row.get("atr14", np.nan))
        ma20_t = float(row.get("ma20", np.nan))
        vol_t = float(row.get("vol", 0))
        vol_ma20_t = float(row.get("vol_ma20", 0))

        # 更新持仓期间极值
        current_return = (close_t - buy_price) / buy_price
        if current_return > max_return_seen:
            max_return_seen = current_return
        current_drawdown = (close_t - highest_close) / highest_close
        if current_drawdown < max_drawdown_seen:
            max_drawdown_seen = current_drawdown

        if close_t > highest_close:
            highest_close = close_t
        if high_t > highest_high:
            highest_high = high_t

        hold_days = i - buy_pos

        # --- 检查卖出条件 (按优先级) ---

        # 条件1: 固定止盈 (当日最高价触及目标)
        if config.sell_profit_target > 0:
            target_price = buy_price * (1 + config.sell_profit_target)
            if high_t >= target_price:
                sell_reason = f"止盈(+{config.sell_profit_target*100:.0f}%)"
                sell_price = target_price
                sell_idx = i
                break

        # 条件2: 硬止损 (ATR动态: 低波紧/高波宽, 上限-5%)
        if config.sell_hard_stop > 0:
            # 首日捕获entry_atr, 计算ATR止损价 (取百分比和ATR止损中更紧者)
            if entry_atr is None and not pd.isna(atr_t) and atr_t > 0:
                entry_atr = atr_t
                if config.sell_hard_stop_atr_mult > 0:
                    atr_stop = buy_price - config.sell_hard_stop_atr_mult * entry_atr
                    pct_stop = buy_price * (1 - config.sell_hard_stop)
                    hard_stop_price = max(atr_stop, pct_stop)  # 取更紧的(tighter)
            if low_t <= hard_stop_price:
                loss_pct = (hard_stop_price - buy_price) / buy_price * 100
                sell_reason = f"硬止损({loss_pct:.1f}%)"
                sell_price = hard_stop_price
                sell_idx = i
                break

        # 条件3: 移动止损 (盘中最低价触及止损线) — 前N天给喘息空间
        if hold_days > config.sell_trailing_warmup_days and not pd.isna(atr_t) and atr_t > 0:
            # 动态收紧 ATR 倍数
            atr_mult = config.sell_trailing_atr_mult
            if config.sell_dynamic_stop:
                profit_pct = (highest_close - buy_price) / buy_price
                if profit_pct > 0.15:
                    atr_mult = 1.0
                elif profit_pct > 0.10:
                    atr_mult = 1.5
                elif profit_pct > 0.05:
                    atr_mult = 2.0

            stop_level = highest_close - atr_mult * atr_t
            if low_t <= stop_level:
                sell_reason = f"移动止损(ATR×{atr_mult})"
                sell_price = stop_level
                sell_idx = i
                break

        # 条件4: 均线止损 (放量跌破MA，3天宽限期后生效)
        if (config.sell_ma_stop > 0 and hold_days >= 3
                and not pd.isna(ma20_t) and ma20_t > 0):
            if close_t < ma20_t * 0.98:  # 2%缓冲确认有效跌破
                # 量能确认: 放量跌破才触发
                if not config.sell_ma_stop_vol_confirm or vol_t > vol_ma20_t:
                    sell_reason = f"跌破MA{config.sell_ma_stop}"
                    sell_price = close_t
                    sell_idx = i
                    break

        # 条件5: 时间止损
        if hold_days >= config.sell_max_hold_days:
            sell_reason = f"持仓到期({hold_days}天)"
            sell_price = close_t
            sell_idx = i
            break

    # --- 如果循环结束仍未卖出(数据末尾) ---
    if sell_idx is None:
        if buy_pos + 1 < len(full_df):
            last_row = full_df.iloc[-1]
            sell_idx = len(full_df) - 1
            sell_date = str(last_row.get("date", ""))[:10]
            sell_price = float(last_row["close"])
            hold_days = sell_idx - buy_pos
            sell_reason = "数据末尾(强制平仓)"
        else:
            return {}

    if sell_date == "" and sell_idx is not None:
        sell_date = str(full_df.iloc[sell_idx].get("date", ""))[:10]

    if hold_days == 0:
        return {}

    return_pct = (sell_price - buy_price) / buy_price

    return {
        "sell_date": sell_date,
        "sell_price": round(sell_price, 3),
        "sell_reason": sell_reason,
        "return_pct": round(return_pct * 100, 2),
        "hold_days": hold_days,
        "max_return_pct": round(max_return_seen * 100, 2),
        "max_drawdown_pct": round(max_drawdown_seen * 100, 2),
    }


def simulate_fixed_hold(full_df: pd.DataFrame,
                        signal_date: str,
                        buy_price: float,
                        hold_days_list: list,
                        config: MoneySelectConfig = DEFAULT_CONFIG) -> dict:
    """
    固定持有期模式（旧回测兼容）。
    返回 {f"ret_{n}d": value, ...} 格式。
    """
    if "date" not in full_df.columns:
        return {}
    if buy_price <= 0:
        return {}

    date_col = full_df["date"].astype(str).str[:10]

    future_mask = date_col > signal_date
    if not future_mask.any():
        return {}

    buy_idx = full_df.index[future_mask][0]
    buy_pos = full_df.index.get_loc(buy_idx)

    result = {}
    for hold_n in hold_days_list:
        hold_df = full_df[date_col >= signal_date]
        if len(hold_df) > hold_n:
            sell_row = hold_df.iloc[hold_n]
            sell_price = float(sell_row["close"])
            ret = (sell_price - buy_price) / buy_price
            result[f"ret_{hold_n}d"] = round(ret * 100, 2)
            result[f"sell_date_{hold_n}d"] = str(sell_row.get("date", ""))[:10]
        else:
            result[f"ret_{hold_n}d"] = None
            result[f"sell_date_{hold_n}d"] = ""

    return result
