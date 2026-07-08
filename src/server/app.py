"""대시보드 서버 — 캔들 + AI 작도 + 포트폴리오 REST/WS API.

실행: uvicorn src.server.app:app --reload
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from ..config import db_path, load_config, save_config
from ..data.exchange import Exchange
from ..data.store import Store
from ..logging_setup import setup_logging
from ..trading.paper_broker import PaperBroker

setup_logging("server")
log = logging.getLogger("server")
app = FastAPI(title="AI Trading Dashboard")


class BasicAuthMiddleware(BaseHTTPMiddleware):
    """DASHBOARD_USER/DASHBOARD_PASS가 .env에 둘 다 설정된 경우에만 활성화되는 HTTP Basic Auth.

    localhost 전용 가정(ROADMAP §1)을 벗어나 외부에 노출할 때 사용. HTTPS는 이 미들웨어의
    책임 범위가 아니며, 외부 노출 시 리버스 프록시(nginx/Caddy 등)에서 별도로 구성해야 한다.
    """

    async def dispatch(self, request: Request, call_next):
        user, pw = os.getenv("DASHBOARD_USER"), os.getenv("DASHBOARD_PASS")
        if not (user and pw):
            return await call_next(request)

        auth = request.headers.get("authorization", "")
        if auth.startswith("Basic "):
            try:
                got_user, _, got_pw = base64.b64decode(auth[6:]).decode("utf-8").partition(":")
            except Exception:
                got_user, got_pw = "", ""
            if secrets.compare_digest(got_user, user) and secrets.compare_digest(got_pw, pw):
                return await call_next(request)

        return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="AI Trading Dashboard"'})


app.add_middleware(BasicAuthMiddleware)

cfg = load_config()
exchange = Exchange(cfg["exchange"])
STATIC = Path(__file__).parent / "static"

# 대시보드 설정 UI에서 편집 가능한 필드만 화이트리스트 (나머지는 config.yaml 직접 수정 필요)
_EDITABLE_RISK_KEYS = {"min_risk_reward", "risk_per_trade_pct", "max_position_pct",
                       "max_open_positions", "daily_loss_limit_pct", "min_order_value"}
_EDITABLE_SCREENER_KEYS = {"top_by_volume", "min_quote_volume", "max_candidates", "active_preset"}


class ConfigUpdate(BaseModel):
    risk: dict[str, float] | None = None
    screener: dict | None = None
    presets: dict[str, dict[str, float]] | None = None


def store() -> Store:
    # SQLite 커넥션은 스레드 간 공유하지 않는다 — 요청마다 생성
    return Store(db_path())


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def get_config():
    return {"exchange": cfg["exchange"], "timeframe": cfg["timeframe"],
            "quote": cfg["quote_currency"]}


@app.get("/api/symbols")
def symbols():
    """분석된 심볼 + 거래대금 상위 심볼 목록."""
    s = store()
    analyzed = list({a["symbol"] for a in s.recent_analyses(100)})
    top = [r["symbol"] for r in exchange.top_symbols(
        cfg["quote_currency"], 30, cfg["screener"]["min_quote_volume"])]
    seen, out = set(), []
    for sym in analyzed + top:
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return {"analyzed": analyzed, "symbols": out}


@app.get("/api/ohlcv")
def ohlcv(symbol: str, timeframe: str | None = None, limit: int = 300):
    try:
        df = exchange.ohlcv(symbol, timeframe or cfg["timeframe"], limit)
    except Exception as e:
        raise HTTPException(400, str(e))
    return df.to_dict(orient="records")


@app.get("/api/analysis")
def analysis(symbol: str, timeframe: str | None = None):
    a = store().latest_analysis(symbol, timeframe)
    if not a:
        raise HTTPException(404, "분석 없음")
    return a


@app.get("/api/analysis/history")
def analysis_history(symbol: str, timeframe: str | None = None, limit: int = 20):
    """과거 분석 목록 (당시 작도를 차트에서 다시 볼 수 있게)."""
    return store().analyses_for(symbol, timeframe, limit)


@app.post("/api/analyze")
def run_analysis(symbol: str, timeframe: str | None = None):
    """대시보드에서 수동으로 AI 분석 실행 (ANTHROPIC_API_KEY 필요)."""
    from ..analysis.ai_analyst import AIAnalyst, PROMPT_VERSION, htf_context
    tf = timeframe or cfg["timeframe"]
    df = exchange.ohlcv(symbol, tf, cfg["candles_limit"])
    try:
        analyst = AIAnalyst(cfg)
        htf = htf_context(exchange, symbol, tf, cfg)
        result = analyst.analyze(symbol, tf, df, htf)
    except Exception as e:
        raise HTTPException(500, f"AI 분석 실패: {e}")
    s = store()
    s.save_analysis(symbol, tf, analyst.model,
                    [d.model_dump() for d in result.drawings],
                    result.trade_plan.model_dump(),
                    price_at_analysis=float(df["close"].iloc[-1]),
                    prompt_version=PROMPT_VERSION)
    return s.latest_analysis(symbol, tf)


@app.get("/api/performance")
def performance():
    """AI 판단 성과 통계 (기본 채점창, performance.eval_after_candles 기준)."""
    from ..analysis.evaluator import compute_stats
    return compute_stats(store().performance_rows())


@app.get("/api/performance/windows")
def performance_windows():
    """채점창(캔들 수)별 성과 통계 — 단기/중기 판단력 분리 비교."""
    from ..analysis.evaluator import compute_stats
    s = store()
    windows = cfg.get("performance", {}).get("eval_windows") or [
        cfg.get("performance", {}).get("eval_after_candles", 12)]
    return {str(w): compute_stats(s.performance_rows_for_window(w)) for w in windows}


@app.post("/api/performance/evaluate")
def performance_evaluate():
    """평가 시점이 지난 분석을 즉시 채점."""
    from ..analysis.evaluator import compute_stats, evaluate_multi_window, evaluate_pending
    s = store()
    n = evaluate_pending(cfg, s, exchange)
    n2 = evaluate_multi_window(cfg, s, exchange)
    return {"evaluated": n, "evaluated_windows": n2, "stats": compute_stats(s.performance_rows())}


@app.get("/api/screen")
def screen(preset: str | None = None):
    """스크리너 실행 → 조건 통과 종목 목록 (지표 포함)."""
    from ..screener.screener import Screener
    try:
        results = Screener(cfg, exchange).run(preset)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return [{"symbol": r.symbol, "close": r.close, "rsi": r.rsi,
             "volume_ratio": r.volume_ratio, "change_24h_pct": r.change_24h_pct,
             "reasons": r.reasons} for r in results]


@app.get("/api/screen/presets")
def screen_presets():
    """스크리너 프리셋 이름 목록 (대시보드 select용)."""
    sc = cfg["screener"]
    return {"presets": list(sc["presets"]), "active": sc.get("active_preset", "default")}


@app.get("/api/config/full")
def get_config_full():
    """설정 UI가 편집 가능한 값들 (리스크 한도, 스크리너 조건/프리셋)."""
    return {
        "risk": {k: cfg["risk"][k] for k in _EDITABLE_RISK_KEYS if k in cfg["risk"]},
        "screener": {k: cfg["screener"][k] for k in _EDITABLE_SCREENER_KEYS if k in cfg["screener"]},
        "presets": cfg["screener"]["presets"],
    }


@app.put("/api/config/full")
def update_config_full(body: ConfigUpdate):
    """설정 변경을 메모리(cfg)와 config.yaml에 반영.

    주의: 이미 실행 중인 오케스트레이터 프로세스는 시작 시 로드한 cfg를 계속 쓰므로
    반영하려면 재시작이 필요하다. 대시보드(이 프로세스)는 즉시 반영된다.
    """
    if body.risk:
        for k, v in body.risk.items():
            if k in _EDITABLE_RISK_KEYS:
                cfg["risk"][k] = v
    if body.screener:
        if "active_preset" in body.screener and body.screener["active_preset"] not in cfg["screener"]["presets"]:
            raise HTTPException(400, f"알 수 없는 프리셋: {body.screener['active_preset']}")
        for k, v in body.screener.items():
            if k in _EDITABLE_SCREENER_KEYS:
                cfg["screener"][k] = v
    if body.presets:
        for name, cond in body.presets.items():
            if name in cfg["screener"]["presets"]:
                cfg["screener"]["presets"][name].update(cond)
    save_config(cfg)
    return get_config_full()


@app.get("/api/portfolio")
def portfolio():
    s = store()
    broker = PaperBroker(cfg, s)
    open_orders = s.open_orders()
    prices = {}
    for o in open_orders:
        try:
            prices[o["symbol"]] = exchange.last_price(o["symbol"])
        except Exception:
            pass
    pf = broker.portfolio(prices)
    pf["recent_orders"] = s.recent_orders(30)
    pf["equity_curve"] = s.equity_curve()
    return pf


@app.get("/api/orders")
def orders(symbol: str | None = None):
    all_orders = store().recent_orders(200)
    if symbol:
        all_orders = [o for o in all_orders if o["symbol"] == symbol]
    return all_orders


@app.websocket("/ws/price")
async def ws_price(ws: WebSocket):
    """{"symbol": "BTC/USDT"} 수신 후 3초마다 현재가 푸시."""
    await ws.accept()
    symbol = None
    try:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_json(), timeout=3)
                symbol = msg.get("symbol", symbol)
            except asyncio.TimeoutError:
                pass
            if symbol:
                price = await asyncio.to_thread(exchange.last_price, symbol)
                await ws.send_json({"symbol": symbol, "price": price})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        log.warning("ws 종료: %s", e)
