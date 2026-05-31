# MoneySelect 使用说明书

> 口袋支点选股系统 — 识别主升浪中的低风险再启动点

---

## 1. 环境准备

```bash
pip install mootdx requests pandas numpy
```

| 依赖 | 用途 |
|------|------|
| mootdx | TCP直连通达信，拉取K线+全市场股票列表 |
| requests | HTTP API请求（腾讯/同花顺） |
| pandas + numpy | 数据处理+技术指标计算 |

---

## 2. 启动命令

```bash
cd MoneyPacket
python -m moneypacket.main <子命令> [参数]
```

两个子命令：

| 子命令 | 功能 |
|--------|------|
| `scan` | 单日选股扫描，输出符合条件的信号列表 |
| `backtest` | 历史回测，验证信号在过去的胜率和收益 |

---

## 3. scan — 单日选股

### 3.1 最快上手：默认扫描

```bash
python -m moneypacket.main scan
```

使用默认配置：全A股池（~3888只），当天日期，最低分40。

> 全A股扫描需要遍历拉取K线，耗时约3-8分钟。日常快速使用建议加 `--pool hot`。

### 3.2 快速扫描：当日强势股池

```bash
python -m moneypacket.main scan --pool hot
```

只扫描同花顺当日强势股（60-130只），73ms获取股票列表，总耗时约10-30秒。

### 3.3 历史日期扫描

```bash
python -m moneypacket.main scan --date 2026-05-07
```

扫描指定日期的信号（自动使用该日期之前的数据，严格防未来函数）。

### 3.4 自定义股票扫描

```bash
python -m moneypacket.main scan --custom 600519,000858,300308,688017
```

只扫描指定的几只股票，最快。

### 3.5 调整信号阈值

```bash
# 只看高质量信号（S/A级）
python -m moneypacket.main scan --min-score 60

# 宽松模式（看更多候选）
python -m moneypacket.main scan --min-score 20
```

### 3.6 完整参数列表

```
python -m moneypacket.main scan [参数]

参数:
  --date DATE       扫描日期 YYYY-MM-DD（默认: 今天）
  --pool POOL       股票池类型（默认: all）
                    可选: all | hot | hs300 | zz500 | hs300+zz500 | custom
  --custom CODES    自定义股票列表，逗号分隔（如: 600519,002463）
                    指定后自动切换为 custom 池
  --min-score N     最低输出分数（默认: 40）
  --output FORMAT   输出方式（默认: both）
                    可选: console | csv | both
```

### 3.7 输出解读

```
======================================================================
  MoneySelect 口袋支点选股 — 2026-05-07
  扫描股票: 2660 只 | 输出信号: 11 只
======================================================================

  A级 (60-79)  重点关注
  ────────────────────────────────────────────────────────────
  601996 丰林集团     | 平台突破       | 64分
    收盘:3.08 | 20日涨幅:+36.3% | 量比:1.31
    → 中期上升趋势(MA20>MA60)；振幅逐步收窄；放量突破整理平台
```

| 字段 | 含义 |
|------|------|
| 股票代码+名称 | 6位代码 + 证券简称 |
| 信号类型 | 回踩反包 / 平台突破 / VCP启动 |
| 分数 | 0-100综合评分 |
| 等级 | S(80+)/A(60-79)/B(40-59)/C(0-39) |
| 收盘价 | 信号日收盘价 |
| 20日涨幅 | 过去20个交易日累计涨幅 |
| 量比 | 当日成交量 / 20日均量 |
| 描述 | 图形结构中文解释 |

---

## 4. backtest — 历史回测

### 4.1 基础回测

```bash
python -m moneypacket.main backtest --start 2026-01-01 --end 2026-05-30
```

使用默认全A股池，回测区间内的每一天执行信号扫描，模拟买入持有N天。

### 4.2 快速回测（小池子）

```bash
python -m moneypacket.main backtest \
  --pool hot \
  --start 2026-03-01 --end 2026-05-30
```

### 4.3 自定义股票回测

```bash
python -m moneypacket.main backtest \
  --custom 600519,002463,300308,688017 \
  --start 2026-01-01 --end 2026-05-30
```

### 4.4 调整持有周期

```bash
# 只看5日和20日持有收益
python -m moneypacket.main backtest \
  --start 2026-01-01 \
  --hold 5,20

# 更多持有周期
python -m moneypacket.main backtest \
  --start 2026-01-01 \
  --hold 3,5,10,15,20,30
```

### 4.5 完整参数列表

```
python -m moneypacket.main backtest [参数]

参数:
  --start DATE      回测起始日期 YYYY-MM-DD（必填）
  --end DATE        回测结束日期 YYYY-MM-DD（默认: 今天）
  --pool POOL       股票池类型（默认: all）
                    可选: all | hot | hs300 | zz500 | hs300+zz500 | custom
  --custom CODES    自定义股票列表，逗号分隔
  --hold DAYS       持有天数，逗号分隔（默认: 5,10,20）
  --min-score N     最低分数阈值（默认: 40）
```

### 4.6 回测报告解读

```
============================================================
  回测汇总报告
============================================================
  总信号数: 1

  按等级分布:
    S级: 0 个
    A级: 1 个
    B级: 0 个
    C级: 0 个

  按持有期表现:
    5d:  信号1个 胜率100.0% 均收益1.12%  盈亏比999  最佳1.12%  最差1.12%
    10d: 信号1个 胜率0.0%   均收益-2.01% 盈亏比0.0  最佳-2.01% 最差-2.01%
    20d: 信号0个 胜率0%     均收益0%     盈亏比0    最佳0%     最差0%

  按信号类型表现(10日持有):
    回踩反包: 信号1个 胜率0.0% 均收益-2.01%
```

| 指标 | 含义 |
|------|------|
| 总信号数 | 回测期内触发的信号总数 |
| 按等级分布 | S/A/B/C各级别的信号数量 |
| 胜率 | 持有N日后收益>0的比例 |
| 均收益 | 所有持有期的平均收益率 |
| 盈亏比 | 平均盈利 / 平均亏损（>1表示盈利大于亏损） |
| 最佳/最差 | 持有期内最大单笔盈利/亏损 |

---

## 5. 股票池对比

| 选项 | 来源 | 数量 | 速度 | 适用场景 |
|------|------|------|------|----------|
| `all`（默认） | mootdx TCP | ~3,888 | 慢(3-8分钟) | 全面周度扫描 |
| `hot` | 同花顺强势股 | ~60-130 | 快(10-30秒) | 日常快速扫描 |
| `hs300` | 东财成分股 | ~300 | 快 | 大盘蓝筹精选 |
| `zz500` | 东财成分股 | ~500 | 快 | 中盘成长精选 |
| `hs300+zz500` | 东财成分股 | ~800 | 快 | 中大市值全覆盖 |
| `custom` | 手动指定 | 不限 | 最快 | 盯盘核心池 |

> 注意：`hs300` / `zz500` 依赖东财 push2 接口，部分网络环境（公司代理/VPN）可能被拦截。此时会自动 fallback 到 `hot` 池。

---

## 6. 信号类型说明

| 类型 | 触发条件 | 技术含义 |
|------|----------|----------|
| **回踩反包** | 缩量回踩MA10/MA20 + 今日阳线反包昨日阴线 | 主力洗盘后重新拉升，趋势延续信号 |
| **平台突破** | 放量（>1.5x均量）突破过去10日整理平台 | 筹码消化完毕，进入加速阶段 |
| **VCP启动** | 波动率极致收敛后突然放大 + 阳线放量 | 经典的波动率收缩形态末端启动 |

---

## 7. 评分等级

| 分数 | 等级 | 建议 |
|------|------|------|
| 80-100 | S | 强烈关注，高置信度 |
| 60-79 | A | 重点关注，可考虑建仓 |
| 40-59 | B | 观察级别，等二次确认 |
| 0-39 | C | 仅供参考 |

---

## 8. 输出文件

### 选股结果 CSV

位置：`output/signals/YYYY-MM-DD_moneypacket.csv`

包含字段：date, code, name, signal_types, score, grade, close, ma20, atr14, chg_20d, amp_ratio, vol_ratio, obv_slope, trend_summary, compression_summary, fund_summary, trigger_summary, description

### 回测记录 CSV

位置：`output/backtest/backtest_YYYYMMDD_HHMMSS.csv`

包含字段：signal_date, code, signal_types, score, grade, signal_close, buy_date, buy_price, ret_5d, ret_10d, ret_20d

---

## 9. 典型使用流程

### 场景一：收盘后选股（日常）

```bash
# 快速扫当日强势股
python -m moneypacket.main scan --pool hot --min-score 50

# 对感兴趣的信号，切换到全市场深度扫描
python -m moneypacket.main scan --pool all --min-score 60
```

### 场景二：盯盘核心池

```bash
# 扫自己的自选股
python -m moneypacket.main scan \
  --custom 600519,000858,300308,688017,002463,300476 \
  --min-score 30
```

### 场景三：策略回测验证

```bash
# 回测3个月，检验信号质量
python -m moneypacket.main backtest \
  --pool hot \
  --start 2026-02-01 --end 2026-05-30 \
  --hold 5,10,20

# 重点看：胜率、盈亏比、按信号类型的收益分布
```

### 场景四：周末全面复盘

```bash
# 全市场扫描上周五
python -m moneypacket.main scan --pool all --date 2026-05-29 --min-score 40

# 回看过去一个月的信号表现
python -m moneypacket.main backtest \
  --pool all \
  --start 2026-04-01 --end 2026-05-30
```

---

## 10. 调参指南

所有阈值集中在 [moneypacket/config.py](moneypacket/config.py)，修改后立即生效：

```python
@dataclass
class MoneySelectConfig:
    # 趋势 — 信号太少就降低涨幅要求
    min_20d_return: float = 0.15    # 0.10=更宽松，0.20=更严格

    # 压缩 — 信号太少就放宽收窄比
    amp_narrow_ratio: float = 0.85  # 0.95=更容易通过

    # 量能 — 信号太少就降低量比要求
    fund_vol_ratio: float = 1.05    # 1.0=不要求放量

    # 输出 — 想要更多候选就降低
    min_score: int = 40             # 20=几乎全输出

    # 股票池
    stock_pool: str = "all"         # "hot"=快速模式
```

---

## 11. 常见问题

**Q: 为什么扫不到信号？**
A: 口袋支点信号天然稀缺（全市场每天约5-20个）。如果连续多日为零，检查：(1) 市场是否处于单边下跌/急速上涨（无压缩） (2) `min_score` 阈值是否过高。

**Q: 全市场扫描太慢怎么办？**
A: 日常用 `--pool hot`（10-30秒），周末用 `--pool all`（3-8分钟）。

**Q: 回测信号很少怎么办？**
A: 降低 `--min-score 20` 并扩大回测区间。信号稀缺本身说明模型特异性高，假信号少。

**Q: 东财接口报错？**
A: mootdx + 同花顺 + 腾讯接口均不受影响。只有 `hs300`/`zz500` 依赖东财 push2，失败时会自动 fallback 到 `hot`。
