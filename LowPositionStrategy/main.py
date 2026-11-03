"""低位选股命令行：scan / download / compare。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from config import ROOT, STRATEGIES, ScanConfig
from data import MarketData, completed_date, local_now, symbol_for
from scanner import market_allowed_map, scan_pool
from backtest.low_position import run_low_position_backtest
from fundamental_data import FundamentalData
from fundamentals import MODES, SCAN_MODES, FundamentalConfig, build_panels, row_on
from profiles import DEFAULT_PROFILE, PROFILES
from win_rate_study import compare_win_rate


def parser():
    p = argparse.ArgumentParser(description="低位股扫描与候选策略验证（收盘日线）")
    sub = p.add_subparsers(dest="command", required=True)
    for command in ("scan", "download", "compare"):
        q = sub.add_parser(command)
        q.add_argument("--profile", choices=list(PROFILES), default=DEFAULT_PROFILE,
                       help="规则方案；默认胜率优先版。original为原技术版，strict为第二版严格基本面")
        q.add_argument("--pool", choices=["mainboard", "all"], default="mainboard", help="主板或沪深A股")
        group = q.add_mutually_exclusive_group()
        group.add_argument("--custom", help="自定义股票，逗号分隔")
        group.add_argument("--pool-file", type=Path, help="带code/name列的CSV")
        q.add_argument("--date", help="结束日期，默认最近已完成日线")
        q.add_argument("--workers", type=int, default=4, choices=range(1, 9))
        q.add_argument("--limit", type=int, help="仅扫描股票池前N只，用于试运行")
        q.add_argument("--cache-dir", type=Path, default=ROOT / "output" / "cache")
        q.add_argument("--output-dir", type=Path, default=ROOT / "output")
        cache = q.add_mutually_exclusive_group()
        cache.add_argument("--offline", action="store_true", help="只读有覆盖区间的缓存")
        cache.add_argument("--refresh", action="store_true", help="强制重新获取")
        q.add_argument("--lookback", type=int)
        q.add_argument("--position-threshold", type=float)
        q.add_argument("--min-volume-ratio", type=float)
        q.add_argument("--min-amount", type=float, help="20日平均成交额下限，元，默认5000万元")
        q.add_argument("--max-atr-ratio", type=float)
        q.add_argument("--min-score", type=float)
        q.add_argument("--no-market-filter", action="store_true")
        q.add_argument("--fundamentals", choices=SCAN_MODES,
                       help="胜率版默认advisory：基本面仅评分，缺失不阻止技术信号；严格筛选可显式指定")
        q.add_argument("--industry-quantile", type=float, default=.40)
        q.add_argument("--history-quantile", type=float, default=.40)
        q.add_argument("--min-peers", type=int, default=5, help="同日同行同估值指标的最少样本数，含自身")
        q.add_argument("--min-valuation-history", type=int, default=252)
        q.add_argument("--require-history-valuation", action="store_true", help="同时强制要求自身历史估值分位，默认只展示")
        q.add_argument("--min-roe", type=float, default=.08, help="两年年报ROE下限，0.08=8%%")
        if command != "download":
            q.add_argument("--strategy", choices=STRATEGIES)
            q.add_argument("--stop-loss", type=float)
            q.add_argument("--take-profit", type=float)
            q.add_argument("--max-hold-days", type=int)
            q.add_argument("--max-entry-gap", type=float, help="下一交易日开盘跳空绝对值上限，0表示关闭")
            q.add_argument("--exit-on-recovery", action=argparse.BooleanOptionalAction, default=None,
                           help="收盘修复MA5后下一交易日开盘退出，适用于mean_reversion")
        if command == "scan":
            q.add_argument("--top", type=int, default=30, help="控制台最多显示数量，CSV保存全部")
            q.add_argument("--no-report", action="store_true", help="不生成 HTML 收盘报告")
        else:
            q.add_argument("--start", required=True, help="起始日期YYYY-MM-DD")
        if command == "compare":
            q.add_argument("--compare-mode", choices=["win_rate", "fundamentals", "strategies"], default="win_rate",
                           help="默认固定五方案，仅按训练段选择；也可比较基本面或技术策略")
            q.add_argument("--split-date", required=True, help="验证集开始日期；各段独立从空仓开始")
            q.add_argument("--commission", type=float, default=.0003)
            q.add_argument("--stamp-tax", type=float, default=.0005)
            q.add_argument("--slippage", type=float, default=.001)
    r = sub.add_parser("report", help="用已有扫描结果重新生成 HTML 报告")
    r.add_argument("--scan-dir", type=Path, required=True, help="scan 输出目录（含 watchlist.csv/summary.json）")
    r.add_argument("--cache-dir", type=Path, default=ROOT / "output" / "cache")
    r.add_argument("--date", help="报告日期，默认取 summary.json 的市场日期")
    r.add_argument("--refresh", action="store_true", help="强制刷新估值快照与板块资金流")
    return p


def download_pool(provider, stocks, start, end, workers):
    frames, errors = {}, []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(provider.history, symbol_for(s["code"]), start, end): s for s in stocks}
        for i, future in enumerate(as_completed(futures), 1):
            stock = futures[future]
            try:
                frame = future.result()
                name = frame.attrs.get("name") or stock["name"]
                if not name or any(x in name.upper() for x in ("ST", "退", "PT")):
                    raise ValueError("证券名称缺失或风险警示/退市股票")
                frames[stock["code"]] = frame
            except Exception as exc:
                errors.append({"code": stock["code"], "reason": str(exc)})
            if i % 50 == 0 or i == len(stocks):
                print(f"下载 {i}/{len(stocks)}，成功 {len(frames)}，失败 {len(errors)}")
    return frames, errors


def compare(frames, benchmark, args, config, out, panels=None, coverage_matched=False):
    panels = panels or {}
    close = benchmark.set_index("日期")["收盘"].sort_index()
    allowed_map = market_allowed_map(benchmark, config.market_mode)
    rows, trade_frames = [], []
    intervals = [("train", args.start, (pd.Timestamp(args.split_date) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")),
                 ("validation", args.split_date, args.date)]
    arms = ([(config.strategy, mode) for mode in MODES] if args.compare_mode == "fundamentals"
            else [(strategy, config.fundamentals) for strategy in STRATEGIES])
    for strategy, mode in arms:
        for segment, start, end in intervals:
            results = []
            eligible_signals, rejected_signals, financial_days, valuation_days, quality_days, total_days = 0, 0, 0, 0, 0, 0
            for code, frame in sorted(frames.items()):
                bars = frame[frame["日期"] <= pd.Timestamp(end)]
                panel = panels.get(code)
                entry_map = None
                if mode not in ("off", "advisory"):
                    entry_map = {}
                    if panel is not None:
                        allowed = panel["value_allowed"] if mode == "value" else panel["quality_allowed"]
                        if mode == "value_quality":
                            allowed = panel["value_allowed"] & panel["quality_allowed"]
                        entry_map = dict(zip(panel["date"].dt.strftime("%Y-%m-%d"), allowed.astype(bool)))
                if coverage_matched:
                    if panel is None:
                        entry_map = {}
                    else:
                        common = panel["financial_data_ok"] & panel["value_data_ok"] & panel["quality_data_ok"]
                        if mode != "off":
                            common &= panel["value_allowed"] if mode == "value" else panel["quality_allowed"]
                            if mode == "value_quality":
                                common &= panel["value_allowed"]
                        entry_map = dict(zip(panel["date"].dt.strftime("%Y-%m-%d"), common.astype(bool)))
                result = run_low_position_backtest(
                    bars, strategy=strategy, lookback=config.lookback,
                    position_threshold=config.position_threshold, min_volume_ratio=config.min_volume_ratio,
                    min_amount=config.min_amount, max_atr_ratio=config.max_atr_ratio,
                    min_score=config.min_score, stop_loss=args.stop_loss, take_profit=args.take_profit,
                    max_hold_days=args.max_hold_days, trade_start=start, trade_end=end,
                    market_allowed=allowed_map if config.market_filter else None,
                    commission=args.commission, stamp_tax=args.stamp_tax, slippage=args.slippage,
                    limit_pct=.20 if code.startswith(("300", "301", "688", "689")) else .10,
                    entry_allowed=entry_map,
                    max_entry_gap=getattr(args, "max_entry_gap", None),
                    exit_on_recovery=getattr(args, "exit_on_recovery", False),
                )
                results.append(result)
                signals = result["signals"]
                dates = signals["日期"].dt.strftime("%Y-%m-%d")
                signal_mask = signals["LP_SIGNAL"] & signals["日期"].between(pd.Timestamp(start), pd.Timestamp(end))
                if config.market_filter:
                    signal_mask &= dates.map(allowed_map).fillna(False).astype(bool)
                allowed_mask = dates.map(entry_map).fillna(False).astype(bool) if entry_map is not None else pd.Series(True, index=dates.index)
                eligible_signals += int((signal_mask & allowed_mask).sum())
                rejected_signals += int((signal_mask & ~allowed_mask).sum())
                window_dates = bars.loc[bars["日期"].between(pd.Timestamp(start), pd.Timestamp(end)), "日期"]
                total_days += len(window_dates)
                if panel is not None:
                    observed = panel[panel["date"].isin(window_dates)]
                    financial_days += int(observed["financial_data_ok"].sum())
                    valuation_days += int(observed["value_data_ok"].sum())
                    quality_days += int(observed["quality_data_ok"].sum())
                trades = result["trades"].assign(code=code, strategy=strategy, segment=segment, fundamentals=mode)
                if panel is not None and not trades.empty:
                    audit_columns = ["date", "report_date", "financial_available_date", "industry", "pe_ttm", "pb",
                                     "industry_percentile", "history_percentile", "peer_count", "financial_reason"]
                    trades = trades.merge(panel[audit_columns].rename(columns={"date": "signal_date"}), on="signal_date", how="left")
                trade_frames.append(trades)
            trades = pd.concat([r["trades"] for r in results], ignore_index=True)
            n = len(trades)
            wins = int((trades["pnl"] > 0).sum())
            rate = wins / n if n else float("nan")
            z = 1.96
            lower = ((rate + z*z/(2*n) - z*(rate*(1-rate)/n + z*z/(4*n*n))**.5) / (1+z*z/n)) if n else float("nan")
            gains = float(trades.loc[trades["pnl"] > 0, "pnl"].sum())
            losses = float(-trades.loc[trades["pnl"] < 0, "pnl"].sum())
            status = "样本不足" if n < 30 else "仍需跨时期检验"
            if mode not in ("off", "advisory") and ((mode in ("value", "value_quality") and valuation_days < .8 * total_days)
                                   or (mode in ("quality", "value_quality") and quality_days < .8 * total_days)):
                status = "财务覆盖不足，不能用于优劣结论"
            rows.append({"strategy": strategy, "fundamentals": mode, "coverage_matched": coverage_matched,
                         "segment": segment, "stocks": len(results),
                         "trades": n, "win_rate": rate, "win_rate_lower95": lower,
                         "profit_factor": gains/losses if losses else (float("inf") if gains else 0.),
                         "mean_stock_return": sum(r["total_return"] for r in results)/len(results),
                         "worst_stock_drawdown": min(r["max_drawdown"] for r in results),
                         "open_positions": sum(r["open_shares"] > 0 for r in results),
                         "eligible_signals": eligible_signals, "rejected_signals": rejected_signals,
                         "financial_coverage": financial_days / total_days if total_days else 0.,
                         "valuation_coverage": valuation_days / total_days if total_days else 0.,
                         "quality_coverage": quality_days / total_days if total_days else 0.,
                         "sample_status": status})
    table = pd.DataFrame(rows)
    prefix = "matched_" if coverage_matched else ""
    table.to_csv(out / f"{prefix}comparison.csv", index=False, encoding="utf-8-sig")
    pd.concat(trade_frames, ignore_index=True).to_csv(out / f"{prefix}comparison_trades.csv", index=False, encoding="utf-8-sig")
    print(table[["strategy", "fundamentals", "segment", "trades", "win_rate", "profit_factor", "mean_stock_return", "sample_status"]].to_string(index=False))
    print("mean_stock_return为各股票独立账户收益均值；worst_stock_drawdown为最差单股回撤，均非组合净值。")
    print("当前股票池存在幸存者偏差；验证区间不能反复用于调参。评分不是胜率。")
    print("基本面覆盖率和被过滤信号数见comparison.csv；同行仅来自本次成功取得数据的股票池。")
    if args.compare_mode == "fundamentals" and panels and not coverage_matched:
        print("\n补充对照：四组共同限制在财务数据完整的股票/日期，减少数据缺失造成的比较偏差。", flush=True)
        compare(frames, benchmark, args, config, out, panels, coverage_matched=True)
    return table


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    p = parser()
    args = p.parse_args(argv)
    if args.command == "report":
        from report import build_report

        try:
            path = build_report(args.scan_dir, args.cache_dir, args.date, args.refresh)
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"报告生成失败: {exc}", file=sys.stderr)
            return 2
        print(f"HTML 报告: {path}")
        return 0
    try:
        if args.command == "compare" and args.compare_mode == "win_rate":
            specific = ("strategy", "lookback", "position_threshold", "min_volume_ratio", "min_amount",
                        "max_atr_ratio", "min_score", "fundamentals", "stop_loss", "take_profit",
                        "max_hold_days", "max_entry_gap", "exit_on_recovery")
            if any(getattr(args, key, None) is not None for key in specific) or args.no_market_filter or args.profile != DEFAULT_PROFILE:
                raise ValueError("win_rate固定比较五组预设，不接受单组规则覆盖；自定义规则请用--compare-mode fundamentals或strategies")
        profile = PROFILES[args.profile]
        config = profile.scan_config(
            strategy=getattr(args, "strategy", None), lookback=args.lookback,
            position_threshold=args.position_threshold, min_volume_ratio=args.min_volume_ratio,
            min_amount=args.min_amount, max_atr_ratio=args.max_atr_ratio, min_score=args.min_score,
            market_filter=not args.no_market_filter,
            market_mode=getattr(profile, "market_mode", "base"),
            fundamentals="off" if args.command == "download" else args.fundamentals,
        )
        if args.command != "download":
            for key in ("stop_loss", "take_profit", "max_hold_days", "max_entry_gap"):
                if getattr(args, key) is None:
                    setattr(args, key, getattr(profile, key))
            if args.exit_on_recovery is None:
                args.exit_on_recovery = config.strategy == "mean_reversion"
            if args.max_entry_gap == 0:
                args.max_entry_gap = None
            if (not 0 < args.stop_loss < 1 or args.take_profit <= 0 or args.max_hold_days < 1
                    or (args.max_entry_gap is not None and not 0 < args.max_entry_gap < 1)):
                raise ValueError("止损、止盈、持有期或跳空参数无效")
            if args.exit_on_recovery and config.strategy != "mean_reversion":
                raise ValueError("exit-on-recovery仅适用于mean_reversion策略；更换策略时可用--no-exit-on-recovery关闭")
        financial_config = FundamentalConfig(industry_quantile=args.industry_quantile,
                                             history_quantile=args.history_quantile,
                                             min_peers=args.min_peers, min_history=args.min_valuation_history,
                                             min_roe=args.min_roe, require_history=args.require_history_valuation)
        end = pd.Timestamp(args.date or completed_date()).normalize()
        if end > pd.Timestamp(completed_date()):
            raise ValueError("结束日尚未完成收盘，请选择已完成交易日")
        args.date = end.strftime("%Y-%m-%d")
        if args.limit is not None and args.limit < 1:
            raise ValueError("limit必须为正整数")
        if args.command == "scan" and args.top < 1:
            raise ValueError("top必须为正整数")
        if args.command != "scan":
            if pd.Timestamp(args.start) >= end:
                raise ValueError("start必须早于结束日期")
            if args.command == "compare" and not pd.Timestamp(args.start) < pd.Timestamp(args.split_date) < end:
                raise ValueError("split-date必须严格位于start和结束日期之间")
            if args.command == "compare" and (not 0 < args.stop_loss < 1 or args.take_profit <= 0
                    or args.max_hold_days < 1 or args.commission < 0 or args.stamp_tax < 0
                    or not 0 <= args.slippage < 1):
                raise ValueError("止损、止盈、持有期或费用参数无效")
        start = ((end if args.command == "scan" else pd.Timestamp(args.start))
                 - pd.Timedelta(days=max(400, config.lookback * 3))).strftime("%Y-%m-%d")
        provider = MarketData(args.cache_dir, args.offline, args.refresh)
        stocks = provider.stock_pool(args.pool, args.custom.split(",") if args.custom else None, args.pool_file)
        if args.limit:
            stocks = stocks[:args.limit]
        if not stocks:
            raise ValueError("股票池为空")
        out = args.output_dir / f"{args.command}_{args.date}_{local_now():%H%M%S%f}"
        out.mkdir(parents=True, exist_ok=True)
        print(f"股票池 {len(stocks)} 只；请求截止 {args.date}；策略 {config.strategy}；基本面 {config.fundamentals}", flush=True)
        metadata = {"command": args.command, "requested_end": args.date, "fetch_start": start,
                    "config": asdict(config), "created_at": local_now().isoformat(),
                    "fundamental_config": asdict(financial_config),
                    "financial_timing": "max(NOTICE_DATE, UPDATE_DATE)的次日生效；无公告日期不使用",
                    "peer_scope": "本次成功取得行情和基本面数据的股票池，同日同行同指标比较，含自身",
                    "stocks": stocks, "arguments": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()}}
        (out / "run.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        panels, frames, price_errors, financial_errors = {}, None, [], []
        need_financial = (args.command != "download" and not (args.command == "compare" and args.compare_mode == "win_rate") and
                          (config.fundamentals != "off" or (args.command == "compare" and args.compare_mode == "fundamentals")))
        if need_financial:
            frames, price_errors = download_pool(provider, stocks, start, args.date, args.workers)
            pd.DataFrame(price_errors, columns=["code", "reason"]).to_csv(out / "errors.csv", index=False, encoding="utf-8-sig")
            if not frames:
                raise ValueError("所有股票行情下载失败，详见errors.csv")
            financial_provider = FundamentalData(args.cache_dir, args.offline, args.refresh)
            panels, financial_errors = build_panels(financial_provider, [s for s in stocks if s["code"] in frames],
                                                    start, args.date, financial_config, args.workers)
            pd.DataFrame(financial_errors, columns=["code", "status", "reason"]).to_csv(out / "financial_errors.csv", index=False, encoding="utf-8-sig")
            if panels and args.command == "compare":
                audit = pd.concat([f[f["date"].between(pd.Timestamp(args.start), end)] for f in panels.values()], ignore_index=True)
                audit.to_csv(out / "fundamentals.csv", index=False, encoding="utf-8-sig")
        if args.command == "scan":
            scanned_stocks = [s for s in stocks if frames is None or s["code"] in frames]
            result, issues, summary = scan_pool(provider, scanned_stocks, start, args.date, config, args.workers,
                                               fundamental_panels=panels, frames=frames)
            if profile.max_entries_per_day is not None and not result.empty:
                signal_rows = result[result["stage"] == "signal"].sort_values(
                    ["score", "position", "code"], ascending=[False, True, True]
                )
                keep = set(signal_rows.head(profile.max_entries_per_day).index)
                demoted = signal_rows.index.difference(keep)
                if len(demoted):
                    result.loc[demoted, "stage"] = "watch"
                    result.loc[demoted, "reason"] = result.loc[demoted, "reason"] + "；每日信号上限，降为观察"
                summary["signal_count"] = int((result["stage"] == "signal").sum())
                summary["watch_count"] = int((result["stage"] == "watch").sum())
            summary["max_entries_per_day"] = profile.max_entries_per_day
            if price_errors:
                issues = pd.concat([issues, pd.DataFrame(price_errors).assign(status="error")], ignore_index=True)
            summary.update(pool_count=len(stocks), error_count=summary["error_count"] + len(price_errors),
                           fundamental_mode=config.fundamentals, fundamental_loaded_count=len(panels),
                           fundamental_error_count=len(financial_errors), profile=args.profile,
                           fundamental_policy="仅评分，缺失不阻止技术信号" if config.fundamentals == "advisory" else "按指定模式过滤")
            if need_financial:
                audit = [row_on(f, summary["market"]["date"]) for f in panels.values()]
                audit_rows = [r.to_dict() for r in audit if r is not None]
                pd.DataFrame(audit_rows, columns=None if audit_rows else
                             ["code", "date", "report_date", "financial_available_date", "financial_reason"]).to_csv(
                                 out / "fundamentals.csv", index=False, encoding="utf-8-sig")
            for key in ("stop_loss", "take_profit", "max_hold_days", "max_entry_gap", "exit_on_recovery"):
                result[key] = getattr(args, key)
            result["entry_rule"] = "信号后下一交易日开盘；满足跳空限制才入场；按实际成交价计算退出价"
            result[result["stage"] == "signal"].to_csv(out / "signals.csv", index=False, encoding="utf-8-sig")
            result[result["stage"] == "watch"].to_csv(out / "watchlist.csv", index=False, encoding="utf-8-sig")
            issues.to_csv(out / "issues.csv", index=False, encoding="utf-8-sig")
            (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"实际交易日 {summary['market']['date']}；{summary['market']['reason']}")
            print(f"转强信号 {summary['signal_count']}，低位观察 {summary['watch_count']}，下载失败 {summary['error_count']}")
            if need_financial:
                print(f"基本面有效面板 {len(panels)}；基本面排除低位候选 {summary['fundamental_rejected_count']}")
                if config.fundamentals == "advisory":
                    print("基本面仅影响排序；缺失明确标注，信号未必获得基本面确认。")
            if not result.empty:
                print(result.head(args.top)[["code", "name", "stage", "score", "position", "reason"]].to_string(index=False))
            if not getattr(args, "no_report", False):
                try:
                    from report import build_report

                    report_path = build_report(out, args.cache_dir, summary["market"]["date"])
                    print(f"HTML 报告: {report_path}")
                except Exception as exc:  # noqa: BLE001
                    print(f"HTML 报告生成失败（不影响扫描结果）: {exc}", file=sys.stderr)
            code = 2 if summary["error_count"] == len(stocks) or (need_financial and config.fundamentals != "advisory" and not panels) else 0
        else:
            if frames is None:
                frames, price_errors = download_pool(provider, stocks, start, args.date, args.workers)
                pd.DataFrame(price_errors, columns=["code", "reason"]).to_csv(out / "errors.csv", index=False, encoding="utf-8-sig")
            if not frames:
                raise ValueError("所有股票下载失败，详见errors.csv")
            if args.command == "compare":
                benchmark = provider.history("sh000001", start, args.date)
                if args.compare_mode == "win_rate":
                    compare_win_rate(frames, benchmark, args, out)
                else:
                    compare(frames, benchmark, args, config, out, panels)
            code = 2 if need_financial and not panels else 0
        print(f"结果目录: {out}")
        return code
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"执行失败: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
