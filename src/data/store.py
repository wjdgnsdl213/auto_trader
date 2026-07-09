"""SQLite 저장소 — 분석(작도·매매계획), 주문, 에쿼티 기록."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path

log = logging.getLogger("store")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    model TEXT,
    drawings_json TEXT NOT NULL,      -- AI 작도 (지지/저항/추세선/존)
    trade_plan_json TEXT NOT NULL,    -- AI 매매계획
    status TEXT NOT NULL DEFAULT 'proposed',  -- proposed | approved | rejected
    reject_reason TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    analysis_id INTEGER,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,               -- buy | sell
    qty REAL NOT NULL,
    entry REAL NOT NULL,              -- 체결가 (수수료/슬리피지 반영)
    stop_loss REAL,
    take_profit REAL,
    status TEXT NOT NULL DEFAULT 'open',  -- open | closed
    closed_at INTEGER,
    closed_price REAL,
    pnl REAL,
    close_reason TEXT                 -- stop_loss | take_profit | trailing_stop | manual
);
CREATE TABLE IF NOT EXISTS equity (
    ts INTEGER NOT NULL,
    balance REAL NOT NULL,            -- 현금
    equity REAL NOT NULL              -- 현금 + 포지션 평가액
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    analysis_id INTEGER NOT NULL,
    window_candles INTEGER NOT NULL,  -- 채점 창(캔들 수) — 단기/중기 성과 분리
    outcome TEXT,
    return_pct REAL,
    price REAL,
    evaluated_at INTEGER,
    UNIQUE(analysis_id, window_candles)
);
"""


# 성과 추적용 추가 컬럼 (기존 DB에는 마이그레이션으로 더해진다)
_ANALYSIS_EXTRA_COLS = {
    "price_at_analysis": "REAL",   # 분석 시점 종가 (성과 기준가)
    "outcome": "TEXT",             # win | loss | hold_ok | hold_missed | no_data (NULL=미평가)
    "outcome_return_pct": "REAL",  # 계획을 따랐을 때 수익률 %
    "outcome_price": "REAL",       # 평가 시점 가격
    "evaluated_at": "INTEGER",
    "prompt_version": "TEXT",      # 분석 시점의 AI 프롬프트 버전 (A/B 비교용)
    "watch_levels_json": "TEXT",   # hold일 때 AI가 지목한 재진입 후보가 (감시 레벨 재분석용)
}

# 트레일링 스탑 / 부분 익절용 추가 컬럼
_ORDER_EXTRA_COLS = {
    "peak_price": "REAL",          # 진입 이후 유리한 방향 극값 (buy=최고가, sell=최저가) — 트레일링 기준
    "partial_pnl": "REAL DEFAULT 0",  # 부분 청산으로 이미 실현된 손익 누적
}


class Store:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """기존 DB에 없는 컬럼을 추가 (데이터 보존). 스키마 변경 시 여기에 테이블별 항목만 추가하면 된다."""
        for table, extra_cols in (("analyses", _ANALYSIS_EXTRA_COLS), ("orders", _ORDER_EXTRA_COLS)):
            cols = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in extra_cols.items():
                if name not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                    log.info("마이그레이션: %s.%s 컬럼 추가 (%s)", table, name, typ)

    # ── analyses ─────────────────────────────────────────────
    def save_analysis(self, symbol: str, timeframe: str, model: str,
                      drawings: list, trade_plan: dict,
                      price_at_analysis: float | None = None,
                      prompt_version: str | None = None,
                      watch_levels: list | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO analyses (created_at, symbol, timeframe, model, drawings_json,"
            " trade_plan_json, price_at_analysis, prompt_version, watch_levels_json)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (int(time.time()), symbol, timeframe, model,
             json.dumps(drawings, ensure_ascii=False),
             json.dumps(trade_plan, ensure_ascii=False), price_at_analysis, prompt_version,
             json.dumps(watch_levels or [], ensure_ascii=False)),
        )
        self.conn.commit()
        return cur.lastrowid

    def set_analysis_status(self, analysis_id: int, status: str, reason: str | None = None):
        self.conn.execute("UPDATE analyses SET status=?, reject_reason=? WHERE id=?",
                          (status, reason, analysis_id))
        self.conn.commit()

    def latest_analysis(self, symbol: str, timeframe: str | None = None) -> dict | None:
        q = "SELECT * FROM analyses WHERE symbol=?"
        args: list = [symbol]
        if timeframe:
            q += " AND timeframe=?"
            args.append(timeframe)
        row = self.conn.execute(q + " ORDER BY id DESC LIMIT 1", args).fetchone()
        return self._analysis_dict(row) if row else None

    def analyses_for(self, symbol: str, timeframe: str | None = None,
                     limit: int = 20) -> list[dict]:
        q = "SELECT * FROM analyses WHERE symbol=?"
        args: list = [symbol]
        if timeframe:
            q += " AND timeframe=?"
            args.append(timeframe)
        rows = self.conn.execute(q + " ORDER BY id DESC LIMIT ?",
                                 (*args, limit)).fetchall()
        return [self._analysis_dict(r) for r in rows]

    def recent_analyses(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM analyses ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._analysis_dict(r) for r in rows]

    def latest_analyses_per_symbol(self) -> list[dict]:
        """(symbol, timeframe)별 가장 최근 분석 1건. 감시 레벨 재분석 대상 조회용 —
        새 분석이 생기면 자동으로 이전 분석의 감시 레벨은 더 이상 여기 나오지 않는다."""
        rows = self.conn.execute(
            "SELECT a.* FROM analyses a"
            " INNER JOIN (SELECT symbol, timeframe, MAX(id) id FROM analyses"
            "             GROUP BY symbol, timeframe) latest"
            " ON a.symbol = latest.symbol AND a.timeframe = latest.timeframe"
            " AND a.id = latest.id"
        ).fetchall()
        return [self._analysis_dict(r) for r in rows]

    # ── 성과 추적 ────────────────────────────────────────────
    def unevaluated_analyses(self, before_created: int) -> list[dict]:
        """아직 평가 안 됐고, 평가 시점이 지난(created_at <= before) 분석들."""
        rows = self.conn.execute(
            "SELECT * FROM analyses WHERE outcome IS NULL AND created_at <= ?"
            " ORDER BY id", (before_created,)).fetchall()
        return [self._analysis_dict(r) for r in rows]

    def set_outcome(self, analysis_id: int, outcome: str,
                    return_pct: float | None, price: float | None):
        self.conn.execute(
            "UPDATE analyses SET outcome=?, outcome_return_pct=?, outcome_price=?,"
            " evaluated_at=? WHERE id=?",
            (outcome, return_pct, price, int(time.time()), analysis_id))
        self.conn.commit()

    def performance_rows(self) -> list[dict]:
        """평가 완료된 분석의 채점 데이터 (집계용)."""
        rows = self.conn.execute(
            "SELECT model, outcome, outcome_return_pct, trade_plan_json, prompt_version"
            " FROM analyses WHERE outcome IS NOT NULL AND outcome != 'no_data'").fetchall()
        out = []
        for r in rows:
            tp = json.loads(r["trade_plan_json"])
            out.append({"model": r["model"], "outcome": r["outcome"],
                        "return_pct": r["outcome_return_pct"],
                        "action": tp.get("action"), "confidence": tp.get("confidence"),
                        "prompt_version": r["prompt_version"]})
        return out

    # ── 다중 채점창 (단기/중기 성과 분리) ────────────────────
    def get_evaluation(self, analysis_id: int, window: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM evaluations WHERE analysis_id=? AND window_candles=?",
            (analysis_id, window)).fetchone()
        return dict(row) if row else None

    def set_evaluation(self, analysis_id: int, window: int, outcome: str,
                       return_pct: float | None, price: float | None):
        self.conn.execute(
            "INSERT INTO evaluations (analysis_id, window_candles, outcome, return_pct,"
            " price, evaluated_at) VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(analysis_id, window_candles) DO UPDATE SET"
            " outcome=excluded.outcome, return_pct=excluded.return_pct,"
            " price=excluded.price, evaluated_at=excluded.evaluated_at",
            (analysis_id, window, outcome, return_pct, price, int(time.time())),
        )
        self.conn.commit()

    def performance_rows_for_window(self, window: int) -> list[dict]:
        """지정 채점창의 평가 데이터 (집계용)."""
        rows = self.conn.execute(
            "SELECT a.model, e.outcome, e.return_pct, a.trade_plan_json FROM evaluations e"
            " JOIN analyses a ON a.id = e.analysis_id"
            " WHERE e.window_candles=? AND e.outcome IS NOT NULL AND e.outcome != 'no_data'",
            (window,)).fetchall()
        out = []
        for r in rows:
            tp = json.loads(r["trade_plan_json"])
            out.append({"model": r["model"], "outcome": r["outcome"],
                        "return_pct": r["return_pct"],
                        "action": tp.get("action"), "confidence": tp.get("confidence")})
        return out

    @staticmethod
    def _analysis_dict(row) -> dict:
        d = dict(row)
        d["drawings"] = json.loads(d.pop("drawings_json"))
        d["trade_plan"] = json.loads(d.pop("trade_plan_json"))
        watch_levels_json = d.pop("watch_levels_json", None)
        d["watch_levels"] = json.loads(watch_levels_json) if watch_levels_json else []
        return d

    # ── orders ───────────────────────────────────────────────
    def open_order(self, symbol: str, side: str, qty: float, entry: float,
                   stop_loss: float | None, take_profit: float | None,
                   analysis_id: int | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO orders (created_at, analysis_id, symbol, side, qty, entry, stop_loss,"
            " take_profit, peak_price) VALUES (?,?,?,?,?,?,?,?,?)",
            (int(time.time()), analysis_id, symbol, side, qty, entry, stop_loss, take_profit, entry),
        )
        self.conn.commit()
        return cur.lastrowid

    def close_order(self, order_id: int, price: float, pnl: float, reason: str):
        row = self.conn.execute("SELECT partial_pnl FROM orders WHERE id=?", (order_id,)).fetchone()
        total_pnl = pnl + (row["partial_pnl"] or 0.0 if row else 0.0)
        self.conn.execute(
            "UPDATE orders SET status='closed', closed_at=?, closed_price=?, pnl=?, close_reason=?"
            " WHERE id=?",
            (int(time.time()), price, total_pnl, reason, order_id),
        )
        self.conn.commit()

    def partial_close_order(self, order_id: int, remaining_qty: float, realized_pnl: float,
                            new_stop_loss: float | None, new_take_profit: float | None):
        """부분 청산 — 잔여 수량으로 줄이고 실현손익을 누적, 손절/목표를 갱신 (open 상태 유지)."""
        self.conn.execute(
            "UPDATE orders SET qty=?, partial_pnl=partial_pnl+?, stop_loss=?, take_profit=?"
            " WHERE id=?",
            (remaining_qty, realized_pnl, new_stop_loss, new_take_profit, order_id),
        )
        self.conn.commit()

    def update_peak(self, order_id: int, peak_price: float):
        self.conn.execute("UPDATE orders SET peak_price=? WHERE id=?", (peak_price, order_id))
        self.conn.commit()

    def update_stop(self, order_id: int, stop_loss: float):
        self.conn.execute("UPDATE orders SET stop_loss=? WHERE id=?", (stop_loss, order_id))
        self.conn.commit()

    def open_orders(self, symbol: str | None = None) -> list[dict]:
        q = "SELECT * FROM orders WHERE status='open'"
        args: tuple = ()
        if symbol:
            q += " AND symbol=?"
            args = (symbol,)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY id", args).fetchall()]

    def recent_orders(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def closed_pnl_since(self, ts: int) -> float:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(pnl),0) s FROM orders WHERE status='closed' AND closed_at>=?",
            (ts,)).fetchone()
        return float(row["s"])

    # ── equity / kv ──────────────────────────────────────────
    def record_equity(self, balance: float, equity: float):
        self.conn.execute("INSERT INTO equity (ts, balance, equity) VALUES (?,?,?)",
                          (int(time.time()), balance, equity))
        self.conn.commit()

    def equity_curve(self, limit: int = 500) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM (SELECT * FROM equity ORDER BY ts DESC LIMIT ?) ORDER BY ts", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def kv_set(self, key: str, value: str):
        self.conn.execute(
            "INSERT INTO kv (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()
