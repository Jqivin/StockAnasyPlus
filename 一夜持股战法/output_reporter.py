"""
一夜持股战法 — 结果输出
控制台表格 + CSV 文件输出
"""

import csv
import os
from datetime import datetime
from realtime_filter import StockQuote


def print_result(stocks: list[StockQuote], date: str, stats: dict, to_csv: bool = True):
    """
    打印最终选股结果。

    参数:
      stocks: 最终通过选股的列表
      date:   交易日期 YYYY-MM-DD
      stats:  各阶段统计 {"stage0": N, "stage1": N, "stage2": N, "stage3": N}
      to_csv: 是否同时输出 CSV
    """
    print()
    print("=" * 90)
    print(f"  一夜持股战法 — 选股结果 ({date})")
    print("=" * 90)

    if not stocks:
        print()
        print("  *** 无符合条件的股票 ***")
        print()
        _print_funnel(stats)
        return

    # 表头
    header = (
        f"{'代码':<8} {'简称':<8} {'涨幅%':<8} {'换手%':<8} "
        f"{'市值亿':<8} {'涨停次':<8} {'5日涨%':<8} "
        f"{'行业':<10} {'行业涨%':<8} {'差值%':<8}"
    )
    sep = "-" * len(header)

    print(header)
    print(sep)

    for q in stocks:
        delta = q.change_pct - q.sector_change_pct
        print(
            f"{q.code:<8} {q.name:<8} "
            f"{q.change_pct:<8.2f} {q.turnover_pct:<8.2f} "
            f"{q.mcap_yi:<8.0f} {q.limit_up_count:<8} "
            f"{q.gain_5d:<8.1f} {q.industry:<10} "
            f"{q.sector_change_pct:<8.2f} {delta:<8.2f}"
        )

    print(sep)
    print()

    # 漏斗统计
    _print_funnel(stats)

    # CSV 输出
    if to_csv:
        _write_csv(stocks, date)


def _print_funnel(stats: dict):
    """打印筛选漏斗"""
    print("-" * 40)
    print("筛选漏斗统计:")
    print(f"  初始股票池:        {stats.get('stage0', 0):>5} 只")
    print(f"  阶段1-实时行情过滤:  {stats.get('stage1', 0):>5} 只 (剩余 {stats.get('stage1_rate', 0)}%)")
    print(f"  阶段2-历史K线过滤:   {stats.get('stage2', 0):>5} 只")
    print(f"  阶段3-行业对比过滤:  {stats.get('stage3', 0):>5} 只")
    print(f"  总耗时:             {stats.get('elapsed', 0):>5.1f}s")
    print("-" * 40)


def _write_csv(stocks: list[StockQuote], date: str):
    """输出选股结果到 CSV"""
    output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
    os.makedirs(output_dir, exist_ok=True)

    filename = os.path.join(output_dir, f"result_{date}.csv")
    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "代码", "简称", "涨幅%", "换手%", "市值(亿)", "PE(TTM)", "PB",
            "20日涨停次数", "5日涨幅%", "行业", "行业涨幅%", "差值%", "收盘价", "最高价"
        ])
        for q in stocks:
            delta = q.change_pct - q.sector_change_pct
            writer.writerow([
                q.code, q.name, f"{q.change_pct:.2f}", f"{q.turnover_pct:.2f}",
                f"{q.mcap_yi:.0f}", f"{q.pe_ttm:.1f}", f"{q.pb:.2f}",
                q.limit_up_count, f"{q.gain_5d:.1f}",
                q.industry, f"{q.sector_change_pct:.2f}", f"{delta:.2f}",
                f"{q.price:.2f}", f"{q.high:.2f}"
            ])

    print(f"  结果已保存至: {filename}")


def print_stage_header(stage: str):
    """打印阶段标题"""
    print(f"\n{'='*50}")
    print(f"  {stage}")
    print(f"{'='*50}")
