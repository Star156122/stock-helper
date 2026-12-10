"""股市資訊小幫手 主程式。

用法：
    python main.py check     盤中檢查：觸發條件就推送提醒（同一天同一條件只推一次）
    python main.py summary   收盤摘要：AI 摘要 + 走勢圖 + 今日觸發清單
    python main.py show 2330 查看資料庫中某檔股票的歷史紀錄

常用參數：
    --dry-run   不送到 Discord，只在終端機印出訊息內容
    --force     忽略「今天是否有交易」的檢查，也不管今天是否已推送過
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from stock_helper import chart, notifier, summarizer
from stock_helper.config import DEFAULT_DB, DEFAULT_WATCHLIST, OUTPUT_DIR, ConfigError, Settings, load_settings
from stock_helper.fetcher import fetch_many
from stock_helper.rules import Alert, DailyStat, compute_stat, evaluate
from stock_helper.storage import Storage

TZ = ZoneInfo("Asia/Taipei")
log = logging.getLogger("stock_helper")


def today_tw() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).with_name(".env"))
    except ImportError:
        pass


def collect(settings: Settings, db: Storage):
    """擷取 → 存入資料庫 → 從資料庫讀回歷史 → 計算當日統計與觸發條件。"""
    fetched, failed = fetch_many(settings.stocks)
    stats: dict[str, DailyStat] = {}
    alerts: list[Alert] = []
    history = {}
    for stock in settings.stocks:
        if stock.code in fetched:
            df, source = fetched[stock.code]
            db.upsert_prices(stock.code, df, source)
            log.info("%s 取得 %d 筆（來源：%s），資料庫共 %d 筆",
                     stock.symbol, len(df), source, db.count_prices(stock.code))
        hist = db.load_prices(stock.code, limit=max(settings.rules.chart_days, settings.rules.volume_window + 1) + 5)
        history[stock.code] = hist
        stat = compute_stat(stock, hist, settings.rules)
        if stat is None:
            if stock.code not in failed:
                failed[stock.code] = f"{stock.label}：歷史資料不足，無法計算漲跌"
            continue
        stats[stock.code] = stat
        alerts.extend(evaluate(stock, stat, settings.rules))
    return stats, alerts, failed, history


def is_trading_today(stats: dict[str, DailyStat]) -> bool:
    return any(s.date == today_tw() for s in stats.values())


def failure_note(failed: dict[str, str]) -> str:
    return "⚠ 以下股票資料擷取失敗：\n" + "\n".join(f"- {msg}" for msg in failed.values()) if failed else ""


def cmd_check(settings: Settings, db: Storage, args) -> int:
    stats, alerts, failed, _ = collect(settings, db)
    if not stats:
        notifier.send(args.webhook, content=failure_note(failed) or "沒有任何股票資料", dry_run=args.dry_run)
        return 1
    if not args.force and not is_trading_today(stats):
        log.info("最新資料日期不是今天（%s），可能是假日或尚未開盤，略過。", today_tw())
        return 0

    new_alerts = [a for a in alerts if args.force or not db.alert_sent(a.code, a.date, a.rule)]
    log.info("觸發 %d 項條件，其中 %d 項今天尚未推送", len(alerts), len(new_alerts))
    if not new_alerts:
        return 0

    notifier.send(args.webhook, embeds=notifier.alert_embeds(new_alerts, stats), dry_run=args.dry_run)
    if not args.dry_run:
        for a in new_alerts:
            db.record_alert(a.code, a.date, a.rule, f"{a.title}｜{a.detail}")
    return 0


def cmd_summary(settings: Settings, db: Storage, args) -> int:
    stats, alerts, failed, history = collect(settings, db)
    if not stats:
        notifier.send(args.webhook, content=failure_note(failed) or "沒有任何股票資料", dry_run=args.dry_run)
        return 1
    date = max(s.date for s in stats.values())
    if not args.force:
        if not is_trading_today(stats):
            log.info("今天（%s）沒有交易資料，略過收盤摘要。", today_tw())
            return 0
        if db.alert_sent("*", date, "daily_summary"):
            log.info("%s 的收盤摘要已經推送過了。", date)
            return 0

    ordered = [stats[s.code] for s in settings.stocks if s.code in stats]
    result = summarizer.summarize(ordered, alerts)
    log.info("摘要來源：%s %s", result.source, result.note)

    image = chart.draw_chart(
        [(s, history[s.code]) for s in settings.stocks if s.code in stats],
        OUTPUT_DIR / f"chart_{date}.png", days=settings.rules.chart_days,
    )
    log.info("走勢圖已存到 %s", image)

    embed = notifier.summary_embed(date, result.text, result.source, summarizer.DISCLAIMER, image.name)
    notifier.send(args.webhook, content=failure_note(failed), embeds=[embed], files=[image], dry_run=args.dry_run)
    if not args.dry_run:
        db.record_alert("*", date, "daily_summary", result.source)
    return 0


def cmd_show(settings: Settings, db: Storage, args) -> int:
    df = db.load_prices(args.code, limit=args.days)
    if df.empty:
        print(f"資料庫裡沒有 {args.code} 的資料，請先執行 check 或 summary。")
        return 1
    print(df.to_string(index=False))
    print(f"\n共 {db.count_prices(args.code)} 筆（顯示最近 {len(df)} 筆）")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_env()
    parser = argparse.ArgumentParser(description="股市資訊小幫手")
    parser.add_argument("--watchlist", default=str(DEFAULT_WATCHLIST), help="關注清單路徑")
    parser.add_argument("--db", default=os.getenv("STOCK_DB", str(DEFAULT_DB)), help="SQLite 資料庫路徑")
    parser.add_argument("--dry-run", action="store_true", help="只印出訊息，不推送到 Discord")
    parser.add_argument("--force", action="store_true", help="忽略交易日與重複推送檢查")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="盤中檢查並推送提醒")
    sub.add_parser("summary", help="推送收盤摘要")
    show = sub.add_parser("show", help="查看某檔股票的歷史紀錄")
    show.add_argument("code")
    show.add_argument("--days", type=int, default=10)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("yfinance", "urllib3", "peewee", "httpx", "matplotlib"):
        logging.getLogger(noisy).setLevel(logging.ERROR)  # 擷取失敗由本程式自己記錄
    args.webhook = os.getenv("DISCORD_WEBHOOK_URL")

    try:
        settings = load_settings(args.watchlist)
    except ConfigError as exc:
        log.error("設定檔錯誤：%s", exc)
        return 2

    commands = {"check": cmd_check, "summary": cmd_summary, "show": cmd_show}
    try:
        with Storage(args.db) as db:
            return commands[args.command](settings, db, args)
    except notifier.NotifyError as exc:
        log.error("%s", exc)
        return 3


if __name__ == "__main__":
    sys.exit(main())
