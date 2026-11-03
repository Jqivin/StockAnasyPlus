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
from .data_layer import fetch_kline, tencent_quote_batch, normalize_code, compute_market_context
from .engine import detect_signal
from .scorer import calculate_score, get_grade
from .indicators import add_all_indicators
from .sell import simulate_sell, simulate_fixed_hold
from .database import TradeDB


def run_backtest(stock_codes: list[str],
                 start_date: str,
                 end_date: str,
                 hold_days: list = None,
                 config: MoneySelectConfig = DEFAULT_CONFIG,
                 run_id: str = None,
                 no_market_filter: bool = False) -> dict:
    """
    执行回测。

    Args:
        stock_codes: 待回测的股票代码列表
        start_date: 回测起始日期 YYYY-MM-DD
        end_date: 回测结束日期 YYYY-MM-DD
        hold_days: 持有天数列表，默认 [5, 10, 20]
        config: 配置
        run_id: 回测运行ID，用于数据库区分不同回测

    Returns:
        {summary: {...}, trades: [...], daily_stats: [...]}
    """
    if hold_days is None:
        hold_days = [5, 10, 20]

    print(f"回测区间: {start_date} → {end_date}")
    print(f"股票池: {len(stock_codes)} 只")
    print(f"持有期: {hold_days} 天\n")

    # 生成交易日列表（依次尝试股票池中的K线日期，直到成功）
    trade_dates = []
    for ref_code in stock_codes:
        trade_dates = _generate_trade_dates(ref_code, start_date, end_date)
        if trade_dates:
            break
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
    skipped_days = 0
    for t_idx, trade_date in enumerate(trade_dates):
        # --- 市场情绪前置过滤 ---
        market_ctx = {}
        if config.use_market_filter or config.use_relative_strength:
            market_ctx = compute_market_context(all_klines, trade_date)
            if not no_market_filter and config.use_market_filter and not market_ctx.get("is_healthy", True):
                skipped_days += 1
                daily_signal_counts.append(
                    {"date": trade_date, "signals": 0, "skipped": True,
                     "up_ratio": market_ctx["up_ratio"]})
                continue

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
                score = calculate_score(result, config, market_ctx)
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
                buy_date = str(next_day.get("date", ""))[:10]

                # 构建交易记录
                trade = {
                    "signal_date": trade_date,
                    "code": code,
                    "signal_types": "+".join(result.get("types", [])),
                    "score": score,
                    "grade": grade,
                    "signal_close": result.get("close", 0),
                    "buy_date": buy_date,
                    "buy_price": round(buy_price, 3),
                }

                # --- 卖出模拟（非固定持有模式） ---
                if config.sell_strategy != "fixed_hold":
                    sell_result = simulate_sell(
                        full_df, trade_date, buy_price, config)
                    if sell_result:
                        trade.update({
                            "sell_date": sell_result["sell_date"],
                            "sell_price": sell_result["sell_price"],
                            "sell_reason": sell_result["sell_reason"],
                            "return_pct": sell_result["return_pct"],
                            "hold_days": sell_result["hold_days"],
                            "max_return_pct": sell_result["max_return_pct"],
                            "max_drawdown_pct": sell_result["max_drawdown_pct"],
                        })

                # --- 固定持有期收益（兼容旧模式） ---
                fixed_rets = simulate_fixed_hold(
                    full_df, trade_date, buy_price, hold_days, config)
                trade.update(fixed_rets)

                all_trades.append(trade)
            except Exception as e:
                continue  # 单只股票异常不影响整体回测

        daily_signal_counts.append({"date": trade_date, "signals": day_signals})

        # 进度
        if (t_idx + 1) % 50 == 0:
            print(f"  回测进度: {t_idx + 1}/{len(trade_dates)} | "
                  f"累计信号: {len(all_trades)}")

    if skipped_days > 0:
        print(f"  市场过滤: 跳过 {skipped_days} 个弱势交易日")

    # 汇总统计
    summary = _compute_summary(all_trades, hold_days, config)

    # 数据库存储
    if config.use_database and all_trades:
        run_id = run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        db_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            config.db_path)
        db = TradeDB(db_path)
        for t in all_trades:
            t["run_id"] = run_id
        db.insert_trades_batch(all_trades)
        print(f"  交易记录已写入数据库: {db_path} (run_id={run_id})")
        db.close()

    return {
        "summary": summary,
        "trades": all_trades,
        "daily_stats": daily_signal_counts,
        "run_id": run_id,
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
                     hold_days: list,
                     config: MoneySelectConfig = DEFAULT_CONFIG) -> dict:
    """
    计算回测汇总统计。
    """
    summary = {
        "total_signals": len(trades),
        "by_grade": {},
        "by_hold": {},
        "sell_stats": {},
    }

    # 按等级统计
    for grade in ["S", "A", "B", "C"]:
        grade_trades = [t for t in trades if t.get("grade") == grade]
        summary["by_grade"][grade] = len(grade_trades)

    # ---- 卖出策略统计 (非固定持有模式) ----
    if config.sell_strategy != "fixed_hold":
        completed = [t for t in trades if t.get("return_pct") is not None]
        if completed:
            rets = [t["return_pct"] for t in completed]
            wins = [r for r in rets if r > 0]
            losses = [r for r in rets if r <= 0]
            avg_win = np.mean(wins) if wins else 0
            avg_loss = np.mean(losses) if losses else 0
            hold_days_list = [t["hold_days"] for t in completed]

            summary["sell_stats"] = {
                "completed": len(completed),
                "win_rate": round(len(wins) / len(rets) * 100, 1),
                "avg_return": round(np.mean(rets), 2),
                "avg_win": round(avg_win, 2),
                "avg_loss": round(avg_loss, 2),
                "profit_factor": round(abs(avg_win / avg_loss), 2) if avg_loss != 0 else 999,
                "max_return": round(max(rets), 2),
                "min_return": round(min(rets), 2),
                "avg_hold_days": round(np.mean(hold_days_list), 1),
                "max_drawdown_avg": round(np.mean([t.get("max_drawdown_pct", 0) for t in completed]), 2),
                "max_return_avg": round(np.mean([t.get("max_return_pct", 0) for t in completed]), 2),
            }

            # 按卖出原因统计
            reason_stats = defaultdict(lambda: {"count": 0, "returns": [], "hold_days": []})
            for t in completed:
                reason = t.get("sell_reason", "未知")
                # 简化原因标签
                if "移动止损" in reason:
                    label = "移动止损"
                elif "跌破MA" in reason:
                    label = "均线止损"
                elif "止盈" in reason:
                    label = "止盈"
                elif "持仓到期" in reason:
                    label = "时间到期"
                elif "数据末尾" in reason:
                    label = "强制平仓"
                else:
                    label = reason
                reason_stats[label]["count"] += 1
                reason_stats[label]["returns"].append(t["return_pct"])
                reason_stats[label]["hold_days"].append(t["hold_days"])

            summary["sell_stats"]["by_reason"] = {}
            for reason, stat in reason_stats.items():
                r = stat["returns"]
                summary["sell_stats"]["by_reason"][reason] = {
                    "count": stat["count"],
                    "win_rate": round(len([x for x in r if x > 0]) / len(r) * 100, 1) if r else 0,
                    "avg_return": round(np.mean(r), 2) if r else 0,
                    "avg_hold_days": round(np.mean(stat["hold_days"]), 1),
                }

    # 按持有期统计 (固定持有)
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
                # 优先使用卖出收益，否则用 10日 收益
                ret_val = t.get("return_pct")
                if ret_val is None:
                    ret_val = t.get("ret_10d")
                if ret_val is not None:
                    type_stats[st]["returns"].append(ret_val)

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
    sell_stats = summary.get("sell_stats", {})

    print("\n" + "=" * 70)
    print("  回测汇总报告")
    print("=" * 70)
    print(f"  总信号数: {summary.get('total_signals', 0)}")

    print(f"\n  按等级分布:")
    for grade in ["S", "A", "B", "C"]:
        count = summary.get("by_grade", {}).get(grade, 0)
        print(f"    {grade}级: {count} 个")

    # --- 卖出策略统计 ---
    if sell_stats:
        print(f"\n  【卖出策略统计】")
        print(f"    完成交易: {sell_stats.get('completed', 0)} 笔")
        print(f"    胜率: {sell_stats.get('win_rate', 0)}%")
        print(f"    均收益: {sell_stats.get('avg_return', 0)}%")
        print(f"    均盈利: {sell_stats.get('avg_win', 0)}%  "
              f"均亏损: {sell_stats.get('avg_loss', 0)}%")
        print(f"    盈亏比: {sell_stats.get('profit_factor', 0)}")
        print(f"    最佳: {sell_stats.get('max_return', 0)}%  "
              f"最差: {sell_stats.get('min_return', 0)}%")
        print(f"    均持仓: {sell_stats.get('avg_hold_days', 0)} 天")
        print(f"    持仓期均最大盈利: {sell_stats.get('max_return_avg', 0)}%")
        print(f"    持仓期均最大回撤: {sell_stats.get('max_drawdown_avg', 0)}%")

        by_reason = sell_stats.get("by_reason", {})
        if by_reason:
            print(f"\n    按卖出原因:")
            for reason, s in sorted(by_reason.items(), key=lambda x: x[1]["count"], reverse=True):
                print(f"      {reason}: {s['count']}笔 "
                      f"胜率{s['win_rate']}% "
                      f"均收益{s['avg_return']}% "
                      f"均持{s['avg_hold_days']}天")

    print(f"\n  【固定持有期表现(对比参考)】")
    for hold_label, stats in summary.get("by_hold", {}).items():
        print(f"    {hold_label}: "
              f"信号{stats['count']}个 "
              f"胜率{stats['win_rate']}% "
              f"均收益{stats['avg_return']}% "
              f"盈亏比{stats['profit_factor']} "
              f"最佳{stats.get('max_return', 0)}% "
              f"最差{stats.get('min_return', 0)}%")

    print(f"\n  按信号类型表现:")
    for stype, stats in summary.get("by_type", {}).items():
        print(f"    {stype}: 信号{stats['count']}个 "
              f"胜率{stats['win_rate_10d']}% "
              f"均收益{stats['avg_return_10d']}%")

    # ---- 具体股票排行 ----
    if trades:
        # 优先按卖出收益排，否则按10日收益
        def _sort_key(t):
            ret = t.get("return_pct")
            if ret is not None:
                return ret
            return t.get("ret_10d", 0)

        ranked = [t for t in trades if t.get("return_pct") is not None or t.get("ret_10d") is not None]
        ranked.sort(key=_sort_key, reverse=True)

        print(f"\n  TOP {min(top_n, len(ranked))} 涨幅榜:")
        print(f"  {'─' * 80}")
        has_sell = any(t.get("sell_reason") for t in ranked)
        if has_sell:
            print(f"  {'代码':<8s} {'名称':<8s} {'信号日':<12s} {'类型':<8s} {'分':>3s} {'收益':>7s} {'持仓':>4s} {'卖出原因':<14s}")
            for t in ranked[:top_n]:
                name = t.get("name", "")
                sell_r = t.get("sell_reason", "")[:14]
                hold_d = t.get("hold_days", "?")
                ret_v = t.get("return_pct") or t.get("ret_10d") or 0
                print(f"  {t['code']:<8s} {name:<8s} {t['signal_date']:<12s} "
                      f"{t.get('signal_types',''):<8s} {t.get('score',0):>3d} {ret_v:>6.2f}% "
                      f"{str(hold_d):>4s} {sell_r:<14s}")
        else:
            print(f"  {'代码':<8s} {'名称':<10s} {'信号日':<12s} {'类型':<10s} {'分':>3s} {'收益':>8s}")
            print(f"  {'─' * 66}")
            for t in ranked[:top_n]:
                name = t.get("name", "")
                ret_v = t.get("ret_10d") or 0
                print(f"  {t['code']:<8s} {name:<10s} {t['signal_date']:<12s} "
                      f"{t.get('signal_types',''):<10s} {t.get('score',0):>3d} {ret_v:>7.2f}%")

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
    sell_stats = summary.get("sell_stats", {})
    has_sell = bool(sell_stats)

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

    # --- 卖出策略统计 ---
    if sell_stats:
        lines.append(sep)
        lines.append("【卖出策略统计】")
        lines.append(f"  完成交易: {sell_stats.get('completed', 0)} 笔")
        lines.append(f"  胜率: {sell_stats.get('win_rate', 0)}%")
        lines.append(f"  均收益: {sell_stats.get('avg_return', 0)}%")
        lines.append(f"  均盈利: {sell_stats.get('avg_win', 0)}%  均亏损: {sell_stats.get('avg_loss', 0)}%")
        lines.append(f"  盈亏比: {sell_stats.get('profit_factor', 0)}")
        lines.append(f"  最佳: {sell_stats.get('max_return', 0)}%  最差: {sell_stats.get('min_return', 0)}%")
        lines.append(f"  均持仓: {sell_stats.get('avg_hold_days', 0)} 天")
        lines.append(f"  持仓均最大盈利: {sell_stats.get('max_return_avg', 0)}%")
        lines.append(f"  持仓均最大回撤: {sell_stats.get('max_drawdown_avg', 0)}%")
        lines.append("")

        by_reason = sell_stats.get("by_reason", {})
        if by_reason:
            lines.append("  按卖出原因:")
            for reason, s in sorted(by_reason.items(), key=lambda x: x[1]["count"], reverse=True):
                lines.append(f"    {reason}: {s['count']}笔 胜率{s['win_rate']}% "
                           f"均收益{s['avg_return']}% 均持{s['avg_hold_days']}天")
            lines.append("")

    # 持有期表现
    lines.append("【固定持有期表现(对比参考)】")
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
    lines.append("【按信号类型表现】")
    for stype, stats in summary.get("by_type", {}).items():
        lines.append(f"  {stype}: 信号{stats['count']}个 | "
                     f"胜率{stats['win_rate_10d']}% | "
                     f"均收益{stats['avg_return_10d']}%")
    lines.append("")

    # 全部股票排名
    if trades:
        def _sort_key(t):
            ret = t.get("return_pct")
            if ret is not None:
                return ret
            return t.get("ret_10d", 0)

        ranked = [t for t in trades if t.get("return_pct") is not None or t.get("ret_10d") is not None]
        ranked.sort(key=_sort_key, reverse=True)

        lines.append(sep)
        lines.append(f"  全部信号明细（按收益排序，共{len(ranked)}条）")
        lines.append(sep)

        if has_sell:
            lines.append(f"{'排名':<6s} {'代码':<8s} {'名称':<10s} {'信号日':<12s} {'买入日':<12s} {'卖出日':<12s} {'类型':<10s} {'评分':<6s} {'等级':<6s} {'收益':<8s} {'持仓':<6s} {'最大盈利':<10s} {'最大回撤':<10s} {'卖出原因':<14s}")
            lines.append("-" * 130)
            for i, t in enumerate(ranked, 1):
                name = t.get("name", "")
                lines.append(
                    f"{i:<6d} "
                    f"{t.get('code',''):<8s} "
                    f"{name:<10s} "
                    f"{t.get('signal_date',''):<12s} "
                    f"{t.get('buy_date',''):<12s} "
                    f"{t.get('sell_date',''):<12s} "
                    f"{t.get('signal_types',''):<10s} "
                    f"{t.get('score',0):<6d} "
                    f"{t.get('grade',''):<6s} "
                    f"{_fmt(t.get('return_pct')):<8s} "
                    f"{str(t.get('hold_days','?')):<6s} "
                    f"{_fmt(t.get('max_return_pct')):<10s} "
                    f"{_fmt(t.get('max_drawdown_pct')):<10s} "
                    f"{t.get('sell_reason','')[:14]:<14s}"
                )
        else:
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
