"""固定的研究方案；不遍历参数网格，不根据后段结果自动调整规则。"""
from dataclasses import dataclass

from config import ScanConfig


@dataclass(frozen=True)
class RuleProfile:
    name: str
    strategy: str = "confirmed_reversal"
    position_threshold: float = .40
    min_volume_ratio: float = 1.10
    stop_loss: float = .06
    take_profit: float = .12
    max_hold_days: int = 20
    max_entry_gap: float | None = None
    exit_on_recovery: bool = False
    max_entries_per_day: int | None = None
    market_mode: str = "base"
    loss_pause_after: int | None = None
    loss_pause_days: int = 0
    fundamentals: str = "advisory"
    min_score: float = 60

    def scan_config(self, **overrides):
        values = dict(strategy=self.strategy, position_threshold=self.position_threshold, min_volume_ratio=self.min_volume_ratio,
                      fundamentals=self.fundamentals, market_mode=self.market_mode, min_score=self.min_score)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return ScanConfig(**values)


PROFILES = {
    "original": RuleProfile("original", fundamentals="off"),
    "strict": RuleProfile("strict", fundamentals="value_quality"),
    "reversal_short": RuleProfile("reversal_short", take_profit=.04, max_hold_days=10, max_entry_gap=.03),
    "pullback_short": RuleProfile("pullback_short", strategy="pullback_rebound", position_threshold=.70, min_volume_ratio=.8,
                                  stop_loss=.05, take_profit=.04, max_hold_days=10, max_entry_gap=.03),
    "pullback_top1": RuleProfile("pullback_top1", strategy="pullback_rebound", position_threshold=.70, min_volume_ratio=.8,
                                 stop_loss=.05, take_profit=.05, max_hold_days=8, max_entry_gap=.03,
                                 max_entries_per_day=1, market_mode="uptrend",
                                 loss_pause_after=2, loss_pause_days=5, min_score=60),
    "pullback_fast": RuleProfile("pullback_fast", strategy="pullback_rebound", position_threshold=.70, min_volume_ratio=.8,
                                 stop_loss=.04, take_profit=.03, max_hold_days=8, max_entry_gap=.03),
    "mean_reversion_short": RuleProfile("mean_reversion_short", strategy="mean_reversion", position_threshold=.85,
                                        min_volume_ratio=.5, stop_loss=.05, take_profit=.04, max_hold_days=8,
                                        max_entry_gap=.03, exit_on_recovery=True),
}
DEFAULT_PROFILE = "pullback_top1"
WIN_RATE_CANDIDATES = ("original", "reversal_short", "pullback_short", "pullback_top1", "pullback_fast", "mean_reversion_short")
