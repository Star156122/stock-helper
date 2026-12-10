"""走勢圖：每檔股票一張小圖，畫近 N 個交易日收盤價與設定價位線。"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # 不開視窗，伺服器（GitHub Actions）上也能畫圖
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

import pandas as pd  # noqa: E402

from .config import Stock  # noqa: E402

CJK_FONTS = ["Microsoft JhengHei", "Noto Sans CJK TC", "Noto Sans CJK JP", "PingFang TC", "Heiti TC"]
UP_COLOR, DOWN_COLOR = "#d32f2f", "#2e7d32"  # 台股：紅漲綠跌


def _pick_cjk_font() -> str | None:
    available = {f.name for f in font_manager.fontManager.ttflist}
    return next((name for name in CJK_FONTS if name in available), None)


def draw_chart(series: list[tuple[Stock, pd.DataFrame]], out_path: Path | str, days: int = 30) -> Path:
    """series：[(股票, 依日期排序的價格表)]。回傳圖片路徑。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    font = _pick_cjk_font()
    if font:
        plt.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    n = len(series)
    cols = 1 if n == 1 else 2
    rows = (n + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(6.4 * cols, 2.8 * rows), squeeze=False)

    for ax, (stock, df) in zip(axes.flat, series):
        df = df.tail(days)
        dates = pd.to_datetime(df["date"])
        closes = df["close"].astype(float)
        if len(closes) >= 2:
            color = UP_COLOR if closes.iloc[-1] >= closes.iloc[0] else DOWN_COLOR
        else:
            color = "#555555"
        ax.plot(dates, closes, color=color, linewidth=1.8)
        ax.fill_between(dates, closes, closes.min(), color=color, alpha=0.08)
        if len(closes):
            ax.scatter(dates.iloc[-1], closes.iloc[-1], color=color, zorder=3, s=18)
            ax.annotate(f"{closes.iloc[-1]:,.2f}", (dates.iloc[-1], closes.iloc[-1]),
                        textcoords="offset points", xytext=(-4, 6), ha="right", fontsize=8)
        for target, style in ((stock.target_below, DOWN_COLOR), (stock.target_above, UP_COLOR)):
            if target is not None:
                ax.axhline(target, color=style, linestyle="--", linewidth=0.9, alpha=0.7)
        title = stock.label if font else stock.code
        change = (closes.iloc[-1] / closes.iloc[0] - 1) * 100 if len(closes) >= 2 else 0.0
        ax.set_title(f"{title}  ({len(closes)}D {change:+.1f}%)", fontsize=10, loc="left")
        ax.grid(alpha=0.25)
        ax.tick_params(labelsize=7)
        ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%m/%d"))

    for ax in list(axes.flat)[n:]:
        ax.axis("off")

    fig.tight_layout()
    fig.savefig(out_path, dpi=130)
    plt.close(fig)
    return out_path
