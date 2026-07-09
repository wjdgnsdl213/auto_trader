"""PriceStream(실시간 웹소켓 시세) 검증 — 가짜 async watch_tickers를 주입해 실제
네트워크/ccxt.pro 없이 구독·틱 디스패치·재구독·해지 로직만 확인한다."""
import asyncio
import time
from queue import Empty, Queue

import pytest

from src.server.price_stream import PriceStream


class FakeAsyncExchange:
    """watch_tickers 호출마다 미리 준비된 틱을 순서대로 돌려주는 가짜 거래소.

    각 호출은 asyncio.Event로 깨어날 때까지 대기하다가, 테스트 코드가 push_ticks()로
    다음 틱을 큐에 넣고 이벤트를 set()하면 반환한다 — 실제 웹소켓의 "다음 업데이트까지
    대기" 동작을 흉내낸다.
    """

    def __init__(self):
        self._pending: list[dict] = []
        self._wake = asyncio.Event()
        self.watch_calls: list[list[str]] = []
        self.closed = False

    async def watch_tickers(self, symbols):
        self.watch_calls.append(list(symbols))
        while not self._pending:
            await self._wake.wait()
            self._wake.clear()
        return self._pending.pop(0)

    def push_ticks(self, tickers: dict):
        """테스트 스레드에서 호출 — 다음 watch_tickers() 응답으로 tickers를 밀어넣는다."""
        self._pending.append(tickers)
        self._wake.set()

    async def close(self):
        self.closed = True


@pytest.fixture
def fake_exchange():
    return FakeAsyncExchange()


@pytest.fixture
def stream(fake_exchange):
    # watch_timeout을 짧게 둬야 마지막 대기 중인 watch_tickers 호출이 빨리 취소되어
    # 테스트 종료(stream.stop()) 시 스레드가 곧바로 정리된다.
    s = PriceStream(exchange_factory=lambda: fake_exchange, watch_timeout=0.3)
    yield s
    s.stop()


def _wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_subscribe_receives_tick_via_queue(stream, fake_exchange):
    q: Queue = Queue()
    stream.subscribe("profile1", {"BTC/USDT"}, q)
    assert _wait_for(lambda: fake_exchange.watch_calls)
    fake_exchange.push_ticks({"BTC/USDT": {"last": 61000.0}})

    kind, symbol, price, _ts = q.get(timeout=2.0)
    assert kind == "tick"
    assert symbol == "BTC/USDT"
    assert price == 61000.0
    assert stream.get_price("BTC/USDT") == 61000.0


def test_tick_only_dispatched_to_subscribed_profiles(stream, fake_exchange):
    q1: Queue = Queue()
    q2: Queue = Queue()
    stream.subscribe("p1", {"BTC/USDT"}, q1)
    stream.subscribe("p2", {"ETH/USDT"}, q2)
    assert _wait_for(lambda: fake_exchange.watch_calls)
    fake_exchange.push_ticks({"BTC/USDT": {"last": 100.0}, "ETH/USDT": {"last": 200.0}})

    ev1 = q1.get(timeout=2.0)
    assert ev1[1] == "BTC/USDT"
    with pytest.raises(Empty):
        q1.get(timeout=0.3)  # BTC 구독자에겐 ETH 틱이 오면 안 됨

    ev2 = q2.get(timeout=2.0)
    assert ev2[1] == "ETH/USDT"


def test_unsubscribe_stops_dispatch(stream, fake_exchange):
    q: Queue = Queue()
    stream.subscribe("p1", {"BTC/USDT"}, q)
    assert _wait_for(lambda: fake_exchange.watch_calls)
    stream.unsubscribe("p1")

    fake_exchange.push_ticks({"BTC/USDT": {"last": 999.0}})
    with pytest.raises(Empty):
        q.get(timeout=0.5)


def test_update_symbols_changes_subscription_set(stream):
    """비동기 루프 타이밍에 의존하지 않는 순수 상태 검증 — 다음 watch_tickers 호출은
    (타이밍 상관없이) 결국 이 갱신된 집합을 사용하게 된다."""
    q: Queue = Queue()
    stream.subscribe("p1", {"BTC/USDT"}, q)
    assert stream._all_symbols() == {"BTC/USDT"}
    stream.update_symbols("p1", {"ETH/USDT", "SOL/USDT"})
    assert stream._all_symbols() == {"ETH/USDT", "SOL/USDT"}


def test_update_symbols_ignored_for_unknown_profile(stream):
    stream.update_symbols("no-such-profile", {"BTC/USDT"})
    assert stream._all_symbols() == set()


def test_update_symbols_reflected_in_subsequent_watch_call(stream, fake_exchange):
    q: Queue = Queue()
    stream.subscribe("p1", {"BTC/USDT"}, q)
    assert _wait_for(lambda: fake_exchange.watch_calls)
    stream.update_symbols("p1", {"ETH/USDT"})
    # 짧은 watch_timeout 덕분에 진행 중이던 호출이 취소·재시도되며 갱신된 구독을 반영한다
    assert _wait_for(lambda: fake_exchange.watch_calls and fake_exchange.watch_calls[-1] == ["ETH/USDT"], timeout=3.0)


def test_get_price_returns_none_for_unknown_symbol(stream):
    assert stream.get_price("UNKNOWN/USDT") is None


def test_ticker_without_last_price_is_ignored(stream, fake_exchange):
    q: Queue = Queue()
    stream.subscribe("p1", {"BTC/USDT"}, q)
    assert _wait_for(lambda: fake_exchange.watch_calls)
    fake_exchange.push_ticks({"BTC/USDT": {"last": None}})
    with pytest.raises(Empty):
        q.get(timeout=0.5)
    assert stream.get_price("BTC/USDT") is None
