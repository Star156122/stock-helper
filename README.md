# 股市資訊小幫手

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Star156122/stock-helper/blob/main/colab_demo.ipynb)

自動抓取關注的台股資料，在漲跌幅、價位或成交量觸發條件時推送提醒到 Discord，收盤後再用 AI（Claude 或 Gemini）把當日數據整理成白話摘要並附上走勢圖。讓上班族、學生不用一直盯盤。

> 本專案只做資訊整理與提醒，**不提供任何投資建議**。報價約有 20 分鐘延遲。

## 功能

| 功能 | 說明 |
|---|---|
| 多檔股票擷取 | 依 `watchlist.json` 逐檔抓取；單檔失敗不影響其他檔 |
| 資料來源備案 | yfinance 失敗自動重試 3 次，仍失敗改用證交所開放資料（僅上市股） |
| 歷史資料累積 | 存進 SQLite（`data/stock.db`），同一天重複執行會覆蓋為最新值 |
| 條件判斷 | 單日漲跌 ≥ 3%、跌破／突破自訂價位、成交量 ≥ 前 5 日均量 1.5 倍 |
| 盤中提醒 | 同一檔、同一天、同一條件只推一次，不會洗版 |
| AI 收盤摘要 | 把數據交給大型語言模型產生白話摘要；輸出會經過防護檢查 |
| 走勢圖 | 近 30 個交易日收盤價，紅漲綠跌，並標出自訂價位線 |
| 自動排程 | GitHub Actions：盤中每 30 分鐘檢查，14:10 推送收盤摘要 |

## 系統流程

```
排程 (GitHub Actions)
  → 擷取 (fetcher.py：yfinance → 證交所備案)
  → 儲存 (storage.py：SQLite)
  → 判斷 (rules.py)
      ├─ 盤中：有新觸發 → 提醒訊息
      └─ 收盤：AI 摘要 (summarizer.py) + 走勢圖 (chart.py)
  → 推送 (notifier.py：Discord Webhook)
```

## 專案結構

```
main.py                    主程式（check / summary / show）
watchlist.json             關注清單與提醒門檻
stock_helper/
  config.py                讀取並檢查設定檔
  fetcher.py               資料擷取（含重試與備案）
  storage.py               SQLite 歷史資料與提醒紀錄
  rules.py                 漲跌幅、均量計算與條件判斷
  summarizer.py            AI 摘要、Prompt、防護檢查
  chart.py                 走勢圖
  notifier.py              Discord 推送
tests/test_stock_helper.py 36 個單元測試（不需網路）
.github/workflows/stock-helper.yml  排程
```

## 在自己電腦上執行

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env      # 再用記事本填入 Discord Webhook 與 API 金鑰
```

```powershell
.\.venv\Scripts\python.exe main.py --dry-run --force summary   # 只印出，不推送
.\.venv\Scripts\python.exe main.py summary                     # 推送收盤摘要
.\.venv\Scripts\python.exe main.py check                       # 盤中檢查
.\.venv\Scripts\python.exe main.py show 2330                   # 查看歷史紀錄
.\.venv\Scripts\python.exe -m pytest -q                        # 執行測試
```

- `--dry-run`：不送到 Discord，只在終端機顯示內容
- `--force`：忽略「今天有沒有交易」與「今天推過了沒」的檢查（展示、測試用）

## AI 模型設定

`LLM_PROVIDER` 可設為 `claude`、`gemini` 或 `none`；沒設定時依有填的金鑰自動選擇，都沒填就用固定格式摘要。

| 模型 | 環境變數 | 預設模型 |
|---|---|---|
| Anthropic Claude | `ANTHROPIC_API_KEY` | `claude-opus-5-5`（可用 `CLAUDE_MODEL` 改） |
| Google Gemini | `GEMINI_API_KEY`（Google AI Studio 可免費申請） | `gemini-3.5-flash-lite`（可用 `GEMINI_MODEL` 改） |

**防護檢查**（`summarizer.check_output`）：模型輸出若出現「買進、賣出、逢低、布局、建議……」等投資建議用語、漏掉任何一檔股票、或過長，就不採用，改送固定格式摘要，並在紀錄中寫明原因。模型呼叫失敗（金鑰錯誤、額度用完、網路問題）也會退回固定格式，確保每天都收得到摘要。

## 部署到 GitHub Actions

1. 把整個資料夾推到 GitHub 儲存庫。
2. 儲存庫 → Settings → Secrets and variables → Actions：
   - Secrets 新增 `DISCORD_WEBHOOK_URL`，以及 `GEMINI_API_KEY` 或 `ANTHROPIC_API_KEY`
   - （選填）Variables 新增 `LLM_PROVIDER`
3. Actions 分頁 → 「股市資訊小幫手」→ Run workflow，選 `summary` 並勾選 force，手動測試一次。
4. 之後就會在平日自動執行。每次執行完會把 `data/stock.db` commit 回儲存庫，歷史資料因此能持續累積。

## 已知限制

- Yahoo 報價約延遲 20 分鐘，不適合用於即時交易決策；GitHub Actions 排程也可能延遲數分鐘。
- 盤中的「成交量」是到目前為止的累計量，量增條件通常要到收盤附近才較準確。
- 證交所備案資料只有最近一個交易日，且只涵蓋上市股；它的成交量統計口徑和 Yahoo 不同（例如 2330 在 2026-12-09，證交所是 30,235,682 股，Yahoo 是 24,644,380 股），改用備案時量增判斷可能失準。
- 國定假日靠「最新資料日期是不是今天」來判斷，沒有內建休市日曆。
- 中文字型：Windows 會使用微軟正黑體；GitHub Actions 會在畫圖前安裝 Noto CJK，找不到中文字型時圖表標題只顯示代號。
