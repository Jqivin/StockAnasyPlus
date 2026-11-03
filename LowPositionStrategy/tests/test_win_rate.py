"""胜率优先规则：允许缺失但不伪造财务确认，选择隔离后段，遵守成交时序。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backtest.low_position import run_low_position_backtest
from config import ScanConfig
from fundamentals import advisory_score, decision
from main import main
from profiles import DEFAULT_PROFILE, PROFILES
from scanner import evaluate_stock
from test_low_position import bars, fake_signals
from win_rate_study import compare_win_rate, evaluate_profile, select_training_profile


def test_advisory_missing_is_neutral_and_strict_still_blocks():
    score, status, reason = advisory_score(None)
    assert score == 50 and status == "缺失" and "未获基本面确认" in reason
    assert decision(None, "advisory")[0]
    assert not decision(None, "value_quality")[0]
    assert advisory_score(pd.Series({"value_data_ok": float("nan"), "quality_data_ok": float("nan")}))[0] == 50


def test_financial_ranking_never_changes_technical_entry_gate():
    frame = bars()
    prepared = frame.assign(LP_SETUP=True, LP_SIGNAL=True, LP_POSITION=.2, LP_RSI=50.,
                            LP_VOLUME_RATIO=1.2, LP_SCORE=60., LP_REASON="测试信号")
    config = ScanConfig(fundamentals="advisory", min_score=60)
    bad = pd.Series(dict(quality_data_ok=True, quality_allowed=False, financial_reason="扣非亏损"))
    asof = frame["日期"].iloc[-1].strftime("%Y-%m-%d")
    with patch("scanner.add_low_position_features", return_value=prepared):
        row, reason = evaluate_stock(frame, "000001", "测试公司", asof, config, financial=bad)
        neutral, _ = evaluate_stock(frame, "000001", "测试公司", asof, config)
    assert reason is None and row["stage"] == neutral["stage"] == "signal"
    assert row["score"] < 60 and row["technical_score"] == 60
    assert "扣非亏损" in row["reason"] and neutral["fundamental_data_status"] == "缺失"


@pytest.mark.parametrize("opening", [10.8, 9.2])
def test_gap_guard_skips_both_directions_without_delayed_entry(opening):
    frame = fake_signals()
    frame.loc[1, ["开盘", "收盘"]] = opening
    frame.loc[1, "最高"] = 12.
    frame.loc[1, "最低"] = 5.
    with patch("backtest.low_position.add_low_position_features", return_value=frame):
        blocked = run_low_position_backtest(frame, max_entry_gap=.03)
        original = run_low_position_backtest(frame)
    assert blocked["total_trades"] == 0 and blocked["open_shares"] == 0
    assert pd.isna(blocked["win_rate"]) and pd.isna(blocked["win_rate_lower95"])
    assert original["total_trades"] == 1


def test_exact_gap_threshold_is_allowed():
    frame = fake_signals()
    frame.loc[1, "开盘"] = 10.3
    with patch("backtest.low_position.add_low_position_features", return_value=frame):
        result = run_low_position_backtest(frame, max_entry_gap=.03)
    assert result["total_trades"] == 1


@pytest.mark.parametrize("recovery_day", [1, 2])
def test_recovery_exit_uses_previous_close_and_respects_t_plus_one(recovery_day):
    frame = fake_signals()
    frame[["开盘", "收盘"]] = 10.
    frame["最高"], frame["最低"] = 10.1, 9.9
    frame["LP_EXIT_SIGNAL"] = False
    frame.loc[recovery_day, "LP_EXIT_SIGNAL"] = True
    with patch("backtest.low_position.add_low_position_features", return_value=frame):
        result = run_low_position_backtest(frame, strategy="mean_reversion")
    trade = result["trades"].iloc[0]
    assert trade["exit_date"] == frame.iloc[recovery_day + 1]["日期"]
    assert trade["reason"] == "recovery_exit"
    assert trade["exit_date"] > trade["entry_date"]


def test_training_selector_rejects_high_win_rate_with_losses_or_tiny_sample():
    base = dict(trades=100, trading_stocks=20, entry_months=12, profit_factor=1.3,
                mean_trade_return=.005, mean_stock_return=.01, worst_stock_drawdown=-.1,
                win_rate_lower95=.60)
    table = pd.DataFrame([
        dict(base, profile="valid"),
        dict(base, profile="losing", win_rate_lower95=.85, profit_factor=.8),
        dict(base, profile="tiny", win_rate_lower95=.90, trades=1),
        dict(base, profile="concentrated", win_rate_lower95=.80, trading_stocks=1),
    ])
    assert select_training_profile(table) == "valid"
    assert select_training_profile(table.iloc[1:]) is None


def test_training_selector_prioritizes_profit_factor_for_return_goal():
    base = dict(trades=40, trading_stocks=15, entry_months=8, mean_trade_return=.004,
                mean_stock_return=.005, worst_stock_drawdown=-.12, win_rate_lower95=.40)
    table = pd.DataFrame([
        dict(base, profile="high_win", profit_factor=1.20, win_rate_lower95=.60),
        dict(base, profile="higher_pf", profit_factor=1.80, win_rate_lower95=.45),
    ])
    assert select_training_profile(table) == "higher_pf"


def test_training_results_are_independent_of_later_prices():
    frame = bars(220)
    end = frame["日期"].iloc[179].strftime("%Y-%m-%d")
    altered = frame.copy()
    altered.loc[180:, ["开盘", "最高", "最低", "收盘"]] *= 10
    costs = dict(commission=.0003, stamp_tax=.0005, slippage=.001)
    expected, expected_trades = evaluate_profile({"000001": frame}, frame, PROFILES[DEFAULT_PROFILE], "2025-01-01", end, costs)
    actual, actual_trades = evaluate_profile({"000001": altered}, altered, PROFILES[DEFAULT_PROFILE], "2025-01-01", end, costs)
    pd.testing.assert_series_equal(pd.Series(expected), pd.Series(actual))
    pd.testing.assert_frame_equal(expected_trades, actual_trades)


def test_default_scan_survives_financial_failure_and_exports_rules(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    frame = bars()
    for symbol in ("sz000001", "sh000001"):
        frame.to_csv(cache / f"{symbol}_qfq.csv", index=False)
        meta = dict(schema=1, adjust="qfq", start="2020-01-01", end="2027-01-01", name="测试公司")
        (cache / f"{symbol}_qfq.json").write_text(json.dumps(meta), encoding="utf-8")
    prepared = frame.assign(LP_SETUP=True, LP_SIGNAL=True, LP_POSITION=.2, LP_RSI=50.,
                            LP_VOLUME_RATIO=1.2, LP_SCORE=95., LP_REASON="测试信号")
    failures = [{"code": "000001", "status": "fundamental_error", "reason": "没有缓存"}]
    with patch("main.build_panels", return_value=({}, failures)), patch("scanner.add_low_position_features", return_value=prepared):
        code = main(["scan", "--custom", "000001", "--date", frame["日期"].iloc[-1].strftime("%Y-%m-%d"),
                     "--offline", "--no-market-filter", "--cache-dir", str(cache), "--output-dir", str(tmp_path / "out")])
    assert code == 0
    folder = next((tmp_path / "out").iterdir())
    result = pd.read_csv(folder / "signals.csv")
    assert len(result) == 1 and result.iloc[0]["fundamental_data_status"] == "缺失"
    assert result.iloc[0]["stop_loss"] == .05 and result.iloc[0]["take_profit"] == .05
    assert result.iloc[0]["max_hold_days"] == 8 and result.iloc[0]["max_entry_gap"] == .03
    assert len(pd.read_csv(folder / "financial_errors.csv")) == 1


def test_fixed_study_rejects_ignored_rule_overrides(tmp_path):
    assert main(["compare", "--start", "2023-01-01", "--split-date", "2025-01-01", "--date", "2026-10-23",
                 "--take-profit", ".01", "--output-dir", str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())


def test_study_freezes_training_selection_before_review(tmp_path):
    args = SimpleNamespace(start="2023-01-01", split_date="2025-01-01", date="2026-10-23",
                           commission=.0003, stamp_tax=.0005, slippage=.001)
    base = dict(trades=100, trading_stocks=20, entry_months=12, profit_factor=1.3,
                mean_trade_return=.005, mean_stock_return=.01, worst_stock_drawdown=-.1,
                win_rate=.65, win_rate_lower95=.55)
    def evaluate(frames, benchmark, profile, start, end, costs):
        row = dict(base, profile=profile.name)
        if start == args.start:
            if profile.name == "pullback_short":
                row.update(win_rate=.75, win_rate_lower95=.65)
        else:
            frozen = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
            assert frozen["selected_profile"] == "pullback_short"
            if profile.name == "pullback_short":
                row.update(win_rate=.4, profit_factor=.7, mean_trade_return=-.01, mean_stock_return=-.02)
        return row, pd.DataFrame(columns=["profile", "pnl", "return"])
    with patch("win_rate_study.WIN_RATE_CANDIDATES", ("original", "pullback_short")), patch("win_rate_study.evaluate_profile", side_effect=evaluate):
        compare_win_rate({}, pd.DataFrame(), args, tmp_path)
    selection = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert selection["selected_profile"] == "pullback_short"
    assert selection["historical_review_passed"] is False
