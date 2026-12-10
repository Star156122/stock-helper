"""單元測試：用假資料測試各種情境，不需要網路。執行：python -m pytest -q"""

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stock_helper import notifier, summarizer  # noqa: E402
from stock_helper.config import ConfigError, Rules, Stock, load_settings  # noqa: E402
from stock_helper.fetcher import FetchError, parse_twse_day_all, with_retry  # noqa: E402
from stock_helper.rules import compute_stat, evaluate, fmt_pct, reference_price  # noqa: E402
from stock_helper.storage import Storage  # noqa: E402

RULES = Rules()
TSMC = Stock("2330", "台積電", "TW", target_below=2150)


def make_df(closes, volumes=None):
    volumes = volumes or [1000] * len(closes)
    dates = pd.bdate_range("2026-11-02", periods=len(closes)).strftime("%Y-%m-%d")
    return pd.DataFrame({"date": dates, "open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": volumes})


# ---------- 條件判斷 ----------
def test_big_drop_triggers_alert():
    # 重現文件中 11/06 的實測：昨收 2,240 → 收盤 2,135，跌 4.69%
    stat = compute_stat(TSMC, make_df([2200, 2210, 2230, 2235, 2240, 2135]), RULES)
    assert stat.pct == -4.69
    assert stat.change == -105
    rules = {a.rule for a in evaluate(TSMC, stat, RULES)}
    assert rules == {"pct_change", "below_target"}


def test_small_move_no_alert():
    stat = compute_stat(Stock("0050", "元大台灣50"), make_df([100, 101, 102, 101, 100, 101]), RULES)
    assert stat.pct == 1.0
    assert evaluate(Stock("0050", "元大台灣50"), stat, RULES) == []


def test_exactly_threshold_triggers():
    stat = compute_stat(Stock("X", "X"), make_df([100, 100, 100, 100, 100, 103]), RULES)
    assert [a.rule for a in evaluate(Stock("X", "X"), stat, RULES)] == ["pct_change"]


def test_big_rise_direction_is_up():
    stat = compute_stat(Stock("X", "X"), make_df([100, 100, 100, 100, 100, 110]), RULES)
    alert = evaluate(Stock("X", "X"), stat, RULES)[0]
    assert alert.direction == 1 and "大漲" in alert.title


def test_volume_spike_uses_previous_five_days_only():
    df = make_df([100] * 6, volumes=[1000, 1000, 1000, 1000, 1000, 1500])
    stat = compute_stat(Stock("X", "X"), df, RULES)
    assert stat.avg_volume == 1000 and stat.volume_ratio == 1.5
    assert [a.rule for a in evaluate(Stock("X", "X"), stat, RULES)] == ["volume_spike"]


def test_volume_rule_skipped_when_history_too_short():
    stat = compute_stat(Stock("X", "X"), make_df([100, 101], volumes=[10, 99999]), RULES)
    assert stat.volume_ratio is None
    assert evaluate(Stock("X", "X"), stat, RULES) == []


def test_target_above():
    stock = Stock("X", "X", target_above=105)
    stat = compute_stat(stock, make_df([100, 100, 100, 100, 104, 106]), RULES)
    assert "above_target" in {a.rule for a in evaluate(stock, stat, RULES)}


def test_single_day_cannot_compute():
    assert compute_stat(TSMC, make_df([2000]), RULES) is None


def test_unsorted_input_is_sorted():
    df = make_df([100, 100, 100, 100, 100, 90]).iloc[::-1]
    assert compute_stat(Stock("X", "X"), df, RULES).pct == -10.0


def test_fmt_pct_sign_not_color():
    assert fmt_pct(-4.69) == "▼ -4.69%"
    assert fmt_pct(2.1) == "▲ +2.10%"
    assert fmt_pct(0) == "－ 0.00%"


# ---------- 設定檔 ----------
def write_json(tmp_path, data):
    p = tmp_path / "w.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


def test_load_real_watchlist():
    settings = load_settings()
    assert settings.stocks and settings.stocks[0].symbol.endswith(".TW")


@pytest.mark.parametrize("data, msg", [
    ({"stocks": []}, "非空"),
    ({"stocks": [{"code": "2330", "market": "US"}]}, "TW 或 TWO"),
    ({"stocks": [{"code": "2330"}, {"code": "2330"}]}, "重複"),
    ({"stocks": [{"code": "2330", "target_below": "abc"}]}, "數字"),
    ({"stocks": [{"code": "2330", "target_below": -1}]}, "大於 0"),
    ({"stocks": [{"name": "沒代號"}]}, "缺少 code"),
])
def test_bad_watchlist(tmp_path, data, msg):
    with pytest.raises(ConfigError, match=msg):
        load_settings(write_json(tmp_path, data))


def test_otc_symbol(tmp_path):
    s = load_settings(write_json(tmp_path, {"stocks": [{"code": "6488", "market": "two"}]}))
    assert s.stocks[0].symbol == "6488.TWO"


# ---------- 資料擷取 ----------
def test_retry_then_success():
    calls = []

    def flaky():
        calls.append(1)
        return pd.DataFrame() if len(calls) < 3 else make_df([1, 2])

    assert len(with_retry(flaky, retries=3, wait=0)) == 2
    assert len(calls) == 3


def test_retry_gives_up():
    with pytest.raises(FetchError, match="重試 3 次"):
        with_retry(lambda: pd.DataFrame(), retries=3, wait=0, what="test")


def test_parse_twse_roc_date():
    rows = [{"Date": "1151209", "Code": "2330", "TradeVolume": "30,123,456", "OpeningPrice": "2,100.00",
             "HighestPrice": "2,150.00", "LowestPrice": "2,090.00", "ClosingPrice": "2,135.00"}]
    df = parse_twse_day_all(rows, "2330")
    assert df.iloc[0]["date"] == "2026-12-09"
    assert df.iloc[0]["close"] == 2135.0 and df.iloc[0]["volume"] == 30123456
    assert parse_twse_day_all(rows, "9999").empty


def test_parse_twse_no_trade():
    rows = [{"Date": "1151209", "Code": "2330", "ClosingPrice": "--"}]
    assert parse_twse_day_all(rows, "2330").empty


# ---------- 儲存 ----------
def test_storage_upsert_and_dedupe(tmp_path):
    with Storage(tmp_path / "t.db") as db:
        db.upsert_prices("2330", make_df([1, 2, 3]), "test")
        db.upsert_prices("2330", make_df([1, 2, 5]), "test")  # 同日期覆蓋
        df = db.load_prices("2330")
        assert list(df["close"]) == [1, 2, 5]
        assert db.count_prices("2330") == 3
        assert list(db.load_prices("2330", limit=2)["close"]) == [2, 5]

        assert not db.alert_sent("2330", "2026-11-04", "pct_change")
        db.record_alert("2330", "2026-11-04", "pct_change", "x")
        db.record_alert("2330", "2026-11-04", "pct_change", "x")  # 重複不報錯
        assert db.alert_sent("2330", "2026-11-04", "pct_change")
        assert not db.alert_sent("2330", "2026-11-05", "pct_change")


def test_storage_persists_between_runs(tmp_path):
    path = tmp_path / "t.db"
    with Storage(path) as db:
        db.upsert_prices("2330", make_df([1, 2]), "test")
    with Storage(path) as db:
        assert db.count_prices("2330") == 2


# ---------- 除息日 ----------
def test_ex_dividend_uses_reference_price():
    # 2026-12-10 台積電實例：昨收 2,120、除息 7 元 → 參考價 2,113 進位到 2,115，收 2,110 是 −0.24%（不是 −0.47%）
    df = make_df([2130, 2120, 2110]).assign(dividend=[0, 0, 7.0])
    stat = compute_stat(TSMC, df, RULES)
    assert stat.prev_close == 2115
    assert stat.pct == -0.24
    assert stat.dividend == 7.0


def test_reference_price_tick_rounding():
    assert reference_price(2120, 7) == 2115        # 1000 元以上，升降單位 5 元
    assert reference_price(213.0, 3.0) == 210.0
    assert reference_price(91.1, 0.36, etf=True) == 90.75  # ETF 50 元以上，單位 0.05
    assert reference_price(100, 0) == 100


def test_ex_dividend_large_payout_not_false_alarm():
    # 配 5 元讓昨收 100 → 參考價 95；今天收 95 是平盤，不應觸發大跌
    stock = Stock("2603", "長榮", "TW")
    df = make_df([100, 100, 95]).assign(dividend=[0, 0, 5.0])
    stat = compute_stat(stock, df, RULES)
    assert stat.pct == 0
    assert evaluate(stock, stat, RULES) == []


def test_storage_keeps_dividend_and_migrates_old_db(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)  # 模擬舊版沒有 dividend 欄位的資料庫
    conn.execute("CREATE TABLE prices (code TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL,"
                 " close REAL NOT NULL, volume INTEGER, source TEXT, updated_at TEXT, PRIMARY KEY (code, date))")
    conn.commit(); conn.close()
    with Storage(path) as db:
        db.upsert_prices("2330", make_df([2120, 2110]).assign(dividend=[0, 7.0]), "test")
        assert db.load_prices("2330")["dividend"].tolist() == [0, 7.0]


def test_summary_mentions_ex_dividend():
    df = make_df([2130, 2120, 2110]).assign(dividend=[0, 0, 7.0])
    stat = compute_stat(TSMC, df, RULES)
    assert summarizer.build_payload([stat], [])["stocks"][0]["ex_dividend"] == 7.0
    assert "今日除息 7 元" in summarizer.template_summary([stat], [])


# ---------- AI 摘要與防護檢查 ----------
def sample():
    stat = compute_stat(TSMC, make_df([2200, 2210, 2230, 2235, 2240, 2135]), RULES)
    return [stat], evaluate(TSMC, stat, RULES)


def test_guard_rejects_advice():
    stats, _ = sample()
    problems = summarizer.check_output("2330 台積電今天大跌，建議逢低布局。", stats)
    assert any("投資建議" in p for p in problems)


def test_guard_rejects_missing_stock():
    stats, _ = sample()
    assert any("漏掉" in p for p in summarizer.check_output("今天大盤下跌。", stats))


def test_guard_accepts_good_text():
    stats, _ = sample()
    assert summarizer.check_output("• 2330 台積電：收盤 2,135.00，▼ -4.69%", stats) == []


def test_summary_falls_back_when_model_gives_advice(monkeypatch):
    stats, alerts = sample()
    monkeypatch.setitem(summarizer.PROVIDERS, "claude", lambda payload: "2330 可以逢低買進")
    result = summarizer.summarize(stats, alerts, provider="claude")
    assert result.source == "template" and "未通過檢查" in result.note
    assert "2330" in result.text


def test_summary_falls_back_on_api_error(monkeypatch):
    stats, alerts = sample()

    def boom(payload):
        raise RuntimeError("金鑰錯誤")

    monkeypatch.setitem(summarizer.PROVIDERS, "gemini", boom)
    result = summarizer.summarize(stats, alerts, provider="gemini")
    assert result.source == "template" and "金鑰錯誤" in result.note


class FakeApiError(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.code = code


def test_retry_on_503_then_success(monkeypatch):
    monkeypatch.setattr(summarizer.time, "sleep", lambda s: None)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise FakeApiError(503)
        return "ok"

    assert summarizer.call_with_retry(flaky, "gemini") == "ok"
    assert len(calls) == 3


def test_no_retry_on_404(monkeypatch):
    monkeypatch.setattr(summarizer.time, "sleep", lambda s: None)
    calls = []

    def gone():
        calls.append(1)
        raise FakeApiError(404)  # 模型下架：重試也沒用

    with pytest.raises(FakeApiError):
        summarizer.call_with_retry(gone, "gemini")
    assert len(calls) == 1


def test_summary_uses_model_text(monkeypatch):
    stats, alerts = sample()
    monkeypatch.setitem(summarizer.PROVIDERS, "claude", lambda payload: "• 2330 台積電：收盤 2,135.00，▼ -4.69%")
    result = summarizer.summarize(stats, alerts, provider="claude")
    assert result.source == "claude"


def test_payload_contains_numbers_not_colors():
    stats, alerts = sample()
    payload = summarizer.build_payload(stats, alerts)
    assert payload["stocks"][0]["pct"] == -4.69
    assert payload["alerts"][0]["code"] == "2330"


def test_template_summary_counts():
    stats, alerts = sample()
    text = summarizer.template_summary(stats, alerts)
    assert "0 檔上漲、1 檔下跌" in text and "⚠ 今日觸發" in text


def test_pick_provider(monkeypatch):
    for k in ("LLM_PROVIDER", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert summarizer.pick_provider() == "none"
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert summarizer.pick_provider() == "gemini"
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    assert summarizer.pick_provider() == "claude"


# ---------- Discord ----------
def test_alert_embed_colors():
    stats, alerts = sample()
    embeds = notifier.alert_embeds(alerts, {s.code: s for s in stats})
    assert all(e["color"] == notifier.DOWN_COLOR for e in embeds)  # 下跌 = 綠色


def test_send_splits_more_than_ten_embeds(monkeypatch):
    sent = []
    monkeypatch.setattr(notifier, "_post", lambda url, payload, files: sent.append(payload))
    notifier.send("https://example.invalid", embeds=[{"title": str(i)} for i in range(23)])
    assert [len(p["embeds"]) for p in sent] == [10, 10, 3]


def test_send_without_webhook_raises():
    with pytest.raises(notifier.NotifyError, match="DISCORD_WEBHOOK_URL"):
        notifier.send(None, content="hi")


def test_guard_rejects_wrong_up_down_count():
    # 實測 Gemini 曾把「2 檔上漲、3 檔下跌」寫成「1 檔上漲、4 檔下跌」
    stats, _ = sample()  # 只有 1 檔，且是下跌
    problems = summarizer.check_output("今天共 1 檔上漲、0 檔下跌。• 2330 台積電：收盤 2,135.00", stats)
    assert any("上漲檔數寫錯" in p for p in problems)
    assert summarizer.check_output("今天 0 檔上漲、1 檔下跌。• 2330 台積電", stats) == []


def test_payload_has_precomputed_overview():
    stats, alerts = sample()
    ov = summarizer.build_payload(stats, alerts)["overview"]
    assert (ov["up_count"], ov["down_count"], ov["flat_count"]) == (0, 1, 0)
    assert ov["biggest_mover"] == "2330 台積電"
