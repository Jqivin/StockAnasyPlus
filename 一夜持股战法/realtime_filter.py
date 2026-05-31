"""
一夜持股战法 — 阶段1: 实时行情过滤
通过腾讯财经 API 批量拉取行情，执行涨幅/换手/市值/尾盘承接过滤。
"""

import urllib.request
import time
from config import (
    TENCENT_BATCH_SIZE, REQUEST_DELAY, API_RETRIES,
    GAIN_MIN, GAIN_MAX, TURNOVER_MIN, TURNOVER_MAX,
    MCAP_MIN, MCAP_MAX,
)
from utils import get_prefix, safe_float


class StockQuote:
    """个股行情数据结构"""
    __slots__ = ("code", "name", "price", "open", "high", "low", "last_close",
                 "change_pct", "turnover_pct", "mcap_yi", "pe_ttm", "pb",
                 "limit_up", "limit_down", "industry", "limit_up_count",
                 "gain_5d", "sector_name", "sector_change_pct")

    def __init__(self):
        self.code = ""
        self.name = ""
        self.price = 0.0
        self.open = 0.0
        self.high = 0.0
        self.low = 0.0
        self.last_close = 0.0
        self.change_pct = 0.0
        self.turnover_pct = 0.0
        self.mcap_yi = 0.0
        self.pe_ttm = 0.0
        self.pb = 0.0
        self.limit_up = 0.0
        self.limit_down = 0.0
        self.industry = ""          # 阶段3填充
        self.limit_up_count = 0     # 阶段2填充
        self.gain_5d = 0.0          # 阶段2填充
        self.sector_name = ""       # 阶段3填充
        self.sector_change_pct = 0.0  # 阶段3填充


def tencent_quote_batch(codes: list[str]) -> dict[str, StockQuote]:
    """
    批量拉取腾讯财经实时行情。
    返回: {code: StockQuote}（仅包含成功解析的股票）
    """
    if not codes:
        return {}

    prefixed = []
    for c in codes:
        prefix = get_prefix(c)
        prefixed.append(f"{prefix}{c}")

    result = {}
    batch_str = ",".join(prefixed)
    url = f"https://qt.gtimg.cn/q={batch_str}"

    req = urllib.request.Request(url)
    req.add_header("User-Agent", "Mozilla/5.0")

    for attempt in range(API_RETRIES + 1):
        try:
            resp = urllib.request.urlopen(req, timeout=15)
            data = resp.read().decode("gbk", errors="replace")

            for line in data.strip().split(";"):
                line = line.strip()
                if not line or "=" not in line or '"' not in line:
                    continue
                # 提取: v_sh600001="..."
                eq_idx = line.index("=")
                key_part = line[:eq_idx]
                val_start = line.index('"') + 1
                val_end = line.rindex('"')
                vals = line[val_start:val_end].split("~")

                if len(vals) < 53:
                    continue

                # 取纯6位代码
                raw_key = key_part.split("_")[-1] if "_" in key_part else key_part
                code = raw_key[2:] if len(raw_key) > 2 and raw_key[:2].lower() in ("sh", "sz", "bj") else raw_key
                if not code.isdigit() or len(code) != 6:
                    continue

                name = vals[1]
                # ST 二次过滤（阶段0已过滤，但以防万一）
                if "ST" in name.upper():
                    continue

                q = StockQuote()
                q.code = code
                q.name = name
                q.price = safe_float(vals[3])
                q.last_close = safe_float(vals[4])
                q.open = safe_float(vals[5])
                q.change_pct = safe_float(vals[32])
                q.high = safe_float(vals[33])
                q.low = safe_float(vals[34])
                q.turnover_pct = safe_float(vals[38])
                q.pe_ttm = safe_float(vals[39])
                q.mcap_yi = safe_float(vals[44])
                q.pb = safe_float(vals[46])
                q.limit_up = safe_float(vals[47])
                q.limit_down = safe_float(vals[48])

                # 跳过无数据/停牌的（价格为0）
                if q.price <= 0 or q.last_close <= 0:
                    continue

                result[code] = q
            break  # 成功，跳出重试循环
        except Exception as e:
            if attempt < API_RETRIES:
                time.sleep(REQUEST_DELAY * 2)
            else:
                print(f"  [警告] 腾讯行情批次查询失败: {e}")
    return result


def _check_realtime_conditions(q: StockQuote) -> tuple[bool, str]:
    """
    检查实时行情条件(4,5,7,8,9,10,12)。
    返回: (是否通过, 失败原因)
    """
    # 条件4,5: 涨幅 3%-6%
    if q.change_pct < GAIN_MIN:
        return False, f"涨幅{q.change_pct:.1f}% < {GAIN_MIN}%"
    if q.change_pct > GAIN_MAX:
        return False, f"涨幅{q.change_pct:.1f}% > {GAIN_MAX}%"

    # 条件7,8: 换手率 5%-10%
    if q.turnover_pct < TURNOVER_MIN:
        return False, f"换手率{q.turnover_pct:.1f}% < {TURNOVER_MIN}%"
    if q.turnover_pct > TURNOVER_MAX:
        return False, f"换手率{q.turnover_pct:.1f}% > {TURNOVER_MAX}%"

    # 条件9,10: 市值 60亿-150亿
    if q.mcap_yi < MCAP_MIN:
        return False, f"市值{q.mcap_yi:.0f}亿 < {MCAP_MIN}亿"
    if q.mcap_yi > MCAP_MAX:
        return False, f"市值{q.mcap_yi:.0f}亿 > {MCAP_MAX}亿"

    return True, "OK"


def filter_by_realtime(all_codes: list[str], verbose: bool = True) -> list[StockQuote]:
    """
    阶段1: 批量拉取腾讯财经行情 → 实时条件过滤。

    输入: 股票代码列表（~3000+只）
    输出: 通过过滤的 StockQuote 列表
    """
    passed = []
    total = len(all_codes)
    batch_count = (total + TENCENT_BATCH_SIZE - 1) // TENCENT_BATCH_SIZE

    for i in range(0, total, TENCENT_BATCH_SIZE):
        batch = all_codes[i:i + TENCENT_BATCH_SIZE]
        batch_num = i // TENCENT_BATCH_SIZE + 1
        if verbose and batch_num % 20 == 1:
            print(f"  [腾讯行情] 批次 {batch_num}/{batch_count} ({len(batch)}只) ...")

        quotes = tencent_quote_batch(batch)

        for code, q in quotes.items():
            ok, reason = _check_realtime_conditions(q)
            if ok:
                passed.append(q)

        time.sleep(REQUEST_DELAY)

    print(f"[阶段1] 腾讯财经过滤: {total} → {len(passed)} 只")
    return passed


if __name__ == "__main__":
    # 简单测试
    test_codes = ["600519", "000858", "002475", "601012", "688017", "300750"]
    quotes = tencent_quote_batch(test_codes)
    for code, q in quotes.items():
        ok, reason = _check_realtime_conditions(q)
        print(f"{q.name}({code}): 涨幅{q.change_pct}% 市值{q.mcap_yi}亿 → {'通过' if ok else '排除:'+reason}")
