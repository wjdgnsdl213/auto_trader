"""ccxt.pro 웹소켓 기반 실시간 시세 스트림 — 여러 프로필 러너가 공유하는 싱글턴.

각 프로필 러너는 자신이 관심 있는 종목 집합(보유 포지션 ∪ 관망 감시 레벨)을 등록하고,
가격 틱이 도착하면 자신의 큐로 ("tick", symbol, price) 이벤트를 받는다. 이 클래스는
감지·디스패치만 하고 DB/AI는 절대 건드리지 않는다 — SQLite 커넥션은 스레드 간 공유하지
않는다는 기존 원칙(src/server/app.py의 store() 참고)을 깨지 않기 위함이다.

REST 폴링(--watch-only의 check_watch_levels)과 달리, 대시보드 다중 러너는 이 스트림의
틱 이벤트로 손절/익절과 감시 레벨 도달을 실시간으로 감지한다(오케스트레이터의
check_exits_for/maybe_reanalyze 참고).
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from queue import Queue
from typing import Callable

log = logging.getLogger("price_stream")


class PriceStream:
    def __init__(self, exchange_id: str = "binance",
                 exchange_factory: Callable[[], object] | None = None,
                 reconnect_base_delay: float = 2.0, watch_timeout: float = 15.0):
        self.exchange_id = exchange_id
        self._exchange_factory = exchange_factory or self._default_exchange_factory
        self.reconnect_base_delay = reconnect_base_delay
        self.watch_timeout = watch_timeout

        self._lock = threading.Lock()
        self._subs: dict[str, set[str]] = {}    # profile -> symbols
        self._queues: dict[str, Queue] = {}      # profile -> queue
        self._latest: dict[str, float] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _default_exchange_factory(self):
        import ccxt.pro as ccxtpro
        return getattr(ccxtpro, self.exchange_id)({"enableRateLimit": True})

    # ── 공개 API (임의 스레드에서 호출 가능) ─────────────────────
    def subscribe(self, profile: str, symbols: set[str], queue: Queue):
        with self._lock:
            self._subs[profile] = set(symbols)
            self._queues[profile] = queue
        self._ensure_running()

    def update_symbols(self, profile: str, symbols: set[str]):
        with self._lock:
            if profile not in self._subs:
                return
            self._subs[profile] = set(symbols)

    def unsubscribe(self, profile: str):
        with self._lock:
            self._subs.pop(profile, None)
            self._queues.pop(profile, None)

    def get_price(self, symbol: str) -> float | None:
        with self._lock:
            return self._latest.get(symbol)

    def stop(self):
        """전체 스트림 종료 (테스트/앱 셧다운용)."""
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)

    def _all_symbols(self) -> set[str]:
        with self._lock:
            out: set[str] = set()
            for syms in self._subs.values():
                out |= syms
            return out

    def _targets_for(self, symbol: str) -> list[Queue]:
        with self._lock:
            return [self._queues[p] for p, syms in self._subs.items()
                    if symbol in syms and p in self._queues]

    # ── 내부: 전용 스레드 + asyncio 루프 ─────────────────────────
    def _ensure_running(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="price-stream")
            self._thread.start()

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception:
            log.exception("price stream 루프 비정상 종료")
        finally:
            loop.close()

    async def _main(self):
        ex = self._exchange_factory()
        delay = self.reconnect_base_delay
        try:
            while not self._stop.is_set():
                symbols = list(self._all_symbols())
                if not symbols:
                    await asyncio.sleep(1)
                    continue
                try:
                    tickers = await asyncio.wait_for(ex.watch_tickers(symbols), timeout=self.watch_timeout)
                    delay = self.reconnect_base_delay
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    log.warning("웹소켓 오류(%s) — %.1fs 후 재연결", e, delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60)
                    continue
                self._dispatch(tickers)
        finally:
            close = getattr(ex, "close", None)
            if close:
                try:
                    await close()
                except Exception:
                    pass

    def _dispatch(self, tickers: dict):
        now = time.time()
        for symbol, t in tickers.items():
            price = t.get("last")
            if price is None:
                continue
            with self._lock:
                self._latest[symbol] = price
            for q in self._targets_for(symbol):
                try:
                    q.put_nowait(("tick", symbol, price, now))
                except Exception:
                    pass


_stream: PriceStream | None = None
_stream_lock = threading.Lock()


def get_stream() -> PriceStream:
    """프로세스 전역 공유 PriceStream (lazy 생성)."""
    global _stream
    with _stream_lock:
        if _stream is None:
            _stream = PriceStream()
        return _stream
