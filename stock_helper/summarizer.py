"""AI 盤後摘要：把當日數據交給大型語言模型，產生白話的收盤摘要。

支援的模型（依環境變數自動選擇，也可用 LLM_PROVIDER 指定）：
    - claude ：Anthropic Claude（ANTHROPIC_API_KEY）
    - gemini ：Google Gemini（GEMINI_API_KEY，有免費額度）
    - none   ：不呼叫模型，使用固定格式的文字摘要

模型輸出會經過「防護檢查」：出現投資建議用語或漏掉股票時，改用固定格式摘要，
確保推送出去的內容只描述數據、不給建議。
"""

from __future__ import annotations

import json
import re
import logging
import os
import time
from dataclasses import dataclass

from .rules import Alert, DailyStat, fmt_pct, fmt_price

log = logging.getLogger(__name__)

DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"

SYSTEM_PROMPT = """你是「台股盤後資訊整理助手」，負責把使用者關注股票的當日數據，整理成一段給一般上班族看的繁體中文盤後摘要。

規則（務必遵守）：
1. 只能使用使用者提供的 JSON 數據，不可以加入任何外部消息、新聞、原因推測或產業分析。
2. 絕對不可以給投資建議或預測：不能出現買進、賣出、加碼、減碼、停損、停利、進場、出場、逢低、布局、目標價、看好、看壞等字眼，也不能預測明天走勢。
3. 漲跌方向只看 pct 欄位的正負號：pct > 0 是上漲、pct < 0 是下跌、pct = 0 是平盤。
4. 數字直接引用 JSON 的值，不要自己計算：漲跌幅保留兩位小數並加上 % 符號，價格保留兩位小數並加千分位（例如 2,110.00），成交量直接使用 volume_lots 欄位，單位是「張」，加千分位（例如 25,143 張）。
5. 每一檔股票都要提到，一檔不能漏。
6. 有 ex_dividend 欄位的股票代表今天除息：pct 已經是跟除息參考價比較的結果，該檔那一行要加註「今日除息 X 元」，不可以把配息說成下跌。

輸出格式：
- 第一行：一句話總覽今天關注清單的整體表現。上漲、下跌、平盤的檔數與漲跌幅最大的股票，一律直接使用 overview 欄位，不要自己數，寫法例如「2 檔上漲、3 檔下跌」。
- 接著每檔一行，格式：「• 代號 名稱：收盤 X，▲/▼ 漲跌幅，一句簡短描述」。
- 若 alerts 不是空的，最後加一行「⚠ 今日觸發：」並列出觸發的提醒。
- 全文 300 字以內，不要使用 Markdown 標題，不要加免責聲明（系統會自動附上）。"""

BANNED_PHRASES = [
    "買進", "買入", "賣出", "加碼", "減碼", "停損", "停利", "進場", "出場",
    "逢低", "布局", "佈局", "目標價", "建議", "看好", "看壞", "應該買", "可以買",
]

DISCLAIMER = "本訊息僅為資訊整理，不構成任何投資建議；報價約有 20 分鐘延遲。"


@dataclass(frozen=True)
class SummaryResult:
    text: str
    source: str              # claude / gemini / template
    note: str = ""           # 若退回固定格式，記錄原因


def count_moves(stats: list[DailyStat]) -> tuple[int, int, int]:
    ups = sum(s.pct > 0 for s in stats)
    downs = sum(s.pct < 0 for s in stats)
    return ups, downs, len(stats) - ups - downs


def build_payload(stats: list[DailyStat], alerts: list[Alert]) -> dict:
    ups, downs, flats = count_moves(stats)
    top = max(stats, key=lambda s: abs(s.pct)) if stats else None
    return {
        "date": max((s.date for s in stats), default=""),
        # 實測發現模型會數錯幾檔漲跌，所以由程式先算好，模型只負責改寫成白話
        "overview": {
            "up_count": ups, "down_count": downs, "flat_count": flats,
            "biggest_mover": f"{top.code} {top.name}" if top else None,
            "biggest_mover_pct": top.pct if top else None,
        },
        "stocks": [
            {
                "code": s.code, "name": s.name, "close": s.close, "prev_close": s.prev_close,
                "change": s.change, "pct": s.pct, "volume_lots": round(s.volume / 1000),
                "volume_ratio_vs_avg": s.volume_ratio,
                **({"ex_dividend": s.dividend} if s.dividend else {}),
            }
            for s in stats
        ],
        "alerts": [{"code": a.code, "name": a.name, "alert": a.title} for a in alerts],
    }


def template_summary(stats: list[DailyStat], alerts: list[Alert]) -> str:
    """不依賴模型的固定格式摘要，也是模型失敗時的備案。"""
    if not stats:
        return "今天沒有可用的股價資料。"
    ups, downs, flats = count_moves(stats)
    top = max(stats, key=lambda s: abs(s.pct))
    lines = [f"關注 {len(stats)} 檔：{ups} 檔上漲、{downs} 檔下跌、{flats} 檔平盤；"
             f"波動最大的是 {top.code} {top.name}（{fmt_pct(top.pct)}）。"]
    for s in stats:
        lines.append(f"• {s.code} {s.name}：收盤 {fmt_price(s.close)}，{fmt_pct(s.pct)}，"
                     f"成交 {s.volume / 1000:,.0f} 張"
                     + (f"（今日除息 {s.dividend:g} 元）" if s.dividend else ""))
    if alerts:
        lines.append("⚠ 今日觸發：" + "；".join(f"{a.code} {a.title}" for a in alerts))
    return "\n".join(lines)


def check_output(text: str, stats: list[DailyStat]) -> list[str]:
    """防護檢查：回傳問題清單，空清單代表通過。"""
    problems = []
    if not text.strip():
        problems.append("模型回傳空白內容")
    hits = [p for p in BANNED_PHRASES if p in text]
    if hits:
        problems.append(f"出現投資建議用語：{'、'.join(hits)}")
    missing = [s.code for s in stats if s.code not in text]
    if missing:
        problems.append(f"漏掉股票：{'、'.join(missing)}")
    ups, downs, flats = count_moves(stats)
    for label, real in (("上漲", ups), ("下跌", downs), ("平盤", flats)):
        said = re.findall(rf"(\d+)\s*檔\s*{label}", text)
        if said and int(said[0]) != real:
            problems.append(f"{label}檔數寫錯：寫 {said[0]} 檔，實際 {real} 檔")
    if len(text) > 1500:
        problems.append(f"內容過長（{len(text)} 字）")
    return problems


def _user_prompt(payload: dict) -> str:
    return ("以下是今天的收盤數據（JSON），請依規則產生盤後摘要：\n"
            + json.dumps(payload, ensure_ascii=False, indent=2))


def call_claude(payload: dict) -> str:
    import anthropic

    client = anthropic.Anthropic()  # 讀取 ANTHROPIC_API_KEY 或 `ant auth login` 的登入資訊
    response = client.beta.messages.create(
        model=os.getenv("CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL),
        max_tokens=4000,
        output_config={"effort": "low"},  # 摘要是簡單任務，用低推理強度即可
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # 若模型因安全機制拒答，伺服器端自動改用其他模型
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": _user_prompt(payload)}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude 拒絕回答")
    return "".join(block.text for block in response.content if block.type == "text").strip()


def call_gemini(payload: dict) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client()  # 讀取 GEMINI_API_KEY
    response = client.models.generate_content(
        model=os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        contents=_user_prompt(payload),
        config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT),
    )
    return (response.text or "").strip()


PROVIDERS = {"claude": call_claude, "gemini": call_gemini}


def pick_provider() -> str:
    chosen = os.getenv("LLM_PROVIDER", "").strip().lower()
    if chosen:
        return chosen
    if os.getenv("ANTHROPIC_API_KEY"):
        return "claude"
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    return "none"


TRANSIENT_CODES = {429, 500, 502, 503, 504}  # 限流、伺服器忙碌：等一下再試通常就好


def is_transient(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    return code in TRANSIENT_CODES


def call_with_retry(func, provider: str, retries: int = 3, wait: float = 5.0) -> str:
    """暫時性錯誤（例如 503 需求過高）最多重試 retries 次；其他錯誤（金鑰錯、模型下架）直接拋出。"""
    for attempt in range(1, retries + 1):
        try:
            return func()
        except Exception as exc:
            if attempt == retries or not is_transient(exc):
                raise
            log.warning("%s 暫時無法使用（第 %d/%d 次）：%s，%.0f 秒後重試",
                        provider, attempt, retries, getattr(exc, "code", ""), wait * attempt)
            time.sleep(wait * attempt)
    raise RuntimeError("unreachable")


def summarize(stats: list[DailyStat], alerts: list[Alert], provider: str | None = None) -> SummaryResult:
    provider = (provider or pick_provider()).lower()
    if provider in ("none", "template", "") or not stats:
        return SummaryResult(template_summary(stats, alerts), "template")
    if provider not in PROVIDERS:
        return SummaryResult(template_summary(stats, alerts), "template",
                             f"不支援的 LLM_PROVIDER：{provider}")

    try:
        text = call_with_retry(lambda: PROVIDERS[provider](build_payload(stats, alerts)), provider)
    except Exception as exc:  # 金鑰錯誤、模型下架、額度用完……一律退回固定格式
        log.warning("%s 摘要失敗，改用固定格式：%s", provider, exc)
        return SummaryResult(template_summary(stats, alerts), "template", f"{provider} 呼叫失敗：{exc}")

    problems = check_output(text, stats)
    if problems:
        log.warning("%s 摘要未通過防護檢查，改用固定格式：%s\n原始輸出：\n%s", provider, problems, text)
        return SummaryResult(template_summary(stats, alerts), "template",
                             f"{provider} 輸出未通過檢查：{'；'.join(problems)}")
    return SummaryResult(text, provider)
