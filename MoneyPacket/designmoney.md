# MoneySelect — 口袋支点选股系统 设计文档

> 版本: 1.0 | 日期: 2026-05-31 | 作者: Jqivin

---

## 1. 项目概述

### 1.1 目标

构建 `MoneySelect` 程序，实现"Pocket Signal（口袋支点升级版）"选股模型，在 A 股全市场中自动识别处于上升趋势中、强势整理末端、即将二次启动的股票。

### 1.2 核心能力

| 能力 | 描述 |
|------|------|
| 全市场扫描 | 扫描指定股票池（默认沪深300+中证500），识别口袋支点信号 |
| 多维度验证 | 趋势+结构+资金三重验证，降低假信号率 |
| 信号分类 | 自动归类为回踩/突破/反包/VCP启动四种类型 |
| 强度评分 | 0-100 综合评分，便于排序和阈值过滤 |
| 可回测 | 所有计算仅使用历史数据，严格的时点对齐，杜绝未来函数 |

---

## 2. 系统架构

```
┌─────────────────────────────────────────────────────────────┐
│                      MoneySelect                            │
├─────────────────────────────────────────────────────────────┤
│  1. 数据层 (data_layer.py)                                  │
│     ├── mootdx K线批量拉取 (日线/周线)                       │
│     ├── 腾讯财经 实时行情/PE/PB/市值                         │
│     └── 东财 push2 个股基本信息                              │
├─────────────────────────────────────────────────────────────┤
│  2. 指标层 (indicators.py)                                  │
│     ├── MA5/MA10/MA20/MA60 均线                             │
│     ├── ATR(14) 平均真实波幅                                │
│     ├── OBV 能量潮                                          │
│     ├── 日振幅 (high-low)/close                             │
│     └── 量比 / 放量缩量判定                                 │
├─────────────────────────────────────────────────────────────┤
│  3. 信号引擎 (engine.py)                                    │
│     ├── A.趋势过滤器 (trend_filter)                         │
│     ├── B.结构压缩检测 (compression_detect)                  │
│     ├── C.资金行为检测 (fund_flow_detect)                    │
│     └── D.触发条件匹配 (trigger_match)                      │
├─────────────────────────────────────────────────────────────┤
│  4. 评分模块 (scorer.py)                                    │
│     ├── 四级打分 (Trend/Compression/Fund/Trigger 各25分)    │
│     └── 加权综合评分 (0-100)                                │
├─────────────────────────────────────────────────────────────┤
│  5. 输出层 (reporter.py)                                    │
│     ├── 信号股票列表 (console/CSV)                           │
│     ├── 信号类型标签                                        │
│     ├── 图形结构解释文本                                     │
│     └── 回测统计报告                                        │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. 文件结构

```
MoneyPacket/
├── requirement.md          # 需求文档
├── designmoney.md          # 本设计文档
├── moneypacket/            # 主程序包
│   ├── __init__.py
│   ├── config.py           # 配置参数（股票池、阈值、均线周期等）
│   ├── data_layer.py       # 数据获取层（mootdx K线 + 腾讯行情）
│   ├── indicators.py       # 技术指标计算（MA/ATR/OBV/振幅/量能）
│   ├── engine.py           # 信号检测引擎（四大过滤器）
│   ├── scorer.py           # 强度评分模块
│   ├── reporter.py         # 输出与格式化
│   ├── backtest.py         # 回测框架
│   └── main.py             # 主入口（选股/回测 CLI）
├── output/                 # 输出目录
│   ├── signals/            # 每日选股结果 CSV
│   └── backtest/           # 回测报告
└── tests/                  # 单元测试
    ├── test_indicators.py
    ├── test_engine.py
    └── test_backtest.py
```

---

## 4. 算法详解

### 4.1 趋势过滤器 (Trend Filter) — 必须全部通过

```
条件 A1: MA20 > MA60  (中期趋势向上)
         或 MA5 > MA20   (短期趋势向上，允许中期盘整后的再启动)

条件 A2: (Close[t] - Close[t-20]) / Close[t-20] > 0.15
         (过去20个交易日累计涨幅 > 15%)
```

**实现细节：**
- MA 使用 SMA（简单移动平均），避免 EMA 在短周期过度敏感
- A1 的两个子条件为 OR 关系：中期趋势向上 OR 短期强势，满足其一即可
- A2 确保有足够的"上升趋势"，过滤横盘震荡股

**防未来函数：** 所有 MA 和涨幅均使用信号日及之前的数据计算。

---

### 4.2 结构压缩检测 (Compression Detection) — 必须全部通过

```
条件 B1: 10日振幅收窄
        avg(振幅[-5:]) < avg(振幅[-10:-5]) * 0.85
        (近5日均振幅 比 前5日均振幅 缩小 15% 以上)

条件 B2: ATR下降趋势
        对近10日的 ATR(14) 做线性回归，斜率 < 0
        (ATR 处于下降通道，波动率持续收敛)

条件 B3: 无跌破MA20
        近10日内，每日最低价 >= MA20
        (允许触及MA20，但不允许收盘跌破)
```

**振幅定义：** `Amplitude = (High - Low) / Close * 100`

**ATR(14) 计算：**
```
TR = max(High - Low, |High - PrevClose|, |Low - PrevClose|)
ATR = SMA(TR, 14)
```

**实现细节：**
- B1 中的 0.85 是经验阈值，可在 config 中调整
- B2 使用 numpy.polyfit 做一阶线性回归，斜率 < 0 即判定为下降
- B3 用最低价判断，盘中刺破不算跌破，收盘价在 MA20 上方即可

**防未来函数：** 所有计算窗口严格截止到信号日。

---

### 4.3 资金行为检测 (Fund Flow Detection) — 必须全部通过

```
条件 C1: 下跌缩量，上涨放量
        定义: 近10日，上涨日(=收盘>开盘)的均量 > 下跌日的均量 * 1.2
        即: avg_volume_up / avg_volume_down > 1.2

条件 C2: OBV保持上升趋势
        对近20日的 OBV 做线性回归，斜率 > 0
        (OBV 趋势向上，说明资金持续流入)
```

**OBV 计算：**
```
if Close[t] > Close[t-1]:
    OBV[t] = OBV[t-1] + Volume[t]
elif Close[t] < Close[t-1]:
    OBV[t] = OBV[t-1] - Volume[t]
else:
    OBV[t] = OBV[t-1]
```

**实现细节：**
- C1 需要近10日内既有上涨日又有下跌日，全涨/全跌则跳过
- C2 使用 20 日 OBV 做线性回归，周期可在 config 调整

**防未来函数：** OBV 是累积指标，每步仅使用当日量价，无未来信息。

---

### 4.4 触发条件匹配 (Trigger Match) — 满足任意一种

```
触发类型1: 【回踩反包】
  - 今日收盘 > 今日开盘 (阳线)
  - 今日最低价 距离 MA10 或 MA20 在 2% 以内 (回踩均线)
  - 今日成交量 < MA(VOL, 20) (缩量回踩)
  - 今日收盘 > 昨日最高价 (反包昨日阴线实体)

触发类型2: 【平台突破】
  - 今日收盘 > 过去10日最高价 (突破整理平台)
  - 今日成交量 > MA(VOL, 20) * 1.5 (放量)
  - 前一日收盘 < 过去10日最高价 (前一日未突破，今天是突破日)

触发类型3: 【VCP启动】
  - 过去5日的ATR是过去20日中最低的 (波动率极致收敛)
  - 今日振幅 > 前5日均振幅 * 1.5 (波动率突然放大)
  - 今日收盘 > 今日开盘 (阳线启动)
  - 今日成交量 > MA(VOL, 20) (放量确认)
```

**实现细节：**
- 类型1 强调"缩量+回踩+反包"三个要素同时满足
- 类型2 强调"前一日未突破+今日放量突破"，精准捕捉突破瞬间
- 类型3 是经典的 VCP (Volatility Contraction Pattern) 末端信号
- 三种类型可同时触发，互不排斥

**防未来函数：** 所有判断仅使用当日及之前数据。

---

## 5. 评分体系

### 5.1 四级评分 (各 0-25 分，总分 100)

| 维度 | 分值 | 评分规则 |
|------|------|----------|
| **趋势强度** | 0-25 | MA20/MA60 斜率差距越大分越高；20日涨幅在 20-40% 区间最优 |
| **结构压缩** | 0-25 | 振幅收窄幅度越大分越高；ATR 下降斜率越陡分越高 |
| **资金行为** | 0-25 | 上涨/下跌量比越大分越高；OBV 上升斜率越陡分越高 |
| **触发信号** | 0-25 | 多信号叠加加分；VCP 额外 +5（技术含义更强） |

### 5.2 评分细则

```python
# 趋势强度 (0-25)
trend_score = 0
trend_score += min((ma20 - ma60) / ma60 * 100, 10)  # MA差距分, 上限10
trend_score += min((chg_20d - 15) / 2, 10)           # 涨幅分, 20-40%最优, 上限10
trend_score += 5 if ma5 > ma20 else 0                 # 短期强势加分

# 结构压缩 (0-25)
compression_score = 0
compression_score += min((1 - amp_ratio) * 30, 10)   # 振幅收窄幅度, 上限10
compression_score += min(abs(atr_slope) * 50, 10)     # ATR下降速度, 上限10
compression_score += 5 if min_low_10d > ma20 else 0   # 站稳MA20加分

# 资金行为 (0-25)
fund_score = 0
fund_score += min((vol_ratio - 1.2) * 12.5, 10)      # 量比, 上限10
fund_score += min(obv_slope_normalized * 20, 10)      # OBV斜率, 上限10
fund_score += 5 if obv_at_high else 0                 # OBV在20日高位加分

# 触发信号 (0-25, 不封顶但截断到25)
trigger_score = 0
trigger_score += 10 if signal_pullback else 0
trigger_score += 12 if signal_breakout else 0
trigger_score += 15 if signal_vcp else 0             # VCP含金量最高
trigger_score = min(trigger_score, 25)
```

### 5.3 综合等级

| 分数区间 | 等级 | 操作建议 |
|----------|------|----------|
| 80-100 | S | 强烈关注，高置信度 |
| 60-79 | A | 重点关注，可考虑建仓 |
| 40-59 | B | 观察，等二次确认 |
| 0-39 | C | 仅记录，不做交易依据 |

---

## 6. 数据获取方案

### 6.1 K线数据（主力：mootdx）

```python
from mootdx.quotes import Quotes
client = Quotes.factory(market='std')

# 批量拉取日线（深圳=0, 上海=1, 日线=4）
# 每只股票拉取 120 根日线（覆盖 20/60 均线计算 + 安全边际）
klines = client.bars(symbol='688017', category=4, offset=120)
# 字段: open, close, high, low, vol, amount, datetime
```

### 6.2 股票池获取

**方案 A（推荐）：** 沪深300 + 中证500 成分股，通过腾讯财经获取PE/PB/市值做初筛

**方案 B：** 同花顺当日强势股 + 行业板块领涨股，聚焦活跃标的

**方案 C：** 用户自定义股票列表（通过 config.py 或命令行参数传入）

**默认实现：** 方案 A + 方案 B 的混合——先用同花顺强势股缩小范围，再对候选股票执行完整信号检测。

### 6.3 实时行情（辅助：腾讯财经）

用于获取PE/PB/市值，配合基本面过滤（如排除PE>500或ST股）。

---

## 7. 回测框架设计

### 7.1 回测流程

```
for each 交易日 T in [start_date, end_date]:
    1. 拉取 T 日及之前的 K线数据 (仅使用 <=T 的数据)
    2. 运行信号检测引擎
    3. 记录当日触发的所有信号
    4. 模拟持仓: 如果前一日有信号，T日开盘买入
       持有 N 个交易日 (默认5/10/20)，记录收益率
```

### 7.2 回测指标

| 指标 | 含义 |
|------|------|
| 胜率 | 持有N日后收益>0的比例 |
| 平均收益 | 所有信号的持有期平均收益 |
| 盈亏比 | 平均盈利 / 平均亏损 |
| 信号频率 | 每日平均信号数量 |
| 最大回撤 | 持仓期间最大回撤 |

### 7.3 防未来函数检查清单

| 检查项 | 说明 |
|--------|------|
| MA 计算 | 仅用当日及之前 close |
| ATR 计算 | 仅用当日及之前 high/low/close |
| OBV 计算 | 逐日累积，无未来数据 |
| 突破判断 | 今日收盘 vs 历史最高价（不含今日之前未知的高点） |
| 振幅比较 | 前5日 vs 前10-5日，严格按时间切分 |
| 回测买入价 | 信号日次日开盘价（非信号日收盘价） |

---

## 8. 配置参数 (config.py)

```python
@dataclass
class MoneySelectConfig:
    # === 均线周期 ===
    ma_short: int = 5
    ma_mid: int = 10
    ma_trend: int = 20
    ma_long: int = 60

    # === 趋势阈值 ===
    trend_ma_condition: str = "or"     # "and" | "or" — A1条件内部逻辑
    min_20d_return: float = 0.15       # 20日最低涨幅

    # === 结构压缩 ===
    amp_narrow_window: int = 5          # 振幅收窄的近端窗口
    amp_compare_window: int = 5         # 振幅收窄的远端对比窗口
    amp_narrow_ratio: float = 0.85      # 近端/远端 < 0.85 算收窄
    atr_period: int = 14                # ATR计算周期
    atr_slope_window: int = 10          # ATR斜率观察窗口

    # === 资金行为 ===
    fund_vol_window: int = 10           # 量比观察窗口
    fund_vol_ratio: float = 1.2         # 涨日量/跌日量 最低比值
    obv_slope_window: int = 20          # OBV斜率观察窗口

    # === 触发条件 ===
    pullback_ma_distance: float = 0.02  # 回踩均线距离阈值
    breakout_lookback: int = 10         # 平台突破回看天数
    breakout_vol_ratio: float = 1.5     # 突破放量倍率
    vcp_atr_rank_window: int = 20       # VCP ATR比较窗口
    vcp_amp_expand_ratio: float = 1.5   # VCP振幅放大倍率

    # === 股票池 ===
    stock_pool: str = "hs300+zz500"     # "hs300"|"zz500"|"all"|"custom"
    custom_stocks: list[str] = field(default_factory=list)

    # === 输出 ===
    min_score: int = 40                 # 最低输出分数
    output_format: str = "console"      # "console"|"csv"|"both"
```

---

## 9. 主流程伪代码

```python
def run_screening(date: str, config: MoneySelectConfig) -> list[Signal]:
    """
    单日全市场选股主流程
    """
    # 1. 获取股票池
    stock_codes = get_stock_pool(config)

    # 2. 批量拉取K线（并行）
    all_klines = fetch_klines_batch(stock_codes, offset=120)

    # 3. 逐一检测
    signals = []
    for code, df_klines in all_klines.items():
        # 数据充足性检查（至少需要60根K线）
        if len(df_klines) < 60:
            continue

        # A. 趋势过滤
        if not check_trend(df_klines, config):
            continue

        # B. 结构压缩检测
        if not check_compression(df_klines, config):
            continue

        # C. 资金行为检测
        if not check_fund_flow(df_klines, config):
            continue

        # D. 触发条件匹配
        trigger_types = match_triggers(df_klines, config)
        if not trigger_types:
            continue

        # E. 评分
        score = calculate_score(df_klines, trigger_types, config)

        if score >= config.min_score:
            signals.append(Signal(
                code=code,
                name=stock_names[code],
                types=trigger_types,
                score=score,
                description=generate_description(df_klines, trigger_types),
            ))

    # 4. 按评分排序输出
    signals.sort(key=lambda s: s.score, reverse=True)
    return signals
```

---

## 10. 输出格式示例

### 10.1 Console 输出

```
======================================================================
  MoneySelect 口袋支点选股 — 2026-05-31
  扫描股票: 800 只 | 输出信号: 12 只 | 最低分: 40
======================================================================

🏆 S级 (80-100)
  600519 贵州茅台 | 回踩+突破 | 89分
    趋势: MA20>MA60(↑) 20日涨幅+22% | 结构: 振幅收窄35% ATR↓
    资金: 涨跌量比1.8x OBV↑ | 触发: 缩量回踩MA20后阳线反包
    解读: 中期上升趋势，高位缩量回踩20日均线获支撑，今日反包昨日阴线，
          伴随温和放量，是典型的趋势延续信号。关注明日能否站稳今日阳线实体上沿。

⭐ A级 (60-79)
  300308 中际旭创 | 突破 | 75分
    趋势: MA5>MA20(↑) 20日涨幅+18% | 结构: 振幅收窄28% ATR↓
    资金: 涨跌量比1.5x OBV↑ | 触发: 放量突破10日整理平台
    解读: ...

💡 B级 (40-59)
  688017 绿的谐波 | VCP启动 | 58分
    ...

======================================================================
  完整信号列表已保存: output/signals/2026-05-31.csv
======================================================================
```

### 10.2 CSV 字段

| 字段 | 说明 |
|------|------|
| date | 信号日期 |
| code | 股票代码 |
| name | 股票名称 |
| signal_types | 信号类型（回踩/突破/反包/VCP） |
| score | 综合评分 0-100 |
| grade | S/A/B/C |
| trend_detail | 趋势详情 (MA关系+涨幅) |
| compression_detail | 结构压缩详情 |
| fund_detail | 资金行为详情 |
| trigger_detail | 触发条件详情 |
| close | 信号日收盘价 |
| ma20 | 20日均线值 |
| atr14 | ATR(14)值 |
| volume_ratio | 当日量/20日均量 |
| description | 图形结构解释文本 |

---

## 11. 技术选型与依赖

| 依赖 | 版本 | 用途 |
|------|------|------|
| mootdx | >=0.10 | 批量K线数据拉取 (TCP 7709) |
| pandas | >=1.5 | 数据处理与时间序列计算 |
| numpy | >=1.24 | 线性回归（ATR/OBV斜率） |
| requests | latest | 腾讯行情API（辅助） |
| stockstats | any | 可选，快速计算技术指标 |

**无需额外安装的数据源依赖**（均通过mootdx和腾讯免费API直连）。

---

## 12. 实现计划

| 阶段 | 文件 | 预计工时 | 说明 |
|------|------|----------|------|
| Phase 1 | `config.py` | 0.5h | 配置类定义 |
| Phase 2 | `data_layer.py` | 1h | mootdx批量K线 + 股票池管理 |
| Phase 3 | `indicators.py` | 1.5h | MA/ATR/OBV/振幅 计算函数 |
| Phase 4 | `engine.py` | 2h | 四个过滤器 + 触发条件匹配 |
| Phase 5 | `scorer.py` | 0.5h | 评分模块 |
| Phase 6 | `reporter.py` | 0.5h | 格式化输出 (console + CSV) |
| Phase 7 | `main.py` | 0.5h | CLI入口 |
| Phase 8 | `backtest.py` | 1.5h | 回测框架 |
| Phase 9 | `tests/` | 1h | 单元测试 |
| **总计** | | **~9h** | |

---

## 13. 关键风险与注意事项

1. **mootdx 服务器依赖**：需国内IP，海外服务器需代理。非交易时间逐笔成交为空（正常现象），但日线K线数据全天可用。

2. **股票池覆盖**：mootdx 支持沪深北三市场，但部分新上市股票（<60个交易日）因数据不足自动跳过。

3. **信号稀疏性**：口袋支点信号本身较稀缺（每日约 5-20 只在 800 只股票中触发），属于正常现象，不应为了增加信号数量而放宽阈值。

4. **回测真实性**：回测使用信号日次日开盘价模拟买入（而非信号日收盘价），这更接近实盘交易的真实滑点。

5. **市场环境依赖**：在单边下跌市中，趋势过滤(A条件)会排除几乎所有股票，信号数趋近于零——这是设计预期，不是bug。

---

> 下一步：按 Phase 1→9 顺序开始编码实现。
