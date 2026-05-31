"""
一夜持股战法 — 阶段3: 行业对比过滤
通过东财 API 获取个股行业归属 + 行业涨跌幅，执行行业对比过滤。
"""

import requests
import time
from config import SECTOR_GAIN_DELTA_MIN, REQUEST_DELAY, API_RETRIES
from realtime_filter import StockQuote
from utils import safe_float, get_prefix

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _fetch_industry_sectors() -> list[dict]:
    """
    拉取全行业板块涨跌幅排名（东财行业板块 API）。
    返回: [{name, change_pct, code, up_count, down_count, leader}, ...]
    """
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    params = {
        "pn": "1", "pz": "200", "po": "1", "np": "1",
        "fltt": "2", "invt": "2",
        "fs": "m:90+t:2",
        "fields": "f2,f3,f4,f12,f13,f14,f104,f105,f128,f136,f140,f141",
    }
    headers = {"User-Agent": UA}

    for attempt in range(API_RETRIES + 1):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=15)
            d = r.json()
            items = d.get("data", {}).get("diff", [])
            if not items:
                return []

            sectors = []
            for item in items:
                sectors.append({
                    "name": str(item.get("f14", "")),
                    "change_pct": safe_float(item.get("f3", 0)),
                    "code": str(item.get("f12", "")),
                    "up_count": safe_float(item.get("f104", 0)),
                    "down_count": safe_float(item.get("f105", 0)),
                    "leader": str(item.get("f140", "")),
                })
            return sectors
        except Exception as e:
            if attempt < API_RETRIES:
                time.sleep(REQUEST_DELAY * 2)
            else:
                print(f"  [警告] 行业板块API失败: {e}")
                return []
    return []


def _fetch_stock_industry(code: str) -> str:
    """
    获取个股所属行业名称（东财个股信息 API, 字段 f127）。
    """
    market_code = 1 if code.startswith("6") else 0
    url = "https://push2.eastmoney.com/api/qt/stock/get"
    params = {
        "fltt": "2", "invt": "2",
        "fields": "f57,f58,f127",
        "secid": f"{market_code}.{code}",
    }
    headers = {"User-Agent": UA}

    for attempt in range(API_RETRIES + 1):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=10)
            d = r.json().get("data", {})
            return str(d.get("f127", ""))
        except Exception as e:
            if attempt < API_RETRIES:
                time.sleep(REQUEST_DELAY * 2)
            else:
                return ""
    return ""


def _match_sector(stock_industry: str, sectors: list[dict]) -> dict | None:
    """
    将个股行业名匹配到板块行情。

    匹配策略（按优先级）:
    1. 精确匹配
    2. 个股行业名 in 板块名
    3. 板块名 in 个股行业名
    4. 去掉"行业"后缀后匹配
    """
    if not stock_industry or not sectors:
        return None

    # 1. 精确匹配
    for s in sectors:
        if s["name"] == stock_industry:
            return s

    # 2. 子串匹配（个股行业 in 板块名）
    for s in sectors:
        if stock_industry in s["name"]:
            return s

    # 3. 反向子串匹配（板块名 in 个股行业）
    for s in sectors:
        if s["name"] in stock_industry:
            return s

    # 4. 去掉"行业"后缀再匹配
    stock_clean = stock_industry.replace("行业", "")
    for s in sectors:
        sector_clean = s["name"].replace("行业", "")
        if sector_clean == stock_clean or stock_clean in sector_clean or sector_clean in stock_clean:
            return s

    return None


def filter_by_sector(quotes: list[StockQuote], verbose: bool = True) -> list[StockQuote]:
    """
    阶段3: 行业对比过滤。

    过滤条件:
      条件14: 个股涨幅 > 板块涨幅
      条件15: 个股涨幅 - 板块涨幅 >= 1%

    输入: 阶段2通过的 StockQuote 列表
    输出: 阶段3通过的 StockQuote 列表（含 industry, sector_name, sector_change_pct）
    """
    if not quotes:
        return []

    # 1. 先拉全行业板块数据（只需1次）
    if verbose:
        print("  [行业对比] 拉取全行业板块数据...")
    sectors = _fetch_industry_sectors()
    if not sectors:
        print("[阶段3] 行业板块数据拉取失败，不执行行业过滤")
        return quotes  # 行业数据获取失败时不排除

    # 2. 逐股获取行业并对比
    passed = []
    total = len(quotes)

    for i, q in enumerate(quotes):
        if verbose:
            print(f"  [行业对比] {i+1}/{total}: {q.name}({q.code}) ...")

        # 获取个股行业
        q.industry = _fetch_stock_industry(q.code)
        if not q.industry:
            if verbose:
                print(f"    [跳过] {q.name}({q.code}): 无法获取行业")
            continue  # 行业未知则排除

        # 匹配行业板块
        sector = _match_sector(q.industry, sectors)
        if not sector:
            if verbose:
                print(f"    [跳过] {q.name}({q.code}): 行业'{q.industry}'无法匹配板块")
            continue  # 无法匹配则排除

        q.sector_name = sector["name"]
        q.sector_change_pct = sector["change_pct"]

        # 条件14: 个股涨幅 > 板块涨幅
        if q.change_pct <= q.sector_change_pct:
            if verbose:
                print(f"    [排除] 个股{q.change_pct:.1f}% <= 板块{q.sector_change_pct:.1f}%")
            continue

        # 条件15: 个股涨幅 - 板块涨幅 >= 1%
        delta = q.change_pct - q.sector_change_pct
        if delta < SECTOR_GAIN_DELTA_MIN:
            if verbose:
                print(f"    [排除] 差值{delta:.2f}% < {SECTOR_GAIN_DELTA_MIN}%")
            continue

        passed.append(q)
        time.sleep(REQUEST_DELAY)

    print(f"[阶段3] 行业对比过滤: {total} → {len(passed)} 只")
    return passed


if __name__ == "__main__":
    # 简单测试
    sectors = _fetch_industry_sectors()
    print(f"行业板块数: {len(sectors)}")
    for s in sectors[:5]:
        print(f"  {s['name']}: {s['change_pct']}%")
