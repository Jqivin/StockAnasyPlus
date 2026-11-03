"""
SQLite 数据存储层
-----------------
存储完整的交易记录（买入+卖出+风控指标），支持按不同维度查询分析。
"""

import os
import sqlite3
from datetime import datetime


class TradeDB:
    """回测交易数据库"""

    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                name TEXT DEFAULT '',
                signal_date TEXT NOT NULL,
                signal_types TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL DEFAULT 0,
                grade TEXT NOT NULL DEFAULT 'C',
                signal_close REAL NOT NULL DEFAULT 0,
                buy_date TEXT NOT NULL,
                buy_price REAL NOT NULL DEFAULT 0,
                sell_date TEXT NOT NULL DEFAULT '',
                sell_price REAL DEFAULT 0,
                sell_reason TEXT DEFAULT '',
                return_pct REAL DEFAULT 0,
                hold_days INTEGER DEFAULT 0,
                max_return_pct REAL DEFAULT 0,
                max_drawdown_pct REAL DEFAULT 0,
                run_id TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_code ON trades(code);
            CREATE INDEX IF NOT EXISTS idx_signal_date ON trades(signal_date);
            CREATE INDEX IF NOT EXISTS idx_grade ON trades(grade);
            CREATE INDEX IF NOT EXISTS idx_sell_reason ON trades(sell_reason);
            CREATE INDEX IF NOT EXISTS idx_run_id ON trades(run_id);
            CREATE INDEX IF NOT EXISTS idx_return ON trades(return_pct);

            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL,
                name TEXT DEFAULT '',
                signal_date TEXT NOT NULL,
                signal_types TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL DEFAULT 0,
                grade TEXT NOT NULL DEFAULT 'C',
                buy_date TEXT NOT NULL,
                buy_price REAL NOT NULL DEFAULT 0,
                is_held INTEGER NOT NULL DEFAULT 1,
                sell_date TEXT DEFAULT '',
                sell_price REAL DEFAULT 0,
                sell_reason TEXT DEFAULT '',
                return_pct REAL DEFAULT 0,
                hold_days INTEGER DEFAULT 0,
                max_return_pct REAL DEFAULT 0,
                max_drawdown_pct REAL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','localtime')),
                updated_at TEXT DEFAULT (datetime('now','localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_pos_code ON positions(code);
            CREATE INDEX IF NOT EXISTS idx_pos_held ON positions(is_held);
            CREATE INDEX IF NOT EXISTS idx_pos_signal ON positions(signal_date);
        """)
        self.conn.commit()

    def insert_trade(self, trade: dict):
        """插入单笔交易"""
        self.conn.execute("""
            INSERT INTO trades (code, name, signal_date, signal_types, score, grade,
                               signal_close, buy_date, buy_price,
                               sell_date, sell_price, sell_reason,
                               return_pct, hold_days, max_return_pct, max_drawdown_pct,
                               run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade.get("code", ""),
            trade.get("name", ""),
            trade.get("signal_date", ""),
            trade.get("signal_types", ""),
            trade.get("score", 0),
            trade.get("grade", ""),
            trade.get("signal_close", 0),
            trade.get("buy_date", ""),
            trade.get("buy_price", 0),
            trade.get("sell_date", ""),
            trade.get("sell_price", 0),
            trade.get("sell_reason", ""),
            trade.get("return_pct", 0),
            trade.get("hold_days", 0),
            trade.get("max_return_pct", 0),
            trade.get("max_drawdown_pct", 0),
            trade.get("run_id", ""),
        ))
        self.conn.commit()

    def insert_trades_batch(self, trades: list[dict]):
        """批量插入交易"""
        rows = [(
            t.get("code", ""), t.get("name", ""),
            t.get("signal_date", ""), t.get("signal_types", ""),
            t.get("score", 0), t.get("grade", ""),
            t.get("signal_close", 0), t.get("buy_date", ""),
            t.get("buy_price", 0), t.get("sell_date", ""),
            t.get("sell_price", 0), t.get("sell_reason", ""),
            t.get("return_pct", 0), t.get("hold_days", 0),
            t.get("max_return_pct", 0), t.get("max_drawdown_pct", 0),
            t.get("run_id", ""),
        ) for t in trades]
        self.conn.executemany("""
            INSERT INTO trades (code, name, signal_date, signal_types, score, grade,
                               signal_close, buy_date, buy_price,
                               sell_date, sell_price, sell_reason,
                               return_pct, hold_days, max_return_pct, max_drawdown_pct,
                               run_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        self.conn.commit()

    def get_all_trades(self, run_id: str = None) -> list[dict]:
        """获取所有交易"""
        if run_id:
            cur = self.conn.execute(
                "SELECT * FROM trades WHERE run_id=? ORDER BY return_pct DESC", (run_id,))
        else:
            cur = self.conn.execute("SELECT * FROM trades ORDER BY return_pct DESC")
        return [dict(row) for row in cur.fetchall()]

    def get_summary(self, run_id: str = None) -> dict:
        """获取汇总统计"""
        where = f"WHERE run_id='{run_id}'" if run_id else ""
        cur = self.conn.execute(f"""
            SELECT
                COUNT(*) as total,
                ROUND(AVG(return_pct), 2) as avg_return,
                ROUND(AVG(CASE WHEN return_pct > 0 THEN return_pct ELSE NULL END), 2) as avg_win,
                ROUND(AVG(CASE WHEN return_pct <= 0 THEN return_pct ELSE NULL END), 2) as avg_loss,
                ROUND(SUM(CASE WHEN return_pct > 0 THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 1) as win_rate,
                ROUND(AVG(hold_days), 1) as avg_hold_days,
                ROUND(MAX(return_pct), 2) as max_return,
                ROUND(MIN(return_pct), 2) as min_return,
                ROUND(AVG(max_return_pct), 2) as avg_max_return,
                ROUND(AVG(max_drawdown_pct), 2) as avg_max_drawdown
            FROM trades {where}
        """)
        row = cur.fetchone()
        if row:
            d = dict(row)
            avg_win = d.get("avg_win") or 0
            avg_loss = abs(d.get("avg_loss") or 0)
            d["profit_factor"] = round(avg_win / avg_loss, 2) if avg_loss > 0 else 999
            return d
        return {}

    def get_by_grade(self, run_id: str = None) -> list[dict]:
        """按等级统计"""
        where = f"WHERE run_id='{run_id}'" if run_id else ""
        cur = self.conn.execute(f"""
            SELECT grade,
                   COUNT(*) as count,
                   ROUND(AVG(return_pct), 2) as avg_return,
                   ROUND(SUM(CASE WHEN return_pct > 0 THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 1) as win_rate
            FROM trades {where}
            GROUP BY grade ORDER BY grade
        """)
        return [dict(row) for row in cur.fetchall()]

    def get_by_signal_type(self, run_id: str = None) -> list[dict]:
        """按信号类型统计"""
        where = f"WHERE run_id='{run_id}'" if run_id else ""
        cur = self.conn.execute(f"""
            SELECT signal_types,
                   COUNT(*) as count,
                   ROUND(AVG(return_pct), 2) as avg_return,
                   ROUND(SUM(CASE WHEN return_pct > 0 THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 1) as win_rate
            FROM trades {where}
            GROUP BY signal_types ORDER BY count DESC
        """)
        return [dict(row) for row in cur.fetchall()]

    def get_by_sell_reason(self, run_id: str = None) -> list[dict]:
        """按卖出原因统计"""
        where = f"WHERE run_id='{run_id}'" if run_id else ""
        cur = self.conn.execute(f"""
            SELECT sell_reason,
                   COUNT(*) as count,
                   ROUND(AVG(return_pct), 2) as avg_return,
                   ROUND(AVG(hold_days), 1) as avg_hold_days
            FROM trades {where}
            GROUP BY sell_reason ORDER BY count DESC
        """)
        return [dict(row) for row in cur.fetchall()]

    def get_run_ids(self) -> list[str]:
        """获取所有回测运行ID"""
        cur = self.conn.execute(
            "SELECT DISTINCT run_id, COUNT(*) as cnt FROM trades GROUP BY run_id ORDER BY run_id DESC")
        return [dict(row) for row in cur.fetchall()]

    def open_position(self, pos: dict):
        """开仓（插入新持仓记录）"""
        self.conn.execute("""
            INSERT INTO positions (code, name, signal_date, signal_types, score, grade,
                                   buy_date, buy_price, is_held)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """, (
            pos.get("code", ""),
            pos.get("name", ""),
            pos.get("signal_date", ""),
            pos.get("signal_types", ""),
            pos.get("score", 0),
            pos.get("grade", ""),
            pos.get("buy_date", ""),
            pos.get("buy_price", 0),
        ))
        self.conn.commit()

    def mark_sold(self, pos_id: int, sell_info: dict):
        """标记持仓已卖出"""
        self.conn.execute("""
            UPDATE positions SET
                is_held = 0,
                sell_date = ?,
                sell_price = ?,
                sell_reason = ?,
                return_pct = ?,
                hold_days = ?,
                max_return_pct = ?,
                max_drawdown_pct = ?,
                updated_at = datetime('now','localtime')
            WHERE id = ?
        """, (
            sell_info.get("sell_date", ""),
            sell_info.get("sell_price", 0),
            sell_info.get("sell_reason", ""),
            sell_info.get("return_pct", 0),
            sell_info.get("hold_days", 0),
            sell_info.get("max_return_pct", 0),
            sell_info.get("max_drawdown_pct", 0),
            pos_id,
        ))
        self.conn.commit()

    def get_open_positions(self) -> list[dict]:
        """获取所有持仓中的记录"""
        cur = self.conn.execute(
            "SELECT * FROM positions WHERE is_held=1 ORDER BY buy_date DESC")
        return [dict(row) for row in cur.fetchall()]

    def get_position_summary(self) -> dict:
        """获取持仓/平仓汇总"""
        cur = self.conn.execute("""
            SELECT
                COUNT(*) as total,
                COALESCE(SUM(CASE WHEN is_held=1 THEN 1 ELSE 0 END), 0) as held,
                COALESCE(SUM(CASE WHEN is_held=0 THEN 1 ELSE 0 END), 0) as closed,
                ROUND(AVG(CASE WHEN is_held=0 THEN return_pct ELSE NULL END), 2) as avg_return,
                ROUND(COALESCE(SUM(CASE WHEN is_held=0 AND return_pct > 0 THEN 1 ELSE 0 END), 0) * 100.0 /
                      NULLIF(SUM(CASE WHEN is_held=0 THEN 1 ELSE 0 END), 0), 1) as win_rate
            FROM positions
        """)
        row = cur.fetchone()
        return dict(row) if row else {}

    def close(self):
        self.conn.close()
