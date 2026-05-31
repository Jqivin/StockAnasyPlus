# 一夜持股战法 - 选股程序 设计文档

> 版本: 1.0 | 日期: 2026-05-21

---

## 一、需求概述

基于"一夜持股战法"的 15 条选股条件，实现一个 A 股收盘前（14:50-15:00）自动筛选程序。程序从全市场 A 股主板中筛选出符合全部条件的标的，供次日开盘卖出。

### 战法条件总览

| # | 条件 | 阈值 | 分类 |
|---|------|------|------|
| 1 | 非ST | — | 市场过滤 |
| 2 | 非创业板 | — | 市场过滤 |
| 3 | 非科创板 | — | 市场过滤 |
| 4 | 今日涨幅 >= 3% | ≥3% | 实时行情 |
| 5 | 今日涨幅 <= 6% | ≤6% | 实时行情 |
| 6 | 20日内涨停次数 >= 1 | ≥1 | 历史K线 |
| 7 | 换手率 >= 5% | ≥5% | 实时行情 |
| 8 | 换手率 <= 10% | ≤10% | 实时行情 |
| 9 | 总市值 >= 60亿 | ≥60亿 | 实时行情 |
| 10 | 总市值 <= 150亿 | ≤150亿 | 实时行情 |
| 11 | 收盘价创20日新高 | — | 历史K线 |
| 12 | (最高价-收盘价)/最高价 <= 1.5% | ≤1.5% | 实时行情 |
| 13 | 5日涨幅 <= 20% | ≤20% | 历史K线 |
| 14 | 个股涨幅 > 所属板块涨幅 | — | 行业对比 |
| 15 | 个股涨幅 - 板块涨幅 >= 1% | ≥1% | 行业对比 |

---

## 二、数据源映射

根据 a-stock-data SKILL.md 的数据源，将 15 个条件映射到具体 API：

### 2.1 腾讯财经 API → 实时行情（条件 4,5,7,8,9,10,12 及市场过滤）

```
URL: https://qt.gtimg.cn/q=sh600001,sz000001,...
编码: GBK, ~ 分隔 88 字段
```

提取字段：

| 条件 | 腾讯字段索引 | 字段名 | 说明 |
|------|------------|--------|------|
| 4,5 | 32 | change_pct | 今日涨跌幅% |
| 7,8 | 38 | turnover_pct | 换手率% |
| 9,10 | 44 | mcap_yi | 总市值(亿) |
| 12 | 33, 3 | high, price | 最高价, 当前价 |
| 1 | 1 | name | 名称（含"ST"则排除）|

### 2.2 mootdx K线 → 历史数据（条件 6,11,13）

```python
from mootdx.quotes import Quotes
client = Quotes.factory(market='std')
# category=4 (日线), offset=25 (拉最近25根K线，足够覆盖20日+5日)
klines = client.bars(symbol='600001', category=4, offset=25)
```

提取字段：

| 条件 | K线字段 | 计算逻辑 |
|------|--------|---------|
| 6 | open, close, high, low | 逐日判断: close ≈ limit_up_price (9.9%~10.1%) |
| 11 | close | 今日close >= max(前20日close) |
| 13 | close | (今日close - 5日前close) / 5日前close ≤ 20% |

### 2.3 东财行业板块 API → 行业对比（条件 14,15）

```python
# 个股所属行业 → 东财个股信息 API
URL: https://push2.eastmoney.com/api/qt/stock/get
# 行业板块涨跌 → 东财行业板块 API
URL: https://push2.eastmoney.com/api/qt/clist/get (fs: "m:90+t:2")
```

提取字段：

| 条件 | 数据 | 说明 |
|------|------|------|
| 14,15 | 个股涨幅 vs 行业涨幅 | 个股 f3(change_pct) - 行业 f3(change_pct) |

---

## 三、系统架构

```
┌─────────────────────────────────────────────────────────────┐
│                    一夜持股战法 选股引擎                       │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌──────────┐   ┌──────────────┐   ┌───────────────┐       │
│  │ 股票池    │──▶│ 阶段1: 实时   │──▶│ 阶段2: 历史   │       │
│  │ 构建器    │   │ 行情过滤      │   │ K线过滤       │       │
│  └──────────┘   └──────────────┘   └───────────────┘       │
│       │               │                    │                │
│       │         腾讯财经 API           mootdx K线            │
│       │         (批量查询)            (逐股查询)              │
│       │               │                    │                │
│       │         过滤条件:              过滤条件:              │
│       │         1,2,3,4,5,7,8,        6,11,13              │
│       │         9,10,12                                     │
│       │               │                    │                │
│       │               ▼                    ▼                │
│       │         ┌──────────────┐   ┌───────────────┐       │
│       │         │  剩余 ~50只   │──▶│  剩余 ~5只     │       │
│       │         └──────────────┘   └───────────────┘       │
│       │                                      │              │
│       │                                      ▼              │
│       │                             ┌───────────────┐       │
│       │                             │ 阶段3: 行业    │       │
│       │                             │ 对比过滤       │       │
│       │                             └───────────────┘       │
│       │                                      │              │
│       │                          东财行业板块API              │
│       │                                      │              │
│       │                               过滤条件: 14,15        │
│       │                                      │              │
│       │                                      ▼              │
│       │                             ┌───────────────┐       │
│       │                             │ 最终结果 ~3只   │       │
│       │                             └───────────────┘       │
└─────────────────────────────────────────────────────────────┘
```

### 三阶段漏斗设计

| 阶段 | 数据源 | 过滤条件 | 预计剩余 |
|------|--------|---------|---------|
| 股票池构建 | 代码范围生成 | 主板且非ST | ~3500 |
| 阶段1: 实时行情 | 腾讯财经(批量) | 4,5,7,8,9,10,12 | ~30-80 |
| 阶段2: 历史K线 | mootdx | 6,11,13 | ~3-10 |
| 阶段3: 行业对比 | 东财行业板块 | 14,15 | ~1-5 |

---

## 四、模块设计

### 4.1 模块概览

```
一夜持股战法/
├── main.py                 # 入口 + 流程编排
├── config.py               # 配置参数（阈值集中管理）
├── stock_universe.py       # 股票池构建器
├── realtime_filter.py      # 阶段1: 实时行情过滤（腾讯财经）
├── history_filter.py       # 阶段2: 历史K线过滤（mootdx）
├── sector_filter.py        # 阶段3: 行业对比过滤（东财）
├── output_reporter.py      # 结果输出（表格 + 摘要）
└── utils.py                # 归一化工具函数
```

### 4.2 config.py — 阈值配置

```python
# 市场过滤
EXCLUDE_ST = True
ALLOWED_PREFIXES = ("60", "00")   # 仅主板: 600/601/603/605, 000/001/002/003
EXCLUDE_PREFIXES = ("30", "688", "8")  # 排除创业板/科创板/北交所

# 实时行情阈值
GAIN_MIN = 3.0           # 涨幅下限%
GAIN_MAX = 6.0           # 涨幅上限%
TURNOVER_MIN = 5.0       # 换手率下限%
TURNOVER_MAX = 10.0      # 换手率上限%
MCAP_MIN = 60            # 总市值下限(亿)
MCAP_MAX = 150           # 总市值上限(亿)
CLOSE_TO_HIGH_MAX = 1.5  # (高-收)/高 上限%

# 历史K线阈值
LIMIT_UP_DAYS = 20       # 统计涨停的回看天数
LIMIT_UP_MIN_COUNT = 1   # 最低涨停次数
HIGH_20D_DAYS = 20       # 创N日新高的回看天数
GAIN_5D_MAX = 20.0       # 5日涨幅上限%
LIMIT_UP_THRESHOLD = 9.9 # 涨停判定(主板10%，精确到9.9%)

# 行业对比阈值
SECTOR_GAIN_DELTA_MIN = 1.0  # 个股-行业差值下限%

# 系统参数
TENCENT_BATCH_SIZE = 50  # 腾讯API每次查询数量（实测可支持更多，保守取50）
KIINE_LOOKBACK = 25       # K线拉取天数（覆盖20日+5日）
REQUEST_DELAY = 0.3       # API请求间隔(秒)
```

### 4.3 stock_universe.py — 股票池构建

**策略**: 通过腾讯财经 API 批量试探性查询，筛选出主板非ST股票。

```python
def build_stock_pool() -> list[str]:
    """
    构造候选股票池。
    
    方案: 从预设代码范围生成，利用腾讯财经 name 字段含"ST"判断。
    上海主板: 600000-605999 (约600只)
    深圳主板: 000001-003999 (约400只, 排除300xxx创业板)
    
    小优化: 跳过已退市/停牌的代码（腾讯返回空或字段缺失）。
    """
```

**代码范围明细**:

| 范围 | 前缀 | 说明 |
|------|------|------|
| 600000-600999 | 600 | 上海主板-金融/蓝筹 |
| 601000-601999 | 601 | 上海主板-大盘股 |
| 603000-603999 | 603 | 上海主板-中小盘 |
| 605000-605999 | 605 | 上海主板-次新 |
| 000001-000999 | 000 | 深圳主板 |
| 001000-001999 | 001 | 深圳主板(新) |
| 002000-002999 | 002 | 中小板 |
| 003000-003999 | 003 | 中小板(新) |

> **注**: 以上为大致范围，实际代码不连续。腾讯财经对无效代码返回空字段，可据此过滤。

### 4.4 realtime_filter.py — 阶段1: 实时行情

**职责**: 批量拉取腾讯财经行情，执行 7 项过滤。

```python
def filter_by_realtime(all_codes: list[str]) -> list[StockQuote]:
    """
    阶段1: 腾讯财经批量查询 → 实时条件过滤
    
    输入: 股票代码列表（~3500只）
    过程:
      1. 分批调用 tencent_quote(batch), 每批50只
      2. 逐条执行过滤:
         - name 不含 "ST"
         - 3% <= change_pct <= 6%
         - 5% <= turnover_pct <= 10%
         - 60 <= mcap_yi <= 150
         - (high - price) / high * 100 <= 1.5%
      3. 通过的全部保留
    输出: 过滤后的 StockQuote 列表
    
    注意: 腾讯API返回GBK编码，需要正确处理中文名称。
    """
```

**数据结构**:

```python
@dataclass
class StockQuote:
    code: str           # 6位代码
    name: str           # 简称
    price: float        # 当前价
    open: float         # 今开
    high: float         # 最高
    low: float          # 最低
    last_close: float   # 昨收
    change_pct: float   # 涨幅%
    turnover_pct: float # 换手率%
    mcap_yi: float      # 总市值(亿)
    pe_ttm: float       # PE(TTM)
    pb: float           # PB
    limit_up: float     # 涨停价
    limit_down: float   # 跌停价
    industry: str       # 行业（阶段3填充）
```

### 4.5 history_filter.py — 阶段2: 历史K线

**职责**: 对阶段1剩余的 ~50只股票，逐只拉取 mootdx 日K线，执行 3 项过滤。

```python
def filter_by_history(quotes: list[StockQuote]) -> list[StockQuote]:
    """
    阶段2: mootdx K线查询 → 历史条件过滤
    
    过程:
      对每只股票:
        1. 拉取最近25根日K线 (category=4, offset=25)
        2. 条件6: 统计20日内涨停次数
           - 涨停判定: (high >= limit_up_price * 0.995) 且 涨幅>=9.9%
           - 20日内 >= 1 次
        3. 条件11: 收盘价创20日新高
           - today_close >= max(前19根K线 close)
        4. 条件13: 5日涨幅 <= 20%
           - (today_close - 5日前close) / 5日前close * 100 <= 20%
        5. 条件允差: K线数据为空则排除
    """
```

**涨停判定逻辑**（主板 ±10% 涨跌停）:

```python
def is_limit_up(row) -> bool:
    """单日涨停判定"""
    # 方法1: 涨幅 >= 9.9%（主板10%涨跌停, 考虑四舍五入）
    if row["change_pct"] >= 9.9:
        return True
    # 方法2: 收盘价达到涨停价 (last_close * 1.1 取两位小数)
    limit_up_price = round(row["last_close"] * 1.1, 2)
    if row["close"] >= limit_up_price:
        return True
    return False
```

**5日涨幅计算**:

```python
def calc_5day_gain(klines: list) -> float:
    """最近5个交易日的累计涨幅"""
    if len(klines) < 5:
        return float("inf")
    close_today = klines[0]["close"]
    close_5d_ago = klines[4]["close"]  # 0=今天, 4=5日前
    return (close_today - close_5d_ago) / close_5d_ago * 100
```

### 4.6 sector_filter.py — 阶段3: 行业对比

**职责**: 获取剩余股票的行业归属 + 行业涨幅，对比过滤。

```python
def filter_by_sector(quotes: list[StockQuote]) -> list[StockQuote]:
    """
    阶段3: 行业对比过滤
    
    过程:
      1. 拉取全行业涨跌排名（东财行业板块 API）
      2. 对每只候选股票:
         a. 获取个股所属行业（东财个股信息 API, 字段 f127）
         b. 在行业列表中匹配涨幅
         c. 条件14: 个股涨幅 > 板块涨幅
         d. 条件15: 个股涨幅 - 板块涨幅 >= 1%
      3. 将行业信息回填到 StockQuote.industry
    """
```

**行业匹配逻辑**:

```python
def match_industry_sector(stock_industry_name: str, sector_list: list[dict]) -> dict | None:
    """
    个股行业名 → 板块行情匹配
    
    东财个股信息返回的行业名（f127）可能与板块名称不完全一致，需要模糊匹配。
    例如: 个股"半导体"可能对应板块"半导体"或"半导体行业"。
    
    策略:
      1. 精确匹配 first
      2. 子串匹配（个股行业名 in 板块名 或 板块名 in 个股行业名）
      3. 匹配不到则排除该股票（数据不完整）
    """
```

### 4.7 output_reporter.py — 结果输出

**职责**: 格式化输出最终选股结果。

```python
def print_result(stocks: list[StockQuote], date: str):
    """
    打印选股结果表（控制台 + 可选文件输出）
    
    格式:
    ╔══════════════════════════════════════════════════════════════╗
    ║  一夜持股战法 — 选股结果 (2026-05-21)                        ║
    ╠════╤══════╤══════╤══════╤══════╤══════╤══════╤══════╤══════╣
    ║代码│简称  │涨幅% │换手% │市值亿│涨停次│5日涨%│行业  │行业涨%║
    ╠════╪══════╪══════╪══════╪══════╪══════╪══════╪══════╪══════╣
    ║xxx │xxxx  │ x.xx │ x.xx │ xxx  │  x   │ x.xx │xxxx  │ x.xx ║
    ╚════╧══════╧══════╧══════╧══════╧══════╧══════╧══════╧══════╝
    
    筛选漏斗摘要:
    - 初始股票池: 3500只
    - 实时行情过滤后: 50只
    - 历史K线过滤后: 5只
    - 行业对比过滤后: 3只
    """
```

---

## 五、主流程编排 (main.py)

```python
def main(trade_date: str = None):
    """一夜持股战法选股主流程"""
    
    # 0. 初始化
    if trade_date is None:
        trade_date = datetime.now().strftime("%Y-%m-%d")
    
    print(f"=== 一夜持股战法选股 [{trade_date}] ===")
    total_start = time.time()
    
    # 1. 股票池构建
    stage, t0 = "股票池构建", time.time()
    all_codes = build_stock_pool()
    print(f"[{stage}] 候选池: {len(all_codes)} 只 | 耗时 {time.time()-t0:.1f}s")
    
    # 2. 阶段1: 实时行情过滤 (腾讯财经)
    stage, t0 = "阶段1-实时行情", time.time()
    passed_realtime = filter_by_realtime(all_codes)
    print(f"[{stage}] 通过: {len(passed_realtime)} 只 | 耗时 {time.time()-t0:.1f}s")
    
    if not passed_realtime:
        print("无股票通过实时行情过滤，退出。")
        return
    
    # 3. 阶段2: 历史K线过滤 (mootdx)
    stage, t0 = "阶段2-历史K线", time.time()
    passed_history = filter_by_history(passed_realtime)
    print(f"[{stage}] 通过: {len(passed_history)} 只 | 耗时 {time.time()-t0:.1f}s")
    
    if not passed_history:
        print("无股票通过历史K线过滤，退出。")
        return
    
    # 4. 阶段3: 行业对比过滤 (东财)
    stage, t0 = "阶段3-行业对比", time.time()
    final_stocks = filter_by_sector(passed_history)
    print(f"[{stage}] 通过: {len(final_stocks)} 只 | 耗时 {time.time()-t0:.1f}s")
    
    # 5. 输出结果
    print_result(final_stocks, trade_date)
    print(f"\n总耗时: {time.time()-total_start:.1f}s")
    
    return final_stocks
```

### 执行流程时序

```
时间轴 (收盘前执行, 14:50起)
│
├─ 14:50:00  build_stock_pool()         ~2s   (本地计算)
├─ 14:50:02  filter_by_realtime()       ~15s  (腾讯API ~70次 × 0.2s)
├─ 14:50:17  filter_by_history()        ~25s  (mootdx ~50次 × 0.5s)
├─ 14:50:42  filter_by_sector()         ~3s   (东财API ~2次)
├─ 14:50:45  print_result()             ~0.1s
│
└─ 14:50:46  完成 → 输出最终标的
```

> **预计总耗时**: ~45-60 秒（首次）；如果缓存股票池可减少 ~2s。

---

## 六、数据关系图

```
                    ┌──────────────────┐
                    │  腾讯财经 API     │
                    │  qt.gtimg.cn     │
                    └──────┬───────────┘
                           │
          ┌────────────────┼────────────────┐
          │                │                │
     price/open        change_pct      turnover_pct
     high/low         mcap_yi          pe_ttm/pb
     last_close       name(ST)         limit_up/down
          │                │                │
          ▼                ▼                ▼
    ┌──────────┐   ┌──────────┐   ┌──────────┐
    │条件12    │   │条件4,5   │   │条件7,8   │
    │尾盘承接  │   │涨幅      │   │换手率    │
    └──────────┘   └──────────┘   └──────────┘
                           │
                    ┌──────┴───────────┐
                    │东财个股信息 API   │
                    │push2.eastmoney   │
                    │→ industry(f127)  │
                    └──────┬───────────┘
                           │
          ┌────────────────┼────────────────┐
          │                                 │
    ┌─────┴─────┐                   ┌──────┴───────────┐
    │mootdx K线 │                   │东财行业板块 API    │
    │bars()     │                   │push2.eastmoney    │
    │category=4 │                   │→ 行业涨幅排名      │
    └─────┬─────┘                   └──────┬───────────┘
          │                                 │
    ┌─────┼─────┐                    ┌──────┴──────┐
    │     │     │                    │             │
    ▼     ▼     ▼                    ▼             ▼
  条件6 条件11 条件13              条件14        条件15
  涨停  新高   5日涨幅             个股>行业      差值≥1%
```

---

## 七、关键技术决策

### 7.1 股票池构建策略

**决策**: 预设代码范围 + 腾讯财经"是否存在"过滤。

**理由**:
- 无"全市场股票列表"免费 API（东财全量列表接口不稳定）
- 代码范围可穷举（上海主板 ~600只, 深圳主板 ~400只, 合计 ~3500-3800只含已退市）
- 腾讯财经对不存在/已退市的代码返回空字段，天然过滤
- 批量查询可并行加速

### 7.2 腾讯批量 vs 逐股查询

**决策**: 腾讯财经使用批量查询（50只/次），mootdx 逐股查询。

**理由**:
- 腾讯财经原生支持逗号分隔批量 `q=sh600001,sh600002,...`，无额外开销
- mootdx 的 `client.bars()` 一次只能查一只股票
- 但 mootdx 只需查阶段1剩余的 ~50只，总体可控

### 7.3 涨停判定方式

**决策**: 双重判定（涨幅 ≥ 9.9% OR 收盘价 >= 涨停价）

**理由**:
- 主板 ±10% 涨跌停制度
- 由于四舍五入，实际涨停价 = `round(昨收 * 1.1, 2)`
- 双重判定覆盖正常涨停和接近涨停的边缘情况
- ST 股已在阶段1排除，不涉及 5% 涨跌停

### 7.4 交易时段考虑

**决策**: 程序在收盘前（14:50-15:00）运行。

**理由**:
- "一夜持股"本质是尾盘买入策略，依赖当日最终数据
- 14:50 后成交量/价格基本稳定，接近收盘价
- 腾讯财经和东财 API 在交易时段实时更新
- 需在 15:00 收盘前完成筛选并执行买入

### 7.5 非交易日处理

```python
def is_trading_day(date: str) -> bool:
    """简易交易日判断：拉一个指数的K线，看最新日期是否匹配"""
    klines = client.bars(symbol='000001', category=4, offset=1)
    latest = str(klines[0].get('datetime', ''))[:10] if klines else ''
    return latest == date
```

---

## 八、风险与限制

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| 腾讯API限流 | 阶段1超时 | 批次间 sleep 0.3s，失败重试 2 次 |
| mootdx TCP超时 | 阶段2部分失败 | 单股超时 5s，失败则跳过并记录 |
| 股票池构建遗漏 | 漏掉标的 | 定期校验代码范围（半年一次） |
| 行业名匹配失败 | 阶段3排除合格标的 | 模糊匹配 + 未匹配则保留而非排除 |
| 非交易日运行 | 无数据 | 运行前校验交易日 |
| 盘中数据波动 | 14:50 数据可能 14:59 变化 | 优先 14:55 后运行 |

---

## 九、文件结构

```
一夜持股战法/
├── main.py                 # 主入口
├── config.py               # 阈值配置
├── stock_universe.py       # 股票池构建 (build_stock_pool)
├── realtime_filter.py      # 阶段1: 腾讯财经过滤
├── history_filter.py       # 阶段2: mootdx K线过滤
├── sector_filter.py        # 阶段3: 东财行业对比
├── output_reporter.py      # 结果输出
├── utils.py                # 工具函数
│   ├── get_prefix()        # 市场前缀转换
│   ├── normalize_code()    # 代码归一化
│   ├── is_limit_up()       # 涨停判定
│   └── calc_5day_gain()    # 5日涨幅计算
├── cache/                  # 缓存目录（可选）
│   └── stock_pool.json     # 有效股票池缓存
└── output/                 # 输出目录（可选）
    └── result_20260521.csv # 选股结果CSV
```

---

## 十、待确认事项

1. **股票池覆盖**: 预设代码范围是否需包含 603000-603999 和 605000-605999？→ 是，全部上海主板代码。
2. **股票池缓存**: 是否需要缓存有效股票池？→ 建议每日刷新（新股上市/退市）。
3. **输出格式**: 仅控制台打印 or 同时输出 CSV？→ 两者都支持。
4. **历史回测**: 是否需要支持历史某日选股（回测模式）？→ V2.0 规划。
5. **通知方式**: 选股结果是否需要邮件/微信通知？→ V2.0 规划。

---

> **设计审核后进入实现阶段。**
