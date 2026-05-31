"""
技术指标计算模块
------------------
- 移动均线 MA (SMA)
- 平均真实波幅 ATR
- 能量潮 OBV
- 日振幅 Amplitude
- 量比 / 放量缩量判定
- 线性回归斜率（用于 ATR/OBV 趋势判断）

所有函数接收 pandas DataFrame，返回 Series 或标量。
输入 DataFrame 需包含列: open, close, high, low, vol
"""

import numpy as np
import pandas as pd


# ============================================================
# 均线计算
# ============================================================

def calc_ma(series: pd.Series, period: int) -> pd.Series:
    """
    计算简单移动平均 (SMA)。

    Args:
        series: 价格序列（通常是 close）
        period: 均线周期

    Returns:
        与输入等长的 MA 序列（前 period-1 个值为 NaN）
    """
    return series.rolling(window=period, min_periods=period).mean()


def add_ma_columns(df: pd.DataFrame,
                   periods: list = None) -> pd.DataFrame:
    """
    为 DataFrame 批量添加 MA 列。

    Args:
        df: 含 'close' 列的 K 线数据
        periods: 均线周期列表，默认 [5, 10, 20, 60]

    Returns:
        添加了 ma5/ma10/ma20/ma60 列的 DataFrame（inplace 修改 + 返回）
    """
    if periods is None:
        periods = [5, 10, 20, 60]
    for p in periods:
        col_name = f"ma{p}"
        df[col_name] = calc_ma(df["close"], p)
    return df


# ============================================================
# ATR — 平均真实波幅
# ============================================================

def calc_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """
    计算 ATR（Average True Range）。

    TR = max(High - Low, |High - PrevClose|, |Low - PrevClose|)
    ATR = SMA(TR, period)

    Args:
        df: 含 'high', 'low', 'close' 列的 K 线数据
        period: ATR 周期，默认 14

    Returns:
        与输入等长的 ATR 序列
    """
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.rolling(window=period, min_periods=period).mean()
    return atr


def add_atr_column(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """
    为 DataFrame 添加 ATR 列。
    """
    df[f"atr{period}"] = calc_atr(df, period)
    return df


# ============================================================
# OBV — 能量潮 (On-Balance Volume)
# ============================================================

def calc_obv(df: pd.DataFrame) -> pd.Series:
    """
    计算 OBV（能量潮）。

    规则:
      Close[t] > Close[t-1] → OBV[t] = OBV[t-1] + Volume[t]
      Close[t] < Close[t-1] → OBV[t] = OBV[t-1] - Volume[t]
      Close[t] = Close[t-1] → OBV[t] = OBV[t-1]

    Args:
        df: 含 'close', 'vol' 列的 K 线数据

    Returns:
        与输入等长的 OBV 序列
    """
    close = df["close"].astype(float)
    vol = df["vol"].astype(float)

    # 计算涨跌方向: 1=涨, -1=跌, 0=平
    direction = np.sign(close.diff())
    direction.iloc[0] = 0  # 第一天无涨跌

    # OBV = 累计(方向 * 成交量)
    obv = (direction * vol).cumsum()
    return obv


def add_obv_column(df: pd.DataFrame) -> pd.DataFrame:
    """
    为 DataFrame 添加 OBV 列。
    """
    df["obv"] = calc_obv(df)
    return df


# ============================================================
# 日振幅
# ============================================================

def calc_amplitude(df: pd.DataFrame) -> pd.Series:
    """
    计算日振幅百分比。
    Amplitude = (High - Low) / Close * 100

    Args:
        df: 含 'high', 'low', 'close' 列的 K 线数据

    Returns:
        振幅序列（百分比形式，如 3.5 表示 3.5%）
    """
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    return (high - low) / close * 100


def add_amplitude_column(df: pd.DataFrame) -> pd.DataFrame:
    """
    为 DataFrame 添加振幅列。
    """
    df["amplitude"] = calc_amplitude(df)
    return df


# ============================================================
# 量能指标
# ============================================================

def calc_volume_ma(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """
    计算成交量均线。
    """
    return df["vol"].rolling(window=period, min_periods=period).mean()


def calc_volume_ratio(df: pd.DataFrame, ma_period: int = 20) -> pd.Series:
    """
    计算量比 = 当日成交量 / 成交量均线。
    """
    vol_ma = calc_volume_ma(df, ma_period)
    return df["vol"] / vol_ma


def add_volume_columns(df: pd.DataFrame, ma_period: int = 20) -> pd.DataFrame:
    """
    为 DataFrame 添加成交量相关列: vol_ma20, vol_ratio
    """
    df[f"vol_ma{ma_period}"] = calc_volume_ma(df, ma_period)
    df["vol_ratio"] = calc_volume_ratio(df, ma_period)
    return df


# ============================================================
# 线性回归斜率 — 用于判断趋势方向
# ============================================================

def calc_slope(series: pd.Series, window: int = 10) -> float:
    """
    对最近 window 个数据点做一阶线性回归，返回斜率。

    使用 numpy.polyfit(x, y, 1) 拟合 y = slope * x + intercept。
    x 归一化为 0 ~ window-1，斜率表示每根 K 线的平均变化量。

    Args:
        series: 待分析序列（如 ATR、OBV）
        window: 取最近多少个数据点

    Returns:
        斜率值（正=上升趋势，负=下降趋势）。数据不足时返回 0。
    """
    # 去除 NaN，取最后 window 个有效值
    valid = series.dropna().tail(window)
    if len(valid) < max(3, window // 2):
        # 至少需要一半的数据点才可信
        return 0.0
    x = np.arange(len(valid))
    y = valid.values.astype(float)
    slope, _ = np.polyfit(x, y, 1)
    return float(slope)


def calc_normalized_slope(series: pd.Series, window: int = 20) -> float:
    """
    计算归一化斜率 = slope / mean(series)，消除量纲影响。

    用于 OBV 这类绝对值很大的序列，使得不同股票的斜率可比较。
    """
    valid = series.dropna().tail(window)
    if len(valid) < max(3, window // 2):
        return 0.0
    mean_val = valid.mean()
    if mean_val == 0:
        return 0.0
    x = np.arange(len(valid))
    y = valid.values.astype(float)
    slope, _ = np.polyfit(x, y, 1)
    return float(slope / abs(mean_val))


# ============================================================
# 综合指标计算（一次性添加所有技术指标列）
# ============================================================

def add_all_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    为 K 线 DataFrame 一次性添加所有技术指标列。

    添加的列:
      ma5, ma10, ma20, ma60     — 移动均线
      atr14                       — 平均真实波幅
      obv                         — 能量潮
      amplitude                   — 日振幅(%)
      vol_ma20, vol_ratio        — 20日均量 + 量比
      is_up_day                   — 是否为上涨日(close > open)

    Args:
        df: 含 open/close/high/low/vol 的 K 线数据

    Returns:
        添加了所有技术指标列的 DataFrame
    """
    df = df.copy()
    # 均线
    add_ma_columns(df)
    # ATR
    add_atr_column(df)
    # OBV
    add_obv_column(df)
    # 振幅
    add_amplitude_column(df)
    # 量能
    add_volume_columns(df)
    # 涨跌标记
    df["is_up_day"] = df["close"] > df["open"]

    return df
