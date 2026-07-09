"""오케스트레이터 — 전체 파이프라인을 주기 실행한다.

사이클: 손절/익절 감시 → 스크리닝 → AI 분석(작도+계획) → 리스크 검증 → 모의 주문
모든 결정과 근거는 SQLite에 기록되어 대시보드에서 확인 가능.

--watch-only 모드(짧은 주기, CLI 단독 실행)는 손절/익절 감시에 더해, 직전 관망(hold) 분석이
남긴 감시 레벨에 가격이 도달했는지도 폴링으로 확인해 도달한 종목만 스크리너 없이 즉시
재분석한다(watch_cycle/check_watch_levels 참고).

대시보드의 프로필별 자동매매는 REST 폴링 대신 실시간 웹소켓(PriceStream, src/server/price_stream.py)
틱 이벤트로 같은 일을 한다 — check_exits_for/maybe_reanalyze/watch_symbols 참고. 두 경로 모두
전체 사이클(스크리너+분석+주문)을 기다리지 않고도 비용을 늘리지 않으면서 반응성을 확보한다.

실행:
  python -m src.orchestrator --once        # 1사이클만 (드라이런 확인용)
  python -m src.orchestrator               # config 주기로 무한 루프
  python -m src.orchestrator --once --no-trade  # 주문 없이 분석까지만
  python -m src.orchestrator --profile <이름>   # 특정 모의투자 프로필로 실행(활성 전환됨)

대시보드(웹)에서도 자동매매 시작/정지가 가능하다 — 대시보드 서버가 떠 있는 동안
백그라운드로 이 오케스트레이터와 동일한 사이클을 반복 실행한다(src/server/app.py 참고).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from .analysis.ai_analyst import AIAnalyst, htf_context
from .analysis.evaluator import evaluate_multi_window, evaluate_pending
from .config import db_path, load_config
from .data.exchange import Exchange
from .data.store import Store
from .logging_setup import setup_logging
from .notify import Notifier
from .screener.screener import Screener
from .trading.paper_broker import PaperBroker
from .trading.risk import RiskValidator

log = logging.getLogger("orchestrator")


def _pid_alive(pid: int) -> bool:
    """PID가 살아있는 프로세스인지 확인. Windows에서는 os.kill(pid, 0)이 실제로
    TerminateProcess를 호출해버리므로(시그널 0도 종료 취급) 절대 쓰지 않는다."""
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 존재하지만 시그널 권한 없음 → 살아있는 것으로 간주
    return True


class PidLock:
    """PID 파일 기반 중복 실행 방지 락. 같은 모드(사이클/감시전용)의 프로세스가 이미
    떠 있으면 획득 실패 — 실수로 2개 띄워 중복 주문 나가는 것을 막는다."""

    def __init__(self, name: str):
        self.path = db_path().parent / f"{name}.lock"

    def acquire(self) -> bool:
        if self.path.exists():
            try:
                pid = int(self.path.read_text().strip())
            except ValueError:
                pid = None
            if pid and _pid_alive(pid):
                return False
        self.path.write_text(str(os.getpid()))
        return True

    def release(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def _triggered_watch_targets(candidates: list[dict], now: int, touch_pct: float,
                             cooldown_sec: float, price_fn) -> list[dict]:
    """감시 레벨 후보 중, 쿨다운을 지났고 현재가가 어떤 레벨에 touch_pct 이내로 근접한
    것만 골라 반환한다. 순수 함수 — price_fn만 주입하면 실거래소/AI 없이 테스트 가능.

    candidates: [{"symbol", "created_at", "watch_levels": [{"price", "note"}, ...]}, ...]
    반환: [{"symbol", "price", "level": {...}}, ...] (종목당 최초로 매칭된 레벨 하나만)
    """
    triggered = []
    for c in candidates:
        if now - c["created_at"] < cooldown_sec:
            continue
        try:
            price = price_fn(c["symbol"])
        except Exception:
            continue
        for lv in c["watch_levels"]:
            if lv["price"] and abs(price - lv["price"]) / lv["price"] <= touch_pct:
                triggered.append({"symbol": c["symbol"], "price": price, "level": lv})
                break
    return triggered


class Orchestrator:
    def __init__(self, cfg: dict, *, trade: bool = True, screener_preset: str | None = None,
                 store_path: Path | None = None):
        """store_path를 주면 그 DB에 바인딩된다(활성 프로필과 무관) — 프로필별 동시 실행용."""
        self.cfg = cfg
        self.trade = trade
        self.screener_preset = screener_preset
        self.x = Exchange(cfg["exchange"])
        self.store = Store(store_path or db_path())
        self.screener = Screener(cfg, self.x)
        self.analyst = AIAnalyst(cfg)
        self.broker = PaperBroker(cfg, self.store)
        self.risk = RiskValidator(cfg)
        self.notifier = Notifier()
        if self.notifier.enabled:
            log.info("텔레그램 알림 활성화")

    def _open_prices(self) -> dict[str, float]:
        return {o["symbol"]: self.x.last_price(o["symbol"])
                for o in self.store.open_orders()}

    def check_exits(self) -> list[dict]:
        """손절/익절 감시 + 알림. --watch-only 모드에서 단독 사용."""
        closed = self.broker.check_exits(self._open_prices())
        for o in closed:
            log.info("청산: %s %s (%s)", o["symbol"], o["side"], o["close_reason"])
            self.notifier.send(f"🔔 청산: {o['symbol']} {o['side']} — {o['close_reason']}")
        return closed

    def check_watch_levels(self) -> list[str]:
        """관망(hold) 분석이 남긴 감시 레벨에 가격이 도달했는지 확인하고, 도달한 종목만
        스크리너를 거치지 않고 즉시 재분석한다(_process 재사용). 사이클 전체를 기다리지 않고
        --watch-only의 짧은 주기로 함께 돌아 반응성을 확보한다."""
        ai_cfg = self.cfg["ai"]
        if not ai_cfg.get("watch_levels_enabled", True):
            return []
        touch_pct = ai_cfg.get("watch_level_touch_pct", 0.3) / 100
        cooldown_sec = ai_cfg.get("watch_level_cooldown_minutes", 15) * 60

        candidates = [
            a for a in self.store.latest_analyses_per_symbol()
            if a["trade_plan"].get("action") == "hold" and a["watch_levels"]
        ]
        triggered = _triggered_watch_targets(
            candidates, int(time.time()), touch_pct, cooldown_sec, self.x.last_price)

        reanalyzed = []
        for t in triggered:
            log.info("감시 레벨 도달: %s @%.8g (레벨 %.8g, %s) — 재분석",
                     t["symbol"], t["price"], t["level"]["price"], t["level"].get("note", ""))
            try:
                self._process(t["symbol"])
                reanalyzed.append(t["symbol"])
            except Exception as e:
                log.warning("%s 감시 레벨 재분석 실패: %s", t["symbol"], e)
        return reanalyzed

    def watch_cycle(self):
        """--watch-only 모드의 짧은 주기 작업 묶음: 손절/익절 감시 + 감시 레벨 재분석."""
        closed = self.check_exits()
        reanalyzed = self.check_watch_levels()
        return closed, reanalyzed

    # ── 실시간(웹소켓) 이벤트 처리 — 대시보드 다중 러너 전용 ─────
    def check_exits_for(self, symbol: str, price: float) -> list[dict]:
        """단일 심볼의 손절/익절만 즉시 확인 (웹소켓 틱 이벤트에서 호출)."""
        closed = self.broker.check_exits({symbol: price})
        for o in closed:
            log.info("청산: %s %s (%s)", o["symbol"], o["side"], o["close_reason"])
            self.notifier.send(f"🔔 청산: {o['symbol']} {o['side']} — {o['close_reason']}")
        return closed

    def maybe_reanalyze(self, symbol: str, price: float) -> bool:
        """직전 관망(hold) 분석의 감시 레벨에 price가 도달했는지(쿨다운 통과 포함) 확인하고,
        도달했으면 즉시 재분석한다. 웹소켓 틱 이벤트에서 호출 — 폴링 없이 실시간 반응."""
        ai_cfg = self.cfg["ai"]
        if not ai_cfg.get("watch_levels_enabled", True):
            return False
        touch_pct = ai_cfg.get("watch_level_touch_pct", 0.3) / 100
        cooldown_sec = ai_cfg.get("watch_level_cooldown_minutes", 15) * 60

        a = self.store.latest_analysis(symbol, self.cfg["timeframe"])
        if not a or a["trade_plan"].get("action") != "hold" or not a["watch_levels"]:
            return False
        candidate = {"symbol": symbol, "created_at": a["created_at"], "watch_levels": a["watch_levels"]}
        triggered = _triggered_watch_targets(
            [candidate], int(time.time()), touch_pct, cooldown_sec, lambda s: price)
        if not triggered:
            return False
        t = triggered[0]
        log.info("감시 레벨 도달(실시간): %s @%.8g (레벨 %.8g, %s) — 재분석",
                 symbol, price, t["level"]["price"], t["level"].get("note", ""))
        try:
            self._process(symbol)
            return True
        except Exception as e:
            log.warning("%s 감시 레벨 재분석 실패: %s", symbol, e)
            return False

    def watch_symbols(self) -> set[str]:
        """웹소켓 구독 대상 종목 = 보유 포지션 ∪ 관망(hold) 감시 레벨이 있는 종목."""
        open_syms = {o["symbol"] for o in self.store.open_orders()}
        hold_syms = {a["symbol"] for a in self.store.latest_analyses_per_symbol()
                     if a["trade_plan"].get("action") == "hold" and a["watch_levels"]}
        return open_syms | hold_syms

    def run_cycle(self):
        # 0) 지난 분석들의 실제 성과 채점
        try:
            n = evaluate_pending(self.cfg, self.store, self.x)
            if n:
                log.info("성과 채점: %d건", n)
            n2 = evaluate_multi_window(self.cfg, self.store, self.x)
            if n2:
                log.info("다중 채점창 평가: %d건", n2)
        except Exception:
            log.exception("성과 채점 실패 (계속 진행)")

        # 1) 보유 포지션 손절/익절 감시
        self.check_exits()

        # 2) 스크리닝
        candidates = self.screener.run(self.screener_preset)
        log.info("스크리너 통과: %s", [c.symbol for c in candidates])

        # 3) 후보별 AI 분석 → 리스크 검증 → 주문
        for cand in candidates:
            try:
                self._process(cand.symbol)
            except Exception as e:
                log.warning("%s 처리 실패: %s", cand.symbol, e)

        # 4) 에쿼티 기록
        pf = self.broker.portfolio(self._open_prices())
        self.store.record_equity(pf["balance"], pf["equity"])
        log.info("잔고 %.2f / 총자산 %.2f / 포지션 %d개",
                 pf["balance"], pf["equity"], len(pf["positions"]))

    def _process(self, symbol: str):
        tf = self.cfg["timeframe"]
        df = self.x.ohlcv(symbol, tf, self.cfg["candles_limit"])
        htf = htf_context(self.x, symbol, tf, self.cfg)
        analysis = self.analyst.analyze(symbol, tf, df, htf)
        aid = self.store.save_analysis(
            symbol, self.cfg["timeframe"], self.analyst.model,
            [d.model_dump() for d in analysis.drawings],
            analysis.trade_plan.model_dump(),
            price_at_analysis=float(df["close"].iloc[-1]),
            prompt_version=self.analyst.prompt_version,
            watch_levels=[w.model_dump() for w in analysis.watch_levels],
        )
        plan = analysis.trade_plan
        log.info("%s AI: %s (확신도 %.2f) — %s", symbol, plan.action, plan.confidence,
                 plan.rationale[:80])

        if not self.trade:
            return

        pf = self.broker.portfolio(self._open_prices())
        existing = sum(p["value"] for p in pf["positions"] if p["symbol"] == symbol)
        decision = self.risk.validate(
            plan, equity=pf["equity"], open_positions=len(pf["positions"]),
            position_value=pf["position_value"], daily_pnl=pf["daily_pnl"],
            existing_position_value=existing,
        )
        if not decision.approved:
            self.store.set_analysis_status(aid, "rejected", decision.reason)
            log.info("  → 거부: %s", decision.reason)
            return

        price = self.x.last_price(symbol)
        side = plan.action
        order_fn = self.broker.buy if side == "buy" else self.broker.sell
        oid = order_fn(symbol, decision.qty, price, plan.stop_loss, plan.take_profit,
                       analysis_id=aid)
        self.store.set_analysis_status(aid, "approved", decision.reason)
        log.info("  → 주문 체결 #%d: %s %s x%s @%s", oid, side, symbol, decision.qty, price)
        self.notifier.send(
            f"📈 모의 주문: {side} {symbol} x{decision.qty} @{price}\n"
            f"손절 {plan.stop_loss} / 목표 {plan.take_profit} (R:R {decision.risk_reward:.2f})\n"
            f"근거: {plan.rationale[:150]}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true", help="1사이클만 실행")
    p.add_argument("--no-trade", action="store_true", help="주문 없이 분석까지만")
    p.add_argument("--watch-only", action="store_true",
                   help="손절/익절 감시만 짧은 주기로 실행 (분석·주문 없음)")
    p.add_argument("--preset", default=None, help="스크리너 프리셋 이름 (기본: config의 active_preset)")
    p.add_argument("--profile", default=None,
                   help="실행할 모의투자 프로필 이름 (기본: 대시보드에서 선택된 활성 프로필). "
                        "지정하면 그 프로필이 활성으로 전환된다.")
    args = p.parse_args()

    setup_logging("orchestrator_watch" if args.watch_only else "orchestrator")

    cfg = load_config()
    from .config import profile_registry
    reg = profile_registry()
    if args.profile:
        reg.set_active(args.profile)
    profile = reg.active()

    orch = Orchestrator(cfg, trade=not args.no_trade, screener_preset=args.preset)

    lock_name = f"orchestrator_watch_{profile}" if args.watch_only else f"orchestrator_{profile}"
    lock = PidLock(lock_name)
    if not lock.acquire():
        log.error("이미 실행 중인 프로세스가 있습니다 (락 파일: %s) — 중복 실행 방지를 위해 종료",
                  lock.path)
        sys.exit(1)

    try:
        if args.watch_only:
            interval = cfg["orchestrator"]["exit_check_minutes"] * 60
            log.info("감시 전용 모드 — %d분마다 손절/익절 + 감시 레벨 확인", interval // 60)
            while True:
                try:
                    orch.watch_cycle()
                except KeyboardInterrupt:
                    raise
                except Exception:
                    log.exception("감시 실패 — 다음 주기에 재시도")
                if args.once:
                    break
                time.sleep(interval)
            return

        interval = cfg["orchestrator"]["interval_minutes"] * 60
        while True:
            try:
                orch.run_cycle()
            except KeyboardInterrupt:
                raise
            except Exception:
                log.exception("사이클 실패 — 다음 주기에 재시도")
            if args.once:
                break
            log.info("다음 사이클까지 %d분 대기", interval // 60)
            time.sleep(interval)
    finally:
        lock.release()


if __name__ == "__main__":
    main()
