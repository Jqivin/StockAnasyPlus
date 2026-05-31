"""
一夜持股战法 — 阶段2: 历史K线过滤
通过 mootdx TCP 获取日K线，执行涨停/新高/5日涨幅过滤。
"""

import time
from mootdx.quotes import Quotes
from config import (
    KIINE_LOOKBACK, LIMIT_UP_DAYS, LIMIT_UP_MIN_COUNT,
    HIGH_20D_DAYS, GAIN_5D_MAX, LIMIT_UP_THRESHOLD,
    MOOTDX_TIMEOUT, REQUEST_DELAY, API_RETRIES,
)
from realtime_filter import StockQuote
from utils import safe_float


# mootdx TCP 服务器池（按地理位置分布）
_MOOTDX_SERVERS = [
    ("110.41.147.114", 7709),   # 深圳双线1
    ("124.70.176.52", 7709),    # 上海双线1
    ("121.36.54.217", 7709),    # 北京双线1
    ("124.71.85.110", 7709),    # 广州双线1
    ("8.129.13.54", 7709),      # 深圳双线2
    ("47.100.236.28", 7709),    # 上海双线2
    ("119.97.185.59", 7709),    # 武汉电信
]

_client_cache = None
_client_server_idx = 0


def _get_client():
    """获取 mootdx 客户端（带服务器故障转移）"""
    global _client_cache, _client_server_idx
    if _client_cache is not None:
        return _client_cache
    for i in range(len(_MOOTDX_SERVERS)):
        idx = (_client_server_idx + i) % len(_MOOTDX_SERVERS)
        host, port = _MOOTDX_SERVERS[idx]
        try:
            client = Quotes.factory(market='std', host=host, port=port, timeout=MOOTDX_TIMEOUT)
            _client_cache = client
            _client_server_idx = idx
            return client
        except Exception:
            continue
    # 最后 fallback：不指定服务器
    return Quotes.factory(market='std')


def _reset_client():
    """服务器故障时重置客户端"""
    global _client_cache, _client_server_idx
    _client_cache = None
    _client_server_idx += 1


def _fetch_kline(code: str) -> list[dict] | None:
    """
    拉取单只股票最近 N 根日K线。
    mootdx.bars() 返回 pandas DataFrame，此处转为统一 list[dict] 格式。
    返回: [{open, close, high, low, vol, datetime}, ...] 按时间升序，失败返回 None
    """
    import pandas as pd
    for attempt in range(API_RETRIES + 1):
        try:
            client = _get_client()
            klines = client.bars(symbol=code, category=4, offset=KIINE_LOOKBACK)
            if klines is None or (isinstance(klines, pd.DataFrame) and klines.empty):
                return None
            result = []
            for _, row in klines.iterrows():
                result.append({
                    "open": safe_float(row.get("open", 0)),
                    "close": safe_float(row.get("close", 0)),
                    "high": safe_float(row.get("high", 0)),
                    "low": safe_float(row.get("low", 0)),
                    "vol": safe_float(row.get("vol", 0)),
                    "datetime": str(row.get("datetime", "")),
                })
            return result
        except Exception:
            _reset_client()
            if attempt < API_RETRIES:
                time.sleep(REQUEST_DELAY * 2)
    return None


def _count_limit_ups(klines: list[dict], days: int) -> int:
    """
    统计最近 N 日内涨停次数。
    对每根K线计算涨幅，达标则计1次。
    """
    count = 0
    lookback = klines[-days:] if len(klines) > days else klines

    for i, row in enumerate(lookback):
        # 计算当日涨幅
        if i == 0:
            if len(klines) > len(lookback):
                # 第一根K线的昨收需要从更早的K线获取
                idx_in_full = len(klines) - len(lookback)
                prev_close = klines[idx_in_full - 1]["close"] if idx_in_full > 0 else 0
            else:
                prev_close = 0
        else:
            prev_close = lookback[i - 1]["close"]

        if prev_close <= 0 or row["close"] <= 0:
            continue

        change_pct = (row["close"] - prev_close) / prev_close * 100

        # 主板涨停判定
        limit_up_price = round(prev_close * 1.1, 2)
        if change_pct >= LIMIT_UP_THRESHOLD or row["close"] >= limit_up_price:
            count += 1

    return count


def _is_20day_high(klines: list[dict]) -> bool:
    """
    判断今日收盘价是否创N日新高。
    klines 按时间升序，最后一条为今日。
    """
    if len(klines) < 2:
        return False

    today_close = klines[-1]["close"]
    # 取最近 HIGH_20D_DAYS 根K线（不含今日）的最高收盘价
    lookback = klines[-HIGH_20D_DAYS - 1:-1] if len(klines) > HIGH_20D_DAYS else klines[:-1]
    if not lookback:
        return False

    max_close = max(r["close"] for r in lookback if r["close"] > 0)
    return today_close >= max_close


def _calc_5day_gain(klines: list[dict]) -> float:
    """
    计算5日涨幅 (%)
    (今日收盘 - 5日前收盘) / 5日前收盘 * 100
    klines 按时间升序，最后一条为今日。
    如果不足5根K线，返回 inf。
    """
    if len(klines) < 5:
        return float("inf")

    today_close = klines[-1]["close"]
    close_5d_ago = klines[-5]["close"]  # 约5个交易日前

    if close_5d_ago <= 0:
        return float("inf")

    return (today_close - close_5d_ago) / close_5d_ago * 100


def filter_by_history(quotes: list[StockQuote], verbose: bool = True) -> list[StockQuote]:
    """
    阶段2: mootdx K线逐股查询 → 历史条件过滤。

    过滤条件:
      条件6:  20日内涨停 >= 1次
      条件13: 5日涨幅 <= 20%

    输入: 阶段1通过的 StockQuote 列表
    输出: 阶段2通过的 StockQuote 列表（含 limit_up_count, gain_5d）
    """
    passed = []
    total = len(quotes)

    for i, q in enumerate(quotes):
        if verbose and (i + 1) % 10 == 0:
            print(f"  [mootdx K线] {i+1}/{total} ...")

        klines = _fetch_kline(q.code)
        if klines is None or len(klines) == 0:
            if verbose:
                print(f"  [跳过] {q.name}({q.code}): K线数据为空")
            continue

        # 条件6: 20日内涨停次数
        limit_up_cnt = _count_limit_ups(klines, LIMIT_UP_DAYS)
        if limit_up_cnt < LIMIT_UP_MIN_COUNT:
            continue

        # 条件13: 5日涨幅 <= 20%
        gain_5d = _calc_5day_gain(klines)
        if gain_5d > GAIN_5D_MAX:
            continue

        # 全部通过，填充字段
        q.limit_up_count = limit_up_cnt
        q.gain_5d = round(gain_5d, 1)
        passed.append(q)

        time.sleep(REQUEST_DELAY)

    print(f"[阶段2] mootdx K线过滤: {total} → {len(passed)} 只")
    return passed


if __name__ == "__main__":
    # 简单测试
    from realtime_filter import tencent_quote_batch
    test_codes = ["600519", "000858"]
    sq = tencent_quote_batch(test_codes)
    quotes = list(sq.values())
    result = filter_by_history(quotes)
    for q in result:
        print(f"{q.name}({q.code}): 涨停{q.limit_up_count}次 5日涨{q.gain_5d}%")
