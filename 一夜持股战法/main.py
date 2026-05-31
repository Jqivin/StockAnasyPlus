"""
一夜持股战法 — 选股主程序
A股收盘前（14:50-15:00）自动筛选符合15条条件的标的。

用法:
  python main.py                  # 当日选股（默认今天）
  python main.py 2026-05-21       # 指定日期选股
  python main.py --verbose        # 详细输出模式（默认）
  python main.py --quiet          # 简洁输出模式
"""

import sys
import time
from datetime import datetime

from config import KIINE_LOOKBACK
from utils import is_trading_day
from stock_universe import build_stock_pool
from realtime_filter import filter_by_realtime
from history_filter import filter_by_history
from sector_filter import filter_by_sector
from output_reporter import print_result


def main(trade_date: str = None, verbose: bool = True):
    """一夜持股战法选股主流程"""

    # 0. 初始化
    if trade_date is None:
        trade_date = datetime.now().strftime("%Y-%m-%d")

    print()
    print("=" * 60)
    print(f"  一夜持股战法 — 选股引擎")
    print(f"  日期: {trade_date}")
    print(f"  启动: {datetime.now().strftime('%H:%M:%S')}")
    print("=" * 60)

    if not is_trading_day(trade_date):
        print(f"[错误] {trade_date} 不是有效的交易日/日期")
        return []

    total_start = time.time()
    stats = {}

    # ============================================================
    # 阶段0: 股票池构建
    # ============================================================
    t0 = time.time()
    all_codes = build_stock_pool()
    stats["stage0"] = len(all_codes)

    if not all_codes:
        print("[错误] 股票池为空，退出。")
        return []

    elapsed = time.time() - t0
    if verbose:
        print(f"[阶段0] 股票池: {stats['stage0']} 只 | 耗时 {elapsed:.1f}s")

    # ============================================================
    # 阶段1: 实时行情过滤（腾讯财经）
    # ============================================================
    t0 = time.time()
    passed_stage1 = filter_by_realtime(all_codes, verbose=verbose)
    stats["stage1"] = len(passed_stage1)
    stats["stage1_rate"] = round(len(passed_stage1) / max(len(all_codes), 1) * 100, 1)

    if not passed_stage1:
        print("\n[结果] 无股票通过实时行情过滤，退出。")
        print(f"总耗时: {time.time() - total_start:.1f}s")
        stats["stage2"] = 0
        stats["stage3"] = 0
        stats["elapsed"] = time.time() - total_start
        print_result([], trade_date, stats)
        return []

    elapsed = time.time() - t0
    if verbose:
        print(f"[阶段1] 实时行情过滤: {stats['stage1']} 只 | 耗时 {elapsed:.1f}s")

    # ============================================================
    # 阶段2: 历史K线过滤（mootdx）
    # ============================================================
    t0 = time.time()
    passed_stage2 = filter_by_history(passed_stage1, verbose=verbose)
    stats["stage2"] = len(passed_stage2)

    if not passed_stage2:
        print("\n[结果] 无股票通过历史K线过滤，退出。")
        print(f"总耗时: {time.time() - total_start:.1f}s")
        stats["stage3"] = 0
        stats["elapsed"] = time.time() - total_start
        print_result([], trade_date, stats)
        return []

    elapsed = time.time() - t0
    if verbose:
        print(f"[阶段2] 历史K线过滤: {stats['stage2']} 只 | 耗时 {elapsed:.1f}s")

    # ============================================================
    # 阶段3: 行业对比过滤（东财）
    # ============================================================
    t0 = time.time()
    passed_stage3 = filter_by_sector(passed_stage2, verbose=verbose)
    stats["stage3"] = len(passed_stage3)
    stats["elapsed"] = round(time.time() - total_start, 1)

    elapsed = time.time() - t0
    if verbose:
        print(f"[阶段3] 行业对比过滤: {stats['stage3']} 只 | 耗时 {elapsed:.1f}s")

    # ============================================================
    # 最终输出
    # ============================================================
    print(f"\n总耗时: {stats['elapsed']}s")
    print_result(passed_stage3, trade_date, stats)

    return passed_stage3


if __name__ == "__main__":
    # 命令行参数解析
    date = None
    verbose = True

    for arg in sys.argv[1:]:
        if arg == "--quiet":
            verbose = False
        elif arg == "--verbose":
            verbose = True
        elif not arg.startswith("--"):
            date = arg

    result_stocks = main(trade_date=date, verbose=verbose)

    # 退出码: 有结果→0, 无结果→1
    sys.exit(0 if result_stocks else 1)
