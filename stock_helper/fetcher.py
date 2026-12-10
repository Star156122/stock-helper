"""資料擷取：以 yfinance 為主，失敗時改用台灣證券交易所開放資料（僅上市股票）。

所有資料來源都整理成同一種表格格式，欄位為：
    date(YYYY-MM-DD 字串), open, high, low, close, volume(股)
換資料來源只需要改這個模組，其他模組不受影響。
"""

from __future__ import annotations

import logging
import time
from typing import Callable

import pandas as pd
import requests

from .config import Stock

log = logging.getLogger(__name__)

COLUMNS = ["date", "open", "high", "low", "close", "volume", "dividend"]  # dividend：當天除息的每股現金股利，沒有則為 0
TWSE_DAY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
REQUEST_INTERVAL = 1.0  # 多檔抓取時每檔之間的間隔秒數，避免請求過於頻繁


class FetchError(RuntimeError):
    """所有資料來源都抓不到資料。"""


def _normalize_yf(hist: pd.DataFrame) -> pd.DataFrame:
    if hist is None or hist.empty:
        return pd.DataFrame(columns=COLUMNS)
    hist = hist.rename(columns=str.lower)
    df = hist[["open", "high", "low", "close", "volume"]].copy()
    # 除息日的漲跌要跟「參考價」比（昨收 − 股利），所以保留當天的現金股利
    df["dividend"] = hist["dividends"].fillna(0).astype(float).round(4) if "dividends" in hist else 0.0
    # yfinance 的索引帶有時區（Asia/Taipei），只取日期部分
    df.insert(0, "date", [ts.strftime("%Y-%m-%d") for ts in df.index])
    df = df.dropna(subset=["close"])
    price_cols = ["open", "high", "low", "close"]
    df[price_cols] = df[price_cols].round(2)  # 去掉 91.0999984 這類浮點誤差
    df["volume"] = df["volume"].fillna(0).astype("int64")
    return df.reset_index(drop=True)[COLUMNS]


def fetch_yfinance(stock: Stock, period: str = "3mo") -> pd.DataFrame:
    import yfinance as yf  # 延後匯入，測試時不需要安裝

    hist = yf.Ticker(stock.symbol).history(period=period, auto_adjust=False)
    return _normalize_yf(hist)


def _roc_to_iso(roc: str) -> str:
    """民國日期 1151209 → 2026-12-09。"""
    roc = roc.strip()
    year = int(roc[:-4]) + 1911
    return f"{year}-{roc[-4:-2]}-{roc[-2:]}"


def _to_float(text: str) -> float | None:
    text = str(text).replace(",", "").strip()
    if text in ("", "--", "---"):
        return None
    return float(text)


def parse_twse_day_all(rows: list[dict], code: str) -> pd.DataFrame:
    """從證交所 STOCK_DAY_ALL 的回傳中找出指定代號的當日資料。"""
    for row in rows:
        if row.get("Code") == code:
            close = _to_float(row.get("ClosingPrice", ""))
            if close is None:  # 當日無成交
                break
            return pd.DataFrame(
                [{
                    "date": _roc_to_iso(row["Date"]),
                    "open": _to_float(row.get("OpeningPrice", "")) or close,
                    "high": _to_float(row.get("HighestPrice", "")) or close,
                    "low": _to_float(row.get("LowestPrice", "")) or close,
                    "close": close,
                    "volume": int(_to_float(row.get("TradeVolume", "0")) or 0),
                    "dividend": 0.0,  # 證交所這份資料沒有股利資訊
                }],
                columns=COLUMNS,
            )
    return pd.DataFrame(columns=COLUMNS)


_twse_cache: dict[str, list[dict]] = {}


def fetch_twse(stock: Stock) -> pd.DataFrame:
    """備案：證交所開放資料，只有「最近一個交易日」一筆，且只涵蓋上市股票。

    搭配資料庫裡累積的歷史資料，仍然可以計算漲跌幅與均量。
    """
    if stock.market != "TW":
        return pd.DataFrame(columns=COLUMNS)
    if "rows" not in _twse_cache:  # 一次下載全部上市股票，多檔共用
        resp = requests.get(TWSE_DAY_ALL_URL, timeout=20)
        resp.raise_for_status()
        _twse_cache["rows"] = resp.json()
    return parse_twse_day_all(_twse_cache["rows"], stock.code)


def with_retry(func: Callable[[], pd.DataFrame], retries: int = 3, wait: float = 2.0,
               what: str = "") -> pd.DataFrame:
    """最多嘗試 retries 次；回傳空表格也視為失敗（Yahoo 偶爾會暫時回傳空資料）。"""
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            df = func()
            if not df.empty:
                return df
            last_error = FetchError("回傳空資料")
        except Exception as exc:  # 網路錯誤、解析錯誤都重試
            last_error = exc
        log.warning("%s 第 %d/%d 次擷取失敗：%s", what, attempt, retries, last_error)
        if attempt < retries:
            time.sleep(wait * attempt)
    raise FetchError(f"{what} 重試 {retries} 次仍失敗：{last_error}")


def fetch_stock(stock: Stock, retries: int = 3, wait: float = 2.0) -> tuple[pd.DataFrame, str]:
    """回傳 (資料表, 資料來源名稱)。"""
    try:
        return with_retry(lambda: fetch_yfinance(stock), retries, wait, f"[yfinance] {stock.symbol}"), "yfinance"
    except FetchError as primary:
        log.warning("%s 改用備案資料來源（證交所開放資料）", stock.symbol)
        try:
            return with_retry(lambda: fetch_twse(stock), 2, wait, f"[TWSE] {stock.code}"), "twse"
        except FetchError as backup:
            raise FetchError(f"{stock.label}：yfinance 與證交所資料都抓不到（{primary}；{backup}）") from backup


def fetch_many(stocks: list[Stock], retries: int = 3, wait: float = 2.0,
               interval: float = REQUEST_INTERVAL):
    """逐檔抓取，單檔失敗不影響其他檔。回傳 (成功 {code: (df, source)}, 失敗 {code: 錯誤訊息})。"""
    ok: dict[str, tuple[pd.DataFrame, str]] = {}
    failed: dict[str, str] = {}
    _twse_cache.clear()
    for i, stock in enumerate(stocks):
        if i:
            time.sleep(interval)
        try:
            ok[stock.code] = fetch_stock(stock, retries, wait)
        except FetchError as exc:
            log.error("%s", exc)
            failed[stock.code] = str(exc)
    return ok, failed
