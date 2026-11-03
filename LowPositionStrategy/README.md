# 低位反转策略

独立的A股收盘选股工具：自动获取日线、批量扫描股票池、输出低位观察名单和转强信号，并支持分段回测比较。低位指历史价格区间中的位置，不代表估值便宜。

## 快速开始

在项目根目录安装依赖并运行：

```powershell
python -m pip install -r LowPositionStrategy/requirements.txt
python LowPositionStrategy/main.py scan
```

默认自动获取沪深主板股票列表，排除名称含ST、退市标识的股票，4线程获取前复权日线，使用`pullback_top1`研究方案；每日最多一个入场信号，基本面改为评分排序，缺失不再封住技术买点。首次全市场运行还会下载财报和历史市值，可先试扫：

日常扫描范围（2026-10-28确认）：使用`--pool mainboard`扫描全部沪深A股主板，排除创业板、科创板和北交所，继续排除ST及退市风险股票。不使用`--limit`、研究池文件或固定科技股名单替代完整主板；单股查询仍可使用`--custom`。每次报告股票池数量、行情成功/失败数和实际行情日期；接口失败必须标为覆盖缺失。

```powershell
python LowPositionStrategy/main.py scan --pool mainboard
```

```powershell
python LowPositionStrategy/main.py scan --limit 50
python LowPositionStrategy/main.py scan --custom 000001,600036,600519 --fundamentals quality
python LowPositionStrategy/main.py scan --pool all --workers 4
python LowPositionStrategy/main.py scan --pool-file my_stocks.csv
```

`--pool all`增加创业板和科创板，不包括北交所。`--custom`和`--pool-file`直接采用自定义股票范围，覆盖`--pool`；文件列为`code,name`或`代码,名称`，代码列保留六位。股票池不会在失败时偷偷替换成热门股榜。

## 第三版：胜率优先的规则修改

默认`--profile pullback_top1`：中期趋势稳定时，参与短线回撤后的转强，每个交易日最多选择一个技术评分最高的信号，技术评分门槛为60分，止盈5%、止损5%、最长持有8个交易日；连续两笔已完成交易亏损后暂停5个自然日；信号后下一交易日开盘跳空绝对值超过3%则跳过。评分门槛已参数化，后续新样本可冻结规则验证。条件与参数属于研究设计，未验证为稳定盈利策略。

- 120日价格位置上限从40%调整为70%，同时要求相对120日高点回撤至少3%；这是趋势中的相对低位，并非长期底部。
- MA60不下降、价格不低于MA60的97%、MA20不低于MA60的98%；过去5日RSI5曾不高于40，且有回踩MA10。
- 阳线收盘靠近当日高点，较前日上涨并收复MA5，距MA20不超过4%，RSI14在35～65，量比0.8～2.5。
- 仍保留大盘环境、成交额、ATR、急跌、停牌和ST过滤。
- 基本面默认`advisory`：技术分占90%、基本面分占10%用于排序；`--min-score`仍只检查技术分。资料缺失记中性50分，输出“缺失/部分/完整”和具体风险，不视为财务确认。排序不会改变独立股票账户回测的入场集合，也没有验证按排名构建组合的效果。

| --profile | 技术与退出规则 | 基本面默认 |
|---|---|---|
| pullback_top1（默认） | 趋势回撤修复；每日最多一个；止损5%、止盈5%、8日 | 仅评分 |
| pullback_short | 趋势回撤修复；止损5%、止盈4%、10日 | 仅评分 |
| original | 原低位突破；止损6%、止盈12%、20日 | 关闭 |
| strict | 第二版原低位突破；止损6%、止盈12%、20日 | 估值与质量硬过滤 |
| reversal_short | 原入场，止损6%、止盈4%、10日 | 仅评分 |
| pullback_fast | 趋势回撤修复；止损4%、止盈3%、8日 | 仅评分 |
| mean_reversion_short | MA120上行时RSI2超卖；修复MA5后退出，另有5%止损、4%止盈、8日上限 | 仅评分 |

固定49股、2025-01-01至2026-10-23历史复核：原规则71笔、胜率40.85%、盈利因子0.91；第三版95笔、胜率46.32%、盈利因子0.68；默认第四版每日最多一个信号、上升趋势过滤及连续亏损暂停，34笔、胜率58.82%、盈利因子1.56、平均单股收益约+0.47%。优势仍小，不能宣传为稳定高胜率。训练段的64.52%也不能当作未来胜率。规则修改、完整试验与限制见[OPTIMIZATION_V4.md](OPTIMIZATION_V4.md)。

```powershell
python LowPositionStrategy/main.py scan
python LowPositionStrategy/main.py scan --profile original
python LowPositionStrategy/main.py scan --profile strict
```

`scan`导出退出比例、持有期与跳空限制供执行参考，不会自动下单。

## HTML 收盘报告

`scan` 结束后自动生成 `report.html`（`--no-report` 可关闭），内容包括：

- **重点观察**：当日转强信号与最接近触发的候选（评分优先、位置次之）；
- **低谷区间**：满足低位、流动性与风险条件的观察名单，按评分展示前 40 只，附搜索筛选；
- **低估科技股**：科技行业（半导体、消费电子、软件、通信、计算机等）中处于低位、且 PE(TTM) 位于同行业较便宜一侧的股票，行业分位由当日全市场快照按行业排名计算；
- **板块资金**：东方财富行业板块主力净流入，展示流入/流出前 20 与对比图；
- **K 线**：点击任意行弹出该股日线图（腾讯前复权缓存，含 MA5/10/20/60 与成交量）。

估值快照与板块资金流按交易日缓存在 `output/cache/`，同一天重复生成不再请求。已有扫描结果可单独重新生成：

```powershell
python LowPositionStrategy/main.py report --scan-dir output/mainboard_asof_20261103/scan_2026-11-03_214945388698
```

报告只做展示与筛选，不改变策略信号，也不写入任何交易指令。行业分类、PE/PB 与主力资金均来自东方财富公开接口，口径与项目自身财务模块不同，不能替代后者用于硬过滤。

## 可选：严格估值与盈利质量筛选

第二版的硬过滤仍可通过`--profile strict`或`--fundamentals value_quality`使用。默认已改成`advisory`，避免历史财报覆盖不足导致所有技术信号被排除。

| 模式 | 含义 |
|---|---|
| off | 原技术规则，便于对照 |
| advisory（默认） | 基本面仅评分和提示，不拦截技术信号 |
| value | 加行业相对估值过滤 |
| quality | 加盈利质量过滤，适合缺少同行的小型自选池 |
| value_quality | 同时要求估值与质量通过 |

```powershell
python LowPositionStrategy/main.py scan --fundamentals value_quality
python LowPositionStrategy/main.py scan --custom 000001,600036 --fundamentals quality
python LowPositionStrategy/main.py scan --fundamentals off
```

行业估值默认要求：正盈利公司的自行计算PE处于本次股票池同日同行的较低40%；银行改用归母权益口径PB。同日同行同指标至少5个有效样本（含自身），样本不足明确排除，不替换成全市场PE。小型自选池建议使用`quality`，或扩大同业股票范围；默认全主板池能提供更广的比较范围，但仍受数据覆盖影响。

盈利质量要求：TTM归母和扣非利润为正、连续两份年报扣非盈利、这两年的ROE均不低于8%、TTM扣非/归母利润至少70%、最新累计扣非利润同比不低于-20%。普通企业另要求TTM经营现金流为正且覆盖同期合并净利润至少80%、资产负债率不高于65%。银行替换为不良率不高于2%、拨备覆盖率不低于150%、核心一级资本充足率不低于9%；这些是本项目研究阈值，不是对监管要求的解释。券商和保险等其他金融机构的质量模型暂不支持，会明确排除。

TTM按“本期累计+上一完整年度-上年同期累计”计算，禁止把半年盈利直接乘2。PE采用历史当天市值/当时已知TTM归母利润，PB采用历史市值/当时已知归母权益；不读取接口直接提供的历史PE，也不把前复权股价除以当前EPS。PB并未进一步调整优先股和永续工具，属于归母权益近似口径。

自身历史估值分位也会展示：滚动3年窗口，至少252条有效估值记录。由于历史财报修订导致可用记录不足，默认不将其作为硬性门槛；需要时显式启用：

```powershell
python LowPositionStrategy/main.py scan --profile strict --require-history-valuation --history-quantile 0.4
python LowPositionStrategy/main.py scan --profile strict --industry-quantile 0.4 --min-peers 5 --min-roe 0.08
```

财报从`max(公告日期,更新日期)`的次日起使用；无公告日期不猜测。公共接口只提供的修订版本，不会按最早公告日期回填到过去；未标明的修订仍可能无法识别，因此这不是具有完整历史版本的专业时点数据库。日期、覆盖率和被过滤原因会输出供审计。第二版实现和真实实验见`OPTIMIZATION_V2.md`。

## 低位策略

| --strategy | 规则 | 适用目的 |
|---|---|---|
| pullback_rebound（默认方案） | MA60稳定，短线回撤后阳线收复MA5 | 趋势中的相对低位修复 |
| mean_reversion | MA120上行，RSI2超卖且处20日区间低位 | 另一组研究候选，使用mean_reversion_short方案启用修复退出 |
| confirmed_reversal | 低位、MA20趋平、收复MA20、突破前5日收盘、放量且收盘靠近最高价 | 等待明确转强，属于待验证候选策略 |
| oversold_rebound | 近期RSI低于30、近期收盘跌破布林下轨，随后收复下轨和MA5 | 超跌后的止跌确认 |
| trend_pullback | MA20高于MA60、MA60向上，缩量回踩后重新收复MA10 | 上升趋势中的相对低位 |
| legacy | 原有均线、RSI和成交量规则 | 兼容旧回测、作为比较基线 |

```powershell
python LowPositionStrategy/main.py scan --strategy oversold_rebound
python LowPositionStrategy/main.py scan --lookback 120 --position-threshold 0.4 --min-amount 50000000
```

低位定义随方案不同：`original/strict`为120日收盘区间下方40%，默认`pullback_top1`为下方70%并要求相对高点至少回撤3%。所有非legacy策略过滤近期急跌、高波动、近20日均成交额不足5000万元的股票。默认要求上证指数MA20不低于MA60且20日跌幅不超过8%。指数弱势时仍输出低位观察名单，但不输出转强信号。`--no-market-filter`可显式关闭。

评分为0～100的规则匹配分，不是胜率或上涨概率。`--min-score`只控制转强信号的阈值，不隐藏尚未转强的低位观察股；`--top`只控制控制台展示数量，CSV保存全部结果。

## 输出和数据规则

结果位于本模块`output/scan_日期_时间/`：

- `signals.csv`：满足策略和市场过滤的转强信号。
- `watchlist.csv`：满足低位、流动性和风险条件，尚待转强的观察股。
- `issues.csv`：逐股下载失败、无数据、停牌、历史不足和规则排除原因。
- `summary.json`：股票池规模、实际交易日、成功/失败数量与市场状态。
- `run.json`：完整参数、股票池快照、下载区间和运行时间，便于复现。
- `fundamentals.csv`：全体成功获取基本面的证券快照，包括PE/PB、同行与自身历史分位、利润、ROE、现金流、公告可用日期及筛选状态。
- `financial_errors.csv`：财报/历史市值下载、解析和覆盖失败；严格模式基本面全失败时退出码为2。advisory模式继续输出技术信号，并显式标记财务缺失。

代码、名称、交易日、策略、评分、价格位置、RSI、量比、20日均成交额、ATR波动率和原因均导出。零信号是有效结果，不会强行挑选股票。

行情采用腾讯前复权日线，按自然年大小的区间分页下载；成交量统一为股，成交额统一为元。部分日期没有成交额时，用收盘价乘成交量估算，并在缓存元数据标记`amount_estimated`。股票列表来自通达信，分别读取上海和深圳市场。

默认采用上海时区，15:10之前不使用当日日线，周末和节假日以基准指数最后一根日线为准。个股必须有同一交易日的数据，否则按停牌/数据落后排除。显式`--date`也不能超过已完成收盘日。

```powershell
python LowPositionStrategy/main.py scan --date 2026-10-23
python LowPositionStrategy/main.py scan --custom 000001,600036 --fundamentals quality --refresh
python LowPositionStrategy/main.py scan --custom 000001,600036 --fundamentals quality --date 2026-10-23 --offline
```

缓存位于`output/cache/`，区分股票/指数和复权口径。在线模式跨自然日重新获取，离线模式要求缓存覆盖请求区间；缓存缺失、损坏和行情失败均显式报告。历史日期的股票池、名称和风险警示使用当前信息，不能据此宣称回测消除了幸存者偏差。

## 批量下载和策略比较

```powershell
python LowPositionStrategy/main.py download --custom 000001,600036 --start 2023-01-01 --date 2026-10-23
python LowPositionStrategy/main.py compare --pool-file LowPositionStrategy/examples/research_pool.csv --start 2023-01-01 --split-date 2025-01-01 --date 2026-10-23
python LowPositionStrategy/main.py compare --compare-mode fundamentals --profile original --pool-file my_stocks.csv --start 2023-01-01 --split-date 2025-01-01 --date 2026-10-23
python LowPositionStrategy/main.py compare --compare-mode strategies --profile original --custom 000001,600036 --start 2023-01-01 --split-date 2025-01-01 --date 2026-10-23
```

`compare`默认`--compare-mode win_rate`，固定比较original、reversal_short、pullback_short、pullback_top1、pullback_fast、mean_reversion_short六组。只按训练段选择：至少30笔、10只发生交易的股票、6个入场月份、盈利因子至少1.05、平均单笔和单股收益为正、最差单股回撤不超过25%；通过后优先盈利因子，再看平均单笔收益和Wilson胜率下限。先保存选择，再计算后段，并单独记录后段是否通过收益底线。不按后段更换赢家。默认研究模式不接受单组规则覆盖，费用仍可配置。

输出`training_profiles.csv`、`selection.json`、`win_rate_comparison.csv`、`win_rate_trades.csv`。零交易的胜率留空，表示无法计算。Wilson下限仅为描述性近似，股票交易存在相关性，不能将其当作严格独立样本置信保证。

`--compare-mode fundamentals`恢复同一技术策略下的`off/value/quality/value_quality`四组对照；`--compare-mode strategies`比较六套技术规则，此时`--fundamentals`控制共同基本面模式。统一退出参数取自`--profile`，可显式覆盖；mean_reversion_short方案专用的修复退出不能直接套用到其他技术策略。训练段和后段独立从空仓开始，指标预热只用之前的历史。已查看的后段不能再称作全新独立验证。

基本面和技术策略对照输出`comparison.csv`、`comparison_trades.csv`。所有模式输出下载错误和运行快照。统计包含扣费胜率、Wilson 95%胜率下限、盈利因子、单股收益均值及最差单股回撤。股票分别使用独立账户，收益均值不是共享资金组合收益；最差单股回撤不是组合回撤。交易数量少于30会标为样本不足，更多交易也不自动证明策略有效。

基本面对比另输出`matched_comparison.csv`和`matched_comparison_trades.csv`，让四组（包括原规则）统一限制在财务/估值数据完整的股票和日期上，避免将数据缺失导致的不同交易时段误判为策略收益差异。覆盖率低于80%的相关对照标记为“财务覆盖不足，不能用于优劣结论”；80%只是本项目的报告警戒阈值，不代表统计有效。`fundamentals.csv`保存交易区间内每日基本面面板，交易记录附信号日及所用财报可用日期。

`download`只预取价格行情；财报和市值会在`scan`/基本面对比时获取并缓存到`output/cache/fundamentals/`。离线运行需要这些缓存已覆盖请求区间。

回测按日推进：T日收盘确认，T+1开盘买入，买入当天不卖出。按100股整手、佣金最低5元、卖出税费、滑点计算净盈亏；一字涨停不买、一字跌停和停牌延迟退出。同日同时触及止盈/止损时按止损处理。无法期末平仓时保留未实现盈亏并报告未平仓数量。费用只是可调模拟参数。

日线无法模拟盘口排队成交；涨跌停按复权价近似判断。科创板最低申报数量、历史涨跌幅制度变化和完整除权除息现金流没有逐项还原，严谨评估优先使用主板与逐笔成交数据。当前获取的前复权历史也不是历史时点冻结数据。

## 第一版技术规则的真实数据验证

2026-10-25使用固定20只沪深股票，训练区间2023-01-01至2024-12-31，验证区间2025-01-01至2026-10-23。保持规则和退出参数一致，未根据验证结果调参。

| 策略 | 训练交易数/胜率 | 验证交易数/胜率 | 验证盈利因子 | 验证单股收益均值 |
|---|---|---|---|---|
| 低位放量转强 | 22 / 50.0% | 30 / 26.7% | 0.43 | -2.60% |
| 超跌止跌反弹 | 10 / 60.0% | 13 / 46.2% | 1.03 | +0.05% |
| 趋势回踩 | 0 / 无交易 | 2 / 50.0% | 3.71 | +0.40% |
| 原始策略 | 38 / 52.6% | 49 / 32.7% | 0.43 | -4.35% |

这些结果不支持将任何一套规则称为已验证的高胜率策略。默认规则是可解释的筛选起点；超跌和回踩样本更少。研究依据、完整实验口径和结果位置见`STRATEGY_RESEARCH.md`。

第二版使用固定50只股票做了功能和历史覆盖检查：49只价格和基本面可用，1只价格数据未通过校验。公开财报修订导致历史覆盖较低，未获得足以验证胜率提高的交易样本；具体结果与局限见`OPTIMIZATION_V2.md`。

## 本地CSV回测兼容入口

在当前项目根目录执行：

```powershell
python LowPositionStrategy/backtest_low_position.py --data 000547_hangtian_data.csv 000001_real_data.csv --save
python LowPositionStrategy/backtest_low_position.py --data LowPositionStrategy/output/cache/sz000001_qfq.csv --strategy confirmed_reversal --lookback 120 --save
```

也可以先进入目录运行：

```powershell
cd LowPositionStrategy
python backtest_low_position.py --data ../000547_hangtian_data.csv ../000001_real_data.csv --save
```

结果默认保存在本模块`backtest_results/`，可用`--output-dir`修改。本地单标的入口默认保留legacy，且不做基准环境过滤；需要与扫描口径一致时使用`main.py compare`。

## 验证代码

```powershell
python -m pytest LowPositionStrategy/tests -q -p no:cacheprovider
```

测试覆盖未来数据不影响历史信号、RSI边界、盘中日期截断、停牌/风险股排除、市场信号降级、部分下载失败、次日成交、T+1、一字板、费用和资金对账、缓存与行情单位。

第二版另覆盖公告/修订日期、TTM拼接、负盈利PE、现金流与负债质量、银行专用口径、同行不足、自身历史不足、信号日财务门槛、共同覆盖对照、财务分页完整性和离线完整扫描（包括财务全失败退出）。当前共41项通过。
