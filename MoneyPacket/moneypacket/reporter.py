"""
输出与格式化模块
------------------
- Console 美化输出（按评分分S/A/B三级展示）
- CSV 导出（包含完整信号详情）
- 图形结构解释文本生成
"""

import csv
import os
from datetime import datetime

from .config import MoneySelectConfig, DEFAULT_CONFIG
from .scorer import get_grade


def generate_description(signal_result: dict) -> str:
    """
    生成图形结构的中文解释文本。

    Args:
        signal_result: detect_signal() 的结果 + score

    Returns:
        简短的结构解释文本
    """
    types = signal_result.get("types", [])
    trend = signal_result.get("trend", {})
    compression = signal_result.get("compression", {})
    fund = signal_result.get("fund", {})

    parts = []

    # 趋势描述
    if trend.get("mid_uptrend"):
        parts.append("中期上升趋势(MA20>MA60)")
    elif trend.get("short_uptrend"):
        parts.append("短期强势(MA5>MA20)")
    parts.append(f"20日涨幅{trend.get('chg_20d', '?')}%")

    # 结构描述
    amp_ratio = compression.get("amp_ratio", 1)
    if amp_ratio < 0.7:
        parts.append("振幅显著收窄")
    elif amp_ratio < 0.85:
        parts.append("振幅逐步收窄")
    if compression.get("below_ma20_days", 1) == 0:
        parts.append("站稳MA20上方")

    # 资金描述
    vol_ratio = fund.get("vol_ratio", 0)
    if vol_ratio > 2.0:
        parts.append("上涨放量明显")
    elif vol_ratio > 1.2:
        parts.append("量价配合良好")
    if fund.get("obv_at_high"):
        parts.append("OBV高位运行")

    # 触发描述
    if "回踩反包" in types:
        parts.append("缩量回踩均线后阳线反包")
    if "平台突破" in types:
        parts.append("放量突破整理平台")
    if "VCP启动" in types:
        parts.append("VCP收敛末端放量启动")

    return "；".join(parts)


def format_console_output(signals: list[dict],
                          scan_date: str,
                          total_scanned: int) -> str:
    """
    格式化控制台输出。

    Args:
        signals: 信号列表 [{code, name, types, score, grade, ...}]
        scan_date: 扫描日期
        total_scanned: 总扫描股票数

    Returns:
        格式化后的字符串
    """
    lines = []
    sep = "=" * 70

    lines.append(sep)
    lines.append(f"  MoneySelect 口袋支点选股 — {scan_date}")
    lines.append(f"  扫描股票: {total_scanned} 只 | 输出信号: {len(signals)} 只")
    lines.append(sep)

    if not signals:
        lines.append("")
        lines.append("  (无信号 — 市场可能处于单边下跌或横盘整理中)")
        lines.append("")
        return "\n".join(lines)

    # 按等级分组
    for grade, emoji, label in [("S", "[S]", "S级 (80-100) 强烈关注"),
                                 ("A", "[A]", "A级 (60-79)  重点关注"),
                                 ("B", "[B]", "B级 (40-59)  观察级别"),
                                 ("C", "[C]", "C级 (0-39)   仅供参考")]:
        group = [s for s in signals if s.get("grade") == grade]
        if not group:
            continue

        lines.append(f"  {label}")
        lines.append(f"  {'─' * 60}")

        for s in group:
            code = s.get("code", "")
            name = s.get("name", "")
            types_str = "+".join(s.get("types", []))
            score = s.get("score", 0)
            desc = s.get("description", "")
            close = s.get("close", 0)
            chg_20d = s.get("chg_20d", 0)
            vol_ratio = s.get("vol_ratio", 0)

            lines.append(f"  {code} {name:<8s} | {types_str:<10s} | {score}分")
            lines.append(f"    收盘:{close:.2f} | 20日涨幅:{chg_20d:+.1f}% | 量比:{vol_ratio:.2f}")
            if desc:
                lines.append(f"    → {desc}")
            lines.append("")

    lines.append(sep)
    return "\n".join(lines)


def export_csv(signals: list[dict],
               scan_date: str,
               output_dir: str = "output/signals") -> str:
    """
    导出信号为 CSV 文件。

    Args:
        signals: 信号列表
        scan_date: 扫描日期 (YYYY-MM-DD)
        output_dir: 输出目录

    Returns:
        保存的文件路径
    """
    os.makedirs(output_dir, exist_ok=True)
    filename = f"{scan_date}_moneypacket.csv"
    filepath = os.path.join(output_dir, filename)

    fieldnames = [
        "date", "code", "name", "signal_types", "score", "grade",
        "close", "ma20", "atr14",
        "chg_20d", "amp_ratio", "vol_ratio", "obv_slope",
        "trend_summary", "compression_summary", "fund_summary",
        "trigger_summary", "description",
    ]

    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for s in signals:
            # 提取摘要字段
            trend = s.get("trend", {})
            compression = s.get("compression", {})
            fund = s.get("fund", {})
            trigger_detail = s.get("trigger_detail", {})

            row = {
                "date": scan_date,
                "code": s.get("code", ""),
                "name": s.get("name", ""),
                "signal_types": "+".join(s.get("types", [])),
                "score": s.get("score", 0),
                "grade": s.get("grade", ""),
                "close": s.get("close", 0),
                "ma20": compression.get("ma20", ""),
                "atr14": compression.get("atr_latest", ""),
                "chg_20d": trend.get("chg_20d", 0),
                "amp_ratio": compression.get("amp_ratio", 0),
                "vol_ratio": fund.get("vol_ratio", 0),
                "obv_slope": fund.get("obv_slope", 0),
                "trend_summary": trend.get("ma_relation", ""),
                "compression_summary": f"振幅收窄={compression.get('amp_ratio', 0)} ATR斜率={compression.get('atr_slope', 0)}",
                "fund_summary": f"量比={fund.get('vol_ratio', 0)} OBV斜率={fund.get('obv_slope', 0)}",
                "trigger_summary": s.get("types", []),
                "description": s.get("description", ""),
            }
            writer.writerow(row)

    return filepath


def output_results(signals: list[dict],
                   scan_date: str,
                   total_scanned: int,
                   config: MoneySelectConfig = DEFAULT_CONFIG) -> None:
    """
    统一输出入口 — 根据 config.output_format 决定输出方式。

    Args:
        signals: 信号列表（已含 score/grade/description）
        scan_date: 扫描日期
        total_scanned: 总扫描数
        config: 配置
    """
    output_fmt = config.output_format

    # Console 输出
    if output_fmt in ("console", "both"):
        print(format_console_output(signals, scan_date, total_scanned))

    # CSV 输出
    if output_fmt in ("csv", "both"):
        filepath = export_csv(signals, scan_date, config.output_dir)
        print(f"  完整信号列表已保存: {filepath}")
