"""Discord Webhook 推送。網址只從環境變數 DISCORD_WEBHOOK_URL 讀取，不寫進程式碼。"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import requests

from .rules import Alert, DailyStat, fmt_pct, fmt_price

log = logging.getLogger(__name__)

UP_COLOR, DOWN_COLOR, NEUTRAL_COLOR = 0xE53935, 0x43A047, 0x1E88E5  # 紅漲綠跌
MAX_EMBEDS = 10           # Discord 單則訊息最多 10 個 embed
MAX_DESCRIPTION = 4000    # embed 描述上限 4096 字


class NotifyError(RuntimeError):
    pass


def _color(direction: int) -> int:
    return UP_COLOR if direction > 0 else DOWN_COLOR if direction < 0 else NEUTRAL_COLOR


def alert_embeds(alerts: list[Alert], stats: dict[str, DailyStat]) -> list[dict]:
    embeds = []
    for a in alerts:
        s = stats.get(a.code)
        fields = []
        if s:
            fields = [
                {"name": "收盤/現價", "value": fmt_price(s.close), "inline": True},
                {"name": "漲跌幅", "value": fmt_pct(s.pct), "inline": True},
                {"name": "成交量", "value": f"{s.volume / 1000:,.0f} 張", "inline": True},
            ]
        embeds.append({
            "title": f"🔔 {a.code} {a.name}｜{a.title}",
            "description": a.detail,
            "color": _color(a.direction),
            "fields": fields,
            "footer": {"text": f"資料日期 {a.date}｜僅為資訊提醒，非投資建議"},
        })
    return embeds


def summary_embed(date: str, text: str, source: str, disclaimer: str, image_name: str | None) -> dict:
    model_label = {"claude": "Claude", "gemini": "Gemini"}.get(source, "固定格式")
    embed = {
        "title": f"📊 {date} 台股收盤摘要",
        "description": text[:MAX_DESCRIPTION],
        "color": NEUTRAL_COLOR,
        "footer": {"text": f"摘要產生：{model_label}｜{disclaimer}"},
    }
    if image_name:
        embed["image"] = {"url": f"attachment://{image_name}"}
    return embed


def _post(url: str, payload: dict, files: list[Path] | None, retries: int = 3) -> None:
    for attempt in range(1, retries + 1):
        handles = []
        try:
            if files:
                handles = [open(p, "rb") for p in files]
                multipart = {f"files[{i}]": (Path(p).name, h, "image/png") for i, (p, h) in enumerate(zip(files, handles))}
                resp = requests.post(url, data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                                     files=multipart, timeout=30)
            else:
                resp = requests.post(url, json=payload, timeout=30)
        except requests.RequestException as exc:
            log.warning("Discord 推送失敗（第 %d 次）：%s", attempt, exc)
            if attempt == retries:
                raise NotifyError(f"Discord 推送失敗：{exc}") from exc
            time.sleep(2 * attempt)
            continue
        finally:
            for h in handles:
                h.close()

        if resp.status_code == 429:  # 被限流：依 Discord 指示的秒數等待後重試
            wait = float(resp.json().get("retry_after", 2))
            log.warning("Discord 限流，%.1f 秒後重試", wait)
            time.sleep(wait)
            continue
        if resp.status_code >= 400:
            raise NotifyError(f"Discord 回應 {resp.status_code}：{resp.text[:300]}")
        return
    raise NotifyError("Discord 推送重試次數用完")


def send(webhook_url: str | None, *, content: str = "", embeds: list[dict] | None = None,
         files: list[Path] | None = None, dry_run: bool = False) -> None:
    """embeds 超過 10 個時自動拆成多則訊息；附件只放在第一則。"""
    embeds = embeds or []
    batches = [embeds[i:i + MAX_EMBEDS] for i in range(0, len(embeds), MAX_EMBEDS)] or [[]]
    for i, batch in enumerate(batches):
        payload = {"username": "股市資訊小幫手"}
        if content and i == 0:
            payload["content"] = content[:2000]
        if batch:
            payload["embeds"] = batch
        batch_files = files if i == 0 else None
        if dry_run:
            print("──── [dry-run] Discord 訊息 ────")
            if payload.get("content"):
                print(payload["content"])
            for e in batch:
                print(f"■ {e['title']}")
                if e.get("description"):
                    print(e["description"])
                for f in e.get("fields", []):
                    print(f"  {f['name']}：{f['value']}")
                print(f"  （{e['footer']['text']}）")
            for p in batch_files or []:
                print(f"📎 附件：{p}")
            continue
        if not webhook_url:
            raise NotifyError("沒有設定 DISCORD_WEBHOOK_URL 環境變數")
        _post(webhook_url, payload, batch_files)
