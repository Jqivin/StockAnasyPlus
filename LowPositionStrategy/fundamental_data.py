"""东方财富公开财报与历史市值；保留公告/更新日期，不使用接口回填的PE。"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd
import requests

from data import local_now, normalize_code

MAIN_COLUMNS = "SECUCODE,REPORT_DATE,NOTICE_DATE,UPDATE_DATE,ORG_TYPE,PARENTNETPROFIT,KCFJCXSYJLR,TOTALOPERATEREVE,ROEJQ,ZCFZL,NONPERLOAN,BLDKBBL,HXYJBCZL"
BALANCE_COLUMNS = "SECUCODE,REPORT_DATE,NOTICE_DATE,UPDATE_DATE,TOTAL_PARENT_EQUITY,TOTAL_ASSETS,TOTAL_LIABILITIES"
CASH_COLUMNS = "SECUCODE,REPORT_DATE,NOTICE_DATE,UPDATE_DATE,NETCASH_OPERATE,NETPROFIT"
VALUE_COLUMNS = "SECURITY_CODE,TRADE_DATE,BOARD_NAME,TOTAL_MARKET_CAP,CLOSE_PRICE,TOTAL_SHARES"


class FundamentalData:
    def __init__(self, cache_dir, offline=False, refresh=False, timeout=12):
        self.root = Path(cache_dir) / "fundamentals"
        self.root.mkdir(parents=True, exist_ok=True)
        self.offline, self.refresh, self.timeout = offline, refresh, timeout

    def _request(self, report, columns, filters, sort):
        rows, page, pages = [], 1, 1
        while page <= pages:
            error = None
            for attempt in range(2):
                try:
                    response = requests.get(
                        "https://datacenter.eastmoney.com/securities/api/data/v1/get",
                        params={"reportName": report, "columns": columns, "filter": filters,
                                "pageSize": 500, "pageNumber": page, "sortColumns": sort,
                                "sortTypes": "-1", "source": "HSF10", "client": "PC"},
                        timeout=self.timeout,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if payload.get("code") == 9201:  # 服务明确返回空数据
                        if page == 1:
                            return []
                        raise ValueError(f"{report}: 后续分页缺失，拒绝保存不完整缓存")
                    result = payload.get("result")
                    if not payload.get("success") or not isinstance(result, dict):
                        raise ValueError(f"{report}: {payload.get('message', '返回格式错误')}")
                    batch = result.get("data")
                    pages = int(result.get("pages", 1))
                    if not isinstance(batch, list) or (pages > 0 and not batch):
                        raise ValueError(f"{report}: 分页数据不完整")
                    rows.extend(batch)
                    error = None
                    break
                except (ValueError, requests.RequestException) as exc:
                    error = exc
                    if attempt == 0:
                        time.sleep(.25)
            if error is not None:
                raise RuntimeError(f"财务接口请求失败: {error}")
            page += 1
        return rows

    def fetch(self, code, valuation_start, end):
        code = normalize_code(code)
        start, end = pd.Timestamp(valuation_start).normalize(), pd.Timestamp(end).normalize()
        path = self.root / f"{code}.json"
        if path.exists() and not self.refresh:
            try:
                bundle = json.loads(path.read_text(encoding="utf-8"))
                covered = (bundle.get("schema") == 1 and bundle.get("code") == code and bundle["start"] <= str(start.date())
                           and bundle["end"] >= str(end.date()) and all(k in bundle for k in ("main", "balance", "cashflow", "valuation")))
                fresh = bundle.get("fetched_day") == local_now().date().isoformat()
                if covered and (self.offline or fresh):
                    return bundle
            except (ValueError, KeyError, OSError):
                if self.offline:
                    raise ValueError(f"{code}: 财务缓存损坏")
        if self.offline:
            raise ValueError(f"{code}: 财务缓存缺失或未覆盖区间")
        secucode = code + (".SH" if code.startswith("6") else ".SZ")
        # TTM需要前年同期和上一完整年度，ROE检查需要两个已公布年报。
        report_start = start - pd.DateOffset(years=3)
        report_filter = f'(SECUCODE="{secucode}")(REPORT_DATE>=\'{report_start:%Y-%m-%d}\')(REPORT_DATE<=\'{end:%Y-%m-%d}\')'
        main = self._request("RPT_F10_FINANCE_MAINFINADATA", MAIN_COLUMNS, report_filter, "REPORT_DATE")
        if not main:
            raise ValueError(f"{code}: 没有正式财报记录")
        org = main[0].get("ORG_TYPE", "")
        balance, cashflow = [], []
        if org in ("通用", "银行"):
            report = "RPT_F10_FINANCE_BBALANCE" if org == "银行" else "RPT_F10_FINANCE_GBALANCE"
            balance = self._request(report, BALANCE_COLUMNS, report_filter, "REPORT_DATE")
            if not balance:
                raise ValueError(f"{code}: 缺少资产负债表")
            if org == "通用":
                cashflow = self._request("RPT_F10_FINANCE_GCASHFLOW", CASH_COLUMNS, report_filter, "REPORT_DATE")
                if not cashflow:
                    raise ValueError(f"{code}: 缺少现金流量表")
        value_filter = f'(SECUCODE="{secucode}")(TRADE_DATE>=\'{start:%Y-%m-%d}\')(TRADE_DATE<=\'{end:%Y-%m-%d}\')'
        valuation = self._request("RPT_VALUEANALYSIS_DET", VALUE_COLUMNS, value_filter, "TRADE_DATE")
        if not valuation:
            raise ValueError(f"{code}: 没有历史市值数据")
        bundle = {"schema": 1, "code": code, "start": str(start.date()), "end": str(end.date()),
                  "source": "eastmoney", "fetched_day": local_now().date().isoformat(),
                  "fetched_at": local_now().isoformat(), "main": main,
                  "balance": balance, "cashflow": cashflow, "valuation": valuation}
        # 单文件替换，避免进程中断留下半份可用缓存。
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        temporary.replace(path)
        return bundle
