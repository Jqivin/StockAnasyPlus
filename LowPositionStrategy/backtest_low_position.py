"""低位反转策略回测命令行入口。

示例：
    python backtest_low_position.py --data 000547_hangtian_data.csv --save
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from backtest.low_position import run_low_position_backtest
from config import ROOT, STRATEGIES

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="低位反转策略回测")
    parser.add_argument("--data", nargs="+", required=True, help="一个或多个CSV行情文件")
    parser.add_argument("--capital", type=float, default=100000, help="初始资金")
    parser.add_argument("--lookback", type=int, default=60, help="低位观察窗口，默认60个交易日")
    parser.add_argument("--position-threshold", type=float, default=0.45, help="价格位于窗口高低点区间的最大位置")
    parser.add_argument("--min-volume-ratio", type=float, default=1.05, help="相对20日均量的最小倍数")
    parser.add_argument("--stop-loss", type=float, default=0.08, help="止损比例")
    parser.add_argument("--take-profit", type=float, default=0.16, help="止盈比例")
    parser.add_argument("--max-hold-days", type=int, default=20, help="最长持有交易日")
    parser.add_argument("--strategy", choices=STRATEGIES, default="legacy")
    parser.add_argument("--min-amount", type=float, default=0, help="新策略20日平均成交额下限")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "backtest_results")
    parser.add_argument("--save", action="store_true", help="保存交易记录、权益曲线和信号")
    args = parser.parse_args()

    out_dir = args.output_dir
    if args.save:
        out_dir.mkdir(parents=True, exist_ok=True)

    for filename in args.data:
        path = Path(filename)
        df = pd.read_csv(path, parse_dates=["日期"])
        result = run_low_position_backtest(
            df,
            initial_capital=args.capital,
            lookback=args.lookback,
            position_threshold=args.position_threshold,
            min_volume_ratio=args.min_volume_ratio,
            stop_loss=args.stop_loss,
            take_profit=args.take_profit,
            max_hold_days=args.max_hold_days,
            strategy=args.strategy,
            min_amount=args.min_amount,
        )
        print(f"\n{path.name}: {df['日期'].min().date()} 至 {df['日期'].max().date()} ({len(df)}条)")
        print(f"信号数: {int(result['signals']['LP_SIGNAL'].sum())}")
        print(f"收益率: {result['total_return']*100:.2f}% | 年化: {result['annual_return']*100:.2f}%")
        print(f"夏普: {result['sharpe_ratio']:.2f} | 最大回撤: {result['max_drawdown']*100:.2f}%")
        print(f"交易次数: {result['total_trades']} | 胜率: {result['win_rate']*100:.2f}% | 盈亏比: {result['profit_factor']:.2f}")
        if not result["trades"].empty:
            print(result["trades"][["entry_date", "exit_date", "return", "reason"]].to_string(index=False))
        print(f"胜率Wilson 95%下限: {result['win_rate_lower95']*100:.2f}% | 期末未平仓股数: {result['open_shares']}")
        if result["total_trades"] < 30:
            print("提示: 交易样本少于30笔，胜率估计不稳定，请扩大独立验证样本。")
        if args.save:
            stem = path.stem
            result["trades"].to_csv(out_dir / f"{stem}_low_position_trades.csv", index=False, encoding="utf-8-sig")
            result["equity_curve"].to_csv(out_dir / f"{stem}_low_position_equity.csv", index=False, encoding="utf-8-sig")
            result["signals"].to_csv(out_dir / f"{stem}_low_position_signals.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()

