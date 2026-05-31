"""
回测框架
--------
对历史区间内的每个交易日执行信号扫描，记录触发信号和模拟持仓收益。

防未来函数:
  - 每个回测日仅使用该日及之前的数据
  - 模拟买入价 = 信号日次日开盘价（不是信号日收盘价）
  - 持有期收益 = (卖出日收盘价 - 买入价) / 买入价

输出:
  - 逐笔交易记录 CSV
  - 汇总统计（胜率/平均收益/盈亏比/信号频率）
"""

import os
import csv
from datetime import datetime, timedelta
from collections import defaultdict

import numpy as np
import pandas as pd

from .config import MoneySelectConfig, DEFAULT_CONFIG
from .data_layer import fetch_kline, tencent_quote_batch, normalize_code
from .engine import detect_signal
from .scorer import calculate_score, get_grade
from .indicators import add_all_indicators


def run_backtest(stock_codes: list[str],
                 start_date: str,
                 end_date: str,
                 hold_days: list = None,
                 config: MoneySelectConfig = DEFAULT_CONFIG) -> dict:
    """
    执行回测。

    Args:
        stock_codes: 待回测的股票代码列表
        start_date: 回测起始日期 YYYY-MM-DD
        end_date: 回测结束日期 YYYY-MM-DD
        hold_days: 持有天数列表，默认 [5, 10, 20]
        config: 配置

    Returns:
        {summary: {...}, trades: [...], daily_stats: [...]}
    """
    if hold_days is None:
        hold_days = [5, 10, 20]

    print(f"回测区间: {start_date} → {end_date}")
    print(f"股票池: {len(stock_codes)} 只")
    print(f"持有期: {hold_days} 天\n")

    # 生成交易日列表（使用第一只股票的K线日期作为参考）
    trade_dates = _generate_trade_dates(stock_codes[0], start_date, end_date)
    if not trade_dates:
        print("[ERROR] 无法生成交易日列表，请检查 mootdx 连接")
        return {"summary": {}, "trades": [], "daily_stats": []}

    print(f"交易日数: {len(trade_dates)}")

    all_trades = []
    daily_signal_counts = []

    # 预拉取所有股票的完整K线（取足够长的历史）
    print("预拉取K线数据...")
    all_klines = {}
    for i, code in enumerate(stock_codes):
        df = fetch_kline(code, offset=250)  # 一年数据
        if not df.empty:
            all_klines[normalize_code(code)] = df
        if (i + 1) % 100 == 0:
            print(f"  拉取进度: {i + 1}/{len(stock_codes)}")

    print(f"有效K线: {len(all_klines)} 只\n")

    # 按交易日回测
    for t_idx, trade_date in enumerate(trade_dates):
        day_signals = 0
        for code, full_df in all_klines.items():
            # 确保有 date 列
            if "date" not in full_df.columns:
                continue
            # date 列格式如 "2026-05-07 15:00"，只比较日期前缀
            date_col = full_df["date"].astype(str).str[:10]
            df_date = full_df[date_col <= trade_date].copy()
            # 每只股票独立检查数据充足性
            if len(df_date) < config.min_klines:
                continue

            # 检测信号
            try:
                result = detect_signal(df_date, config)
                if result is None:
                    continue
                score = calculate_score(result, config)
                if score < config.min_score:
                    continue

                day_signals += 1
                grade = get_grade(score)

                # 获取次日开盘价（模拟买入）—— 防未来函数关键
                # 在完整数据中查找信号日之后的下一个交易日
                future_df = full_df[date_col > trade_date]
                if future_df.empty:
                    continue  # 无法买入（已是最后交易日，跳过）
                next_day = future_df.iloc[0]
                buy_price = float(next_day["open"])

                # 计算各持有期的收益
                trade = {
                    "signal_date": trade_date,
                    "code": code,
                    "signal_types": "+".join(result.get("types", [])),
                    "score": score,
                    "grade": grade,
                    "signal_close": result.get("close", 0),
                    "buy_date": str(next_day.get("date", ""))[:10],
                    "buy_price": round(buy_price, 3),
                }

                # 计算 N 日持有收益
                for hold_n in hold_days:
                    # 在买入日后 hold_n-1 天卖出（买入日已计入第1天）
                    hold_df = full_df[date_col >= trade_date]
                    if len(hold_df) > hold_n:
                        sell_row = hold_df.iloc[hold_n]
                        sell_price = float(sell_row["close"])
                        ret = (sell_price - buy_price) / buy_price
                        trade[f"ret_{hold_n}d"] = round(ret * 100, 2)
                    else:
                        trade[f"ret_{hold_n}d"] = None  # 数据不足

                all_trades.append(trade)
            except Exception as e:
                continue  # 单只股票异常不影响整体回测

        daily_signal_counts.append({"date": trade_date, "signals": day_signals})

        # 进度
        if (t_idx + 1) % 50 == 0:
            print(f"  回测进度: {t_idx + 1}/{len(trade_dates)} | "
                  f"累计信号: {len(all_trades)}")

    # 汇总统计
    summary = _compute_summary(all_trades, hold_days)
    return {
        "summary": summary,
        "trades": all_trades,
        "daily_stats": daily_signal_counts,
    }


def _generate_trade_dates(ref_code: str, start_date: str,
                          end_date: str) -> list[str]:
    """
    使用参考股票的K线日期生成交易日列表。
    """
    df = fetch_kline(ref_code, offset=250)
    if df.empty or "date" not in df.columns:
        return []

    dates = sorted(df["date"].astype(str).unique())
    return [d[:10] for d in dates if start_date <= d[:10] <= end_date]


def _compute_summary(trades: list[dict],
                     hold_days: list) -> dict:
    """
    计算回测汇总统计。
    """
    summary = {
        "total_signals": len(trades),
        "by_grade": {},
        "by_hold": {},
    }

    # 按等级统计
    for grade in ["S", "A", "B", "C"]:
        grade_trades = [t for t in trades if t.get("grade") == grade]
        summary["by_grade"][grade] = len(grade_trades)

    # 按持有期统计
    for hold_n in hold_days:
        col = f"ret_{hold_n}d"
        rets = [t[col] for t in trades if t.get(col) is not None]
        if not rets:
            summary["by_hold"][f"{hold_n}d"] = {
                "count": 0, "win_rate": 0, "avg_return": 0,
                "avg_win": 0, "avg_loss": 0, "profit_factor": 0,
            }
            continue

        wins = [r for r in rets if r > 0]
        losses = [r for r in rets if r <= 0]
        win_rate = len(wins) / len(rets) * 100
        avg_ret = np.mean(rets)
        avg_win = np.mean(wins) if wins else 0
        avg_loss = np.mean(losses) if losses else 0
        profit_factor = abs(avg_win / avg_loss) if avg_loss != 0 else 999

        # 最大单笔收益/亏损
        max_ret = max(rets)
        min_ret = min(rets)

        summary["by_hold"][f"{hold_n}d"] = {
            "count": len(rets),
            "win_rate": round(win_rate, 1),
            "avg_return": round(avg_ret, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "profit_factor": round(profit_factor, 2),
            "max_return": round(max_ret, 2),
            "min_return": round(min_ret, 2),
        }

    # 按信号类型统计
    type_stats = defaultdict(lambda: {"count": 0, "returns": []})
    for t in trades:
        types = t.get("signal_types", "").split("+")
        for st in types:
            if st:
                type_stats[st]["count"] += 1
                # 使用 10日 收益作为基准
                if t.get("ret_10d") is not None:
                    type_stats[st]["returns"].append(t["ret_10d"])

    summary["by_type"] = {}
    for st, stat in type_stats.items():
        rets = stat["returns"]
        summary["by_type"][st] = {
            "count": stat["count"],
            "avg_return_10d": round(np.mean(rets), 2) if rets else 0,
            "win_rate_10d": round(len([r for r in rets if r > 0]) / len(rets) * 100, 1) if rets else 0,
        }

    return summary


def print_backtest_summary(result: dict, top_n: int = 20) -> None:
    """
    打印回测汇总报告（含具体股票涨跌排行）。
    """
    summary = result.get("summary", {})
    trades = result.get("trades", [])

    print("\n" + "=" * 70)
    print("  回测汇总报告")
    print("=" * 70)
    print(f"  总信号数: {summary.get('total_signals', 0)}")

    print(f"\n  按等级分布:")
    for grade in ["S", "A", "B", "C"]:
        count = summary.get("by_grade", {}).get(grade, 0)
        print(f"    {grade}级: {count} 个")

    print(f"\n  按持有期表现:")
    for hold_label, stats in summary.get("by_hold", {}).items():
        print(f"    {hold_label}: "
              f"信号{stats['count']}个 "
              f"胜率{stats['win_rate']}% "
              f"均收益{stats['avg_return']}% "
              f"盈亏比{stats['profit_factor']} "
              f"最佳{stats.get('max_return', 0)}% "
              f"最差{stats.get('min_return', 0)}%")

    print(f"\n  按信号类型表现(10日持有):")
    for stype, stats in summary.get("by_type", {}).items():
        print(f"    {stype}: 信号{stats['count']}个 "
              f"胜率{stats['win_rate_10d']}% "
              f"均收益{stats['avg_return_10d']}%")

    # ---- 具体股票排行（按10日收益排序） ----
    if trades:
        # 过滤有10日收益的
        ranked = [t for t in trades if t.get("ret_10d") is not None]
        ranked.sort(key=lambda t: t.get("ret_10d", 0), reverse=True)

        print(f"\n  TOP {min(top_n, len(ranked))} 涨幅榜 (10日持有):")
        print(f"  {'─' * 66}")
        print(f"  {'代码':<8s} {'名称':<10s} {'信号日':<12s} {'类型':<10s} {'分':>3s} {'收益':>8s}")
        print(f"  {'─' * 66}")
        for t in ranked[:top_n]:
            name = t.get("name", "")
            print(f"  {t['code']:<8s} {name:<10s} {t['signal_date']:<12s} "
                  f"{t.get('signal_types',''):<10s} {t.get('score',0):>3d} {t.get('ret_10d',0):>7.2f}%")

        print(f"\n  BOTTOM {min(top_n, len(ranked))} 跌幅榜 (10日持有):")
        print(f"  {'─' * 66}")
        print(f"  {'代码':<8s} {'名称':<10s} {'信号日':<12s} {'类型':<10s} {'分':>3s} {'收益':>8s}")
        print(f"  {'─' * 66}")
        for t in ranked[-top_n:]:
            name = t.get("name", "")
            print(f"  {t['code']:<8s} {name:<10s} {t['signal_date']:<12s} "
                  f"{t.get('signal_types',''):<10s} {t.get('score',0):>3d} {t.get('ret_10d',0):>7.2f}%")

    print()


def export_backtest_report(result: dict, filepath: str,
                           start_date: str, end_date: str,
                           top_n: int = 50) -> str:
    """
    导出回测完整报告到文本文件（含汇总统计 + 全部股票排名）。

    Args:
        result: run_backtest 返回的结果
        filepath: 输出文件路径
        start_date: 回测起始日期
        end_date: 回测结束日期
        top_n: 涨跌榜各显示多少只（默认50）

    Returns:
        保存的文件路径
    """
    summary = result.get("summary", {})
    trades = result.get("trades", [])

    lines = []
    sep = "=" * 70

    lines.append(sep)
    lines.append(f"  MoneySelect 回测报告")
    lines.append(f"  回测区间: {start_date} → {end_date}")
    lines.append(f"  报告生成: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(sep)
    lines.append("")
    lines.append(f"总信号数: {summary.get('total_signals', 0)}")
    lines.append("")

    # 等级分布
    lines.append("【按等级分布】")
    for grade in ["S", "A", "B", "C"]:
        count = summary.get("by_grade", {}).get(grade, 0)
        lines.append(f"  {grade}级: {count} 个")
    lines.append("")

    # 持有期表现
    lines.append("【按持有期表现】")
    for hold_label, stats in summary.get("by_hold", {}).items():
        lines.append(f"  {hold_label}: "
                     f"信号{stats['count']}个 | "
                     f"胜率{stats['win_rate']}% | "
                     f"均收益{stats['avg_return']}% | "
                     f"盈亏比{stats['profit_factor']} | "
                     f"最佳{stats.get('max_return', 0)}% | "
                     f"最差{stats.get('min_return', 0)}%")
    lines.append("")

    # 信号类型表现
    lines.append("【按信号类型表现 (10日持有)】")
    for stype, stats in summary.get("by_type", {}).items():
        lines.append(f"  {stype}: 信号{stats['count']}个 | "
                     f"胜率{stats['win_rate_10d']}% | "
                     f"均收益{stats['avg_return_10d']}%")
    lines.append("")

    # 全部股票排名
    if trades:
        ranked = [t for t in trades if t.get("ret_10d") is not None]
        ranked.sort(key=lambda t: t.get("ret_10d", 0), reverse=True)

        lines.append(sep)
        lines.append(f"  全部信号明细（按10日收益排序，共{len(ranked)}条）")
        lines.append(sep)
        lines.append(f"{'排名':<6s} {'代码':<8s} {'名称':<12s} {'信号日':<12s} {'类型':<12s} {'评分':<6s} {'等级':<6s} {'收盘':<10s} {'买入':<10s} {'10日收益':<10s} {'5日收益':<10s} {'20日收益':<10s}")
        lines.append("-" * 110)

        for i, t in enumerate(ranked, 1):
            name = t.get("name", "")
            lines.append(
                f"{i:<6d} "
                f"{t.get('code',''):<8s} "
                f"{name:<12s} "
                f"{t.get('signal_date',''):<12s} "
                f"{t.get('signal_types',''):<12s} "
                f"{t.get('score',0):<6d} "
                f"{t.get('grade',''):<6s} "
                f"{t.get('signal_close',0):<10.2f} "
                f"{t.get('buy_price',0):<10.2f} "
                f"{_fmt(t.get('ret_10d')):<10s} "
                f"{_fmt(t.get('ret_5d')):<10s} "
                f"{_fmt(t.get('ret_20d')):<10s}"
            )

    os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
    with open(filepath, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines))

    return filepath


def _fmt(val) -> str:
    """格式化收益率，None -> '-' """
    if val is None:
        return "-"
    return f"{val:.2f}%"


def export_backtest_csv(result: dict, filename: str = None) -> str:
    """
    导出回测交易记录为 CSV。
    """
    if filename is None:
        filename = f"output/backtest/backtest_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    os.makedirs(os.path.dirname(filename), exist_ok=True)
    trades = result.get("trades", [])
    if not trades:
        return ""

    fieldnames = list(trades[0].keys())
    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(trades)

    return filename
