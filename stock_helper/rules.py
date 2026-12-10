"""條件判斷：從歷史資料算出當日統計，再檢查是否觸發提醒。

漲跌一律以數值正負號判斷，不依賴顏色（台股紅漲綠跌，與歐美相反）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

import pandas as pd

from .config import Rules, Stock


@dataclass(frozen=True)
class DailyStat:
    code: str
    name: str
    date: str
    close: float
    prev_close: float        # 漲跌比較基準：一般是昨收，除息日是「參考價」
    change: float            # 漲跌（元）
    pct: float               # 漲跌幅（%）
    volume: int              # 成交量（股）
    avg_volume: Optional[float]   # 前 N 日均量；歷史不足時為 None
    volume_ratio: Optional[float]
    dividend: float = 0.0    # 當天除息的每股現金股利

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Alert:
    code: str
    name: str
    date: str
    rule: str      # 規則代號，用來避免同一天重複提醒
    title: str
    detail: str
    direction: int  # 1 = 上漲方向, -1 = 下跌方向, 0 = 中性（例如量增）


def fmt_pct(pct: float) -> str:
    if pct == 0:
        return "－ 0.00%"
    arrow = "▲" if pct > 0 else "▼"
    return f"{arrow} {pct:+.2f}%"


def fmt_price(price: float) -> str:
    return f"{price:,.2f}"


def tick_size(price: float, etf: bool = False) -> float:
    """台股升降單位（股票與 ETF 的級距不同）。"""
    if etf:
        return 0.01 if price < 50 else 0.05
    for limit, tick in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < limit:
            return tick
    return 5.0


def reference_price(prev_close: float, dividend: float, etf: bool = False) -> float:
    """除息參考價 = 昨收 − 現金股利，再四捨五入到升降單位（與證交所、看盤軟體一致）。"""
    if not dividend:
        return prev_close
    raw = prev_close - dividend
    tick = tick_size(raw, etf)
    return round(round(raw / tick + 1e-9) * tick, 2)


def compute_stat(stock: Stock, df: pd.DataFrame, rules: Rules) -> Optional[DailyStat]:
    """df 需依日期由舊到新排序；至少要有兩個交易日才能算漲跌。"""
    df = df.dropna(subset=["close"]).sort_values("date").reset_index(drop=True)
    if len(df) < 2:
        return None
    today, prev = df.iloc[-1], df.iloc[-2]
    close = float(today["close"])
    dividend = float(today.get("dividend", 0) or 0) if "dividend" in df else 0.0
    # 除息日直接拿昨收比，會把「配掉的股利」誤算成下跌，所以改跟參考價比
    prev_close = reference_price(float(prev["close"]), dividend, etf=stock.code.startswith("00"))
    change = round(close - prev_close, 4)
    pct = round(change / prev_close * 100, 2) if prev_close else 0.0

    avg_volume = volume_ratio = None
    window = df.iloc[-1 - rules.volume_window:-1]  # 不含今天的前 N 日
    if len(window) == rules.volume_window:
        avg_volume = float(window["volume"].mean())
        if avg_volume > 0:
            volume_ratio = round(float(today["volume"]) / avg_volume, 2)

    return DailyStat(
        code=stock.code, name=stock.name, date=str(today["date"]),
        close=close, prev_close=prev_close, change=change, pct=pct,
        volume=int(today["volume"]), avg_volume=avg_volume, volume_ratio=volume_ratio,
        dividend=dividend,
    )


def evaluate(stock: Stock, stat: DailyStat, rules: Rules) -> list[Alert]:
    alerts: list[Alert] = []
    base = dict(code=stock.code, name=stock.name, date=stat.date)

    if abs(stat.pct) >= rules.pct_change:
        up = stat.pct > 0
        alerts.append(Alert(
            **base, rule="pct_change", direction=1 if up else -1,
            title=f"單日{'大漲' if up else '大跌'} {fmt_pct(stat.pct)}",
            detail=(f"收盤 {fmt_price(stat.close)}，{'除息參考價' if stat.dividend else '昨收'} {fmt_price(stat.prev_close)}，"
                    f"{'漲' if up else '跌'} {abs(stat.change):,.2f} 元，超過 ±{rules.pct_change:g}% 門檻"),
        ))

    if stock.target_below is not None and stat.close <= stock.target_below:
        alerts.append(Alert(
            **base, rule="below_target", direction=-1,
            title=f"跌破設定價位 {fmt_price(stock.target_below)}",
            detail=f"目前 {fmt_price(stat.close)}，低於你設定的 {fmt_price(stock.target_below)}",
        ))

    if stock.target_above is not None and stat.close >= stock.target_above:
        alerts.append(Alert(
            **base, rule="above_target", direction=1,
            title=f"突破設定價位 {fmt_price(stock.target_above)}",
            detail=f"目前 {fmt_price(stat.close)}，高於你設定的 {fmt_price(stock.target_above)}",
        ))

    if stat.volume_ratio is not None and stat.volume_ratio >= rules.volume_ratio:
        alerts.append(Alert(
            **base, rule="volume_spike", direction=0,
            title=f"成交量放大 {stat.volume_ratio:.2f} 倍",
            detail=(f"今日 {stat.volume / 1000:,.0f} 張，前 {rules.volume_window} 日均量 "
                    f"{stat.avg_volume / 1000:,.0f} 張，超過 {rules.volume_ratio:g} 倍門檻"),
        ))

    return alerts
