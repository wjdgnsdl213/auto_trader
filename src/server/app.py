"""대시보드 서버 — 캔들 + AI 작도 + 포트폴리오 REST/WS API.

실행: uvicorn src.server.app:app --reload
"""
from __future__ import annotations

import asyncio
import base64
import copy
import logging
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from queue import Empty, Queue

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from ..config import db_path, load_config, profile_registry, save_config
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
_EDITABLE_AI_KEYS = {"strategy"}
_EDITABLE_ORCH_KEYS = {"interval_minutes", "exit_check_minutes"}


class ConfigUpdate(BaseModel):
    risk: dict[str, float] | None = None
    screener: dict | None = None
    presets: dict[str, dict[str, float]] | None = None
    ai: dict[str, str] | None = None
    orchestrator: dict[str, int] | None = None


class ProfileCreate(BaseModel):
    label: str
    initial_balance: float
    strategy: str = "default"


class ProfileActivate(BaseModel):
    name: str


class ProfileStrategyUpdate(BaseModel):
    strategy: str


class RunControl(BaseModel):
    profile: str | None = None
    trade: bool = False
    interval_minutes: int | None = None


def store() -> Store:
    # SQLite 커넥션은 스레드 간 공유하지 않는다 — 요청마다 생성
    return Store(db_path())


def _prices_for_open_orders(s: Store) -> dict[str, float]:
    prices = {}
    for o in s.open_orders():
        try:
            prices[o["symbol"]] = exchange.last_price(o["symbol"])
        except Exception:
            pass
    return prices


# ── 자동매매 백그라운드 러너 (프로필마다 독립 실행, 대시보드에서 시작/정지) ──
_log_buffer: deque[str] = deque(maxlen=200)


class _BufferLogHandler(logging.Handler):
    def emit(self, record):
        _log_buffer.append(self.format(record))


_buffer_handler = _BufferLogHandler()
_buffer_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
logging.getLogger("orchestrator").addHandler(_buffer_handler)

# profile -> {thread, queue, stop, lock, running, trade, label, strategy, interval_minutes,
#             cycles_done, started_at, last_full_at, next_full_at, alerts}
_runners: dict[str, dict] = {}
_runners_lock = threading.Lock()


def _runner_public(state: dict) -> dict:
    return {
        "profile": state["profile"], "label": state["label"], "strategy": state["strategy"],
        "running": state["running"], "trade": state["trade"],
        "interval_minutes": state["interval_minutes"], "cycles_done": state["cycles_done"],
        "started_at": state["started_at"], "next_full_at": state["next_full_at"],
        "alerts": list(state["alerts"]),
    }


def _alert(profile: str, msg: str):
    with _runners_lock:
        r = _runners.get(profile)
        if r:
            r["alerts"].appendleft({"ts": time.time(), "msg": msg})


def _profile_run_loop(profile: str, trade: bool, interval_min: int, strategy: str,
                      store_path: Path, lock, stop: threading.Event, q: Queue):
    """프로필 하나를 담당하는 자동매매 스레드. 실시간 웹소켓(PriceStream) 틱으로
    손절/익절과 감시 레벨 도달을 즉시 처리하고, 설정 주기(interval_min)마다 전체
    사이클(스크리너+분석+주문)을 돈다. 틱이 끊겨도 방치되지 않도록 60초마다 REST로
    손절/익절 안전망을 돌린다."""
    from .price_stream import get_stream
    from ..orchestrator import Orchestrator

    cfg2 = copy.deepcopy(cfg)
    cfg2["ai"]["strategy"] = strategy
    orch = Orchestrator(cfg2, trade=trade, store_path=store_path)
    stream = get_stream()
    interval = interval_min * 60

    def _mark_cycle_done(now: float):
        with _runners_lock:
            r = _runners.get(profile)
            if r:
                r["cycles_done"] += 1
                r["last_full_at"] = now
                r["next_full_at"] = now + interval

    try:
        try:
            orch.run_cycle()
        except Exception:
            log.exception("[%s] 자동매매 초기 사이클 실패", profile)
        _mark_cycle_done(time.time())
        stream.subscribe(profile, orch.watch_symbols(), q)

        last_safety_check = time.time()
        while not stop.is_set():
            with _runners_lock:
                r = _runners.get(profile)
                next_full_at = r["next_full_at"] if r else time.time() + interval
            timeout = max(1.0, min(60.0, next_full_at - time.time()))
            try:
                event = q.get(timeout=timeout)
            except Empty:
                event = None

            if stop.is_set():
                break

            if event is not None and event[0] == "tick":
                _, symbol, price, _ts = event
                try:
                    closed = orch.check_exits_for(symbol, price)
                    for o in closed:
                        _alert(profile, f"청산: {o['symbol']} {o['side']} ({o['close_reason']})")
                    reanalyzed = orch.maybe_reanalyze(symbol, price)
                    if reanalyzed:
                        _alert(profile, f"감시 레벨 도달 → 재분석: {symbol} @{price:.8g}")
                    if closed or reanalyzed:
                        stream.update_symbols(profile, orch.watch_symbols())
                except Exception:
                    log.exception("[%s] %s 틱 처리 실패", profile, symbol)

            now = time.time()
            if now >= next_full_at:
                try:
                    orch.run_cycle()
                except Exception:
                    log.exception("[%s] 자동매매 사이클 실패 — 다음 주기에 재시도", profile)
                _mark_cycle_done(now)
                stream.update_symbols(profile, orch.watch_symbols())
            elif now - last_safety_check >= 60:
                try:
                    orch.check_exits()
                except Exception:
                    log.exception("[%s] 안전망 손절/익절 확인 실패", profile)
                last_safety_check = now
    finally:
        stream.unsubscribe(profile)
        lock.release()
        with _runners_lock:
            _runners.pop(profile, None)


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
    """대시보드에서 수동으로 AI 분석 실행 (ANTHROPIC_API_KEY 필요). 활성 프로필의 전략을 사용한다."""
    from ..analysis.ai_analyst import AIAnalyst, htf_context
    tf = timeframe or cfg["timeframe"]
    df = exchange.ohlcv(symbol, tf, cfg["candles_limit"])
    reg = profile_registry()
    cfg2 = copy.deepcopy(cfg)
    cfg2["ai"]["strategy"] = reg.strategy_for(reg.active())
    try:
        analyst = AIAnalyst(cfg2)
        htf = htf_context(exchange, symbol, tf, cfg2)
        result = analyst.analyze(symbol, tf, df, htf)
    except Exception as e:
        raise HTTPException(500, f"AI 분석 실패: {e}")
    s = store()
    s.save_analysis(symbol, tf, analyst.model,
                    [d.model_dump() for d in result.drawings],
                    result.trade_plan.model_dump(),
                    price_at_analysis=float(df["close"].iloc[-1]),
                    prompt_version=analyst.prompt_version,
                    watch_levels=[w.model_dump() for w in result.watch_levels])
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
    """설정 UI가 편집 가능한 값들 (리스크 한도, 스크리너 조건/프리셋, 기본 전략, 실행 주기).

    ai.strategy는 프로필별 전략의 기본값(fallback)일 뿐 — 실제 전략은 프로필마다 다르게
    설정된다(profiles.json, ProfileRegistry.strategy_for 참고).
    """
    return {
        "risk": {k: cfg["risk"][k] for k in _EDITABLE_RISK_KEYS if k in cfg["risk"]},
        "screener": {k: cfg["screener"][k] for k in _EDITABLE_SCREENER_KEYS if k in cfg["screener"]},
        "presets": cfg["screener"]["presets"],
        "ai": {k: cfg["ai"][k] for k in _EDITABLE_AI_KEYS if k in cfg["ai"]},
        "orchestrator": {k: cfg["orchestrator"][k] for k in _EDITABLE_ORCH_KEYS if k in cfg["orchestrator"]},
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
    if body.ai:
        from ..analysis.strategies import STRATEGIES
        if "strategy" in body.ai and body.ai["strategy"] not in STRATEGIES:
            raise HTTPException(400, f"알 수 없는 매매 전략: {body.ai['strategy']}")
        for k, v in body.ai.items():
            if k in _EDITABLE_AI_KEYS:
                cfg["ai"][k] = v
    if body.orchestrator:
        for k, v in body.orchestrator.items():
            if k in _EDITABLE_ORCH_KEYS:
                cfg["orchestrator"][k] = v
    save_config(cfg)
    return get_config_full()


@app.get("/api/strategies")
def list_strategies():
    """사용 가능한 매매 전략 목록 (대시보드 select용)."""
    from ..analysis.strategies import STRATEGIES
    return {
        "strategies": [{"name": k, "label": v["label"]} for k, v in STRATEGIES.items()],
        "active": cfg["ai"].get("strategy", "default"),
    }


@app.get("/api/profiles")
def list_profiles():
    """모의투자 버전(프로필) 목록. 각 프로필은 독립된 잔고/주문/DB/전략을 가진다."""
    return profile_registry().list()


@app.post("/api/profiles")
def create_profile(body: ProfileCreate):
    """새 모의투자 버전 생성 — 지정한 초기자본·전략으로 즉시 시딩됨."""
    if body.initial_balance <= 0:
        raise HTTPException(400, "초기 자본은 0보다 커야 합니다")
    from ..analysis.strategies import STRATEGIES
    if body.strategy not in STRATEGIES:
        raise HTTPException(400, f"알 수 없는 매매 전략: {body.strategy}")
    name = profile_registry().create(body.label, body.initial_balance, body.strategy)
    return {"name": name}


@app.put("/api/profiles/active")
def set_active_profile(body: ProfileActivate):
    """활성 프로필 전환 — 이후 포트폴리오/주문/수동 분석이 이 프로필을 대상으로 함."""
    try:
        profile_registry().set_active(body.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"active": body.name}


@app.put("/api/profiles/{name}/strategy")
def update_profile_strategy(name: str, body: ProfileStrategyUpdate):
    """프로필의 매매 전략 변경 (실행 중인 러너는 재시작해야 반영됨)."""
    from ..analysis.strategies import STRATEGIES
    if body.strategy not in STRATEGIES:
        raise HTTPException(400, f"알 수 없는 매매 전략: {body.strategy}")
    try:
        profile_registry().set_strategy(name, body.strategy)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"name": name, "strategy": body.strategy}


@app.get("/api/profiles/compare")
def compare_profiles():
    """프로필별 수익률 비교 — 전략을 다르게 설정한 프로필들을 동시에 돌려볼 때 사용."""
    reg = profile_registry()
    with _runners_lock:
        running_profiles = set(_runners.keys())
    out = []
    for p in reg.list():
        try:
            s = Store(reg.db_path_for(p["name"]))
            broker = PaperBroker(cfg, s)
            pf = broker.portfolio(_prices_for_open_orders(s))
        except Exception:
            log.exception("프로필 %s 비교 계산 실패", p["name"])
            continue
        initial = p["initial_balance"]
        equity = pf["equity"]
        return_pct = ((equity - initial) / initial * 100) if initial else 0.0
        out.append({
            "name": p["name"], "label": p["label"], "strategy": p.get("strategy", "default"),
            "initial_balance": initial, "equity": equity, "return_pct": return_pct,
            "running": p["name"] in running_profiles,
        })
    out.sort(key=lambda r: r["return_pct"], reverse=True)
    return out


@app.delete("/api/profiles/{name}")
def delete_profile(name: str):
    try:
        profile_registry().delete(name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"deleted": name}


@app.post("/api/orchestrator/start")
def orchestrator_start(body: RunControl):
    """자동매매 시작 — 프로필 하나를 독립적으로 돌린다. 여러 프로필을 동시에 시작할 수 있어
    같은 시장에서 서로 다른 전략(프로필별 고정)의 수익률을 비교할 수 있다.

    설정 주기(기본 60분)마다 전체 사이클(스크리너+분석+주문)을 돌고, 그 사이에는 실시간
    웹소켓으로 손절/익절과 감시 레벨 도달을 즉시 처리한다."""
    from ..orchestrator import PidLock
    profile = body.profile or profile_registry().active()
    with _runners_lock:
        if profile in _runners:
            raise HTTPException(409, f"이 프로필({profile})은 이미 실행 중입니다")
    lock = PidLock(f"orchestrator_{profile}")
    if not lock.acquire():
        raise HTTPException(
            409, f"이 프로필({profile})을 이미 실행 중인 다른 오케스트레이터 프로세스가 있습니다")
    reg = profile_registry()
    try:
        strategy = reg.strategy_for(profile)
        store_path = reg.db_path_for(profile)
    except KeyError as e:
        lock.release()
        raise HTTPException(404, str(e))
    label = next((p["label"] for p in reg.list() if p["name"] == profile), profile)
    interval_min = body.interval_minutes or cfg["orchestrator"]["interval_minutes"]

    stop = threading.Event()
    q: Queue = Queue()
    state = {
        "profile": profile, "label": label, "strategy": strategy, "running": True,
        "trade": body.trade, "interval_minutes": interval_min,
        "cycles_done": 0, "started_at": time.time(), "last_full_at": None, "next_full_at": None,
        "alerts": deque(maxlen=20), "queue": q, "stop": stop, "lock": lock,
    }
    with _runners_lock:
        _runners[profile] = state
    threading.Thread(target=_profile_run_loop,
                     args=(profile, body.trade, interval_min, strategy, store_path, lock, stop, q),
                     daemon=True).start()
    return _runner_public(state)


@app.post("/api/orchestrator/stop")
def orchestrator_stop(profile: str | None = None):
    profile = profile or profile_registry().active()
    with _runners_lock:
        state = _runners.get(profile)
        if not state:
            raise HTTPException(409, f"{profile} 실행 중이 아닙니다")
    state["stop"].set()
    try:
        # 큐에서 대기 중인 루프를 즉시 깨움 — 안 하면 최대 60초(틱 대기 타임아웃) 지연될 수 있음
        state["queue"].put_nowait(("__stop__",))
    except Exception:
        pass
    return {"stopping": True, "profile": profile}


@app.get("/api/orchestrator/status")
def orchestrator_status():
    with _runners_lock:
        runners = [_runner_public(s) for s in _runners.values()]
    return {"runners": runners, "log": list(_log_buffer)[-50:]}


@app.get("/api/portfolio")
def portfolio():
    s = store()
    broker = PaperBroker(cfg, s)
    pf = broker.portfolio(_prices_for_open_orders(s))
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
