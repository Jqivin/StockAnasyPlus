"""
强度评分模块
------------
四级打分 (Trend / Compression / Fund / Trigger 各 25 分)，总分 0-100。

评分原则:
  - 不封顶的子维度用 min(score, max) 截断
  - 同一维度多项叠加不超过该维度上限
  - 总分直接求和，不做加权（已通过各维度上限平衡）
"""

import numpy as np
import pandas as pd

from .config import MoneySelectConfig, DEFAULT_CONFIG
from .engine import detect_signal
from .indicators import add_all_indicators


def calculate_score(signal_result: dict,
                    config: MoneySelectConfig = DEFAULT_CONFIG,
                    market_context: dict = None) -> int:
    """
    根据检测结果计算综合强度评分 (0-100)。

    Args:
        signal_result: detect_signal() 返回的结果字典
        config: 配置
        market_context: 市场情绪上下文，含 median_ret_20d 等

    Returns:
        0-100 的整数评分
    """
    df = signal_result.get("_df")
    if df is None or df.empty:
        return 0

    latest = df.iloc[-1]
    trend = signal_result.get("trend", {})
    compression = signal_result.get("compression", {})
    fund = signal_result.get("fund", {})
    types = signal_result.get("types", [])

    # ================================================================
    # 维度一: 趋势强度 (0-15) — 短期交易中趋势最重要是"不逆势"而非"极强"
    # ================================================================
    trend_score = 0.0

    # MA20/MA60 差距分 (0-6)
    ma20 = float(latest.get("ma20", np.nan))
    ma60 = float(latest.get("ma60", np.nan))
    if not pd.isna(ma20) and not pd.isna(ma60) and ma60 > 0:
        ma_gap_pct = (ma20 - ma60) / ma60 * 100
        trend_score += min(ma_gap_pct * 1.0, 6)

    # 20日涨幅分 (0-5): 温和上涨最好，暴涨反而有回调风险
    chg_20d = trend.get("chg_20d", 0)
    if 0 < chg_20d <= 30:
        trend_score += min(chg_20d * 0.17, 5)

    # 短期MA态势加分 (0-4)
    ma5 = float(latest.get("ma5", np.nan))
    if not pd.isna(ma5) and not pd.isna(ma20):
        if ma5 > ma20:
            trend_score += 2
        if ma5 > ma10_val if not pd.isna(ma10_val := float(latest.get("ma10", np.nan))) else False:
            trend_score += 2

    trend_score = min(trend_score, 15)

    # ================================================================
    # 维度二: 结构压缩质量 (0-25)
    # ================================================================
    comp_score = 0.0

    # 振幅收窄幅度分 (0-10): ratio越小分越高
    amp_ratio = compression.get("amp_ratio", 1.0)
    if amp_ratio < 1.0:
        # ratio 0.6→10分, 0.7→8分, 0.8→5分, 0.9→2分
        comp_score += min((1.0 - amp_ratio) * 25, 10)

    # ATR 下降速度分 (0-10): 斜率越负分越高
    atr_slope = compression.get("atr_slope", 0)
    atr_latest = compression.get("atr_latest", 1)
    if atr_slope < 0 and atr_latest > 0:
        normalized = abs(atr_slope) / atr_latest * 100  # 归一化下降速度
        comp_score += min(normalized * 1.5, 10)

    # 站稳MA20加分 (0-5)
    below_days = compression.get("below_ma20_days", 99)
    if below_days == 0:
        comp_score += 3  # 从未跌破
        lowest_vs = compression.get("lowest_vs_ma20", 0)
        if lowest_vs > 3:
            comp_score += 2  # 远离MA20，安全边际大

    comp_score = min(comp_score, 25)

    # ================================================================
    # 维度三: 资金行为 (0-30) — 机构资金是A股唯一可靠的上涨驱动力
    # ================================================================
    fund_score = 0.0

    # 涨跌量比分 (0-12): 量价配合越明显，机构参与度越高
    vol_ratio = fund.get("vol_ratio", 1.0)
    if vol_ratio > 1.0:
        fund_score += min((vol_ratio - 0.8) * 5, 12)
    elif vol_ratio > 0:
        fund_score += max((vol_ratio - 1.0) * 3, -3)  # 量价背离扣分

    # OBV斜率分 (0-12): 能量潮方向比价格方向更诚实
    obv_slope = fund.get("obv_slope", 0)
    if obv_slope > 0:
        fund_score += min(obv_slope * 600, 12)
    elif obv_slope < 0:
        fund_score += max(obv_slope * 300, -5)

    # OBV高位加分 (0-6): OBV创新高说明聪明钱在持续买入
    if fund.get("obv_at_high", False):
        fund_score += 6

    fund_score = max(min(fund_score, 30), 0)

    # ================================================================
    # 维度四: 触发信号质量 (0-30) — 入场时机是短线交易的生命线
    # ================================================================
    trigger_score = 0.0

    # 触发日量能扩张加分 (0-8): 量>昨量说明增量资金在行动
    vol_today = float(latest.get("vol", 0))
    vol_yesterday = float(df.iloc[-2].get("vol", 0)) if len(df) >= 2 else 0
    if vol_yesterday > 0:
        vol_expand_ratio = vol_today / vol_yesterday
        if vol_expand_ratio > 1.0:
            trigger_score += min((vol_expand_ratio - 1.0) * 5, 8)

    if "回踩反包" in types:
        trigger_score += 12
        pullback = signal_result.get("trigger_detail", {}).get("pullback", {})
        if pullback.get("vol_ratio", 1) < 0.5:
            trigger_score += 3  # 极致缩量回踩 = 洗盘彻底
        if pullback.get("near_ma20", False) and pullback.get("near_ma10", False):
            trigger_score += 2  # 双均线支撑

    if "平台突破" in types:
        trigger_score += 10
        breakout = signal_result.get("trigger_detail", {}).get("breakout", {})
        breakout_pct = breakout.get("breakout_pct", 0)
        if breakout_pct > 3:
            trigger_score += 3

    if "VCP启动" in types:
        trigger_score += 18  # VCP = 教科书级收敛后启动
        vcp = signal_result.get("trigger_detail", {}).get("vcp", {})
        if vcp.get("vol_ratio", 0) > 2.0:
            trigger_score += 3

    trigger_score = min(trigger_score, 30)

    # ================================================================
    # 维度五: 相对强度 (0-10 bonus)
    # 个股涨幅超越市场均值 → 属于强势行业/题材的概率更高
    # ================================================================
    rs_bonus = 0.0
    if market_context and config.use_relative_strength:
        chg_20d = trend.get("chg_20d", 0)
        market_median = market_context.get("median_ret_20d", 0)
        rs_diff = chg_20d - market_median  # 个股20日涨幅超越市场均值的幅度

        if rs_diff > 3:
            # 超越3%以上开始给加分，线性增长到上限
            rs_bonus = min(rs_diff * 0.6, config.rs_bonus_max)
        elif rs_diff < -5:
            # 严重跑输市场，轻微扣分
            rs_bonus = max(rs_diff * 0.2, -5)

    # ================================================================
    # 综合评分
    # ================================================================
    total = trend_score + comp_score + fund_score + trigger_score + rs_bonus
    # 各维度单独截断后再检查总上限
    total = min(total, 100)

    return max(0, round(total))


def get_grade(score: int) -> str:
    """评分转等级"""
    if score >= 80:
        return "S"
    elif score >= 60:
        return "A"
    elif score >= 40:
        return "B"
    else:
        return "C"
