"""
一夜持股战法 — 回测模块
尾盘买入(当日收盘价) + 次日卖出(次日开盘价)，统计胜率和收益率。
"""

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests
from mootdx.quotes import Quotes

from config import (
    GAIN_MIN, GAIN_MAX, TURNOVER_MIN, TURNOVER_MAX,
    MCAP_MIN, MCAP_MAX, LIMIT_UP_DAYS, LIMIT_UP_MIN_COUNT,
    GAIN_5D_MAX, LIMIT_UP_THRESHOLD, KIINE_LOOKBACK,
    MOOTDX_TIMEOUT, REQUEST_DELAY, API_RETRIES,
)
from utils import is_main_board, safe_float
from history_filter import _get_client, _reset_client

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
CACHE_DIR = Path(__file__).parent / "cache"
CACHE_DIR.mkdir(exist_ok=True)


# ============================================================
# 交易日历
# ============================================================

def get_trading_days(start: str, end: str) -> list[str]:
    """
    获取区间内所有交易日。
    通过上证指数 mootdx K线来推断（有K线的日期就是交易日）。
    缓存到本地以加速。
    """
    cache_file = CACHE_DIR / "trading_days.json"
    if cache_file.exists():
        cached = json.loads(cache_file.read_text())
        # 简单返回缓存（假设一年内交易日不变）
        days = [d for d in cached if start <= d <= end]
        if days:
            return days

    print("[回测] 下载交易日历...")
    client = _get_client()
    klines = client.bars(symbol="000001", category=4, offset=300)
    if klines is None or klines.empty:
        raise RuntimeError("无法获取交易日历")
    days = sorted(set(str(d)[:10] for d in klines["datetime"]))
    cache_file.write_text(json.dumps(days))
    return [d for d in days if start <= d <= end]


# ============================================================
# 静态股票信息缓存
# ============================================================

def _fetch_static_info_batch(codes: list[str]) -> dict[str, dict]:
    """通过 mootdx finance 获取个股总股本/流通股本（东财被代理封禁时的替代方案）"""
    result = {}
    total = len(codes)
    client = _get_client()
    for i, code in enumerate(codes):
        if (i + 1) % 500 == 0:
            print(f"  [静态信息] {i+1}/{total} ...")
        try:
            fin = client.finance(symbol=code)
            if fin is not None and not fin.empty:
                zgb = safe_float(fin.iloc[0].get("zongguben", 0))
                lgb = safe_float(fin.iloc[0].get("liutongguben", 0))
                if zgb > 0:
                    result[code] = {
                        "total_shares": zgb,
                        "float_shares": lgb if lgb > 0 else zgb,  # 全流通时 lgb=zgb
                        "industry": "",
                    }
        except Exception:
            _reset_client()
        time.sleep(0.05)
    return result


def get_stock_info_cache(codes: list[str]) -> dict[str, dict]:
    """获取全部股票的静态信息（总股本/流通股本/行业），带缓存"""
    cache_file = CACHE_DIR / "stock_info.json"
    if cache_file.exists():
        cached = json.loads(cache_file.read_text())
        # 检查是否有新代码
        missing = [c for c in codes if c not in cached]
        if not missing:
            return cached
        print(f"[回测] 补充 {len(missing)} 只新股信息...")
        new_info = _fetch_static_info_batch(missing)
        cached.update(new_info)
        cache_file.write_text(json.dumps(cached, ensure_ascii=False))
        return cached

    print(f"[回测] 下载 {len(codes)} 只股票静态信息...")
    info = _fetch_static_info_batch(codes)
    cache_file.write_text(json.dumps(info, ensure_ascii=False))
    return info


# ============================================================
# K线数据缓存
# ============================================================

def download_kline_cache(codes: list[str], start_date: str, end_date: str) -> dict[str, pd.DataFrame]:
    """
    下载指定区间内所有股票的日K线数据并缓存。
    每只股票存一个 CSV 文件。
    返回: {code: DataFrame}
    """
    kline_dir = CACHE_DIR / "kline"
    kline_dir.mkdir(exist_ok=True)

    need_download = []
    for code in codes:
        f = kline_dir / f"{code}.csv"
        if not f.exists():
            need_download.append(code)

    if need_download:
        print(f"[回测] 需下载 {len(need_download)} 只股票K线数据...")
        client = _get_client()
        for i, code in enumerate(need_download):
            if (i + 1) % 200 == 0:
                print(f"  [K线下载] {i+1}/{len(need_download)} ...")
            try:
                klines = client.bars(symbol=code, category=4, offset=300)
                if klines is not None and not klines.empty:
                    f = kline_dir / f"{code}.csv"
                    klines.to_csv(f, index=False)
            except Exception:
                _reset_client()
            time.sleep(0.05)

    # 加载所有数据
    print("[回测] 加载K线数据到内存...")
    result = {}
    for code in codes:
        f = kline_dir / f"{code}.csv"
        if f.exists():
            df = pd.read_csv(f)
            df["datetime"] = df["datetime"].astype(str).str[:10]
            df = df[df["datetime"].between(start_date, end_date)]
            if len(df) >= 25:
                result[code] = df
    print(f"[回测] 有效K线: {len(result)} 只股票")
    return result


# ============================================================
# 回测引擎
# ============================================================

def _count_limit_ups_historical(klines: pd.DataFrame, idx: int, lookback: int) -> int:
    """历史回测版涨停计数：以 idx 为当日，往前看 lookback 根K线"""
    count = 0
    start = max(0, idx - lookback + 1)
    for i in range(start, idx + 1):
        if i == 0:
            continue
        prev_close = klines.iloc[i - 1]["close"]
        cur_close = klines.iloc[i]["close"]
        if prev_close <= 0 or cur_close <= 0:
            continue
        change_pct = (cur_close - prev_close) / prev_close * 100
        limit_up_price = round(prev_close * 1.1, 2)
        if change_pct >= LIMIT_UP_THRESHOLD or cur_close >= limit_up_price:
            count += 1
    return count


def _calc_5day_gain_historical(klines: pd.DataFrame, idx: int) -> float:
    """历史回测版5日涨幅"""
    if idx < 4:
        return float("inf")
    today_close = klines.iloc[idx]["close"]
    close_5d_ago = klines.iloc[idx - 4]["close"]
    if close_5d_ago <= 0:
        return float("inf")
    return (today_close - close_5d_ago) / close_5d_ago * 100


def run_backtest(
    codes: list[str],
    start_date: str,
    end_date: str,
    verbose: bool = True,
) -> dict:
    """
    回测主函数。

    流程:
      1. 获取交易日历
      2. 下载K线数据
      3. 获取静态股票信息（总股本/流通股本）
      4. 每个交易日执行选股逻辑
      5. 模拟买入(当日收盘) + 卖出(次日收盘)
    """
    # 1. 交易日
    trading_days = get_trading_days(start_date, end_date)
    print(f"[回测] 交易日: {len(trading_days)} 天 ({trading_days[0]} ~ {trading_days[-1]})")

    # 2. K线数据 (需要覆盖 start 之前的25根K线)
    extended_start = trading_days[0]
    for td in sorted(trading_days):
        extended_start = td
        break
    kline_data = download_kline_cache(codes, "2025-04-01", end_date)

    # 3. 静态信息
    stock_info = get_stock_info_cache(codes)

    # 4. 逐日回测
    trades = []
    total_days = len(trading_days)

    for day_idx, today in enumerate(trading_days):
        # 需要次日数据来卖出
        if day_idx >= total_days - 1:
            break
        next_day = trading_days[day_idx + 1]

        if verbose and (day_idx + 1) % 50 == 0:
            print(f"  [回测] {today} ({day_idx+1}/{total_days}) ...")

        candidates = []

        for code in codes:
            if code not in kline_data or code not in stock_info:
                continue

            df = kline_data[code]
            # 找到今天在K线中的位置
            today_rows = df[df["datetime"] == today]
            if today_rows.empty:
                continue
            # 获取 iloc 整数位置（而非 label index）
            label_idx = today_rows.index[0]
            today_idx = df.index.get_loc(label_idx)

            # 确保有足够的历史K线
            if today_idx < 25:
                continue

            row = df.iloc[today_idx]
            prev_row = df.iloc[today_idx - 1]
            info = stock_info[code]

            close = safe_float(row.get("close", 0))
            high = safe_float(row.get("high", 0))
            low = safe_float(row.get("low", 0))
            prev_close = safe_float(prev_row.get("close", 0))
            vol = safe_float(row.get("vol", 0))
            total_shares = info.get("total_shares", 0)
            float_shares = info.get("float_shares", 0)

            if close <= 0 or prev_close <= 0:
                continue

            # 条件4,5: 涨幅 3%-6%
            change_pct = (close - prev_close) / prev_close * 100
            if change_pct < GAIN_MIN or change_pct > GAIN_MAX:
                continue

            # 条件7,8: 换手率 5%-10%
            # mootdx vol 单位是"手"(100股)，需 ×100 转为股数
            if float_shares > 0 and vol > 0:
                turnover = (vol * 100 / float_shares) * 100
                if turnover < TURNOVER_MIN or turnover > TURNOVER_MAX:
                    continue
            else:
                continue  # 无流通股本数据则跳过

            # 条件9,10: 市值 60-200亿
            if total_shares > 0:
                mcap = close * total_shares / 1e8
                if mcap < MCAP_MIN or mcap > MCAP_MAX:
                    continue
            else:
                continue  # 无总股本数据则跳过

            # 条件6: 20日内涨停 >= 1
            lu = _count_limit_ups_historical(df, today_idx, LIMIT_UP_DAYS)
            if lu < LIMIT_UP_MIN_COUNT:
                continue

            # 条件13: 5日涨幅 <= 20%
            g5 = _calc_5day_gain_historical(df, today_idx)
            if g5 > GAIN_5D_MAX:
                continue

            # 找到次日数据（用于计算收益 — 次日开盘价卖出）
            next_rows = df[df["datetime"] == next_day]
            if next_rows.empty:
                continue
            next_pos = df.index.get_loc(next_rows.index[0])
            next_open = safe_float(df.iloc[next_pos]["open"], 0)
            if next_open <= 0:
                continue

            candidates.append({
                "code": code,
                "buy_date": today,
                "buy_price": close,
                "sell_date": next_day,
                "sell_price": next_open,
                "return_pct": (next_open - close) / close * 100,
                "change_pct": change_pct,
                "turnover": turnover,
                "mcap": mcap,
                "limit_ups": lu,
                "gain_5d": g5,
            })

        # 每天只选1只：优先涨幅最大（动量最强）
        if candidates:
            candidates.sort(key=lambda x: x["change_pct"], reverse=True)
            trades.append(candidates[0])

    # 5. 统计
    if not trades:
        return {"trades": [], "win_rate": 0, "avg_return": 0,
                "total_return": 0, "total_trades": 0, "win_count": 0,
                "daily_win_rate": 0}

    df_trades = pd.DataFrame(trades)

    # --- 逐笔统计 ---
    win_count = int((df_trades["return_pct"] > 0).sum())
    total_trades = len(df_trades)
    win_rate = win_count / total_trades * 100
    avg_return = float(df_trades["return_pct"].mean())
    total_return_sum = float(df_trades["return_pct"].sum())  # 保留原始累加供参考

    # --- 每日复利计算（等分资金） ---
    # 每日: 将资金等分给当日所有选股，取平均收益，逐日复利
    daily = df_trades.groupby("buy_date")["return_pct"].mean()
    compound_return = 1.0
    for r in daily:
        compound_return *= (1 + r / 100)
    compound_return_pct = (compound_return - 1) * 100

    # 每日胜率（当天平均收益>0的天数占比）
    daily_win_count = int((daily > 0).sum())
    daily_win_rate = daily_win_count / len(daily) * 100 if len(daily) > 0 else 0

    return {
        "trades": trades,
        "df_trades": df_trades,
        "daily_returns": daily,
        "win_rate": round(win_rate, 1),
        "avg_return": round(avg_return, 2),
        "total_return": round(compound_return_pct, 2),   # 复利口径
        "total_return_sum": round(total_return_sum, 2),  # 累加口径（仅供参考）
        "total_trades": total_trades,
        "win_count": win_count,
        "daily_win_rate": round(daily_win_rate, 1),
        "total_days": len(daily),
        "max_win": round(float(df_trades["return_pct"].max()), 2),
        "max_loss": round(float(df_trades["return_pct"].min()), 2),
    }


def print_backtest_report(result: dict):
    """打印回测报告"""
    print()
    print("=" * 70)
    print("  一夜持股战法 — 回测报告")
    print("=" * 70)

    if not result.get("trades"):
        print("\n  *** 回测期间无符合条件的交易 ***")
        return

    df = result["df_trades"]

    print(f"\n  [交易统计]")
    print(f"  {'─' * 40}")
    print(f"  总交易笔数:        {result['total_trades']}")
    print(f"  盈利笔数:          {result['win_count']}")
    print(f"  亏损笔数:          {result['total_trades'] - result['win_count']}")
    print(f"  逐笔胜率:          {result['win_rate']}%")
    print(f"  选股策略:          每日1只（优先涨幅最大）")
    print()

    print(f"  [收益统计]")
    print(f"  {'─' * 40}")
    print(f"  平均单笔收益:      {result['avg_return']}%")
    print(f"  年化复利收益率:    {result['total_return']}%   <- 正确口径:每日等分资金,逐日复利")
    print(f"  (累加参考):        {result['total_return_sum']}%   <- 错误口径,仅作对比")
    print(f"  盈利日占比:        {result['daily_win_rate']}%")
    print(f"  最大单笔盈利:      {result['max_win']}%")
    print(f"  最大单笔亏损:      {result['max_loss']}%")
    print()

    # 月度分布（复利口径）
    df["month"] = pd.to_datetime(df["buy_date"]).dt.strftime("%Y-%m")
    # 每月内逐日复利
    monthly_compound = {}
    for month, group in df.groupby("month"):
        daily_avg = group.groupby("buy_date")["return_pct"].mean()
        compound = 1.0
        for r in daily_avg:
            compound *= (1 + r / 100)
        monthly_compound[month] = (compound - 1) * 100

    monthly = df.groupby("month").agg(
        交易笔数=("return_pct", "count"),
        交易天数=("buy_date", "nunique"),
        胜率=("return_pct", lambda x: round((x > 0).sum() / len(x) * 100, 1)),
        平均收益=("return_pct", "mean"),
    ).round(2)
    monthly["月度复利%"] = pd.Series(monthly_compound).round(2)

    print(f"  [月度分布]")
    print(f"  {'─' * 70}")
    print(f"  {'月份':<8} {'笔数':<6} {'天数':<6} {'胜率%':<8} {'平均%':<8} {'月度复利%':<10}")
    for month, row in monthly.iterrows():
        print(f"  {month:<8} {int(row['交易笔数']):<6} {int(row['交易天数']):<6} "
              f"{row['胜率']:<8} {row['平均收益']:<8} {row['月度复利%']:<10}")
    print()

    # 最近10笔交易
    print(f"  [最近10笔交易]")
    print(f"  {'─' * 80}")
    print(f"  {'买入日':<12} {'代码':<8} {'买入价':<8} {'卖出价':<8} {'收益%':<8} {'涨幅%':<8} {'市值亿':<8}")
    for t in result["trades"][-10:]:
        print(f"  {t['buy_date']:<12} {t['code']:<8} {t['buy_price']:<8.2f} {t['sell_price']:<8.2f} "
              f"{t['return_pct']:<8.2f} {t['change_pct']:<8.2f} {t['mcap']:<8.0f}")

    # 保存CSV
    output_dir = Path(__file__).parent / "output"
    output_dir.mkdir(exist_ok=True)
    csv_path = output_dir / "backtest_trades.csv"
    df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    print(f"\n  完整交易记录已保存至: {csv_path}")
    print("=" * 70)


if __name__ == "__main__":
    import sys
    from stock_universe import build_stock_pool

    # 日期范围：近一年
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")

    if len(sys.argv) >= 3:
        start, end = sys.argv[1], sys.argv[2]

    print(f"回测区间: {start} ~ {end}")

    # 构建股票池
    codes = build_stock_pool()

    # 运行回测
    result = run_backtest(codes, start, end)
    print_backtest_report(result)
