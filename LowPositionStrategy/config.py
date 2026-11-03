"""低位选股参数。评分是规则匹配程度，不是胜率预测。"""
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STRATEGIES = ("confirmed_reversal", "oversold_rebound", "trend_pullback", "pullback_rebound", "mean_reversion", "legacy")


@dataclass(frozen=True)
class ScanConfig:
    strategy: str = "confirmed_reversal"
    lookback: int = 120
    position_threshold: float = 0.40
    min_volume_ratio: float = 1.10
    min_amount: float = 50_000_000
    max_atr_ratio: float = 0.06
    market_filter: bool = True
    market_mode: str = "base"
    min_score: float = 60
    fundamentals: str = "off"

    def __post_init__(self):
        if self.strategy not in STRATEGIES:
            raise ValueError(f"未知策略: {self.strategy}")
        if self.lookback < 60:
            raise ValueError("lookback 至少为60个交易日")
        if not 0 < self.position_threshold < 1:
            raise ValueError("position_threshold 必须在0和1之间")
        if self.min_volume_ratio <= 0 or self.min_amount < 0 or self.max_atr_ratio <= 0:
            raise ValueError("量能/成交额/波动率参数无效")
        if not 0 <= self.min_score <= 100:
            raise ValueError("min_score 必须在0和100之间")
        if self.market_mode not in ("base", "uptrend", "positive20"):
            raise ValueError("未知市场过滤模式")
        if self.fundamentals not in ("off", "advisory", "value", "quality", "value_quality"):
            raise ValueError("未知基本面筛选模式")
