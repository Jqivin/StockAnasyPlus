"""公告/修订时序、TTM口径、同行截面、质量筛选及离线CLI集成。"""
import copy
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import ScanConfig
from fundamental_data import FundamentalData
from fundamentals import (FundamentalConfig, add_peer_ranks, available_reports,
                          decision, row_on, stock_panel)
from scanner import evaluate_stock
from backtest.low_position import run_low_position_backtest


def bundle(code="000001", factor=1):
    main, balance, cash = [], [], []
    periods = [("2021-12-31", "2022-03-30", 100), ("2022-12-31", "2023-03-30", 120),
               ("2023-03-31", "2023-04-30", 30), ("2023-12-31", "2024-03-30", 140),
               ("2024-03-31", "2024-04-30", 36)]
    for period, notice, profit in periods:
        base = {"REPORT_DATE": period, "NOTICE_DATE": notice, "UPDATE_DATE": notice}
        main.append({**base, "ORG_TYPE": "通用", "PARENTNETPROFIT": profit,
                     "KCFJCXSYJLR": profit * .95, "TOTALOPERATEREVE": profit * 10,
                     "ROEJQ": 12, "ZCFZL": 40})
        balance.append({**base, "TOTAL_PARENT_EQUITY": 1000, "TOTAL_ASSETS": 1400, "TOTAL_LIABILITIES": 400})
        cash.append({**base, "NETCASH_OPERATE": profit * 1.2, "NETPROFIT": profit * 1.1})
    values = [{"TRADE_DATE": str(date.date()), "TOTAL_MARKET_CAP": 1460 * factor,
               "CLOSE_PRICE": 10 * factor, "TOTAL_SHARES": 146, "BOARD_NAME": "测试行业"}
              for date in pd.bdate_range("2024-01-01", "2024-10-31")]
    return {"schema": 1, "code": code, "start": "2010-01-01", "end": "2030-01-01",
            "main": main, "balance": balance, "cashflow": cash, "valuation": values}


def test_announcement_is_not_available_same_day():
    f = stock_panel(bundle(), FundamentalConfig())
    assert row_on(f, "2024-04-30")["report_date"] == pd.Timestamp("2023-12-31")
    row = row_on(f, "2024-05-01")
    assert row["report_date"] == pd.Timestamp("2024-03-31")
    assert row["financial_available_date"] == pd.Timestamp("2024-05-01")


def test_ttm_uses_last_annual_plus_current_minus_previous_ytd():
    row = row_on(stock_panel(bundle(), FundamentalConfig()), "2024-05-01")
    assert row["profit_ttm"] == 146  # 140 + 36 - 30
    assert row["core_profit_ttm"] == pytest.approx(138.7)
    assert row["pe_ttm"] == pytest.approx(10)
    assert row["pb"] == pytest.approx(1.46)
    assert row["cash_coverage"] == pytest.approx(1.2 / 1.1)
    assert bool(row["quality_allowed"])


def test_later_revision_cannot_be_backfilled_to_original_notice():
    b = bundle()
    for source in ("main", "balance", "cashflow"):
        for record in b[source]:
            if record["REPORT_DATE"] == "2023-12-31":
                record["UPDATE_DATE"] = "2025-04-01"
    row = row_on(stock_panel(b, FundamentalConfig()), "2024-05-01")
    assert pd.isna(row["profit_ttm"])
    assert pd.isna(row["pe_ttm"])
    assert not row["quality_allowed"]


def test_missing_notice_is_not_guessed_from_report_period():
    assert available_reports([{"REPORT_DATE": "2023-12-31", "PARENTNETPROFIT": 100}]) == []
    assert available_reports([{"REPORT_DATE": "2023-12-31", "NOTICE_DATE": "2023-11-01"}]) == []


def test_negative_earnings_never_become_cheap_pe():
    b = bundle()
    b["main"][-1]["PARENTNETPROFIT"] = -1000
    row = row_on(stock_panel(b, FundamentalConfig()), "2024-05-01")
    assert pd.isna(row["pe_ttm"])
    assert not row["quality_allowed"]


@pytest.mark.parametrize("change,expected", [("cash", "现金流"), ("debt", "负债"), ("roe", "ROE"), ("core", "扣非")])
def test_quality_rejects_accounting_risks(change, expected):
    b = bundle()
    if change == "cash":
        b["cashflow"][-1]["NETCASH_OPERATE"] = -1000
    elif change == "debt":
        b["main"][-1]["ZCFZL"] = 90
    elif change == "roe":
        b["main"][3]["ROEJQ"] = 2
    else:
        b["main"][-1]["KCFJCXSYJLR"] = -1000
    row = row_on(stock_panel(b, FundamentalConfig()), "2024-05-01")
    assert not row["quality_allowed"]
    assert expected in row["financial_reason"]


def test_bank_uses_asset_quality_instead_of_industrial_cashflow():
    b = bundle()
    b["cashflow"] = []
    for row in b["main"]:
        row.update(ORG_TYPE="银行", ZCFZL=93, NONPERLOAN=1.1, BLDKBBL=200, HXYJBCZL=10)
    row = row_on(stock_panel(b, FundamentalConfig()), "2024-05-01")
    assert row["valuation_metric"] == "pb"
    assert row["quality_allowed"]
    b["main"][-1]["NONPERLOAN"] = 3
    assert not row_on(stock_panel(b, FundamentalConfig()), "2024-05-01")["quality_allowed"]


def test_insufficient_industry_peers_do_not_pass():
    config = FundamentalConfig()
    f = add_peer_ranks({"000001": stock_panel(bundle(), config)}, config)["000001"]
    row = row_on(f, "2024-05-01")
    assert row["peer_count"] == 1
    assert not row["value_allowed"]
    assert not decision(row, "value")[0]
    assert decision(row, "quality")[0]


def test_industry_ranks_use_same_day_and_same_metric():
    config = FundamentalConfig()
    panels = {f"00000{i}": stock_panel(bundle(f"00000{i}", i), config) for i in range(1, 6)}
    ranked = add_peer_ranks(panels, config)
    assert row_on(ranked["000001"], "2024-05-01")["industry_percentile"] == .2
    assert row_on(ranked["000002"], "2024-05-01")["value_allowed"]
    assert not row_on(ranked["000003"], "2024-05-01")["value_allowed"]
    # 次日同行市值变化不会改变前一天的排名。
    changed = copy.deepcopy(panels)
    changed["000005"].loc[changed["000005"]["date"] > pd.Timestamp("2024-05-01"), "valuation_value"] = .01
    reranked = add_peer_ranks(changed, config)
    assert row_on(reranked["000001"], "2024-05-01")["industry_percentile"] == .2


def test_own_history_is_optional_and_strict_when_requested():
    config = FundamentalConfig(require_history=True)
    panels = {f"00000{i}": stock_panel(bundle(f"00000{i}", i), config) for i in range(1, 6)}
    row = row_on(add_peer_ranks(panels, config)["000001"], "2024-05-01")
    assert row["history_count"] < 252
    assert not row["value_data_ok"]
    assert not row["value_allowed"]


def test_missing_fundamentals_blocks_entry_but_off_mode_is_compatible():
    assert not decision(None, "value_quality")[0]
    assert decision(None, "off")[0]


def test_future_financial_report_cannot_change_old_panel():
    b = bundle()
    original = stock_panel(b, FundamentalConfig())
    future = {**b["main"][-1], "REPORT_DATE": "2024-12-31", "NOTICE_DATE": "2025-04-01", "UPDATE_DATE": "2025-04-01"}
    b["main"].append(future)
    pd.testing.assert_frame_equal(original, stock_panel(b, FundamentalConfig()))


def test_backtest_uses_financial_gate_on_signal_day_not_entry_day():
    bars = pd.DataFrame({"日期": pd.bdate_range("2024-05-01", periods=3), "开盘": 10., "最高": 10.1,
                         "最低": 9.9, "收盘": 10., "成交量": 100000., "LP_SIGNAL": [True, False, False], "LP_SCORE": 4})
    with patch("backtest.low_position.add_low_position_features", return_value=bars):
        result = run_low_position_backtest(bars, entry_allowed={"2024-05-02": True})
        assert result["total_trades"] == 0
        result = run_low_position_backtest(bars, entry_allowed={"2024-05-01": True})
        assert result["total_trades"] == 1
        assert result["trades"].iloc[0]["signal_date"] == pd.Timestamp("2024-05-01")


def test_fundamentals_offline_cache_missing(tmp_path):
    with pytest.raises(ValueError, match="缓存"):
        FundamentalData(tmp_path, offline=True).fetch("000001", "2023-01-01", "2024-01-01")


@pytest.mark.parametrize("financial_failure", [False, True])
def test_optimized_scan_cli_offline_end_to_end(tmp_path, financial_failure):
    from main import main
    from contextlib import nullcontext
    cache = tmp_path / "cache"
    (cache / "fundamentals").mkdir(parents=True)
    dates = pd.bdate_range("2024-01-01", "2024-10-31")
    price = pd.DataFrame({"日期": dates, "开盘": 10., "最高": 10.2, "最低": 9.8,
                          "收盘": 10., "成交量": 10000000., "成交额": 100000000.})
    for symbol in ("sh000001", "sz000001", "sz000002", "sz000003", "sz000004", "sz000005"):
        price.to_csv(cache / f"{symbol}_qfq.csv", index=False)
        meta = {"schema": 1, "adjust": "qfq", "start": "2010-01-01", "end": "2030-01-01", "name": "测试公司"}
        (cache / f"{symbol}_qfq.json").write_text(json.dumps(meta), encoding="utf-8")
    for i in range(1, 6):
        b = bundle(f"00000{i}", i)
        (cache / "fundamentals" / f"00000{i}.json").write_text(json.dumps(b), encoding="utf-8")
    prepared = price.assign(LP_SETUP=True, LP_SIGNAL=True, LP_POSITION=.2, LP_RSI=50.,
                            LP_VOLUME_RATIO=1.2, LP_SCORE=95., LP_REASON="测试信号")
    failure_patch = (patch("main.build_panels", return_value=({}, [{"code": f"00000{i}", "status": "fundamental_error", "reason": "失败"} for i in range(1, 6)]))
                     if financial_failure else nullcontext())
    with patch("scanner.add_low_position_features", return_value=prepared), failure_patch:
        code = main(["scan", "--profile", "strict", "--custom", "000001,000002,000003,000004,000005", "--date", "2024-10-31",
                     "--offline", "--cache-dir", str(cache), "--output-dir", str(tmp_path / "out")])
    folder = next((tmp_path / "out").iterdir())
    if financial_failure:
        assert code == 2
        assert pd.read_csv(folder / "fundamentals.csv").empty
        assert len(pd.read_csv(folder / "financial_errors.csv")) == 5
        assert pd.read_csv(folder / "signals.csv").empty
        return
    assert code == 0
    signals = pd.read_csv(folder / "signals.csv", dtype={"code": str})
    assert set(signals["code"]) == {"000001", "000002"}
    assert (pd.to_datetime(signals["financial_available_date"]) <= pd.to_datetime(signals["date"])).all()
    issues = pd.read_csv(folder / "issues.csv")
    assert issues["reason"].str.startswith("基本面过滤").sum() == 3


def test_common_coverage_comparison_uses_same_date_gate_for_baseline(tmp_path):
    from main import compare
    from types import SimpleNamespace
    dates = pd.bdate_range("2024-01-01", "2024-10-31")
    c = 10 * np.exp(np.cumsum(np.random.default_rng(42).normal(-.0002, .012, len(dates))))
    frame = pd.DataFrame({"日期": dates, "开盘": c * .999, "最高": c * 1.01, "最低": c * .99,
                          "收盘": c, "成交量": 10000000., "成交额": 100000000.})
    frames = {f"00000{i}": frame for i in range(1, 6)}
    config = FundamentalConfig()
    panels = add_peer_ranks({code: stock_panel(bundle(code, i), config)
                             for i, code in enumerate(frames, 1)}, config)
    args = SimpleNamespace(compare_mode="fundamentals", start="2024-01-01", split_date="2024-06-01",
                           date="2024-10-31", stop_loss=.06, take_profit=.12, max_hold_days=5,
                           commission=.0003, stamp_tax=.0005, slippage=.001)
    scan_config = ScanConfig(strategy="legacy", lookback=60, position_threshold=.95,
                             min_volume_ratio=.5, min_score=0, market_filter=False)
    compare(frames, frame, args, scan_config, tmp_path, panels)
    table = pd.read_csv(tmp_path / "matched_comparison.csv")
    assert len(table) == 8
    assert table["coverage_matched"].all()
    trades = pd.read_csv(tmp_path / "matched_comparison_trades.csv")
    assert not trades.empty
    assert (pd.to_datetime(trades["financial_available_date"]) <= pd.to_datetime(trades["signal_date"])).all()
    baseline = trades[trades["fundamentals"] == "off"]
    assert (pd.to_datetime(baseline["signal_date"]) >= pd.Timestamp("2024-04-01")).all()


def test_financial_request_does_not_silently_accept_missing_later_page(tmp_path):
    class Response:
        def __init__(self, value):
            self.value = value
        def raise_for_status(self):
            pass
        def json(self):
            return self.value
    first = Response({"success": True, "code": 0, "result": {"pages": 2, "data": [{"REPORT_DATE": "2024-01-01"}]}})
    missing = Response({"success": False, "code": 9201})
    with patch("fundamental_data.requests.get", side_effect=[first, missing, missing]):
        with pytest.raises(RuntimeError, match="分页"):
            FundamentalData(tmp_path)._request("report", "ALL", "filter", "REPORT_DATE")
