"""收盘扫描 HTML 报告：低谷区间、低估科技股、重点观察、K线、板块资金流。

报告只做展示与筛选，不改变策略信号；估值与资金流来自东方财富公开接口，
K线复用扫描缓存（腾讯前复权日线）。
"""
from __future__ import annotations

import html
import json
import math
from pathlib import Path

import pandas as pd

from data import ROOT, local_now
from market_snapshot import TECH_INDUSTRIES, fetch_sector_flow, fetch_snapshot, valuation_table

ECHARTS_URLS = (
    "https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js",
    "https://unpkg.com/echarts@5.5.0/dist/echarts.min.js",
    "https://registry.npmmirror.com/echarts/5.5.0/files/dist/echarts.min.js",
)

UP, DOWN = "#f04438", "#12b76a"


def _echarts_source(cache_dir: Path) -> tuple[str, bool]:
    """返回 (内联JS或CDN地址, 是否内联)。优先下载一次并缓存，离线时退回CDN。"""
    asset = cache_dir / "report_assets" / "echarts.min.js"
    if asset.exists() and asset.stat().st_size > 500_000:
        return asset.read_text(encoding="utf-8"), True
    import requests

    for url in ECHARTS_URLS:
        try:
            response = requests.get(url, timeout=20)
            response.raise_for_status()
            text = response.text
            if len(text) > 500_000 and "echarts" in text[:2000]:
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.write_text(text, encoding="utf-8")
                return text, True
        except Exception:  # noqa: BLE001
            continue
    return ECHARTS_URLS[0], False


def _load_bars(cache_dir: Path, codes: list[str], limit: int = 120) -> dict:
    stocks = {}
    for code in codes:
        symbol = ("sh" if code[0] == "6" else "sz") + code
        path = cache_dir / f"{symbol}_qfq.csv"
        if not path.exists():
            continue
        try:
            df = pd.read_csv(path)
            df = df.dropna(subset=["开盘", "最高", "最低", "收盘"]).tail(limit)
            if len(df) < 20:
                continue
            stocks[code] = {
                "d": [str(x)[:10] for x in df["日期"]],
                "o": [round(float(x), 3) for x in df["开盘"]],
                "c": [round(float(x), 3) for x in df["收盘"]],
                "l": [round(float(x), 3) for x in df["最低"]],
                "h": [round(float(x), 3) for x in df["最高"]],
                "v": [int(float(x)) for x in df["成交量"]],
            }
        except Exception:  # noqa: BLE001
            continue
    return stocks


def _num(value, digits=2, default="—"):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(value):
        return default
    return f"{value:,.{digits}f}"


def _yi(value, digits=2):
    try:
        return f"{float(value) / 1e8:,.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _pct(value, digits=2):
    try:
        return f"{float(value):+.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _cls(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return ""
    return "up" if value > 0 else ("down" if value < 0 else "")


def _row(code, name, cells, note=""):
    name = html.escape(str(name))
    return (f'<tr onclick="showChart(\'{code}\')" title="{html.escape(note)}">'
            f'<td class="mono">{code}</td><td>{name}</td>' + "".join(cells) + "</tr>")


def _index_mas(cache_dir: Path, date: str) -> tuple:
    path = cache_dir / "sh000001_qfq.csv"
    if not path.exists():
        return None, None
    try:
        df = pd.read_csv(path)
        df = df[df["日期"].astype(str) <= str(date)]
        close = pd.to_numeric(df["收盘"], errors="coerce")
        return float(close.rolling(20).mean().iloc[-1]), float(close.rolling(60).mean().iloc[-1])
    except Exception:  # noqa: BLE001
        return None, None


def build_report(scan_dir, cache_dir=None, date=None, refresh=False, chart_limit=90) -> Path:
    scan_dir = Path(scan_dir)
    cache_dir = Path(cache_dir or ROOT / "output" / "cache")
    summary = json.loads((scan_dir / "summary.json").read_text(encoding="utf-8"))
    market = summary.get("market", {})
    date = date or market.get("date") or local_now().date().isoformat()

    watch = pd.read_csv(scan_dir / "watchlist.csv", dtype={"code": str})
    signals = pd.read_csv(scan_dir / "signals.csv", dtype={"code": str})
    for frame in (watch, signals):
        if not frame.empty:
            frame["code"] = frame["code"].astype(str).str.zfill(6)
            for col in ("score", "position", "rsi", "volume_ratio", "amount20", "close", "atr_pct"):
                if col in frame:
                    frame[col] = pd.to_numeric(frame[col], errors="coerce")

    snapshot, flow = None, None
    try:
        snapshot = fetch_snapshot(cache_dir, date, refresh)
    except Exception as exc:  # noqa: BLE001
        print(f"  估值快照获取失败：{exc}")
    try:
        flow = fetch_sector_flow(cache_dir, date, refresh)
        if flow is not None and not flow.empty:
            base = flow["board"].astype(str).str.replace(r"[ⅡⅢⅣ]+$", "", regex=True)
            drop = flow["board"].astype(str).str.endswith(("Ⅱ", "Ⅲ", "Ⅳ")) & base.isin(set(flow["board"].astype(str)))
            flow = flow[~drop].reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  板块资金流获取失败：{exc}")

    if snapshot is not None:
        snapshot = snapshot[["code", "name", "change_pct", "industry", "pe_ttm", "pb", "market_cap"]]
        drop_cols = [c for c in ("industry", "pe_ttm", "pb", "market_cap", "change_pct") if c in watch.columns]
        watch = watch.drop(columns=drop_cols).merge(snapshot.drop(columns=["name"]), on="code", how="left")
    else:
        for col in ("change_pct", "industry", "pe_ttm", "pb", "market_cap"):
            watch[col] = float("nan")

    watch = watch.sort_values(["score", "position", "code"], ascending=[False, True, True]).reset_index(drop=True)
    signal_codes = set(signals["code"]) if not signals.empty else set()

    # 重点观察：信号 + 评分最高 + 接近触发（评分>=90），最多 20 只
    focus_parts = [signals]
    if not watch.empty:
        focus_parts.append(watch.head(12))
        focus_parts.append(watch[watch["score"] >= 90].head(10))
    focus = pd.concat([f for f in focus_parts if not f.empty], ignore_index=True) if any(
        not f.empty for f in focus_parts) else pd.DataFrame()
    if not focus.empty:
        focus = focus.drop_duplicates("code").head(20).reset_index(drop=True)

    # 低估科技股：低位观察里、属于科技行业、PE(TTM) 为正在行业内偏便宜的
    tech = pd.DataFrame()
    if snapshot is not None and not watch.empty:
        valued = valuation_table(snapshot, tech_only=True)
        tech = watch[watch["code"].isin(set(valued["code"]))].merge(
            valued[["code", "industry_pe_percentile", "industry_pe_median", "industry_size"]], on="code", how="left")
        tech = tech[(tech["pe_ttm"] > 0) & tech["industry_pe_percentile"].notna()]
        tech = tech.sort_values(["industry_pe_percentile", "score"], ascending=[True, False]).head(30)

    # 嵌入 K 线：重点观察 + 低谷前 40 + 科技前 25，去重后截断
    chart_codes = []
    for frame in (focus, watch.head(40), tech.head(25)):
        if frame is not None and not frame.empty:
            chart_codes.extend(str(c) for c in frame["code"])
    seen, ordered = set(), []
    for code in chart_codes:
        if code not in seen:
            seen.add(code)
            ordered.append(code)
    ordered = ordered[:chart_limit]
    bars = _load_bars(cache_dir, ordered)
    pool = pd.concat([f for f in (signals, watch) if not f.empty], ignore_index=True) if (not signals.empty or not watch.empty) else pd.DataFrame()
    names = {str(r["code"]): str(r["name"]) for _, r in pool.drop_duplicates("code").iterrows()} if not pool.empty else {}
    for code, payload in bars.items():
        payload["n"] = names.get(code, code)
    data = {"stocks": bars}
    data_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")

    # 为避免过度抽象，表格逐段手工拼接
    def stock_row(r):
        code = str(r["code"])
        name = html.escape(str(r.get("name", code)))
        chg = r.get("change_pct")
        pos = r.get("position")
        pos_txt = f"{float(pos) * 100:.0f}%" if pd.notna(pos) else "—"
        pe = r.get("pe_ttm")
        pe_txt = "亏损" if pd.notna(pe) and float(pe) < 0 else _num(pe, 1)
        cells = [
            f'<td class="mono">{code}</td>',
            f"<td>{name}</td>",
            f'<td class="hide-sm">{html.escape(str(r.get("industry") or "—"))}</td>',
            f'<td class="num">{_num(r.get("close"))}</td>',
            f'<td class="num {_cls(chg)}">{_pct(chg)}</td>',
            f'<td class="num">{pos_txt}</td>',
            f'<td class="num">{_num(r.get("rsi"), 1)}</td>',
            f'<td class="num">{_num(r.get("volume_ratio"), 2)}</td>',
            f'<td class="num">{_yi(r.get("amount20"))}</td>',
            f'<td class="num">{pe_txt}</td>',
            f'<td class="num"><b>{_num(r.get("score"), 0)}</b></td>',
            '<td><span class="btn">K线</span></td>',
        ]
        return (f'<tr onclick="showChart(\'{code}\')"><td class="mono">{code}</td><td>{name}</td>'
                + "".join(cells[2:]) + "</tr>")
    def table_html(frame, cols, empty):
        if frame is None or frame.empty:
            return f'<p class="empty">{empty}</p>'
        head = "".join(f"<th>{c}</th>" for c in cols)
        body = "".join(stock_row(r) for _, r in frame.iterrows())
        return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'

    columns = ["代码", "名称", "行业", "收盘", "涨跌", "120日位置", "RSI", "量比", "20日额(亿)", "PE(TTM)", "评分", "图"]
    focus_html = table_html(focus, columns, "今日没有转强信号，也没有接近触发的候选。")
    low_html = table_html(watch.head(40), columns,
                          "今日没有满足低位与流动性条件的观察股。")
    if not watch.empty:
        low_html += (f'<p class="note">共 {len(watch)} 只处于低位观察区间，此处按评分排序展示前 40 只；'
                     f'完整清单见 scan 输出目录的 watchlist.csv。</p>')

    tech_html = '<p class="empty">缺少估值快照，无法筛选低估科技股。</p>'
    if not tech.empty:
        rows = []
        for _, r in tech.iterrows():
            code = str(r["code"])
            rows.append(
                f'<tr onclick="showChart(\'{code}\')"><td class="mono">{code}</td>'
                f'<td>{html.escape(str(r["name"]))}</td>'
                f'<td>{html.escape(str(r["industry"]))}</td>'
                f'<td class="num">{_num(r["pe_ttm"], 1)}</td>'
                f'<td class="num">{_num(r.get("industry_pe_median"), 1)}</td>'
                f'<td class="num">{_num(float(r["industry_pe_percentile"]) * 100, 0)}%</td>'
                f'<td class="num">{float(r["position"]) * 100:.0f}%</td>'
                f'<td class="num">{_pct(r.get("change_pct"))}</td>'
                f'<td class="num"><b>{_num(r["score"], 0)}</b></td>'
                f'<td><span class="btn">K线</span></td></tr>')
        tech_html = ('<div class="scroll"><table><thead><tr><th>代码</th><th>名称</th><th>行业</th>'
                     '<th>PE(TTM)</th><th>行业中位PE</th><th>行业分位</th><th>120日位置</th><th>涨跌</th>'
                     f'<th>评分</th><th>图</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')

    flow_html = '<p class="empty">板块资金流获取失败。</p>'
    flow_json = "[]"
    if flow is not None and not flow.empty:
        flow = flow.sort_values("main_inflow", ascending=False)
        top = flow.head(20)
        bottom = flow.tail(20).iloc[::-1]
        rows = []
        for _, r in pd.concat([top, bottom]).iterrows():
            rows.append(
                f'<tr><td>{html.escape(str(r["board"]))}</td>'
                f'<td class="num {_cls(r["change_pct"])}">{_pct(r["change_pct"])}</td>'
                f'<td class="num {_cls(r["main_inflow"])}">{_yi(r["main_inflow"])}</td>'
                f'<td class="num">{_num(r.get("main_ratio"), 2)}%</td>'
                f'<td class="num">{_yi(r.get("super_large"))}</td>'
                f'<td class="num">{_yi(r.get("large"))}</td></tr>')
        flow_html = ('<div class="scroll tall"><table><thead><tr><th>板块</th><th>涨跌</th>'
                     '<th>主力净流入(亿)</th><th>主力占比</th><th>超大单(亿)</th><th>大单(亿)</th>'
                     f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
        flow_json = json.dumps([
            {"b": str(r["board"]), "v": round(float(r["main_inflow"]) / 1e8, 2)}
            for _, r in flow.iterrows()], ensure_ascii=False)

    market_ok = bool(market.get("allowed"))
    state = "通过" if market_ok else "未通过（信号降级为观察）"
    ma20, ma60 = market.get("ma20"), market.get("ma60")
    if ma20 is None or ma60 is None:
        c20, c60 = _index_mas(cache_dir, date)
        ma20 = ma20 if ma20 is not None else c20
        ma60 = ma60 if ma60 is not None else c60
    echarts_js, inlined = _echarts_source(cache_dir)

    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A股收盘扫描报告 · {html.escape(date)}</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--line:#e6e8ec;--text:#1f2329;--muted:#6b7280;--up:{UP};--down:{DOWN};--accent:#2f6fed}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}}
header{{background:linear-gradient(135deg,#1f2a44,#2f4f8f);color:#fff;padding:26px 32px}}
header h1{{margin:0 0 6px;font-size:22px;font-weight:650}}
header .meta{{color:#c9d6ee;font-size:13px}}
header .metrics{{display:flex;flex-wrap:wrap;gap:14px;margin-top:16px}}
header .metric{{background:rgba(255,255,255,.12);border-radius:10px;padding:8px 14px;min-width:130px}}
header .metric span{{display:block;font-size:12px;color:#c9d6ee}}
header .metric b{{font-size:17px}}
.warn{{color:#ffd7a8}} .ok{{color:#9be2b6}}
main{{max-width:1420px;margin:0 auto;padding:22px 20px 60px}}
section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-bottom:18px}}
section h2{{margin:0 0 4px;font-size:17px}}
section .sub{{color:var(--muted);font-size:12.5px;margin:0 0 14px}}
.scroll{{overflow:auto;max-height:560px;border:1px solid var(--line);border-radius:10px}}
.scroll.tall{{max-height:620px}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
thead th{{position:sticky;top:0;background:#f1f3f7;z-index:1;text-align:left;padding:8px 10px;white-space:nowrap;color:#414755;font-weight:600}}
tbody td{{padding:7px 10px;border-top:1px solid #f0f1f4;white-space:nowrap}}
tbody tr{{cursor:pointer}}
tbody tr:hover{{background:#f4f8ff}}
.num{{text-align:right;font-variant-numeric:tabular-nums}}
.mono{{font-family:ui-monospace,Consolas,monospace}}
.up{{color:var(--up)}} .down{{color:var(--down)}}
.btn{{display:inline-block;padding:1px 8px;border:1px solid #c9d4ea;border-radius:6px;color:var(--accent);font-size:12px}}
.empty{{color:var(--muted);padding:8px 2px}}
.note{{color:var(--muted);font-size:12.5px;margin:6px 0 12px}}
.search{{padding:7px 10px;border:1px solid var(--line);border-radius:8px;width:260px;margin-bottom:10px}}
#modal{{display:none;position:fixed;inset:0;background:rgba(17,24,39,.55);z-index:99;align-items:center;justify-content:center;padding:24px}}
#modal.open{{display:flex}}
.sheet{{background:#fff;border-radius:14px;width:min(1080px,96vw);height:min(720px,92vh);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 60px rgba(0,0,0,.3)}}
.sheet .bar{{display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line)}}
.sheet .bar b{{font-size:15px}}
.sheet .bar button{{border:0;background:#eef1f6;border-radius:8px;padding:6px 12px;cursor:pointer}}
#chart{{flex:1;min-height:0;position:relative}}
.hide-sm{{}}
@media(max-width:760px){{.hide-sm{{display:none}}header{{padding:18px}}main{{padding:14px}}}}
</style></head>
<body>
<header>
  <h1>A股收盘扫描报告 · {html.escape(date)}</h1>
  <div class="meta">策略 {html.escape(str(summary.get("profile", "—")))} · 股票池 {summary.get("pool_count", "—")} 只 · 行情成功 {summary.get("fetched_count", "—")} · 失败 {summary.get("error_count", "—")}</div>
  <div class="metrics">
    <div class="metric"><span>上证收盘</span><b>{_num(market.get("close"))}</b></div>
    <div class="metric"><span>MA20 / MA60</span><b>{_num(ma20)} / {_num(ma60)}</b></div>
    <div class="metric"><span>市场过滤</span><b class="{"ok" if market_ok else "warn"}">{state}</b></div>
    <div class="metric"><span>转强信号</span><b>{summary.get("signal_count", 0)}</b></div>
    <div class="metric"><span>低位观察</span><b>{summary.get("watch_count", 0)}</b></div>
  </div>
</header>
<main>
<section>
  <h2>一、重点观察</h2>
  <p class="sub">今日信号与最接近触发的候选（评分优先、位置次之），点击任意行查看 K 线。评分是规则匹配分，不是胜率。</p>
  {focus_html}
</section>
<section>
  <h2>二、处于低谷区间的股票</h2>
  <p class="sub">满足低位、流动性与风险条件、尚待转强的观察名单（120日位置越低越靠区间底部）。</p>
  <input class="search" id="lowSearch" placeholder="输入代码或名称筛选…" oninput="filterRows('lowTable', this.value)">
  <div id="lowTable">{low_html}</div>
</section>
<section>
  <h2>三、低估科技股</h2>
  <p class="sub">科技行业（半导体、消费电子、软件、通信等）中处于低位、且 PE(TTM) 位于同行业较便宜一侧的股票；行业分位 0% 表示同业最便宜。</p>
  {tech_html}
</section>
<section>
  <h2>四、今日板块资金净流入</h2>
  <p class="sub">东方财富行业板块主力净流入（亿元），按净流入排序，展示流入前 20 与流出后 20。</p>
  <div id="flowChart" style="height:320px;margin-bottom:14px"></div>
  {flow_html}
</section>
</main>
<div id="modal" onclick="if(event.target===this)closeChart()">
  <div class="sheet">
    <div class="bar"><b id="chartTitle">K线</b><button onclick="closeChart()">关闭 ✕</button></div>
    <div id="chart"></div>
  </div>
</div>
<script>window.DATA = {data_json};</script>
<script>window.FLOW = {flow_json};</script>
<script>{"/* echarts inlined */" if inlined else ""}</script>
"""
    page += ("<script>\n" + echarts_js + "\n</script>\n") if inlined else f'<script src="{echarts_js}"></script>\n'
    page += """<script>
(function(){
  var chart=null, flowChart=null;
  function el(id){return document.getElementById(id);}
  function fmt(n,d){ if(n===null||n===undefined||isNaN(n))return '-'; return Number(n).toFixed(d); }
  window.showChart=function(code){
    var s=window.DATA.stocks[code];
    el('chartTitle').textContent = s ? (s.n+'  '+code) : ('K线数据未嵌入：'+code);
    if(!s){ el('modal').classList.remove('open'); alert('该股未嵌入K线数据（缓存缺失或非扫描范围）'); return; }
    el('modal').classList.add('open');
    if(!chart){ chart=echarts.init(el('chart')); window.addEventListener('resize',function(){chart.resize();}); }
    var dates=s.d,o=s.o,c=s.c,l=s.l,h=s.h,v=s.v;
    var ohlc=[];
    for(var i=0;i<dates.length;i++){ ohlc.push([o[i],c[i],l[i],h[i]]); }
    function ma(n){ var r=[],sum=0; for(var i=0;i<c.length;i++){ sum+=c[i]; if(i>=n) sum-=c[i-n]; r.push(i>=n-1?+(sum/n).toFixed(2):null); } return r; }
    chart.setOption({
      animation:false,
      tooltip:{trigger:'axis',axisPointer:{type:'cross'}},
      legend:{data:['K线','MA5','MA10','MA20','MA60'],top:6,textStyle:{fontSize:12}},
      grid:[{left:56,right:18,top:34,height:'56%'},{left:56,right:18,top:'74%',height:'16%'}],
      xAxis:[{type:'category',data:dates,scale:true,boundaryGap:true,axisLine:{onZero:false},axisLabel:{show:false}},
             {type:'category',gridIndex:1,data:dates,boundaryGap:true,axisLabel:{show:false},axisLine:{onZero:false}}],
      yAxis:[{scale:true,splitNumber:5,splitLine:{lineStyle:{color:'#eef0f4'}}},
             {gridIndex:1,scale:true,splitNumber:2,axisLabel:{show:false},axisLine:{show:false},axisTick:{show:false},splitLine:{show:false}}],
      dataZoom:[{type:'inside',xAxisIndex:[0,1],start:35,end:100}],
      series:[
        {name:'K线',type:'candlestick',data:ohlc,
         itemStyle:{color:'#f04438',color0:'#12b76a',borderColor:'#f04438',borderColor0:'#12b76a'}},
        {name:'MA5',type:'line',data:ma(5),showSymbol:false,connectNulls:false,lineStyle:{width:1,color:'#f7b731'}},
        {name:'MA10',type:'line',data:ma(10),showSymbol:false,connectNulls:false,lineStyle:{width:1,color:'#4b7bec'}},
        {name:'MA20',type:'line',data:ma(20),showSymbol:false,connectNulls:false,lineStyle:{width:1,color:'#a55eea'}},
        {name:'MA60',type:'line',data:ma(60),showSymbol:false,connectNulls:false,lineStyle:{width:1,color:'#778ca3'}},
        {name:'成交量',type:'bar',xAxisIndex:1,yAxisIndex:1,data:v,itemStyle:{color:function(p){var i=p.dataIndex;return c[i]>=o[i]?'#f04438':'#12b76a';}}}
      ]
    },true);
    chart.resize();
    setTimeout(function(){ if(chart){ chart.resize(); } }, 40);
  };
  window.closeChart=function(){ el('modal').classList.remove('open'); };
  window.filterRows=function(containerId, q){
    q=(q||'').trim().toLowerCase();
    var rows=el(containerId).querySelectorAll('tbody tr');
    for(var i=0;i<rows.length;i++){
      var txt=rows[i].innerText.toLowerCase();
      rows[i].style.display = (!q || txt.indexOf(q)>=0) ? '' : 'none';
    }
  };
  window.addEventListener('DOMContentLoaded',function(){
    if(window.FLOW && window.FLOW.length && el('flowChart')){
      flowChart=echarts.init(el('flowChart'));
      var ins=window.FLOW.filter(function(x){return x.v>0;}).sort(function(a,b){return b.v-a.v;}).slice(0,8);
      var outs=window.FLOW.filter(function(x){return x.v<0;}).sort(function(a,b){return a.v-b.v;}).slice(0,8);
      var sorted=ins.concat(outs).sort(function(a,b){return a.v-b.v;});
      flowChart.setOption({
        animation:false,
        grid:{left:128,right:36,top:8,bottom:28},
        xAxis:{type:'value',axisLabel:{formatter:'{value}亿'}},
        yAxis:{type:'category',data:sorted.map(function(x){return x.b;}),axisLabel:{fontSize:11}},
        tooltip:{trigger:'axis',axisPointer:{type:'shadow'},valueFormatter:function(v){return v+' 亿';}},
        series:[{type:'bar',barMaxWidth:18,data:sorted.map(function(x){return {value:x.v,itemStyle:{color:x.v>=0?'#f04438':'#12b76a'}};})}]
      });
    }
    var deep=(location.hash||'').replace(/^#chart=/,'');
    if(deep && window.DATA.stocks[deep]){ showChart(deep); }
  });
})();
</script>
</body></html>"""
    out_path = scan_dir / "report.html"
    out_path.write_text(page, encoding="utf-8")
    return out_path
