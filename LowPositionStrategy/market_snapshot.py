"""收盘快照与板块资金流：东方财富公开行情接口，按交易日缓存。

只用于报告展示（行业、PE/PB、主力净流入），不参与策略信号计算。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd
import requests

from data import local_now

BASE = "https://push2.eastmoney.com/api/qt/clist/get"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
           "Referer": "https://quote.eastmoney.com/"}
A_SHARE_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
SNAPSHOT_FIELDS = "f12,f14,f2,f3,f9,f115,f23,f100,f6,f20,f21,f62"
FLOW_FIELDS = "f12,f14,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87"
INDUSTRY_FS = "m:90+t:2"

TECH_INDUSTRIES = {
    "半导体", "电子元件", "元件", "光学光电子", "消费电子", "电子化学品",
    "计算机设备", "软件开发", "IT服务", "互联网服务", "通信设备", "通信服务",
    "游戏", "军工电子",
}


def _paged(params: dict, timeout: float = 15, sleep: float = .05) -> list[dict]:
    """按 100 条一页抓完整列表；接口对 pz 有上限，必须翻页。"""
    rows, page = [], 1
    while page <= 80:
        payload = None
        for attempt in range(3):
            try:
                response = requests.get(BASE, params={**params, "pn": page, "pz": 100},
                                        headers=HEADERS, timeout=timeout)
                response.raise_for_status()
                payload = response.json()
                break
            except (requests.RequestException, ValueError) as exc:
                if attempt == 2:
                    raise RuntimeError(f"东方财富接口请求失败: {exc}") from exc
                time.sleep(.4)
        data = payload.get("data") or {}
        diff = data.get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        if not diff:
            break
        rows.extend(diff)
        total = int(data.get("total") or 0)
        if total and len(rows) >= total:
            break
        if len(diff) < 100:
            break
        page += 1
        time.sleep(sleep)
    return rows


def _cached(cache_dir: Path, name: str, date: str, builder, refresh: bool) -> pd.DataFrame:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{name}_{date}.csv"
    if path.exists() and not refresh:
        try:
            return pd.read_csv(path, dtype={"code": str})
        except (ValueError, OSError):
            pass
    df = builder()
    df.to_csv(path, index=False, encoding="utf-8-sig")
    return df


def fetch_snapshot(cache_dir, date: str, refresh: bool = False) -> pd.DataFrame:
    def build():
        rows = _paged({"po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f3",
                       "fs": A_SHARE_FS, "fields": SNAPSHOT_FIELDS})
        df = pd.DataFrame(rows).rename(columns={
            "f12": "code", "f14": "name", "f2": "price", "f3": "change_pct",
            "f9": "pe_dynamic", "f115": "pe_ttm", "f23": "pb", "f100": "industry",
            "f6": "amount", "f20": "market_cap", "f21": "float_cap", "f62": "main_inflow"})
        for col in ("price", "change_pct", "pe_dynamic", "pe_ttm", "pb", "amount", "market_cap", "float_cap", "main_inflow"):
            df[col] = pd.to_numeric(df.get(col), errors="coerce")
        df["code"] = df["code"].astype(str).str.zfill(6)
        df["industry"] = df["industry"].fillna("")
        return df

    return _cached(Path(cache_dir), "snapshot", date, build, refresh)


def fetch_sector_flow(cache_dir, date: str, refresh: bool = False) -> pd.DataFrame:
    def build():
        rows = _paged({"po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f62",
                       "fs": INDUSTRY_FS, "fields": FLOW_FIELDS})
        df = pd.DataFrame(rows).rename(columns={
            "f12": "board_code", "f14": "board", "f3": "change_pct", "f62": "main_inflow",
            "f184": "main_ratio", "f66": "super_large", "f69": "super_large_ratio",
            "f72": "large", "f75": "large_ratio", "f78": "medium", "f81": "medium_ratio",
            "f84": "small", "f87": "small_ratio"})
        for col in ("change_pct", "main_inflow", "main_ratio", "super_large", "large", "medium", "small",
                    "super_large_ratio", "large_ratio", "medium_ratio", "small_ratio"):
            df[col] = pd.to_numeric(df.get(col), errors="coerce")
        df = df.dropna(subset=["main_inflow"])
        return df.sort_values("main_inflow", ascending=False).reset_index(drop=True)

    return _cached(Path(cache_dir), "sector_flow", date, build, refresh)


def valuation_table(snapshot: pd.DataFrame, tech_only: bool = False) -> pd.DataFrame:
    """同行业相对估值分位：PE(TTM) 在所属行业内的百分位（0=最便宜）。"""
    df = snapshot.copy()
    df = df[df["pe_ttm"].notna() & (df["pe_ttm"] > 0) & df["industry"].ne("")]
    df["industry_pe_percentile"] = df.groupby("industry")["pe_ttm"].rank(pct=True)
    df["industry_pe_median"] = df.groupby("industry")["pe_ttm"].transform("median")
    df["industry_size"] = df.groupby("industry")["pe_ttm"].transform("size")
    if tech_only:
        df = df[df["industry"].isin(TECH_INDUSTRIES)]
    return df
