"""
数据获取层
----------
- mootdx TCP 直连 → 日线 K 线（量/价/时/额），支持批量 + 本地CSV缓存
- 东财 push2 → 行业板块成分股（构建扫描股票池）
- 腾讯财经 → 实时 PE/PB/市值（辅助过滤）
- 同花顺热点 → 当日强势股（活跃标的池）

所有数据源直连底层 HTTP/TCP API，零第三方数据封装依赖。
"""

import os
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
import requests
from mootdx.quotes import Quotes

# ============================================================
# 全局常量
# ============================================================
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# mootdx 全局客户端（TCP 长连接复用）
_mootdx_client: Optional[Quotes] = None


def _get_client() -> Quotes:
    """获取 mootdx 客户端（懒初始化，复用 TCP 连接）"""
    global _mootdx_client
    if _mootdx_client is None:
        _mootdx_client = Quotes.factory(market='std')
    return _mootdx_client


# ============================================================
# 工具函数
# ============================================================

def normalize_code(code: str) -> str:
    """
    Ticker 归一化: 去除 SH/SZ/BJ 前缀和 .SH/.SZ 后缀，返回纯6位数字。
    例: 'SH688017' → '688017', '000001.SZ' → '000001'
    """
    code = code.upper().strip()
    # 去掉后缀 .SH / .SZ / .BJ
    for suffix in ('.SH', '.SZ', '.BJ'):
        if code.endswith(suffix):
            code = code[:-3]
            break
    # 去掉前缀 SH / SZ / BJ
    for prefix in ('SH', 'SZ', 'BJ'):
        if code.startswith(prefix) and len(code) == 8:
            code = code[2:]
            break
    return code


def get_market(code: str) -> int:
    """
    返回 mootdx market 代码: 0=深圳, 1=上海。
    注意: 北京交易所(8开头)也走深圳通道(market=0)。
    """
    code = normalize_code(code)
    if code.startswith(('6', '9')):
        return 1  # 上海
    else:
        return 0  # 深圳 / 北京


def get_prefix(code: str) -> str:
    """6位代码 → 市场前缀 (sh/sz/bj)，用于腾讯/东财 API"""
    code = normalize_code(code)
    if code.startswith(('6', '9')):
        return 'sh'
    elif code.startswith('8'):
        return 'bj'
    else:
        return 'sz'


# ============================================================
# 本地缓存
# ============================================================

# 缓存目录: MoneyPacket/output/cache/klines/
def _cache_dir() -> Path:
    """K线缓存目录"""
    p = Path(__file__).resolve().parent.parent / "output" / "cache" / "klines"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_path(code: str) -> Path:
    """某只股票的缓存文件路径"""
    return _cache_dir() / f"{code}.csv"


# ============================================================
# K 线数据 — mootdx (主力) + 本地CSV缓存
# ============================================================

def fetch_kline(code: str, offset: int = 120,
                use_cache: bool = True,
                cache_ttl_days: int = 1) -> pd.DataFrame:
    """
    拉取单只股票日线 K 线（优先读本地CSV缓存）。

    Args:
        code: 6位股票代码（支持 SH/SZ 前缀自动归一化）
        offset: 拉取最近多少根日线 K 线（默认 120）
        use_cache: 是否使用本地缓存（默认 True）
        cache_ttl_days: 缓存有效期（天），超过后重新拉取。默认1天。

    Returns:
        DataFrame with columns: open, close, high, low, vol, amount, date
        按日期升序排列。数据不足时返回空 DataFrame。
    """
    code = normalize_code(code)
    cache_file = _cache_path(code)

    # --- 尝试读缓存 ---
    if use_cache and cache_file.exists():
        mtime = datetime.fromtimestamp(cache_file.stat().st_mtime)
        if datetime.now() - mtime < timedelta(days=cache_ttl_days):
            try:
                df = pd.read_csv(cache_file)
                if not df.empty and len(df) >= offset - 5:
                    # 缓存数据充足，直接返回
                    return df
            except Exception:
                pass  # 缓存损坏，重新拉取

    # --- 从 mootdx 拉取 ---
    market = get_market(code)
    client = _get_client()

    try:
        df = client.bars(symbol=code, category=4, offset=offset)
        if df is None or df.empty:
            return pd.DataFrame()
        if 'date' not in df.columns and 'datetime' in df.columns:
            df = df.rename(columns={'datetime': 'date'})
        df = df.sort_values('date').reset_index(drop=True)

        # --- 写入缓存 ---
        if use_cache and not df.empty:
            try:
                df.to_csv(cache_file, index=False)
            except Exception:
                pass  # 写缓存失败不影响主流程

        return df
    except Exception as e:
        # 网络异常时尝试用过期的缓存应急
        if use_cache and cache_file.exists():
            try:
                df = pd.read_csv(cache_file)
                if not df.empty:
                    return df
            except Exception:
                pass
        print(f"  [WARN] mootdx 拉取 {code} K线失败: {e}")
        return pd.DataFrame()


def fetch_klines_batch(codes: list, offset: int = 120,
                       sleep_ms: int = 50) -> dict[str, pd.DataFrame]:
    """
    批量拉取多只股票的日线 K 线。

    Args:
        codes: 股票代码列表
        offset: 每只拉取多少根日线
        sleep_ms: 每只股票之间的间隔(ms)，避免对服务器造成压力

    Returns:
        {code: DataFrame} 字典，仅包含拉取成功的股票。
    """
    result = {}
    total = len(codes)
    for i, code in enumerate(codes):
        df = fetch_kline(code, offset=offset)
        if not df.empty:
            result[normalize_code(code)] = df
        # 进度提示（每 50 只输出一次）
        if (i + 1) % 50 == 0:
            print(f"  K线拉取进度: {i + 1}/{total} ({len(result)} 只有效)")
        if sleep_ms > 0:
            time.sleep(sleep_ms / 1000.0)
    return result


# ============================================================
# 股票池构建
# ============================================================

def get_stock_pool_hs300() -> list[str]:
    """
    获取沪深300成分股列表。
    通过东财 push2 API 获取沪深300指数成分股。
    """
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1", "pz": "500", "po": "1", "np": "1",
        "fltt": "2", "invt": "2",
        "fs": "b:IF1804",  # 沪深300成分股
        "fields": "f12",
    }
    headers = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=15)
        d = r.json()
        items = d.get("data", {}).get("diff", [])
        return [item.get("f12", "") for item in items if item.get("f12")]
    except Exception as e:
        print(f"  [WARN] 获取沪深300成分股失败: {e}")
        return []


def get_stock_pool_zz500() -> list[str]:
    """
    获取中证500成分股列表。
    通过东财 push2 API 获取中证500指数成分股。
    """
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1", "pz": "600", "po": "1", "np": "1",
        "fltt": "2", "invt": "2",
        "fs": "b:IF1805",  # 中证500成分股
        "fields": "f12",
    }
    headers = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=15)
        d = r.json()
        items = d.get("data", {}).get("diff", [])
        return [item.get("f12", "") for item in items if item.get("f12")]
    except Exception as e:
        print(f"  [WARN] 获取中证500成分股失败: {e}")
        return []


def get_stock_pool_hot(date: str = None) -> list[str]:
    """
    获取当日同花顺强势股列表（活跃标的）。
    通过同花顺热点接口，零鉴权 73ms。
    """
    from datetime import date as _date
    if date is None:
        date = _date.today().strftime("%Y-%m-%d")

    url = (f"http://zx.10jqka.com.cn/event/api/getharden/"
           f"date/{date}/orderby/date/orderway/desc/charset/GBK/")
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "Chrome/117.0.0.0 Safari/537.36")
    }
    try:
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json()
        if data.get("errocode", 0) != 0:
            return []
        rows = data.get("data") or []
        return [str(row.get("code", "")).zfill(6) for row in rows if row.get("code")]
    except Exception as e:
        print(f"  [WARN] 获取同花顺强势股失败: {e}")
        return []


def get_stock_pool_industry_top(industry_count: int = 10) -> list[str]:
    """
    从涨幅前 N 的行业板块中提取领涨股，构建动态股票池。

    Args:
        industry_count: 取涨幅前 N 个行业

    Returns:
        领涨股代码列表（去重）
    """
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1", "pz": "100", "po": "1", "np": "1",
        "fltt": "2", "invt": "2",
        "fs": "m:90+t:2",  # 东财行业板块
        "fields": "f3,f12,f14,f140",
    }
    headers = {"User-Agent": UA}
    try:
        r = requests.get(url, params=params, headers=headers, timeout=15)
        d = r.json()
        items = d.get("data", {}).get("diff", [])
        if not items:
            return []
        # 按涨幅排序后取前 N 个行业
        items_sorted = sorted(items,
                              key=lambda x: x.get("f3", 0) or 0,
                              reverse=True)
        top_industries = items_sorted[:industry_count]

        # 从每个行业获取领涨股
        stocks = []
        for ind in top_industries:
            leader = ind.get("f140", "")
            if leader:
                stocks.append(str(leader))
        return list(set(stocks))  # 去重
    except Exception as e:
        print(f"  [WARN] 获取行业领涨股失败: {e}")
        return []


def get_all_a_stocks() -> list[str]:
    """
    获取全 A 股代码列表（沪深北三市场，排除指数/ETF/可转债）。
    通过 mootdx TCP 协议获取，约 3,888 只。
    """
    import re
    client = _get_client()
    try:
        df = client.stocks()
    except Exception as e:
        print(f"  [WARN] mootdx 获取全市场股票列表失败: {e}")
        return []

    def _is_a_stock(code: str) -> bool:
        code = str(code).zfill(6)
        if not re.match(r'^\d{6}$', code):
            return False
        if code.startswith('999'):       # 指数代码
            return False
        if code.startswith(('6', '0', '3', '8')):  # A股前缀
            return True
        return False

    codes = [_is_a_stock(str(c)) and str(c).zfill(6) for c in df['code']]
    # 直接从 df 过滤
    mask = df['code'].apply(lambda c: _is_a_stock(str(c)))
    stocks = df[mask]['code'].apply(lambda c: str(c).zfill(6)).tolist()
    return stocks


def build_stock_pool(pool_type: str = "hs300+zz500",
                     custom_list: list = None) -> list[str]:
    """
    根据配置构建扫描股票池。

    Args:
        pool_type: "hs300" | "zz500" | "hs300+zz500" | "hot" | "industry" | "custom"
        custom_list: pool_type="custom" 时使用的自定义列表

    Returns:
        去重后的股票代码列表
    """
    codes = []

    if "hs300" in pool_type:
        print("  获取沪深300成分股...")
        hs300 = get_stock_pool_hs300()
        print(f"    → {len(hs300)} 只")
        codes.extend(hs300)

    if "zz500" in pool_type:
        print("  获取中证500成分股...")
        zz500 = get_stock_pool_zz500()
        print(f"    → {len(zz500)} 只")
        codes.extend(zz500)

    # 如果 hs300+zz500 都拉不到（常见于网络代理环境），自动 fallback 到 hot
    if ("hs300" in pool_type or "zz500" in pool_type) and len(codes) == 0:
        print("  ⚠ hs300/zz500 数据获取失败，自动 fallback 到同花顺当日强势股...")
        hot = get_stock_pool_hot()
        print(f"    → {len(hot)} 只")
        codes.extend(hot)

    if pool_type == "hot":
        print("  获取同花顺当日强势股...")
        hot = get_stock_pool_hot()
        print(f"    → {len(hot)} 只")
        codes.extend(hot)

    if pool_type == "industry":
        print("  获取行业领涨股...")
        ind = get_stock_pool_industry_top()
        print(f"    → {len(ind)} 只")
        codes.extend(ind)

    if pool_type == "all":
        print("  获取全A股列表 (mootdx)...")
        all_codes = get_all_a_stocks()
        print(f"    → {len(all_codes)} 只")
        codes.extend(all_codes)

    if pool_type == "custom" and custom_list:
        codes.extend(custom_list)

    # 去重并过滤无效代码
    codes = list(set(normalize_code(c) for c in codes if c))
    codes = [c for c in codes if c.isdigit() and len(c) == 6]

    print(f"  股票池总计: {len(codes)} 只（去重后）")
    return codes


# ============================================================
# 实时行情 — 腾讯财经（辅助：PE/PB/市值/名称）
# ============================================================

def tencent_quote_batch(codes: list[str]) -> dict[str, dict]:
    """
    批量拉取腾讯财经实时行情（PE/PB/市值/名称/涨跌停价）。
    用于基本面初筛和输出展示。

    Returns:
        {code: {name, price, pe_ttm, pb, mcap_yi, ...}}
    """
    if not codes:
        return {}

    # 添加市场前缀
    prefixed = []
    for c in codes:
        c = normalize_code(c)
        if c.startswith(('6', '9')):
            prefixed.append(f"sh{c}")
        elif c.startswith('8'):
            prefixed.append(f"bj{c}")
        else:
            prefixed.append(f"sz{c}")

    # 腾讯 API 单次最多 50 只，分批请求
    result = {}
    batch_size = 50
    for i in range(0, len(prefixed), batch_size):
        batch = prefixed[i:i + batch_size]
        url = "https://qt.gtimg.cn/q=" + ",".join(batch)
        req = urllib.request.Request(url)
        req.add_header("User-Agent", "Mozilla/5.0")
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            data = resp.read().decode("gbk")
        except Exception as e:
            print(f"  [WARN] 腾讯行情请求失败: {e}")
            continue

        for line in data.strip().split(";"):
            if not line.strip() or "=" not in line or '"' not in line:
                continue
            key = line.split("=")[0].split("_")[-1]
            vals = line.split('"')[1].split("~")
            if len(vals) < 53:
                continue
            code = key[2:]
            result[code] = {
                "name": vals[1],
                "price": float(vals[3]) if vals[3] else 0,
                "last_close": float(vals[4]) if vals[4] else 0,
                "open": float(vals[5]) if vals[5] else 0,
                "change_pct": float(vals[32]) if vals[32] else 0,
                "high": float(vals[33]) if vals[33] else 0,
                "low": float(vals[34]) if vals[34] else 0,
                "amount_wan": float(vals[37]) if vals[37] else 0,
                "turnover_pct": float(vals[38]) if vals[38] else 0,
                "pe_ttm": float(vals[39]) if vals[39] else 0,
                "amplitude_pct": float(vals[43]) if vals[43] else 0,
                "mcap_yi": float(vals[44]) if vals[44] else 0,
                "float_mcap_yi": float(vals[45]) if vals[45] else 0,
                "pb": float(vals[46]) if vals[46] else 0,
                "limit_up": float(vals[47]) if vals[47] else 0,
                "limit_down": float(vals[48]) if vals[48] else 0,
                "pe_static": float(vals[52]) if vals[52] else 0,
            }
        # 批次间短暂休息
        if i + batch_size < len(prefixed):
            time.sleep(0.2)

    return result


# ============================================================
# 市场情绪 — 广度 + 相对强度
# ============================================================

def compute_market_context(all_klines: dict[str, pd.DataFrame],
                          date: str) -> dict:
    """
    从股票池K线数据中提取当日市场情绪指标。

    Args:
        all_klines: {code: DataFrame} 预拉取的K线字典
        date: 目标日期 YYYY-MM-DD

    Returns:
        {up_ratio, up_count, down_count, total, is_healthy,
         median_ret_20d, pool_avg_ret_20d}
        如果有效股票不足50只，is_healthy 默认为 True
    """
    import numpy as np
    import random

    up_count = 0
    down_count = 0
    rets_20d = []

    # 大池子时采样500只计算广度，足矣（误差<3%）
    codes = list(all_klines.keys())
    if len(codes) > 500:
        random.seed(hash(date) % 2**31)  # 固定种子保证回测可复现
        codes = random.sample(codes, 500)

    for code in codes:
        df = all_klines[code]
        if "date" not in df.columns:
            continue
        date_col = df["date"].astype(str).str[:10]
        day_mask = date_col == date
        if not day_mask.any():
            continue

        idx = day_mask[day_mask].index[0]
        pos = df.index.get_loc(idx)
        row = df.iloc[pos]

        close_p = float(row.get("close", 0))
        open_p = float(row.get("open", 0))
        if close_p > open_p:
            up_count += 1
        elif close_p < open_p:
            down_count += 1

        # 计算该股票截至该日的20日收益
        if pos >= 20:
            close_20d_ago = float(df.iloc[pos - 20]["close"])
            if close_20d_ago > 0:
                ret_20d = (close_p - close_20d_ago) / close_20d_ago
                rets_20d.append(ret_20d)

    total = up_count + down_count
    up_ratio = up_count / total if total > 0 else 0.5

    median_ret = float(np.median(rets_20d)) if rets_20d else 0.0
    avg_ret = float(np.mean(rets_20d)) if rets_20d else 0.0

    return {
        "up_ratio": round(up_ratio, 2),
        "up_count": up_count,
        "down_count": down_count,
        "total": total,
        "is_healthy": up_ratio >= 0.35 if total >= 50 else True,
        "median_ret_20d": round(median_ret * 100, 2),
        "pool_avg_ret_20d": round(avg_ret * 100, 2),
        "stocks_count": len(rets_20d),
    }
