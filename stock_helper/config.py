"""讀取關注清單（watchlist.json）與提醒規則設定。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WATCHLIST = PROJECT_ROOT / "watchlist.json"
DEFAULT_DB = PROJECT_ROOT / "data" / "stock.db"
OUTPUT_DIR = PROJECT_ROOT / "output"

VALID_MARKETS = {"TW", "TWO"}  # TW = 上市（證交所），TWO = 上櫃（櫃買中心）


class ConfigError(ValueError):
    """設定檔格式錯誤。"""


@dataclass(frozen=True)
class Stock:
    code: str
    name: str
    market: str = "TW"
    target_below: Optional[float] = None  # 收盤價「低於或等於」這個價位時提醒
    target_above: Optional[float] = None  # 收盤價「高於或等於」這個價位時提醒

    @property
    def symbol(self) -> str:
        """yfinance 使用的代號，例如 2330.TW、6488.TWO。"""
        return f"{self.code}.{self.market}"

    @property
    def label(self) -> str:
        return f"{self.code} {self.name}"


@dataclass(frozen=True)
class Rules:
    pct_change: float = 3.0      # 單日漲跌幅絕對值 ≥ 此 % 時提醒
    volume_ratio: float = 1.5    # 成交量 ≥ 前 N 日均量的倍數時提醒
    volume_window: int = 5       # 均量取前幾個交易日
    chart_days: int = 30         # 走勢圖顯示幾個交易日


@dataclass(frozen=True)
class Settings:
    stocks: list[Stock]
    rules: Rules = field(default_factory=Rules)


def _optional_price(value, where: str) -> Optional[float]:
    if value is None:
        return None
    try:
        price = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where} 必須是數字，目前是 {value!r}") from exc
    if price <= 0:
        raise ConfigError(f"{where} 必須大於 0，目前是 {price}")
    return price


def load_settings(path: Path | str = DEFAULT_WATCHLIST) -> Settings:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"找不到關注清單：{path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path.name} 不是合法的 JSON：{exc}") from exc

    items = raw.get("stocks")
    if not isinstance(items, list) or not items:
        raise ConfigError("watchlist.json 需要非空的 stocks 陣列")

    stocks: list[Stock] = []
    seen: set[str] = set()
    for i, item in enumerate(items, start=1):
        where = f"stocks 第 {i} 筆"
        code = str(item.get("code", "")).strip()
        if not code:
            raise ConfigError(f"{where} 缺少 code")
        market = str(item.get("market", "TW")).strip().upper()
        if market not in VALID_MARKETS:
            raise ConfigError(f"{where}（{code}）的 market 只能是 TW 或 TWO")
        if code in seen:
            raise ConfigError(f"股票代號 {code} 重複出現")
        seen.add(code)
        stocks.append(
            Stock(
                code=code,
                name=str(item.get("name", code)).strip() or code,
                market=market,
                target_below=_optional_price(item.get("target_below"), f"{where}（{code}）的 target_below"),
                target_above=_optional_price(item.get("target_above"), f"{where}（{code}）的 target_above"),
            )
        )

    r = raw.get("rules", {}) or {}
    defaults = Rules()
    try:
        rules = Rules(
            pct_change=float(r.get("pct_change", defaults.pct_change)),
            volume_ratio=float(r.get("volume_ratio", defaults.volume_ratio)),
            volume_window=int(r.get("volume_window", defaults.volume_window)),
            chart_days=int(r.get("chart_days", defaults.chart_days)),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"rules 設定格式錯誤：{exc}") from exc
    if rules.pct_change <= 0 or rules.volume_ratio <= 0 or rules.volume_window < 1 or rules.chart_days < 2:
        raise ConfigError("rules 的數值必須為正數（volume_window ≥ 1、chart_days ≥ 2）")

    return Settings(stocks=stocks, rules=rules)
