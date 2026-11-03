"""
MoneySelect — 口袋支点选股系统 主入口
=======================================
用法:
  # 单日选股
  python -m moneypacket.main scan

  # 自定义股票池扫描
  python -m moneypacket.main scan --pool hot

  # 指定日期扫描
  python -m moneypacket.main scan --date 2026-05-30

  # 自定义股票扫描
  python -m moneypacket.main scan --custom 600519,000858,300308,688017

  # 回测
  python -m moneypacket.main backtest --start 2026-01-01 --end 2026-05-30

  # 回测（自定义股票池）
  python -m moneypacket.main backtest --pool hot --start 2026-01-01 --end 2026-05-30
"""

import argparse
import sys
import os
from datetime import date, datetime

# 将父目录加入 path，支持直接 python main.py 运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from moneypacket.config import MoneySelectConfig, DEFAULT_CONFIG
from moneypacket.data_layer import (
    build_stock_pool,
    fetch_klines_batch,
    tencent_quote_batch,
    normalize_code,
    compute_market_context,
)
from moneypacket.engine import detect_signal
from moneypacket.scorer import calculate_score, get_grade
from moneypacket.reporter import output_results, generate_description
from moneypacket.backtest import (
    run_backtest, print_backtest_summary, export_backtest_csv,
    export_backtest_report,
)
from moneypacket.database import TradeDB
from moneypacket.sell import simulate_sell


def _find_next_trade_date(all_klines: dict, signal_date: str) -> str:
    """在K线数据中找到 signal_date 之后的第一个交易日"""
    for df in all_klines.values():
        if "date" not in df.columns:
            continue
        dates = df["date"].astype(str).str[:10]
        future = dates[dates > signal_date]
        if len(future) > 0:
            return future.iloc[0]
    return ""


def cmd_scan(args):
    """执行单日选股扫描"""
    scan_date = args.date or date.today().strftime("%Y-%m-%d")
    # 当用户指定 --custom 且未指定 --pool 时，自动切换到 custom 模式
    if args.custom and not args.pool:
        pool_type = "custom"
    else:
        pool_type = args.pool or DEFAULT_CONFIG.stock_pool
    config = MoneySelectConfig(
        stock_pool=pool_type,
        custom_stocks=args.custom.split(",") if args.custom else [],
        min_score=args.min_score,
        output_format=args.output or DEFAULT_CONFIG.output_format,
    )

    print("=" * 60)
    print(f"  MoneySelect 口袋支点选股 — {scan_date}")
    print("=" * 60)

    # Step 1: 构建股票池
    print("\n[1/5] 构建股票池...")
    custom_list = args.custom.split(",") if args.custom else None
    stock_codes = build_stock_pool(config.stock_pool, custom_list)

    if not stock_codes:
        print("[ERROR] 股票池为空，请检查网络或配置")
        return

    # 打开数据库
    db_path = args.db or config.position_db_path
    os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)
    db = TradeDB(db_path)

    # Step 2: 批量拉取K线数据
    from datetime import date as date_type
    today_str = date_type.today().strftime("%Y-%m-%d")
    is_historical = (scan_date != today_str)
    fetch_offset = 250 if is_historical else 120

    print(f"\n[2/5] 批量拉取K线数据 ({len(stock_codes)} 只)...")
    all_klines = fetch_klines_batch(stock_codes, offset=fetch_offset, sleep_ms=30)
    print(f"  成功获取 {len(all_klines)} 只股票的K线数据")

    # Step 2.5: 市场情绪预判
    market_ctx = {}
    skip_market = getattr(args, "no_market_filter", False)
    if config.use_market_filter or config.use_relative_strength:
        market_ctx = compute_market_context(all_klines, scan_date)
        print(f"  市场广度: {market_ctx['up_ratio']*100:.0f}%上涨 "
              f"({market_ctx['up_count']}涨/{market_ctx['down_count']}跌) "
              f"| 池均20日收益: {market_ctx['pool_avg_ret_20d']}%")
        if not skip_market and config.use_market_filter and not market_ctx.get("is_healthy", True):
            print(f"  ⚠ 市场弱势（上涨占比{market_ctx['up_ratio']*100:.0f}%<"
                  f"{config.market_min_up_ratio*100:.0f}%），跳过选股")
            print(f"  提示: 使用 --no-market-filter 可跳过市场过滤")
            db.close()
            return []

    # Step 3: 检查已有持仓是否需要卖出
    print(f"\n[3/5] 检查持仓状态...")
    open_positions = db.get_open_positions()
    sold_list = []
    held_codes = set()
    if open_positions:
        print(f"  当前持仓: {len(open_positions)} 只")
        for pos in open_positions:
            code = pos["code"]
            held_codes.add(code)
            held_codes.add(normalize_code(code))
            if code in all_klines:
                full_df = all_klines[code]
                sell_result = simulate_sell(full_df, pos["signal_date"], pos["buy_price"], config)
                if sell_result:
                    pos["sell_result"] = sell_result
                    pos["_sold"] = True
                    sold_list.append(pos)
                    db.mark_sold(pos["id"], sell_result)
                else:
                    pos["_sold"] = False
            else:
                pos["_sold"] = False
        if sold_list:
            print(f"  触发卖出: {len(sold_list)} 只")
    else:
        print(f"  暂无持仓记录")

    # Step 4: 逐只检测信号
    print(f"\n[4/5] 执行口袋支点信号检测...")
    signals = []
    for i, (code, df) in enumerate(all_klines.items()):
        if "date" in df.columns:
            date_col = df["date"].astype(str).str[:10]
            df = df[date_col <= scan_date].copy()
        if len(df) < config.min_klines:
            continue

        result = detect_signal(df, config)
        if result is None:
            continue
        score = calculate_score(result, config, market_ctx)
        if score < config.min_score:
            continue
        result["code"] = code
        result["score"] = score
        result["grade"] = get_grade(score)
        result["description"] = generate_description(result)
        result["chg_20d"] = result.get("trend", {}).get("chg_20d", 0)
        result["vol_ratio"] = result.get("fund", {}).get("vol_ratio", 0)
        result.pop("_df", None)
        signals.append(result)

        if (i + 1) % 200 == 0:
            print(f"  检测进度: {i + 1}/{len(all_klines)} | 已发现信号: {len(signals)}")

    # Step 5: 获取股票名称 + 保存持仓 + 输出
    print(f"\n[5/5] 获取股票名称并更新持仓...")
    if signals:
        signal_codes = [s["code"] for s in signals]
        quotes = tencent_quote_batch(signal_codes)
        for s in signals:
            code = s["code"]
            if code in quotes:
                s["name"] = quotes[code].get("name", "")

    signals.sort(key=lambda s: s["score"], reverse=True)

    # 保存新信号到持仓表（跳过已持仓的股票）
    buy_date = _find_next_trade_date(all_klines, scan_date)
    new_positions = 0
    for s in signals:
        code = s["code"]
        if normalize_code(code) in held_codes or code in held_codes:
            continue
        db.open_position({
            "code": code,
            "name": s.get("name", ""),
            "signal_date": scan_date,
            "signal_types": s.get("signal_types", ""),
            "score": s["score"],
            "grade": s.get("grade", ""),
            "buy_date": buy_date or scan_date,
            "buy_price": s.get("close", 0),
        })
        held_codes.add(code)
        held_codes.add(normalize_code(code))
        new_positions += 1

    # 输出
    output_results(signals, scan_date, len(all_klines), config)

    # 持仓状态汇总
    print()
    print("-" * 60)
    print(f"  持仓状态汇总")
    print(f"    本次新开仓: {new_positions} 只")
    pos_summary = db.get_position_summary()
    print(f"    历史总交易: {pos_summary.get('total', 0)} 笔")
    print(f"    当前持仓: {pos_summary.get('held', 0)} 只")
    print(f"    已平仓: {pos_summary.get('closed', 0)} 笔")
    if pos_summary.get('closed', 0) > 0:
        print(f"    平仓均收益: {pos_summary.get('avg_return', 0)}%")
        print(f"    平仓胜率: {pos_summary.get('win_rate', 0)}%")

    # 显示当前持仓明细
    open_positions = db.get_open_positions()
    if open_positions:
        print(f"\n  >>> 当前持仓明细:")
        for pos in open_positions:
            print(f"    {pos['code']} {pos['name']:<8s} "
                  f"信号日:{pos['signal_date']} "
                  f"买入日:{pos['buy_date']} "
                  f"买入价:{pos['buy_price']:.2f} "
                  f"评分:{pos['score']} "
                  f"等级:{pos['grade']}")

    # 显示本次卖出的
    if sold_list:
        print(f"\n  >>> 本次触发卖出:")
        for pos in sold_list:
            sr = pos.get("sell_result", {})
            print(f"    {pos['code']} {pos['name']:<8s} "
                  f"买入日:{pos['buy_date']} "
                  f"卖出日:{sr.get('sell_date','?'):<10s} "
                  f"收益:{sr.get('return_pct',0):+.2f}% "
                  f"原因:{sr.get('sell_reason','')}")

    db.close()
    return signals


def cmd_backtest(args):
    """执行回测"""
    start_date = args.start
    end_date = args.end or date.today().strftime("%Y-%m-%d")
    hold_days = [int(d) for d in args.hold.split(",")] if args.hold else [5, 10, 20]

    # 当用户指定 --custom 且未指定 --pool 时，自动切换到 custom 模式
    # 否则使用 config 默认值（目前是 "all"）
    if args.custom and not args.pool:
        pool_type = "custom"
    else:
        pool_type = args.pool or DEFAULT_CONFIG.stock_pool

    config = MoneySelectConfig(
        stock_pool=pool_type,
        custom_stocks=args.custom.split(",") if args.custom else [],
        min_score=args.min_score,
    )

    # 构建股票池
    print("[0] 构建回测股票池...")
    custom_list = args.custom.split(",") if args.custom else None
    stock_codes = build_stock_pool(config.stock_pool, custom_list)

    if not stock_codes:
        print("[ERROR] 股票池为空")
        return

    # 执行回测
    result = run_backtest(
        stock_codes=stock_codes,
        start_date=start_date,
        end_date=end_date,
        hold_days=hold_days,
        config=config,
        no_market_filter=getattr(args, "no_market_filter", False),
    )

    # 获取股票名称（用于输出展示）
    trades = result.get("trades", [])
    if trades:
        codes = list(set(t.get("code", "") for t in trades if t.get("code")))
        print(f"\n获取股票名称 ({len(codes)} 只)...")
        quotes = tencent_quote_batch(codes)
        for t in trades:
            code = t.get("code", "")
            if code in quotes:
                t["name"] = quotes[code].get("name", "")

    # 打印汇总
    print_backtest_summary(result)

    # 导出 CSV
    csv_path = export_backtest_csv(result)
    if csv_path:
        print(f"\n回测交易记录已保存: {csv_path}")

    # 导出完整报告 txt
    report_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "output", "backtest",
        f"report_{start_date}_{end_date}.txt",
    )
    report_path = export_backtest_report(
        result, report_path, start_date, end_date,
    )
    print(f"回测完整报告已保存: {report_path}")

    return result


def main():
    parser = argparse.ArgumentParser(
        description="MoneySelect — 口袋支点选股系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py scan                        # 默认扫描(沪深300+中证500)
  python main.py scan --pool hot             # 扫描当日强势股
  python main.py scan --custom 600519,000858 # 自定义股票
  python main.py backtest --start 2026-01-01 # 回测
        """,
    )
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # ---- scan 子命令 ----
    scan_parser = subparsers.add_parser("scan", help="单日选股扫描")
    scan_parser.add_argument("--date", type=str, default=None,
                             help="扫描日期 YYYY-MM-DD (默认今天)")
    scan_parser.add_argument("--pool", type=str, default=None,
                             choices=["all", "hot", "hs300", "zz500", "hs300+zz500", "industry", "custom"],
                             help="股票池类型 (默认: hs300+zz500)")
    scan_parser.add_argument("--custom", type=str, default=None,
                             help="自定义股票列表, 逗号分隔 (如: 600519,000858)")
    scan_parser.add_argument("--min-score", type=int, default=40,
                             help="最低输出分数 (默认: 40)")
    scan_parser.add_argument("--output", type=str, default=None,
                             choices=["console", "csv", "both"],
                             help="输出方式 (默认: both)")
    scan_parser.add_argument("--db", type=str, default=None,
                             help="数据库路径 (默认: output/positions.db)")
    scan_parser.add_argument("--no-market-filter", action="store_true", default=False,
                             help="跳过市场情绪过滤")
    scan_parser.set_defaults(func=cmd_scan)

    # ---- backtest 子命令 ----
    bt_parser = subparsers.add_parser("backtest", help="历史回测")
    bt_parser.add_argument("--start", type=str, required=True,
                           help="回测起始日期 YYYY-MM-DD")
    bt_parser.add_argument("--end", type=str, default=None,
                           help="回测结束日期 YYYY-MM-DD (默认今天)")
    bt_parser.add_argument("--pool", type=str, default=None,
                           choices=["all", "hot", "hs300", "zz500", "hs300+zz500", "industry", "custom"],
                           help="股票池类型 (默认: hs300+zz500)")
    bt_parser.add_argument("--custom", type=str, default=None,
                           help="自定义股票列表, 逗号分隔")
    bt_parser.add_argument("--hold", type=str, default="5,10,20",
                           help="持有天数, 逗号分隔 (默认: 5,10,20)")
    bt_parser.add_argument("--min-score", type=int, default=40,
                           help="最低分数阈值 (默认: 40)")
    bt_parser.add_argument("--no-market-filter", action="store_true", default=False,
                           help="跳过市场情绪过滤")
    bt_parser.set_defaults(func=cmd_backtest)

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        return

    args.func(args)


if __name__ == "__main__":
    main()
