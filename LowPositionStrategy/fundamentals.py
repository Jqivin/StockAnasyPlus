"""按公告可用日期构建基本面面板，并对相同技术信号做估值/质量对照。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd

MODES = ("off", "value", "quality", "value_quality")
SCAN_MODES = ("off", "advisory", "value", "quality", "value_quality")


@dataclass(frozen=True)
class FundamentalConfig:
    industry_quantile: float = .40
    history_quantile: float = .40
    min_peers: int = 5
    min_history: int = 252
    history_years: int = 3
    require_history: bool = False
    min_roe: float = .08
    min_cash_coverage: float = .8
    max_debt_ratio: float = .65
    min_core_profit_ratio: float = .7
    max_profit_decline: float = -.20
    max_report_age: int = 300

    def __post_init__(self):
        if not 0 < self.industry_quantile <= 1 or not 0 < self.history_quantile <= 1:
            raise ValueError("估值分位阈值必须位于(0,1]")
        if self.min_peers < 3 or self.min_history < 20 or self.history_years < 1:
            raise ValueError("同行至少3只，历史至少20条，观察期至少1年")
        if not 0 <= self.min_roe <= 1 or self.min_cash_coverage < 0 or not 0 < self.max_debt_ratio < 1:
            raise ValueError("盈利质量参数无效")


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else np.nan
    except (TypeError, ValueError):
        return np.nan


def available_reports(rows):
    """无时刻的公告按次日可用；标明更新的财报推迟到更新次日，缺日期不猜。"""
    result = []
    for raw in rows:
        period = pd.to_datetime(raw.get("REPORT_DATE"), errors="coerce")
        notice = pd.to_datetime(raw.get("NOTICE_DATE"), errors="coerce")
        update = pd.to_datetime(raw.get("UPDATE_DATE"), errors="coerce")
        if pd.isna(period) or pd.isna(notice):
            continue
        if notice < period or (not pd.isna(update) and update < period):
            continue
        known = max(notice, update) if not pd.isna(update) else notice
        result.append({**raw, "period": period.normalize(),
                       "available": known.normalize() + pd.Timedelta(days=1)})
    return sorted(result, key=lambda r: (r["available"], r["period"]))


def _known(rows, date):
    latest = {}
    for row in rows:
        if row["available"] <= date:
            latest[row["period"]] = row
    return latest


def _ttm(records, period, field):
    row = records.get(period)
    if row is None:
        return np.nan
    current = _number(row.get(field))
    if period.month == 12:
        return current
    previous_year = pd.Timestamp(period.year - 1, 12, 31)
    same_period = period - pd.DateOffset(years=1)
    annual, previous = records.get(previous_year), records.get(same_period)
    if annual is None or previous is None:
        return np.nan
    return current + _number(annual.get(field)) - _number(previous.get(field))


def _snapshot(sources, date, config):
    main = _known(sources["main"], date)
    if not main:
        return {"financial_reason": "没有当时已公布的财报", "quality_allowed": False,
                "quality_data_ok": False, "financial_data_ok": False}
    period = max(main)
    latest = main[period]
    balance, cash = _known(sources["balance"], date), _known(sources["cashflow"], date)
    sheet = balance.get(period, {})
    profit = _ttm(main, period, "PARENTNETPROFIT")
    core = _ttm(main, period, "KCFJCXSYJLR")
    cf = _ttm(cash, period, "NETCASH_OPERATE")
    consolidated = _ttm(cash, period, "NETPROFIT")
    equity = _number(sheet.get("TOTAL_PARENT_EQUITY"))
    debt = _number(latest.get("ZCFZL")) / 100
    annuals = sorted((r for p, r in main.items() if p.month == 12 and p <= period), key=lambda r: r["period"])[-2:]
    roes = [_number(r.get("ROEJQ")) / 100 for r in annuals]
    annual_profits = [_number(r.get("KCFJCXSYJLR")) for r in annuals]
    # 两份年报必须连续；跳年数据不当作两年稳定。
    consecutive = len(annuals) == 2 and annuals[1]["period"].year - annuals[0]["period"].year == 1
    roe_ok = consecutive and all(math.isfinite(r) and r >= config.min_roe for r in roes)
    annual_ok = consecutive and all(math.isfinite(p) and p > 0 for p in annual_profits)
    core_ratio = core / profit if profit > 0 else np.nan
    coverage = cf / consolidated if consolidated > 0 else np.nan
    previous = main.get(period - pd.DateOffset(years=1), {})
    previous_core = _number(previous.get("KCFJCXSYJLR"))
    growth = _number(latest.get("KCFJCXSYJLR")) / previous_core - 1 if previous_core > 0 else np.nan
    fresh = (date - period).days <= config.max_report_age
    org = latest.get("ORG_TYPE", "")
    required = [profit, core, core_ratio, growth] + roes
    checks = [("财报过期", fresh), ("TTM归母/扣非亏损", profit > 0 and core > 0),
              ("两年扣非盈利不连续", annual_ok), ("两年ROE不足", roe_ok),
              ("非经常性损益占比偏高", core_ratio >= config.min_core_profit_ratio),
              ("扣非利润同比下滑过大", growth >= config.max_profit_decline)]
    if org == "银行":
        npl = _number(latest.get("NONPERLOAN")) / 100
        provision = _number(latest.get("BLDKBBL")) / 100
        capital = _number(latest.get("HXYJBCZL")) / 100
        required += [npl, provision, capital]
        checks += [("不良贷款率超过2%", npl <= .02), ("拨备覆盖率不足150%", provision >= 1.5),
                   ("核心一级资本充足率不足9%", capital >= .09)]
    elif org == "通用":
        required += [coverage, debt]
        checks += [("经营现金流覆盖利润不足", cf > 0 and coverage >= config.min_cash_coverage),
                   ("资产负债率偏高", debt <= config.max_debt_ratio)]
    else:
        checks.append(("当前版本暂不支持该类金融机构的质量筛选", False))
    data_ok = consecutive and all(math.isfinite(v) for v in required) and org in ("通用", "银行")
    failed = [label for label, ok in checks if not ok]
    if not data_ok:
        failed.insert(0, "质量指标缺失或口径不支持")
    available_dates = [latest["available"]] + ([sheet["available"]] if sheet else [])
    available_dates += [r["available"] for r in annuals]
    # 所有被使用的分期数据可用日期均不晚于date；显示最大值供审计。
    for source in (main, cash):
        for p in (period, period - pd.DateOffset(years=1), pd.Timestamp(period.year - 1, 12, 31)):
            if p in source:
                available_dates.append(source[p]["available"])
    return {"report_date": period, "financial_available_date": max(available_dates),
            "org_type": org, "profit_ttm": profit, "core_profit_ttm": core,
            "equity": equity, "core_profit_ratio": core_ratio, "cash_coverage": coverage,
            "roe_min_2y": min(roes) if len(roes) == 2 else np.nan,
            "debt_ratio": debt, "core_profit_yoy": growth,
            "quality_allowed": not failed, "quality_data_ok": data_ok,
            "financial_data_ok": fresh and math.isfinite(profit) and profit > 0,
            "financial_reason": "；".join(failed) if failed else "盈利质量通过"}


def stock_panel(bundle, config):
    values = pd.DataFrame(bundle["valuation"])
    if values.empty:
        raise ValueError("历史市值为空")
    values["date"] = pd.to_datetime(values["TRADE_DATE"], errors="raise").dt.normalize()
    values = values.drop_duplicates("date").sort_values("date")
    for col in ("TOTAL_MARKET_CAP", "CLOSE_PRICE", "TOTAL_SHARES"):
        values[col] = pd.to_numeric(values[col], errors="coerce")
    sources = {k: available_reports(bundle[k]) for k in ("main", "balance", "cashflow")}
    dates = sorted({row["available"] for rows in sources.values() for row in rows})
    snapshots = [{"date": date, **_snapshot(sources, date, config)} for date in dates if date <= values["date"].max()]
    if not snapshots:
        raise ValueError("请求区间没有可用的已公告财报")
    financial = pd.DataFrame(snapshots)
    df = pd.merge_asof(values, financial, on="date", direction="backward")
    fresh = (df["date"] - pd.to_datetime(df["report_date"])).dt.days <= config.max_report_age
    df["financial_data_ok"] = df["financial_data_ok"].fillna(False).astype(bool) & fresh
    df["quality_allowed"] = df["quality_allowed"].fillna(False).astype(bool) & fresh
    df["quality_data_ok"] = df["quality_data_ok"].fillna(False).astype(bool) & fresh
    df.loc[~fresh, "financial_reason"] = "没有已公告财报或财报过期"
    valid_cap = df["TOTAL_MARKET_CAP"] > 0
    df["pe_ttm"] = (df["TOTAL_MARKET_CAP"] / df["profit_ttm"]).where(valid_cap & df["financial_data_ok"])
    df["pb"] = (df["TOTAL_MARKET_CAP"] / df["equity"]).where(valid_cap & (df["equity"] > 0) & fresh)
    df["valuation_metric"] = np.where(df["org_type"] == "银行", "pb", "pe_ttm")
    df["valuation_value"] = np.where(df["org_type"] == "银行", df["pb"], df["pe_ttm"])
    historical = df.set_index("date")["valuation_value"]
    window = f"{config.history_years * 365}D"
    rolling = historical.rolling(window, min_periods=config.min_history)
    df["history_percentile"] = rolling.rank(pct=True).to_numpy()
    df["history_count"] = historical.rolling(window, min_periods=1).count().to_numpy()
    df["industry"] = df["BOARD_NAME"].fillna("")
    df["code"] = bundle["code"]
    return df


def add_peer_ranks(panels, config):
    if not panels:
        return {}
    all_rows = pd.concat(panels.values(), ignore_index=True)
    # 同日、同行业、同种指标比较；不能用未来同行估值填补当前截面。
    valid = ((all_rows["industry"] != "") & (all_rows["valuation_value"] > 0)
             & all_rows["financial_data_ok"])
    subset = all_rows.loc[valid]
    group = subset.groupby(["date", "industry", "valuation_metric"])["valuation_value"]
    all_rows["peer_count"] = 0
    all_rows["industry_percentile"] = np.nan
    all_rows.loc[valid, "peer_count"] = group.transform("count")
    all_rows.loc[valid, "industry_percentile"] = group.rank(pct=True, method="average")
    all_rows["value_data_ok"] = all_rows["peer_count"] >= config.min_peers
    all_rows["value_allowed"] = (all_rows["value_data_ok"]
                                 & (all_rows["industry_percentile"] <= config.industry_quantile))
    if config.require_history:
        all_rows["value_data_ok"] &= all_rows["history_percentile"].notna()
        all_rows["value_allowed"] &= all_rows["value_data_ok"] & (all_rows["history_percentile"] <= config.history_quantile)
    return {code: df.sort_values("date").reset_index(drop=True) for code, df in all_rows.groupby("code")}


def decision(row, mode, config=None):
    if mode not in SCAN_MODES:
        raise ValueError(f"未知基本面模式: {mode}")
    if mode == "off":
        return True, "未启用基本面过滤"
    if mode == "advisory":
        return True, advisory_score(row)[2]
    if row is None:
        return False, "财务/市值数据缺失"
    reasons = []
    if mode in ("value", "value_quality") and not bool(row.get("value_allowed", False)):
        if not bool(row.get("value_data_ok", False)):
            reasons.append("估值样本不足：同行或历史数据不足")
        else:
            reasons.append("行业相对估值或自身历史估值未进入低位")
    if mode in ("quality", "value_quality") and not bool(row.get("quality_allowed", False)):
        reasons.append(str(row.get("financial_reason", "盈利质量未通过")))
    return not reasons, "；".join(reasons) if reasons else "基本面过滤通过"


def advisory_score(row):
    """只参与排序；缺失记中性分并明确标注，不视为估值便宜或盈利合格。"""
    if row is None:
        return 50., "缺失", "基本面仅评分：财务/市值缺失，未获基本面确认"
    def flag(name):
        value = row.get(name, False)
        return pd.notna(value) and bool(value)
    scores, notes = [], []
    if flag("quality_data_ok"):
        scores.append(100. if flag("quality_allowed") else 20.)
        notes.append(str(row.get("financial_reason", "盈利质量未通过")))
    else:
        notes.append("盈利质量资料不完整，未获确认")
        if pd.notna(row.get("financial_reason")):
            notes.append(str(row["financial_reason"]))
    percentile = _number(row.get("industry_percentile"))
    if flag("value_data_ok") and math.isfinite(percentile):
        scores.append(100 * (1 - percentile))
        notes.append(f"同行估值分位{percentile:.0%}")
    else:
        notes.append("同行估值资料不足，未获确认")
    status = "完整" if len(scores) == 2 else "部分" if scores else "缺失"
    return sum(scores) / len(scores) if scores else 50., status, "基本面仅评分：" + "；".join(notes)


def row_on(panel, asof):
    if panel is None or panel.empty:
        return None
    rows = panel[panel["date"] == pd.Timestamp(asof)]
    return rows.iloc[-1] if not rows.empty else None


def build_panels(provider, stocks, start, end, config, workers=4, progress=print):
    panels, errors = {}, []
    valuation_start = pd.Timestamp(start) - pd.DateOffset(years=config.history_years)
    def work(stock):
        return stock_panel(provider.fetch(stock["code"], valuation_start, end), config)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(work, s): s for s in stocks}
        for i, future in enumerate(as_completed(futures), 1):
            code = futures[future]["code"]
            try:
                panels[code] = future.result()
            except Exception as exc:
                errors.append({"code": code, "status": "fundamental_error", "reason": str(exc)})
            if i % 25 == 0 or i == len(stocks):
                progress(f"基本面 {i}/{len(stocks)}，成功 {len(panels)}，失败 {len(errors)}")
    return add_peer_ranks(panels, config), errors
