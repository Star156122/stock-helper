"""產生 colab_demo.ipynb：把專案原始碼內嵌進 notebook，在 Colab 上不需要 GitHub 也能直接執行。

程式有修改時，重新執行一次即可同步：
    .\\.venv\\Scripts\\python.exe tools\\build_colab.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "colab_demo.ipynb"

SOURCE_FILES = [
    "stock_helper/__init__.py",
    "stock_helper/config.py",
    "stock_helper/fetcher.py",
    "stock_helper/storage.py",
    "stock_helper/rules.py",
    "stock_helper/summarizer.py",
    "stock_helper/chart.py",
    "stock_helper/notifier.py",
    "main.py",
    "watchlist.json",
    "tests/test_stock_helper.py",
]

cells = []


def md(text: str) -> None:
    cells.append({"cell_type": "markdown", "metadata": {}, "source": text.strip("\n")})


def code(text: str, form: bool = False) -> None:
    meta = {"cellView": "form"} if form else {}
    cells.append({"cell_type": "code", "metadata": meta, "execution_count": None,
                  "outputs": [], "source": text.strip("\n")})


# ------------------------------------------------------------------ 封面
md("""
# 📈 股市資訊小幫手｜Colab Demo

[GitHub 原始碼](https://github.com/Star156122/stock-helper)

自動抓取關注的台股資料 → 存成歷史紀錄 → 判斷漲跌幅／到價／爆量 → **用大型語言模型（Gemini / Claude）產生白話收盤摘要** → 推送到 Discord。

**使用方式：** 上方選單「執行階段 → 全部執行」，大約 1～2 分鐘跑完。不需要任何金鑰也能跑：
- 沒設定 AI 金鑰 → 摘要改用固定格式（第 6 節會說明）
- 沒設定 Discord Webhook → 只預覽訊息，不會真的推送

| 節 | 內容 |
|---|---|
| 0 | 安裝套件、建立程式檔 |
| 1 | 抓取單一股票，和 Yahoo 股市網頁對照 |
| 2 | 多檔批次抓取，存入 SQLite 並讀回 |
| 3 | 今日條件判斷 |
| 4 | 不同情境測試（大跌、邊界值、到價、爆量、資料不足） |
| 5 | 資料來源備案：模擬 Yahoo 失效 |
| 6 | AI 收盤摘要：Prompt、模型輸出、防護檢查 |
| 7 | 走勢圖 |
| 8 | Discord 推送 |
| 9 | 單元測試 |

> ⚠ 本專案只做資訊整理與提醒，**不提供任何投資建議**。Yahoo 報價約延遲 20 分鐘。
""")

# ------------------------------------------------------------------ 0. 環境
md("## 0. 安裝套件與建立程式檔")
code("""
# @title 安裝套件與中文字型
import sys, subprocess, glob

IN_COLAB = "google.colab" in sys.modules
if IN_COLAB:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q",
                    "yfinance", "pandas", "matplotlib", "requests",
                    "python-dotenv", "anthropic", "google-genai", "pytest"], check=True)
    subprocess.run("apt-get -qq update > /dev/null && apt-get -qq install -y fonts-noto-cjk > /dev/null",
                   shell=True, check=False)
    # Colab 啟動時已經載入 matplotlib，新裝的字型要手動註冊
    from matplotlib import font_manager
    for path in glob.glob("/usr/share/fonts/opentype/noto/NotoSansCJK*.ttc"):
        font_manager.fontManager.addfont(path)
print("環境：", "Google Colab" if IN_COLAB else "本機")
""", form=True)

md("""
下面這些儲存格會把專案的原始碼寫成檔案（和 GitHub 上的版本相同）。
程式碼很長，可以點左側的 ▸ 把這一節收合起來。
""")
code("""
import os
os.makedirs("stock_helper", exist_ok=True)
os.makedirs("tests", exist_ok=True)
""")
for rel in SOURCE_FILES:
    content = (ROOT / rel).read_text(encoding="utf-8")
    code(f"%%writefile {rel}\n{content}")

code("""
# @title 匯入模組、讀取金鑰（Colab 左側 🔑「密鑰」）
import importlib, logging, os, json
import pandas as pd
from IPython.display import Image, display

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", force=True)
for noisy in ("yfinance", "urllib3", "peewee", "httpx", "matplotlib"):
    logging.getLogger(noisy).setLevel(logging.ERROR)

def read_secret(name):
    if IN_COLAB:
        try:
            from google.colab import userdata
            return userdata.get(name)
        except Exception:
            return None
    return os.getenv(name)

for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "DISCORD_WEBHOOK_URL", "LLM_PROVIDER"):
    value = read_secret(key)
    if value:
        os.environ[key] = value
    print(f"{key:20s}", "✅ 已設定" if value else "— 未設定")

import stock_helper.config, stock_helper.fetcher, stock_helper.storage, stock_helper.rules
import stock_helper.summarizer, stock_helper.chart, stock_helper.notifier
for m in (stock_helper.config, stock_helper.fetcher, stock_helper.storage, stock_helper.rules,
          stock_helper.summarizer, stock_helper.chart, stock_helper.notifier):
    importlib.reload(m)

from stock_helper import chart, notifier, summarizer
from stock_helper.config import Rules, Stock, load_settings
from stock_helper.fetcher import fetch_many, fetch_stock, fetch_yfinance
from stock_helper.rules import compute_stat, evaluate, fmt_pct
from stock_helper.storage import Storage

settings = load_settings("watchlist.json")
pd.DataFrame([{"代號": s.code, "名稱": s.name, "市場": s.market, "跌破提醒": s.target_below,
               "突破提醒": s.target_above} for s in settings.stocks])
""", form=True)

# ------------------------------------------------------------------ 1. 單檔
md("""
## 1. 抓取單一股票，與網頁對照

用 yfinance 抓台積電（2330.TW）近 5 個交易日。可以打開 [Yahoo 股市 2330](https://tw.stock.yahoo.com/quote/2330.TW) 對照收盤價。
""")
code("""
from stock_helper.fetcher import with_retry

tsmc = Stock("2330", "台積電")
# Yahoo 偶爾會暫時回傳空資料，所以用重試包起來（最多 3 次）
df = with_retry(lambda: fetch_yfinance(tsmc, period="5d"), what="2330.TW")
df.assign(**{"成交量(張)": (df["volume"] / 1000).round().astype(int)})
""")

# ------------------------------------------------------------------ 2. 多檔 + 儲存
md("""
## 2. 多檔批次抓取，存入 SQLite 並讀回

關注清單中的每一檔都抓近 3 個月，檔與檔之間間隔 1 秒避免請求過於頻繁。單檔失敗不影響其他檔。
""")
code("""
fetched, failed = fetch_many(settings.stocks)
db = Storage("data/stock.db")
rows = []
for stock in settings.stocks:
    if stock.code in fetched:
        data, source = fetched[stock.code]
        db.upsert_prices(stock.code, data, source)
    rows.append({"股票": stock.label, "本次抓到": len(fetched.get(stock.code, ([],))[0]),
                 "來源": fetched.get(stock.code, (None, "失敗"))[1],
                 "資料庫累積筆數": db.count_prices(stock.code)})
print("失敗：", failed or "無")
pd.DataFrame(rows)
""")
code("""
# 從資料庫讀回最近 5 筆，確認資料真的寫進去了
db.load_prices("2330", limit=5)
""")

# ------------------------------------------------------------------ 3. 今日判斷
md("""
## 3. 今日條件判斷

規則（可在 `watchlist.json` 調整）：單日漲跌 ≥ 3%、跌破／突破自訂價位、成交量 ≥ 前 5 日均量 1.5 倍。
漲跌一律看數值正負號，不看顏色（台股紅漲綠跌，與歐美相反）。
""")
code("""
stats, alerts, history = {}, [], {}
for stock in settings.stocks:
    history[stock.code] = db.load_prices(stock.code, limit=40)
    stat = compute_stat(stock, history[stock.code], settings.rules)
    if stat:
        stats[stock.code] = stat
        alerts.extend(evaluate(stock, stat, settings.rules))

pd.DataFrame([{
    "股票": f"{s.code} {s.name}", "日期": s.date, "收盤": round(s.close, 2), "昨收": round(s.prev_close, 2),
    "漲跌幅": fmt_pct(s.pct), "成交量(張)": round(s.volume / 1000), "量比(對5日均量)": s.volume_ratio,
    "觸發": "、".join(a.title for a in alerts if a.code == s.code) or "—",
} for s in stats.values()])
""")

# ------------------------------------------------------------------ 4. 情境測試
md("""
## 4. 不同情境測試

用假資料測試各種狀況，確認每條規則在該觸發時觸發、不該觸發時不觸發。
第一個情境重現了發想階段的實測：台積電 11/06 從 2,240 跌到 2,135（−4.69%）。
""")
code("""
def make_df(closes, volumes=None):
    volumes = volumes or [1000] * len(closes)
    dates = pd.bdate_range("2026-11-02", periods=len(closes)).strftime("%Y-%m-%d")
    return pd.DataFrame({"date": dates, "open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": volumes})

rules = Rules()
scenarios = [
    ("大跌超過 3%＋跌破設定價", Stock("2330", "台積電", target_below=2150), [2200, 2210, 2230, 2235, 2240, 2135], None),
    ("小幅波動（不應觸發）",     Stock("0050", "元大台灣50"), [100, 101, 102, 101, 100, 101], None),
    ("剛好 +3.00%（邊界值）",    Stock("T01", "測試"), [100, 100, 100, 100, 100, 103], None),
    ("−2.99%（差一點，不觸發）", Stock("T02", "測試"), [100, 100, 100, 100, 100, 97.01], None),
    ("突破設定價位",             Stock("T03", "測試", target_above=105), [100, 101, 102, 103, 104, 106], None),
    ("爆量 1.8 倍",              Stock("T04", "測試"), [100] * 6, [1000, 1000, 1000, 1000, 1000, 1800]),
    ("只有 2 天資料（不算均量）", Stock("T05", "測試"), [100, 101], [10, 99999]),
    ("只有 1 天資料（無法計算）", Stock("T06", "測試"), [100], None),
]
rows = []
for name, stock, closes, volumes in scenarios:
    stat = compute_stat(stock, make_df(closes, volumes), rules)
    triggered = evaluate(stock, stat, rules) if stat else []
    rows.append({"情境": name,
                 "漲跌幅": fmt_pct(stat.pct) if stat else "無法計算",
                 "量比": stat.volume_ratio if stat else None,
                 "觸發結果": "、".join(a.title for a in triggered) or "（無）"})
pd.DataFrame(rows)
""")

# ------------------------------------------------------------------ 5. 備案
md("""
## 5. 資料來源備案：模擬 Yahoo 失效

開發時曾遇過 Yahoo 暫時回傳空資料，所以擷取會自動重試；重試仍失敗就改用台灣證券交易所開放資料。
這裡故意讓 yfinance 一直失敗，看程式會不會自己切換。
""")
code("""
import stock_helper.fetcher as fetcher_module

original = fetcher_module.fetch_yfinance
fetcher_module.fetch_yfinance = lambda stock, period="3mo": (_ for _ in ()).throw(ConnectionError("模擬 Yahoo 失效"))
try:
    data, source = fetch_stock(Stock("2330", "台積電"), retries=2, wait=0.5)
    print("改用的資料來源：", source)
    display(data)
finally:
    fetcher_module.fetch_yfinance = original  # 還原
""")

# ------------------------------------------------------------------ 6. AI 摘要
md("""
## 6. AI 收盤摘要

### 6-1 給模型的指示（System Prompt）
重點：只能用提供的數據、不可給投資建議或預測、漲跌只看正負號、每檔都要提到。
""")
code("print(summarizer.SYSTEM_PROMPT)")
md("### 6-2 送給模型的數據（JSON）")
code("""
ordered = [stats[s.code] for s in settings.stocks if s.code in stats]
print(json.dumps(summarizer.build_payload(ordered, alerts), ensure_ascii=False, indent=2))
""")
md("""
### 6-3 呼叫模型

要使用 AI 摘要，請在 Colab 左側 🔑「密鑰」新增 `GEMINI_API_KEY`（[Google AI Studio](https://aistudio.google.com/apikey) 可免費申請）或 `ANTHROPIC_API_KEY`，開啟「筆記本存取權」後，重新執行第 0 節最後一格與本格。
沒有金鑰時會自動改用固定格式摘要。
""")
code("""
result = summarizer.summarize(ordered, alerts)
print(f"摘要來源：{result.source}")
if result.note:
    print(f"備註：{result.note}")
print("─" * 40)
print(result.text)
""")
md("""
### 6-4 防護檢查

模型有時候會「好心」加上投資建議，或漏掉某一檔股票。程式會先檢查輸出，不合格就不採用，改送固定格式摘要。
下面用三種假的模型輸出示範：
""")
code("""
fake_outputs = {
    "合格輸出": summarizer.template_summary(ordered, alerts),
    "夾帶投資建議": summarizer.template_summary(ordered, alerts) + "\\n整體回檔，可以考慮逢低布局。",
    "漏掉股票": "今天關注清單整體震盪，漲跌互見。",
}
for name, text in fake_outputs.items():
    problems = summarizer.check_output(text, ordered)
    print(f"【{name}】", "✅ 通過" if not problems else "❌ 不採用：" + "；".join(problems))
""")

# ------------------------------------------------------------------ 7. 走勢圖
md("## 7. 走勢圖（近 30 個交易日，紅漲綠跌，虛線為自訂價位）")
code("""
image = chart.draw_chart([(s, history[s.code]) for s in settings.stocks if s.code in stats],
                         "output/chart_demo.png", days=settings.rules.chart_days)
display(Image(str(image)))
""")

# ------------------------------------------------------------------ 8. Discord
md("""
## 8. Discord 推送

預設只預覽訊息。若已在 🔑「密鑰」設定 `DISCORD_WEBHOOK_URL`，把下面的勾選框打勾就會真的推送。
""")
code("""
SEND_TO_DISCORD = False  # @param {type:"boolean"}

date = max(s.date for s in ordered)
dry = not (SEND_TO_DISCORD and os.getenv("DISCORD_WEBHOOK_URL"))
if SEND_TO_DISCORD and dry:
    print("⚠ 沒有設定 DISCORD_WEBHOOK_URL，只顯示預覽\\n")

print("① 盤中提醒")
if alerts:
    notifier.send(os.getenv("DISCORD_WEBHOOK_URL"), embeds=notifier.alert_embeds(alerts, stats), dry_run=dry)
else:
    print("今天沒有觸發任何條件\\n")

print("② 收盤摘要")
embed = notifier.summary_embed(date, result.text, result.source, summarizer.DISCLAIMER, image.name)
notifier.send(os.getenv("DISCORD_WEBHOOK_URL"), embeds=[embed], files=[image], dry_run=dry)
print("\\n✅ 已推送到 Discord" if not dry else "")
""")

md("""
### 8-1 主程式一鍵執行

實際部署時，GitHub Actions 就是執行這行指令（`--force` 讓非交易時段也能展示）。
""")
code("""
import subprocess, sys
proc = subprocess.run([sys.executable, "main.py", "--dry-run", "--force", "summary"],
                      capture_output=True, text=True, encoding="utf-8")
print(proc.stdout, proc.stderr)
""")

# ------------------------------------------------------------------ 9. 測試
md("## 9. 單元測試（不需網路，涵蓋規則、設定檔錯誤、重試、儲存、防護檢查、Discord 拆訊息）")
code("""
proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "--color=no", "-p", "no:cacheprovider", "tests"], capture_output=True, text=True, encoding="utf-8")
print(proc.stdout[-1500:], proc.stderr[-500:])
""")

md("""
---
本 notebook 由 `tools/build_colab.py` 從專案原始碼自動產生。完整專案、排程設定與說明請見 GitHub 儲存庫的 README。
""")

nb = {
    "nbformat": 4,
    "nbformat_minor": 0,
    "metadata": {
        "colab": {"provenance": [], "toc_visible": True},
        "kernelspec": {"name": "python3", "display_name": "Python 3"},
        "language_info": {"name": "python"},
    },
    "cells": cells,
}
OUT.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"已產生 {OUT}（{len(cells)} 個儲存格）")
