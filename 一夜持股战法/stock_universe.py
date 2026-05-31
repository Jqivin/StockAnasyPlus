"""
一夜持股战法 — 股票池构建器
通过代码范围生成 + 腾讯财经批量验证，构建主板非ST股票池。
"""

import time
from config import ALLOWED_PREFIXES, EXCLUDE_PREFIXES, TENCENT_BATCH_SIZE, REQUEST_DELAY
from utils import is_main_board, get_prefix
from realtime_filter import tencent_quote_batch


def _generate_main_board_codes() -> list[str]:
    """
    生成所有可能的主板股票代码。

    上海主板: 600000-605999
    深圳主板: 000001-003999 (排除创业板 300xxx-301xxx)

    共约 7000 个待验证代码（含已退市/未发行）。
    """
    codes = []
    # 上海主板: 600, 601, 603, 605
    for prefix in ("600", "601", "603", "605"):
        for i in range(0, 1000):
            codes.append(f"{prefix}{i:03d}")
    # 深圳主板: 000, 001, 002, 003 (排除 300/301 创业板)
    for prefix in ("000", "001", "002", "003"):
        for i in range(0, 1000):
            code = f"{prefix}{i:03d}"
            if is_main_board(code):  # 双重确认排除创业板
                codes.append(code)
    return codes


def build_stock_pool() -> list[str]:
    """
    构造股票池: 生成代码范围 → 腾讯财经批量验证 → 主板+非ST过滤。

    策略:
      1. 生成 ~7000 个候选代码
      2. 200只/批 通过腾讯财经API验证（无效代码返回空字段自动排除）
      3. 名称含ST的排除
      4. 每批 0.15s 延迟，~35批 ≈ 总耗时12-15秒

    返回: 纯6位代码列表
    """
    all_codes = _generate_main_board_codes()
    print(f"[股票池] 代码范围生成 {len(all_codes)} 个候选代码，腾讯财经验证中...")

    valid_codes = []
    total = len(all_codes)
    batch_size = 200  # 腾讯URL可容纳较大批量

    for i in range(0, total, batch_size):
        batch = all_codes[i:i + batch_size]
        batch_num = i // batch_size + 1

        try:
            quotes = tencent_quote_batch(batch)
            for code in sorted(quotes.keys()):
                q = quotes[code]
                # 名称含ST/PT/*ST → 排除
                name_upper = q.name.upper()
                if "ST" in name_upper or "PT" in name_upper:
                    continue
                valid_codes.append(code)
        except Exception as e:
            print(f"  [警告] 批次{batch_num}失败: {e}")

        if batch_num % 10 == 0:
            print(f"  [进度] {i+len(batch)}/{total}, 有效 {len(valid_codes)} 只")

        time.sleep(REQUEST_DELAY)

    print(f"[股票池] 腾讯财经验证完成: {len(all_codes)} 候选 → {len(valid_codes)} 只主板非ST股票")
    return sorted(valid_codes)


if __name__ == "__main__":
    codes = build_stock_pool()
    print(f"共 {len(codes)} 只候选股票")
    if codes:
        print(f"SH: {[c for c in codes if c.startswith('6')][:5]}")
        print(f"SZ: {[c for c in codes if c.startswith('0')][:5]}")
