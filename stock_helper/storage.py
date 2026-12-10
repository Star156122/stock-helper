"""SQLite 儲存：累積每日價量歷史，並記錄已送出的提醒（避免盤中重複推送）。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

from .fetcher import COLUMNS

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    code    TEXT NOT NULL,
    date    TEXT NOT NULL,
    open    REAL,
    high    REAL,
    low     REAL,
    close   REAL NOT NULL,
    volume  INTEGER,
    dividend REAL DEFAULT 0,
    source  TEXT,
    updated_at TEXT,
    PRIMARY KEY (code, date)
);
CREATE TABLE IF NOT EXISTS alerts (
    code    TEXT NOT NULL,
    date    TEXT NOT NULL,
    rule    TEXT NOT NULL,
    message TEXT,
    sent_at TEXT,
    PRIMARY KEY (code, date, rule)
);
"""


class Storage:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """舊版資料庫沒有 dividend 欄位時自動補上。"""
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(prices)")}
        if "dividend" not in cols:
            with self.conn:
                self.conn.execute("ALTER TABLE prices ADD COLUMN dividend REAL DEFAULT 0")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- 價量歷史 ----------
    def upsert_prices(self, code: str, df: pd.DataFrame, source: str = "") -> int:
        """同一天的資料會被覆蓋（盤中多次執行時，以最新一次為準）。"""
        if df.empty:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        if "dividend" not in df:
            df = df.assign(dividend=0.0)
        rows = [
            (code, r.date, r.open, r.high, r.low, float(r.close), int(r.volume), float(r.dividend or 0), source, now)
            for r in df[COLUMNS].itertuples(index=False)
        ]
        with self.conn:
            self.conn.executemany(
                """INSERT INTO prices (code, date, open, high, low, close, volume, dividend, source, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(code, date) DO UPDATE SET
                     open=excluded.open, high=excluded.high, low=excluded.low,
                     close=excluded.close, volume=excluded.volume, dividend=excluded.dividend,
                     source=excluded.source, updated_at=excluded.updated_at""",
                rows,
            )
        return len(rows)

    def load_prices(self, code: str, limit: int | None = None) -> pd.DataFrame:
        """依日期由舊到新回傳；limit 表示只取最近幾筆。"""
        sql = "SELECT date, open, high, low, close, volume, dividend FROM prices WHERE code = ? ORDER BY date DESC"
        params: tuple = (code,)
        if limit:
            sql += " LIMIT ?"
            params = (code, limit)
        df = pd.read_sql_query(sql, self.conn, params=params)
        return df.iloc[::-1].reset_index(drop=True)

    def count_prices(self, code: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM prices WHERE code = ?", (code,)).fetchone()[0]

    # ---------- 提醒紀錄 ----------
    def alert_sent(self, code: str, date: str, rule: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM alerts WHERE code = ? AND date = ? AND rule = ?", (code, date, rule)
        ).fetchone()
        return row is not None

    def record_alert(self, code: str, date: str, rule: str, message: str = "") -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO alerts (code, date, rule, message, sent_at) VALUES (?, ?, ?, ?, ?)",
                (code, date, rule, message, datetime.now().isoformat(timespec="seconds")),
            )
