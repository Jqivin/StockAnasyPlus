"""关注成交时序、因果性和数据失效，而非重复实现指标公式。"""
import sys
from pathlib import Path
from datetime import datetime
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import ScanConfig
from data import MarketData, SHANGHAI, clean_bars, completed_date, normalize_code
from scanner import evaluate_stock, market_allowed_map, scan_pool
from strategy.low_position import add_low_position_features
from backtest.low_position import run_low_position_backtest


def bars(n=180):
    rng = np.random.default_rng(42)
    close = 10 * np.exp(np.cumsum(rng.normal(-.0002, .012, n)))
    return pd.DataFrame({"日期": pd.bdate_range("2025-01-01", periods=n),
                         "开盘": close * .998, "最高": close * 1.01,
                         "最低": close * .99, "收盘": close,
                         "成交量": rng.integers(8_000_000, 12_000_000, n),
                         "成交额": 100_000_000.})


@pytest.mark.parametrize("strategy", ["legacy", "confirmed_reversal", "oversold_rebound", "trend_pullback", "pullback_rebound", "mean_reversion"])
def test_future_rows_do_not_change_past_signals(strategy):
    df = bars()
    full = add_low_position_features(df, lookback=120, strategy=strategy)
    prefix = add_low_position_features(df.iloc[:150], lookback=120, strategy=strategy)
    pd.testing.assert_frame_equal(full.iloc[:150].reset_index(drop=True), prefix)


def test_rsi_all_gains_and_flat():
    df = bars()
    df["收盘"] = np.arange(len(df)) + 10.
    assert add_low_position_features(df)["LP_RSI"].iloc[-1] == 100
    df["收盘"] = 10.
    features = add_low_position_features(df)
    assert features["LP_RSI"].iloc[-1] == 50
    assert not features["LP_SIGNAL"].any()


def test_intraday_cutoff():
    assert completed_date(datetime(2026, 10, 23, 14, 55, tzinfo=SHANGHAI)).isoformat() == "2026-10-22"
    assert completed_date(datetime(2026, 10, 23, 15, 11, tzinfo=SHANGHAI)).isoformat() == "2026-10-23"


def test_codes_and_funds():
    assert normalize_code("sz000001") == "000001"
    assert normalize_code("600519.SH") == "600519"
    for code in ("510300", "159915", "900901", "000001;bad", "920001"):
        with pytest.raises(ValueError):
            normalize_code(code)


def test_invalid_prices_rejected():
    df = bars()
    df.loc[3, "最低"] = df.loc[3, "最高"] + 1
    with pytest.raises(ValueError):
        clean_bars(df)


def test_stale_and_st_excluded():
    df = bars()
    asof = df["日期"].iloc[-1].strftime("%Y-%m-%d")
    assert evaluate_stock(df.iloc[:-1], "000001", "平安银行", asof, ScanConfig())[0] is None
    assert evaluate_stock(df, "000001", "*ST测试", asof, ScanConfig())[0] is None


def test_market_filter_downgrades_signal():
    df = bars()
    asof = df["日期"].iloc[-1].strftime("%Y-%m-%d")
    prepared = df.assign(LP_SIGNAL=True, LP_SETUP=True, LP_POSITION=.2, LP_RSI=50.,
                         LP_VOLUME_RATIO=1.3, LP_SCORE=90., LP_REASON="test")
    with patch("scanner.add_low_position_features", return_value=prepared):
        row, _ = evaluate_stock(df, "000001", "平安银行", asof, ScanConfig(), False)
        assert row["stage"] == "watch"
        row, _ = evaluate_stock(df, "000001", "平安银行", asof, ScanConfig(), True)
        assert row["stage"] == "signal"


def test_uptrend_market_mode_requires_ma20_above_ma60():
    df = bars(180)
    # A long decline with a short bounce: base may allow it, uptrend must reject it.
    df["收盘"] = np.linspace(20, 10, len(df))
    df.loc[len(df) - 5:, "收盘"] = np.linspace(10, 11, 5)
    df["开盘"] = df["收盘"] * .998
    df["最高"] = df["收盘"] * 1.01
    df["最低"] = df["收盘"] * .99
    base = market_allowed_map(df, "base")
    uptrend = market_allowed_map(df, "uptrend")
    date = df["日期"].iloc[-1].strftime("%Y-%m-%d")
    assert base[date] is True
    assert uptrend[date] is False


def test_scan_partial_failure():
    df = bars()
    class Provider:
        def history(self, symbol, start, end):
            if symbol == "sz000002":
                raise RuntimeError("download failed")
            return df
    stocks = [{"code": "000001", "name": "平安银行"}, {"code": "000002", "name": "万科A"}]
    _, issues, summary = scan_pool(Provider(), stocks, "2025-01-01", df["日期"].iloc[-1], ScanConfig(), progress=lambda _: None)
    assert summary["fetched_count"] == 1
    assert summary["error_count"] == 1
    assert "download failed" in issues[issues["status"] == "error"].iloc[0]["reason"]


def fake_signals():
    df = pd.DataFrame({"日期": pd.bdate_range("2025-01-01", periods=4),
                       "开盘": [10., 11., 12., 12.], "最高": [10.2, 12., 12.2, 12.2],
                       "最低": [9.8, 5., 11.5, 11.5], "收盘": [10., 11., 12., 12.],
                       "成交量": 1_000_000., "LP_SIGNAL": [True, False, False, False], "LP_SCORE": 4})
    return df


def test_entry_is_next_day_and_t_plus_one():
    df = fake_signals()
    with patch("backtest.low_position.add_low_position_features", return_value=df):
        result = run_low_position_backtest(df, commission=0, stamp_tax=0, slippage=0,
                                          stop_loss=.1, take_profit=.5)
    assert result["equity_curve"].iloc[0]["equity"] == 100000
    trade = result["trades"].iloc[0]
    assert trade["entry_date"] == df.iloc[1]["日期"]
    assert trade["exit_date"] > trade["entry_date"]
    assert trade["shares"] % 100 == 0
    assert trade["entry_price"] == 11


def test_costs_affect_win_rate_and_reconcile_cash():
    df = fake_signals()
    df[["开盘", "收盘"]] = 10.
    df["最高"], df["最低"] = 10.1, 9.9
    with patch("backtest.low_position.add_low_position_features", return_value=df):
        result = run_low_position_backtest(df, slippage=0)
    assert result["win_rate"] == 0
    assert result["total_return"] < 0
    assert result["final_capital"] == pytest.approx(100000 + result["trades"]["pnl"].sum())


def test_limit_up_not_bought_and_limit_down_delays_exit():
    df = fake_signals()
    df.loc[1, ["开盘", "最高", "最低", "收盘"]] = 11.
    with patch("backtest.low_position.add_low_position_features", return_value=df):
        assert run_low_position_backtest(df)["total_trades"] == 0
    df = fake_signals()
    df.loc[2, ["开盘", "最高", "最低", "收盘"]] = 9.9
    with patch("backtest.low_position.add_low_position_features", return_value=df):
        r = run_low_position_backtest(df, stop_loss=.05, slippage=0)
        assert r["trades"].iloc[0]["exit_date"] == df.iloc[3]["日期"]


def test_missing_offline_cache_is_error(tmp_path):
    with pytest.raises(ValueError, match="缓存"):
        MarketData(tmp_path, offline=True).history("sz000001", "2025-01-01", "2026-01-01")


def test_tencent_units_and_cache_without_network(tmp_path):
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"data": {"sz000001": {"qfqday": [["2026-10-23", "10", "10.1", "10.2", "9.9", "123", {}, "", "12.3"]],
                                        "qt": {"sz000001": ["", "平安银行"]}}}}
    with patch("data.requests.get", return_value=Response()) as get:
        df = MarketData(tmp_path).history("sz000001", "2026-10-01", "2026-10-23")
        assert df.iloc[0]["成交量"] == 12300
        assert df.iloc[0]["成交额"] == 123000
        assert df.attrs["name"] == "平安银行"
        cached = MarketData(tmp_path, offline=True).history("sz000001", "2026-10-01", "2026-10-23")
        assert len(cached) == 1
        assert get.call_count == 1


def test_corrupt_cache_is_not_silently_accepted(tmp_path):
    (tmp_path / "sz000001_qfq.csv").write_text("broken", encoding="utf-8")
    (tmp_path / "sz000001_qfq.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="损坏"):
        MarketData(tmp_path, offline=True).history("sz000001", "2025-01-01", "2026-01-01")


def test_multiyear_history_is_paginated(tmp_path):
    calls = []
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"data": {"sz000001": {"qfqday": [["2025-01-02", "10", "10.1", "10.2", "9.9", "123"]]}}}
    def get(url, params, timeout):
        calls.append(params["param"])
        return Response()
    with patch("data.requests.get", side_effect=get):
        frame = MarketData(tmp_path).history("sz000001", "2024-01-01", "2026-10-23")
    assert len(calls) == 3
    assert frame.attrs["amount_estimated"]
    assert len(frame) == 1


def test_historical_scan_truncates_future_rows():
    df = bars()
    asof = df["日期"].iloc[149].strftime("%Y-%m-%d")
    config = ScanConfig()
    expected = evaluate_stock(df.iloc[:150], "000001", "平安银行", asof, config)
    actual = evaluate_stock(df, "000001", "平安银行", asof, config)
    assert actual == expected


def test_last_day_entry_is_not_force_sold_same_day():
    df = fake_signals().iloc[:2].copy()
    with patch("backtest.low_position.add_low_position_features", return_value=df):
        result = run_low_position_backtest(df)
    assert result["total_trades"] == 0
    assert result["open_shares"] > 0
    assert result["equity_curve"].iloc[0]["equity"] == 100000
