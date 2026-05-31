"""
一夜持股战法 — 工具函数
代码归一化 / 市场前缀 / 涨停判定 / 交易日校验
"""

from datetime import datetime


def normalize_code(code: str) -> str:
    """
    Ticker 格式归一化为纯 6 位数字。
    支持: SH688017 / sh688017 / 688017.SH / 688017.sh / 688017
    """
    code = code.strip().upper()
    if "." in code:
        code = code.split(".")[0]
    for prefix in ("SH", "SZ", "BJ"):
        if code.startswith(prefix):
            code = code[len(prefix):]
    return code


def get_prefix(code: str) -> str:
    """6位代码 → 市场前缀 (sh/sz/bj)"""
    code = normalize_code(code)
    if code.startswith(("6", "9")):
        return "sh"
    elif code.startswith("8"):
        return "bj"
    else:
        return "sz"


def is_main_board(code: str) -> bool:
    """
    判断是否主板（非创业板、非科创板、非北交所）。
    输入: 6位纯数字代码
    """
    code = normalize_code(code)
    if code.startswith("8"):
        return False  # 北交所
    if code.startswith(("300", "301")):
        return False  # 创业板
    if code.startswith(("688", "689")):
        return False  # 科创板
    if code.startswith(("60", "00")):
        return True   # 主板
    return False


def is_limit_up(change_pct: float, close: float, last_close: float) -> bool:
    """
    主板涨停判定（±10% 涨跌停制度）。
    双重判定:
      1. 涨幅 >= 9.8%（覆盖四舍五入误差）
      2. 收盘价达到涨停价 (last_close * 1.1, 取两位小数)
    """
    if change_pct >= 9.8:
        return True
    limit_up_price = round(last_close * 1.1, 2)
    if close >= limit_up_price:
        return True
    return False


def is_trading_day(date: str) -> bool:
    """简易交易日判断：检查日期是否 <= 今天且格式正确"""
    try:
        d = datetime.strptime(date, "%Y-%m-%d")
        return d <= datetime.now()
    except ValueError:
        return False


def safe_float(value, default=0.0) -> float:
    """安全转 float，失败返回默认值"""
    try:
        return float(value) if value else default
    except (ValueError, TypeError):
        return default
