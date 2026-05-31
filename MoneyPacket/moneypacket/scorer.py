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
                    config: MoneySelectConfig = DEFAULT_CONFIG) -> int:
    """
    根据检测结果计算综合强度评分 (0-100)。

    Args:
        signal_result: detect_signal() 返回的结果字典
        config: 配置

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
    # 维度一: 趋势强度 (0-25)
    # ================================================================
    trend_score = 0.0

    # MA20/MA60 差距分 (0-10): 差距越大趋势越强
    ma20 = float(latest.get("ma20", np.nan))
    ma60 = float(latest.get("ma60", np.nan))
    if not pd.isna(ma20) and not pd.isna(ma60) and ma60 > 0:
        ma_gap_pct = (ma20 - ma60) / ma60 * 100
        # ma_gap 0%→0.5分, 2%→4分, 5%→8分, 10%+→10分
        trend_score += min(ma_gap_pct * 1.2, 10)

    # 20日涨幅分 (0-10): 15%→3分, 25%→7分, 35%+→10分
    chg_20d = trend.get("chg_20d", 0)
    if chg_20d > 0:
        trend_score += min((chg_20d - 10) * 0.35, 10)

    # 短期MA态势加分 (0-5)
    ma5 = float(latest.get("ma5", np.nan))
    if not pd.isna(ma5) and not pd.isna(ma20):
        if ma5 > ma20:
            trend_score += 3  # 短期强势
        if ma5 > ma10_val if not pd.isna(ma10_val := float(latest.get("ma10", np.nan))) else False:
            trend_score += 2  # MA5>MA10，攻击形态

    trend_score = min(trend_score, 25)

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
    # 维度三: 资金行为 (0-25)
    # ================================================================
    fund_score = 0.0

    # 涨跌量比分 (0-10)
    vol_ratio = fund.get("vol_ratio", 1.0)
    if vol_ratio > 1.0:
        # 1.2→3分, 1.5→6分, 2.0→8分, 3.0+→10分
        fund_score += min((vol_ratio - 0.8) * 4, 10)

    # OBV斜率分 (0-10)
    obv_slope = fund.get("obv_slope", 0)
    if obv_slope > 0:
        # 归一化斜率转分数
        fund_score += min(obv_slope * 500, 10)
    elif obv_slope < 0:
        fund_score += max(obv_slope * 500, -3)  # OBV下降适当扣分

    # OBV高位加分 (0-5)
    if fund.get("obv_at_high", False):
        fund_score += 5

    fund_score = max(min(fund_score, 25), 0)

    # ================================================================
    # 维度四: 触发信号质量 (0-25)
    # ================================================================
    trigger_score = 0.0

    if "回踩反包" in types:
        trigger_score += 10
        # 回踩越精准分越高
        pullback = signal_result.get("trigger_detail", {}).get("pullback", {})
        if pullback.get("vol_ratio", 1) < 0.5:
            trigger_score += 2  # 极致缩量
        if pullback.get("near_ma20", False) and pullback.get("near_ma10", False):
            trigger_score += 1  # 同时回踩双均线

    if "平台突破" in types:
        trigger_score += 12
        # 突破幅度加分
        breakout = signal_result.get("trigger_detail", {}).get("breakout", {})
        breakout_pct = breakout.get("breakout_pct", 0)
        if breakout_pct > 3:
            trigger_score += 2  # 有效突破（>3%）

    if "VCP启动" in types:
        trigger_score += 15  # VCP 技术含量最高
        vcp = signal_result.get("trigger_detail", {}).get("vcp", {})
        if vcp.get("vol_ratio", 0) > 2.0:
            trigger_score += 2  # 放量明显

    # 多信号叠加奖励（不封顶但截断到25）
    trigger_score = min(trigger_score, 25)

    # ================================================================
    # 综合评分
    # ================================================================
    total = trend_score + comp_score + fund_score + trigger_score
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
