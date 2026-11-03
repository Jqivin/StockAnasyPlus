"""
信号检测引擎 — MoneySelect 核心
--------------------------------
四大过滤器按序执行:
  A. 趋势过滤器    → 确认主升浪
  B. 结构压缩检测  → 确认整理末端
  C. 资金行为检测  → 确认主力未离场
  D. 触发条件匹配  → 确认启动信号

防未来函数原则:
  - 所有计算严格使用信号日及之前的数据
  - 不使用 shift(-1) 等获取未来数据
  - 回测时买入价用信号日次日开盘价（在 backtest.py 中处理）
"""

import numpy as np
import pandas as pd

from .config import MoneySelectConfig, DEFAULT_CONFIG
from .indicators import (
    calc_slope,
    calc_normalized_slope,
    add_all_indicators,
)


# ============================================================
# A. 趋势过滤器
# ============================================================

def check_trend(df_raw: pd.DataFrame,
                config: MoneySelectConfig = DEFAULT_CONFIG) -> tuple[bool, dict]:
    """
    趋势过滤 — 四个条件全部通过才算入池。

    条件 A1: MA20 > MA60（中期上升趋势，硬要求）
    条件 A2: 20日涨幅 > -8%（排除暴跌股，不要求一定大涨）
    条件 A3: 收盘价距MA20 < 15%（不追高，防买在拉升末端）
    条件 A4: 收盘价 > MA60（不在长期熊市）

    设计理念:
      - 旧版要求20日>+15%会把已大幅拉升的股票筛进来，与压缩过滤器矛盾
      - 新版不要求短期大涨，只要求中期趋势向上 + 不追高 + 不在熊市
      - 真正的好买点是"涨过一波→横盘整理→再次启动"，整理期20日涨幅自然不高
    """
    df = add_all_indicators(df_raw)
    latest = df.iloc[-1]
    detail = {}

    ma5 = latest.get("ma5", np.nan)
    ma20 = latest.get("ma20", np.nan)
    ma60 = latest.get("ma60", np.nan)
    close_today = float(latest["close"])

    if pd.isna(ma20) or pd.isna(ma60):
        return False, {"reason": "MA数据不足"}

    # -- A1: 中期趋势 MA20 > MA60 --
    mid_uptrend = ma20 > ma60
    detail["mid_uptrend"] = mid_uptrend
    detail["ma20"] = round(ma20, 2)
    detail["ma60"] = round(ma60, 2)

    # -- A2: 非急跌 20日涨幅 > -8% --
    if len(df) < 21:
        return False, {"reason": "数据不足(需>=21根K线)"}
    close_20d_ago = float(df.iloc[-21]["close"])
    chg_20d = (close_today - close_20d_ago) / close_20d_ago
    detail["chg_20d"] = round(chg_20d * 100, 1)
    a2_pass = chg_20d > config.min_20d_return

    # -- A3: 不追高 收盘距MA20 < 15% --
    ma20_distance = (close_today - ma20) / ma20
    detail["ma20_distance"] = round(ma20_distance * 100, 1)
    a3_pass = ma20_distance < config.max_ma20_distance

    # -- A4: 长期向上 股价 > MA60 --
    above_ma60 = close_today > ma60
    detail["above_ma60"] = above_ma60

    # 短期强势仅用于评分，不作为硬过滤
    short_uptrend = (not pd.isna(ma5)) and ma5 > ma20
    detail["short_uptrend"] = short_uptrend

    passed = mid_uptrend and a2_pass and a3_pass and above_ma60
    if not passed:
        reasons = []
        if not mid_uptrend:
            reasons.append(f"中期无趋势(MA20<={ma20:.1f} MA60<={ma60:.1f})")
        if not a2_pass:
            reasons.append(f"20日急跌({detail['chg_20d']}%<{config.min_20d_return*100:.0f}%)")
        if not a3_pass:
            reasons.append(f"乖离过大({detail['ma20_distance']}%>{config.max_ma20_distance*100:.0f}%)")
        if not above_ma60:
            reasons.append("股价低于MA60(长期熊市)")
        detail["reason"] = "; ".join(reasons)

    return passed, detail


# ============================================================
# B. 结构压缩检测
# ============================================================

def check_compression(df_raw: pd.DataFrame,
                      config: MoneySelectConfig = DEFAULT_CONFIG) -> tuple[bool, dict]:
    """
    结构压缩检测 — 必须全部通过。

    条件 B1: 近5日均振幅 < 前5日均振幅 * 0.85 (振幅收窄)
    条件 B2: 近10日 ATR 斜率 < 0 (ATR 下降趋势)
    条件 B3: 近10日每日最低价 >= MA20 (无跌破MA20)

    Args:
        df_raw: 原始 K 线数据
        config: 配置

    Returns:
        (passed: bool, detail: dict)
    """
    df = add_all_indicators(df_raw)
    detail = {}

    if len(df) < config.amp_narrow_window + config.amp_compare_window:
        return False, {"reason": "数据不足(振幅收窄检测)"}

    # -- B1: 10日振幅收窄 --
    # 近5日（最近端）vs 前5日（次近端）
    amp_series = df["amplitude"].dropna()
    if len(amp_series) < 10:
        return False, {"reason": "振幅数据不足"}

    recent_5_amp = amp_series.iloc[-config.amp_narrow_window:].mean()
    prior_5_amp = amp_series.iloc[-(config.amp_narrow_window + config.amp_compare_window):
                                   -config.amp_narrow_window].mean()
    amp_ratio = recent_5_amp / prior_5_amp if prior_5_amp > 0 else 1.0
    b1_pass = amp_ratio < config.amp_narrow_ratio

    detail["recent_5_amp"] = round(recent_5_amp, 2)
    detail["prior_5_amp"] = round(prior_5_amp, 2)
    detail["amp_ratio"] = round(amp_ratio, 2)

    # -- B2: ATR 不再上升（平坦或下降）--
    # 口袋支点的关键是 ATR 不再扩张，进入低波稳态
    # 条件: ATR斜率 < 0.02 * ATR均值 (允许近似平坦，不强制严格下降)
    atr_series = df.get("atr14", pd.Series())
    if atr_series.dropna().empty:
        return False, {"reason": "ATR数据不足"}

    atr_slope = calc_slope(atr_series, config.atr_slope_window)
    atr_mean = atr_series.dropna().iloc[-config.atr_slope_window:].mean()
    # 允许 ATR 斜率在微正范围内（平坦也算压缩）
    b2_pass = atr_slope < 0.03 * atr_mean if atr_mean > 0 else atr_slope < 0

    detail["atr_slope"] = round(atr_slope, 6)
    detail["atr_latest"] = round(float(atr_series.dropna().iloc[-1]), 3) if not atr_series.dropna().empty else 0

    # -- B3: 近5日无跌破MA20 --
    # 重点是信号日前后的支撑确认，用5日比10日更贴近启动点
    recent_check = df.iloc[-5:]
    lows = recent_check["low"].astype(float)
    mas = recent_check.get("ma20", pd.Series())
    if mas.dropna().empty:
        return False, {"reason": "MA20数据不足"}

    # 收盘价不能跌破 MA20（允许盘中刺破）
    closes = recent_check["close"].astype(float)
    below_ma20_count = (closes < mas).sum()
    b3_pass = below_ma20_count == 0

    detail["below_ma20_days"] = int(below_ma20_count)
    detail["lowest_vs_ma20"] = round(float((lows.iloc[-1] - mas.iloc[-1]) / mas.iloc[-1] * 100), 2)

    passed = b1_pass and b2_pass and b3_pass
    if not passed:
        reasons = []
        if not b1_pass:
            reasons.append(f"振幅未收窄(ratio={detail['amp_ratio']})")
        if not b2_pass:
            reasons.append(f"ATR未下降(slope={detail['atr_slope']})")
        if not b3_pass:
            reasons.append(f"近10日{detail['below_ma20_days']}天跌破MA20")
        detail["reason"] = "; ".join(reasons)

    return passed, detail


# ============================================================
# C. 资金行为检测
# ============================================================

def check_fund_flow(df_raw: pd.DataFrame,
                    config: MoneySelectConfig = DEFAULT_CONFIG) -> tuple[bool, dict]:
    """
    资金行为检测 — 必须全部通过。

    条件 C1: 近10日上涨日均量 > 下跌日均量 * 1.2
    条件 C2: 近20日 OBV 斜率 > 0 (OBV 保持上升趋势)

    Args:
        df_raw: 原始 K 线数据
        config: 配置

    Returns:
        (passed: bool, detail: dict)
    """
    df = add_all_indicators(df_raw)
    detail = {}

    if len(df) < config.fund_vol_window:
        return False, {"reason": "数据不足(资金检测)"}

    # -- C1: 下跌缩量，上涨放量 --
    recent = df.iloc[-config.fund_vol_window:]
    up_days = recent[recent["is_up_day"]]
    down_days = recent[~recent["is_up_day"]]

    if len(up_days) == 0 or len(down_days) == 0:
        # 全涨或全跌，无法判断量价关系，保守通过（不卡死）
        c1_pass = True
        vol_ratio = 999 if len(down_days) == 0 else 0
    else:
        avg_vol_up = up_days["vol"].astype(float).mean()
        avg_vol_down = down_days["vol"].astype(float).mean()
        vol_ratio = avg_vol_up / avg_vol_down if avg_vol_down > 0 else 999
        c1_pass = vol_ratio > config.fund_vol_ratio

    detail["up_days"] = len(up_days)
    detail["down_days"] = len(down_days)
    detail["vol_ratio"] = round(vol_ratio, 2)

    # -- C2: OBV 上升趋势 --
    obv_series = df.get("obv", pd.Series())
    if obv_series.dropna().empty:
        return False, {"reason": "OBV数据不足"}

    obv_slope = calc_normalized_slope(obv_series, config.obv_slope_window)
    c2_pass = obv_slope > 0

    detail["obv_slope"] = round(obv_slope, 6)

    # 附加: OBV 是否在近20日高位（>= 80%分位）
    obv_recent = obv_series.dropna().iloc[-config.obv_slope_window:]
    if len(obv_recent) > 0:
        obv_latest = float(obv_recent.iloc[-1])
        obv_80pct = float(obv_recent.quantile(0.8))
        detail["obv_at_high"] = obv_latest >= obv_80pct
    else:
        detail["obv_at_high"] = False

    passed = c1_pass and c2_pass
    if not passed:
        reasons = []
        if not c1_pass:
            reasons.append(f"涨跌量比{detail['vol_ratio']}<={config.fund_vol_ratio}")
        if not c2_pass:
            reasons.append("OBV未呈上升趋势")
        detail["reason"] = "; ".join(reasons)

    return passed, detail


# ============================================================
# D. 触发条件匹配
# ============================================================

def match_triggers(df_raw: pd.DataFrame,
                   config: MoneySelectConfig = DEFAULT_CONFIG) -> tuple[list[str], dict]:
    """
    触发条件匹配 — 满足任意一种即可。

    类型1【回踩反包】:
      - 今日阳线 (close > open)
      - 最低价 距 MA10 或 MA20 在 2% 以内
      - 今日缩量 (vol < vol_ma20)
      - 今日收盘 > 昨日最高价 (反包)

    类型2【平台突破】:
      - 今日收盘 > 过去10日最高价 (突破)
      - 今日放量 (vol > vol_ma20 * 1.5)
      - 昨日收盘 <= 过去10日(不含今天)最高价 (昨日未突破)

    类型3【VCP启动】:
      - 过去5日 ATR 是过去20日中最低的 (极致收敛)
      - 今日振幅 > 近5日均振幅 * 1.5 (波动率放大)
      - 今日阳线
      - 今日放量 (vol > vol_ma20)

    Args:
        df_raw: 原始 K 线数据
        config: 配置

    Returns:
        (trigger_types: list[str], detail: dict)
        trigger_types 如 ["回踩反包", "平台突破"]
    """
    df = add_all_indicators(df_raw)
    today = df.iloc[-1]
    yesterday = df.iloc[-2] if len(df) >= 2 else None
    if yesterday is None:
        return [], {"reason": "数据不足(触发检测)"}

    trigger_types = []
    detail = {}

    close_t = float(today["close"])
    open_t = float(today["open"])
    high_t = float(today["high"])
    low_t = float(today["low"])
    vol_t = float(today["vol"])
    vol_ma20_t = float(today.get("vol_ma20", np.nan))
    amplitude_t = float(today.get("amplitude", np.nan))
    high_y = float(yesterday["high"])
    vol_y = float(yesterday.get("vol", 0)) if yesterday is not None else 0

    # ---- 触发日质量预检 (所有信号类型通用) ----
    # 1. 收盘在日线上半部: 买家掌控收盘，不是冲高回落
    strong_close = close_t > (high_t + low_t) / 2
    # 2. 成交量扩张: 今日量 > 昨日量 (增量资金进场，不是缩量随机波动)
    vol_expanding = vol_t > vol_y

    if not strong_close:
        return [], {"reason": f"收盘偏弱(close在日线下半部)"}
    if not vol_expanding:
        return [], {"reason": f"量能未扩张(今日量{vol_t:.0f}<昨日量{vol_y:.0f})"}

    is_bullish = close_t > open_t
    is_shrink = not pd.isna(vol_ma20_t) and vol_ma20_t > 0 and vol_t < vol_ma20_t
    is_expand = not pd.isna(vol_ma20_t) and vol_ma20_t > 0 and vol_t > vol_ma20_t * config.breakout_vol_ratio

    # ---- 类型1: 回踩反包 ----
    ma10_t = float(today.get("ma10", np.nan))
    ma20_t = float(today.get("ma20", np.nan))

    near_ma10 = (not pd.isna(ma10_t) and ma10_t > 0
                 and abs(low_t - ma10_t) / ma10_t <= config.pullback_ma_distance)
    near_ma20 = (not pd.isna(ma20_t) and ma20_t > 0
                 and abs(low_t - ma20_t) / ma20_t <= config.pullback_ma_distance)
    is_pullback = near_ma10 or near_ma20

    is_engulfing = close_t > high_y  # 今日收盘高于昨日最高价

    if is_bullish and is_pullback and is_shrink and is_engulfing:
        trigger_types.append("回踩反包")
        detail["pullback"] = {
            "near_ma10": near_ma10,
            "near_ma20": near_ma20,
            "ma10": round(ma10_t, 3) if not pd.isna(ma10_t) else None,
            "ma20": round(ma20_t, 3) if not pd.isna(ma20_t) else None,
            "low": round(low_t, 3),
            "vol_ratio": round(float(today.get("vol_ratio", 0)), 2),
        }

    # ---- 类型2: 平台突破 (可配置开关) ----
    if config.enable_platform_breakout and len(df) >= config.breakout_lookback + 1:
        # 过去10日(不含今天)的最高价
        lookback_high = float(df.iloc[-(config.breakout_lookback + 1):-1]["high"].max())
        yesterday_close = float(yesterday["close"])
        # 今日突破: 收盘价 > 过去10日最高价
        is_breakout_today = close_t > lookback_high
        # 昨日未突破: 昨日收盘 <= 过去10日(截止昨天的)最高价
        yesterday_lookback_high = float(df.iloc[-(config.breakout_lookback + 2):-2]["high"].max()) if len(df) >= config.breakout_lookback + 2 else lookback_high
        was_not_breakout = yesterday_close <= yesterday_lookback_high

        if is_breakout_today and was_not_breakout and is_expand:
            trigger_types.append("平台突破")
            detail["breakout"] = {
                "lookback_high": round(lookback_high, 3),
                "close": round(close_t, 3),
                "breakout_pct": round((close_t - lookback_high) / lookback_high * 100, 2),
                "vol_ratio": round(float(today.get("vol_ratio", 0)), 2),
            }

    # ---- 类型3: VCP启动 ----
    atr_series = df.get("atr14", pd.Series()).dropna()
    amp_series = df.get("amplitude", pd.Series()).dropna()
    if len(atr_series) >= config.vcp_atr_rank_window and len(amp_series) >= 6:
        # 近5日均ATR vs 近20日均ATR
        recent_5_atr_mean = atr_series.iloc[-5:].mean()
        recent_20_atr_min = atr_series.iloc[-config.vcp_atr_rank_window:].min()
        atr_at_lowest = recent_5_atr_mean <= recent_20_atr_min * 1.02  # 允许2%容差

        # 今日振幅 vs 近5日(不含今天)均振幅
        recent_5_amp_mean = amp_series.iloc[-6:-1].mean()
        amp_expanding = (not pd.isna(amplitude_t) and recent_5_amp_mean > 0
                         and amplitude_t > recent_5_amp_mean * config.vcp_amp_expand_ratio)

        # 今日放量 (相对于20日均量，不要求突破级放量)
        vcp_expand = not pd.isna(vol_ma20_t) and vol_ma20_t > 0 and vol_t > vol_ma20_t

        if atr_at_lowest and amp_expanding and is_bullish and vcp_expand:
            trigger_types.append("VCP启动")
            detail["vcp"] = {
                "atr_5d_mean": round(recent_5_atr_mean, 3),
                "atr_20d_min": round(recent_20_atr_min, 3),
                "amp_today": round(amplitude_t, 2) if not pd.isna(amplitude_t) else None,
                "amp_5d_mean": round(recent_5_amp_mean, 2),
                "vol_ratio": round(float(today.get("vol_ratio", 0)), 2),
            }

    if not trigger_types:
        detail["reason"] = "未匹配任何触发条件"

    return trigger_types, detail


# ============================================================
# 综合信号检测（一站式）
# ============================================================

def detect_signal(df_raw: pd.DataFrame,
                  config: MoneySelectConfig = DEFAULT_CONFIG) -> dict | None:
    """
    对单只股票执行完整的四步信号检测。

    这是外部调用的主入口——传入原始K线DataFrame，返回完整检测结果。

    Args:
        df_raw: 原始 K 线数据 (含 open/close/high/low/vol/date)
        config: 配置

    Returns:
        如果触发信号，返回完整结果字典:
          {code, close, date, trend, compression, fund, triggers, types, score_ready}
        如果未触发，返回 None。
    """
    if len(df_raw) < config.min_klines:
        return None

    # A. 趋势过滤
    trend_pass, trend_detail = check_trend(df_raw, config)
    if not trend_pass:
        return None

    # B. 结构压缩
    comp_pass, comp_detail = check_compression(df_raw, config)
    if not comp_pass:
        return None

    # C. 资金行为
    fund_pass, fund_detail = check_fund_flow(df_raw, config)
    if not fund_pass:
        return None

    # D. 触发条件
    trigger_types, trigger_detail = match_triggers(df_raw, config)
    if not trigger_types:
        return None

    # 汇总结果
    latest = df_raw.iloc[-1]
    return {
        "close": float(latest["close"]),
        "date": str(latest.get("date", ""))[:10],
        "trend": trend_detail,
        "compression": comp_detail,
        "fund": fund_detail,
        "trigger_detail": trigger_detail,
        "types": trigger_types,
        # 保留指标 DataFrame 供 scorer 使用（避免重复计算）
        "_df": add_all_indicators(df_raw),
    }
