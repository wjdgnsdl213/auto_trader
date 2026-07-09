"""Store의 분석 저장/조회 검증 — watch_levels 라운드트립, 심볼별 최신 분석 조회."""
import json


def test_save_analysis_watch_levels_roundtrip(store):
    aid = store.save_analysis(
        "BTC/USDT", "4h", "claude-haiku-4-5", drawings=[], trade_plan={"action": "hold"},
        watch_levels=[{"price": 60000.0, "note": "지지 반등 시 매수"}],
    )
    a = store.latest_analysis("BTC/USDT", "4h")
    assert a["id"] == aid
    assert a["watch_levels"] == [{"price": 60000.0, "note": "지지 반등 시 매수"}]


def test_save_analysis_without_watch_levels_defaults_empty(store):
    store.save_analysis("BTC/USDT", "4h", "claude-haiku-4-5", drawings=[], trade_plan={"action": "hold"})
    a = store.latest_analysis("BTC/USDT", "4h")
    assert a["watch_levels"] == []


def test_legacy_row_without_watch_levels_column_parses_empty(store):
    """마이그레이션 이전(watch_levels_json이 NULL)인 기존 행도 안전하게 []로 읽혀야 함."""
    store.conn.execute(
        "INSERT INTO analyses (created_at, symbol, timeframe, drawings_json, trade_plan_json)"
        " VALUES (0, 'ETH/USDT', '4h', '[]', '{\"action\":\"hold\"}')"
    )
    store.conn.commit()
    a = store.latest_analysis("ETH/USDT", "4h")
    assert a["watch_levels"] == []


def test_latest_analyses_per_symbol_returns_only_newest(store):
    store.save_analysis("BTC/USDT", "4h", "m", drawings=[], trade_plan={"action": "hold"},
                        watch_levels=[{"price": 100.0, "note": "old"}])
    newest_id = store.save_analysis(
        "BTC/USDT", "4h", "m", drawings=[], trade_plan={"action": "hold"},
        watch_levels=[{"price": 200.0, "note": "new"}])
    store.save_analysis("ETH/USDT", "1h", "m", drawings=[], trade_plan={"action": "buy"})

    latest = {(a["symbol"], a["timeframe"]): a for a in store.latest_analyses_per_symbol()}
    assert len(latest) == 2
    btc = latest[("BTC/USDT", "4h")]
    assert btc["id"] == newest_id
    assert btc["watch_levels"] == [{"price": 200.0, "note": "new"}]


def test_latest_analyses_per_symbol_separates_timeframes(store):
    store.save_analysis("BTC/USDT", "4h", "m", drawings=[], trade_plan={"action": "hold"})
    store.save_analysis("BTC/USDT", "1h", "m", drawings=[], trade_plan={"action": "hold"})
    latest = store.latest_analyses_per_symbol()
    tfs = {a["timeframe"] for a in latest if a["symbol"] == "BTC/USDT"}
    assert tfs == {"4h", "1h"}
