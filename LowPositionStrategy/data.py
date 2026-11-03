"""公开行情接口、沪深股票池和前复权缓存；失败不会伪装成有效行情。"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from config import ROOT

SHANGHAI = timezone(timedelta(hours=8))
FIELDS = ["日期", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]
PREFIXES = ("000", "001", "002", "003", "600", "601", "603", "605", "300", "301", "688", "689")


def local_now():
    return datetime.now(SHANGHAI)


def completed_date(now=None):
    """15:10以前排除当日未完成/尚未稳定的日线；节假日由基准实际日线确定。"""
    now = now or local_now()
    day = now.date()
    return day - timedelta(days=1) if (now.hour, now.minute) < (15, 10) else day


def normalize_code(code):
    code = str(code).strip().upper()
    code = re.sub(r"^(SH|SZ)", "", code)
    code = re.sub(r"\.(SH|SZ)$", "", code)
    if not re.fullmatch(r"\d{6}", code) or not code.startswith(PREFIXES):
        raise ValueError(f"不是支持的沪深A股代码: {code!r}")
    return code


def symbol_for(code):
    return ("sh" if code.startswith("6") else "sz") + code


def clean_bars(frame):
    missing = set(FIELDS[:-1]) - set(frame.columns)
    if missing:
        raise ValueError(f"行情缺少字段: {sorted(missing)}")
    df = frame.copy()
    df["日期"] = pd.to_datetime(df["日期"], errors="raise").dt.normalize()
    if "成交额" not in df:
        df["成交额"] = df["收盘"].astype(float) * df["成交量"].astype(float)
    for col in FIELDS[1:]:
        df[col] = pd.to_numeric(df[col], errors="raise")
    if df[FIELDS].isna().any().any():
        raise ValueError("行情含缺失值")
    if ((df[["开盘", "最高", "最低", "收盘"]] <= 0).any().any()
            or (df[["成交量", "成交额"]] < 0).any().any()
            or (df["最高"] < df[["开盘", "收盘", "最低"]].max(axis=1)).any()
            or (df["最低"] > df[["开盘", "收盘", "最高"]].min(axis=1)).any()):
        raise ValueError("行情价格/量额不合法")
    return df[FIELDS].drop_duplicates("日期", keep="last").sort_values("日期").reset_index(drop=True)


class MarketData:
    def __init__(self, cache_dir=None, offline=False, refresh=False, timeout=12):
        self.cache_dir = Path(cache_dir or ROOT / "output" / "cache")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline, self.refresh, self.timeout = offline, refresh, timeout

    def history(self, symbol, start, end):
        """股票/指数日线。股票为前复权，成交量为股，成交额为元。"""
        if not re.fullmatch(r"(sh|sz)\d{6}", symbol):
            raise ValueError("无效行情标识")
        start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
        if start > end:
            raise ValueError("行情起始日不能晚于结束日")
        csv = self.cache_dir / f"{symbol}_qfq.csv"
        meta_path = csv.with_suffix(".json")
        if csv.exists() and meta_path.exists() and not self.refresh:
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                covered = (meta.get("schema") == 1 and meta.get("adjust") == "qfq"
                           and meta["start"] <= start.strftime("%Y-%m-%d")
                           and meta["end"] >= end.strftime("%Y-%m-%d"))
                fresh = meta.get("fetched_day") == local_now().date().isoformat()
                if covered and (self.offline or fresh):
                    df = clean_bars(pd.read_csv(csv))
                    df.attrs.update(meta)
                    return df[df["日期"].between(start, end)].reset_index(drop=True)
            except (ValueError, KeyError, OSError):
                if self.offline:
                    raise ValueError(f"{symbol}: 离线缓存损坏，请联网使用--refresh更新")
        if self.offline:
            raise ValueError(f"{symbol}: 离线缓存缺失或未覆盖请求区间")
        pieces, name, estimated = [], "", False
        cursor = start
        while cursor <= end:
            until = min(cursor + pd.Timedelta(days=365), end)
            payload, last_error = None, None
            for attempt in range(2):
                try:
                    response = requests.get(
                        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
                        params={"param": f"{symbol},day,{cursor:%Y-%m-%d},{until:%Y-%m-%d},640,qfq"},
                        timeout=self.timeout,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if payload.get("code", 0) != 0:
                        raise ValueError(str(payload.get("msg", "行情服务错误")))
                    node = payload["data"][symbol]
                    break
                except (requests.RequestException, ValueError, KeyError) as exc:
                    last_error, payload = exc, None
                    if attempt == 0:
                        time.sleep(0.25)
            if payload is None:
                raise RuntimeError(f"{symbol} 行情请求失败: {last_error}")
            qt = node.get("qt", {}).get(symbol, [])
            if len(qt) > 1:
                name = qt[1]
            parsed = []
            for row in node.get("qfqday", node.get("day", [])):
                volume = float(row[5]) * 100
                amount_available = len(row) > 8 and row[8] not in ("", None)
                amount = float(row[8]) * 10000 if amount_available else float(row[2]) * volume
                estimated = estimated or not amount_available
                parsed.append([row[0], row[1], row[3], row[4], row[2], volume, amount])
            if parsed:
                pieces.append(pd.DataFrame(parsed, columns=FIELDS))
            cursor = until + pd.Timedelta(days=1)
        if not pieces:
            raise ValueError(f"{symbol} 未返回日线数据")
        df = clean_bars(pd.concat(pieces, ignore_index=True))
        df = df[df["日期"].between(start, end)].reset_index(drop=True)
        if df.empty:
            raise ValueError(f"{symbol} 请求区间无数据")
        meta = {"schema": 1, "adjust": "qfq", "source": "tencent", "symbol": symbol,
                "name": name, "amount_estimated": estimated,
                "start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d"),
                "fetched_day": local_now().date().isoformat(), "fetched_at": local_now().isoformat()}
        df.to_csv(csv, index=False, encoding="utf-8-sig")
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        df.attrs.update(meta)
        return df

    def stock_pool(self, pool="mainboard", custom=None, pool_file=None):
        """沪深股票列表；不使用当日强势榜替换低位股票池。"""
        if custom:
            return [{"code": c, "name": ""} for c in sorted({normalize_code(c) for c in custom})]
        if pool_file:
            df = pd.read_csv(pool_file, dtype=str).rename(columns={"代码": "code", "名称": "name"})
            if "code" not in df:
                raise ValueError("股票池CSV必须有code或代码列")
            df["code"] = df["code"].map(normalize_code)
            if "name" not in df:
                df["name"] = ""
        else:
            path = self.cache_dir / "universe.csv"
            fresh = path.exists() and datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI).date() == local_now().date()
            if path.exists() and (self.offline or (fresh and not self.refresh)):
                df = pd.read_csv(path, dtype=str).fillna("")
            elif self.offline:
                raise ValueError("离线模式没有股票池缓存，请提供--custom或--pool-file")
            else:
                from mootdx.quotes import Quotes
                client = Quotes.factory(market="std", timeout=self.timeout, auto_retry=False, raise_exception=True)
                frames = []
                try:
                    for market in (0, 1):
                        part = client.stocks(market=market)
                        if part is None or part.empty:
                            raise ValueError(f"无法获取市场{market}的股票列表")
                        frames.append(part[["code", "name"]])
                finally:
                    if hasattr(client, "client"):
                        client.client.disconnect()
                df = pd.concat(frames, ignore_index=True)
                df["code"] = df["code"].astype(str).str.zfill(6)
                df = df[df["code"].str.startswith(PREFIXES)]
                df.to_csv(path, index=False, encoding="utf-8-sig")
        df = df.fillna("").drop_duplicates("code")
        if pool == "mainboard":
            df = df[df["code"].str.startswith(("000", "001", "002", "003", "600", "601", "603", "605"))]
        df = df[~df["name"].str.contains(r"ST|退|^PT", case=False, regex=True)]
        return df[["code", "name"]].sort_values("code").to_dict("records")
