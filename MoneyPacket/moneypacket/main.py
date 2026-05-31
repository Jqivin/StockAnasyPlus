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
)
from moneypacket.engine import detect_signal
from moneypacket.scorer import calculate_score, get_grade
from moneypacket.reporter import output_results, generate_description
from moneypacket.backtest import (
    run_backtest, print_backtest_summary, export_backtest_csv,
    export_backtest_report,
)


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
    print("\n[1/4] 构建股票池...")
    custom_list = args.custom.split(",") if args.custom else None
    stock_codes = build_stock_pool(config.stock_pool, custom_list)

    if not stock_codes:
        print("[ERROR] 股票池为空，请检查网络或配置")
        return

    # Step 2: 批量拉取K线数据
    # 如果是历史日期扫描，需要拉取更多数据以确保覆盖
    from datetime import date as date_type
    today_str = date_type.today().strftime("%Y-%m-%d")
    is_historical = (scan_date != today_str)
    fetch_offset = 250 if is_historical else 120

    print(f"\n[2/4] 批量拉取K线数据 ({len(stock_codes)} 只)...")
    all_klines = fetch_klines_batch(stock_codes, offset=fetch_offset, sleep_ms=30)
    print(f"  成功获取 {len(all_klines)} 只股票的K线数据")

    # Step 3: 逐只检测信号
    # 对于历史扫描，需要截断数据到 scan_date（防未来函数的关键）
    print(f"\n[3/4] 执行口袋支点信号检测...")
    signals = []
    for i, (code, df) in enumerate(all_klines.items()):
        # 过滤到扫描日期（仅保留 <= scan_date 的数据）
        # date 列格式如 "2026-05-07 15:00"，需要只比较日期前缀
        if "date" in df.columns:
            date_col = df["date"].astype(str).str[:10]
            df = df[date_col <= scan_date].copy()
        if len(df) < config.min_klines:
            continue

        result = detect_signal(df, config)
        if result is None:
            continue
        score = calculate_score(result, config)
        if score < config.min_score:
            continue
        result["code"] = code
        result["score"] = score
        result["grade"] = get_grade(score)
        result["description"] = generate_description(result)
        result["chg_20d"] = result.get("trend", {}).get("chg_20d", 0)
        result["vol_ratio"] = result.get("fund", {}).get("vol_ratio", 0)
        # 清理内部数据，不输出
        result.pop("_df", None)
        signals.append(result)

        if (i + 1) % 200 == 0:
            print(f"  检测进度: {i + 1}/{len(all_klines)} | 已发现信号: {len(signals)}")

    # Step 4: 获取股票名称 + 按评分排序
    print(f"\n[4/4] 获取股票名称并排序...")
    if signals:
        signal_codes = [s["code"] for s in signals]
        quotes = tencent_quote_batch(signal_codes)
        for s in signals:
            code = s["code"]
            if code in quotes:
                s["name"] = quotes[code].get("name", "")

    signals.sort(key=lambda s: s["score"], reverse=True)

    # 输出
    output_results(signals, scan_date, len(all_klines), config)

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
    bt_parser.set_defaults(func=cmd_backtest)

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        return

    args.func(args)


if __name__ == "__main__":
    main()
