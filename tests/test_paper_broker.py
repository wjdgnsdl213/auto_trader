import copy

import pytest

from src.trading.paper_broker import PaperBroker


@pytest.fixture
def broker(cfg, store):
    return PaperBroker(cfg, store)


@pytest.fixture
def trailing_cfg(cfg):
    c = copy.deepcopy(cfg)
    c["paper"]["trailing_pct"] = 2.0
    return c


@pytest.fixture
def partial_tp_cfg(cfg):
    c = copy.deepcopy(cfg)
    c["paper"]["partial_tp_pct"] = 50.0
    return c


def test_initial_balance(broker, cfg):
    assert broker.balance == cfg["paper"]["initial_balance"]


def test_buy_reduces_balance(broker):
    before = broker.balance
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 65000)
    assert broker.balance < before
    assert len(broker.store.open_orders()) == 1


def test_insufficient_balance(broker):
    with pytest.raises(ValueError):
        broker.buy("BTC/USDT", 100, 60000, None, None)


def test_take_profit_exit_profits(broker):
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 65000)
    closed = broker.check_exits({"BTC/USDT": 65100})
    assert len(closed) == 1 and closed[0]["close_reason"] == "take_profit"
    orders = broker.store.recent_orders(1)
    assert orders[0]["status"] == "closed"
    assert orders[0]["pnl"] > 0


def test_stop_loss_exit_loses(broker):
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 65000)
    closed = broker.check_exits({"BTC/USDT": 57900})
    assert closed[0]["close_reason"] == "stop_loss"
    assert broker.store.recent_orders(1)[0]["pnl"] < 0


def test_no_exit_in_range(broker):
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 65000)
    assert broker.check_exits({"BTC/USDT": 61000}) == []


def test_roundtrip_conserves_value_minus_fees(broker, cfg):
    """진입가=청산가면 손실은 수수료+슬리피지뿐이어야 한다."""
    initial = broker.balance
    broker.buy("BTC/USDT", 0.01, 60000, None, None)
    o = broker.store.open_orders()[0]
    broker.close(o, 60000, "manual")
    loss = initial - broker.balance
    assert 0 < loss < 60000 * 0.01 * 0.01  # 1% 미만의 마찰비용


def test_portfolio_shape(broker, cfg):
    broker.buy("ETH/USDT", 0.1, 3000, 2800, 3500)
    pf = broker.portfolio({"ETH/USDT": 3100})
    assert pf["equity"] == pytest.approx(pf["balance"] + pf["position_value"])
    fill = 3000 * (1 + cfg["paper"]["slippage_pct"] / 100)  # 체결가는 슬리피지 반영
    assert pf["positions"][0]["unrealized_pnl"] == pytest.approx((3100 - fill) * 0.1)


def test_trailing_stop_moves_up_with_price(trailing_cfg, store):
    broker = PaperBroker(trailing_cfg, store)
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 100000)  # 넉넉한 TP로 트레일링만 확인
    broker.check_exits({"BTC/USDT": 66000})  # 최고가 갱신 → 손절 = 66000*0.98
    o = broker.store.open_orders()[0]
    assert o["stop_loss"] == pytest.approx(66000 * 0.98)
    assert o["stop_loss"] > 58000  # 원래 손절보다 위로 이동(유리한 방향으로만 이동)


def test_trailing_stop_never_loosens(trailing_cfg, store):
    broker = PaperBroker(trailing_cfg, store)
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 100000)
    broker.check_exits({"BTC/USDT": 66000})
    tightened = broker.store.open_orders()[0]["stop_loss"]
    broker.check_exits({"BTC/USDT": 65000})  # 소폭 되돌림(손절선 위)에는 손절이 그대로 유지
    assert broker.store.open_orders()[0]["stop_loss"] == tightened


def test_trailing_stop_triggers_exit(trailing_cfg, store):
    broker = PaperBroker(trailing_cfg, store)
    broker.buy("BTC/USDT", 0.01, 60000, 58000, 100000)
    broker.check_exits({"BTC/USDT": 66000})  # 손절 66000*0.98 = 64680으로 이동
    closed = broker.check_exits({"BTC/USDT": 64000})  # 이동된 손절 하회 → 청산
    assert len(closed) == 1 and closed[0]["close_reason"] == "stop_loss"
    assert broker.store.recent_orders(1)[0]["pnl"] > 0  # 원래 손절가(58000)보다 훨씬 위에서 청산되어 이익


def test_partial_take_profit_keeps_position_open(partial_tp_cfg, store):
    broker = PaperBroker(partial_tp_cfg, store)
    broker.buy("BTC/USDT", 0.02, 60000, 58000, 65000)
    closed = broker.check_exits({"BTC/USDT": 65100})  # TP 도달 → 절반만 청산
    assert closed == []  # 포지션은 아직 open
    o = broker.store.open_orders()[0]
    assert o["qty"] == pytest.approx(0.01)  # 절반 청산됨
    fill = 60000 * (1 + 0.05 / 100)  # entry는 슬리피지 반영된 체결가
    assert o["stop_loss"] == pytest.approx(fill)  # 손절이 본전(체결가)으로 이동
    assert o["take_profit"] is None  # 잔여분은 목표 없이(트레일링/수동청산까지) 유지


def test_partial_take_profit_credits_balance(partial_tp_cfg, store):
    broker = PaperBroker(partial_tp_cfg, store)
    before = broker.balance
    broker.buy("BTC/USDT", 0.02, 60000, 58000, 65000)
    after_buy = broker.balance
    broker.check_exits({"BTC/USDT": 65100})
    assert broker.balance > after_buy  # 부분 청산 대금이 잔고에 반영됨


def test_partial_take_profit_then_final_close_totals_pnl(partial_tp_cfg, store):
    broker = PaperBroker(partial_tp_cfg, store)
    broker.buy("BTC/USDT", 0.02, 60000, 58000, 65000)
    broker.check_exits({"BTC/USDT": 65100})  # 절반 청산 (이익)
    o = broker.store.open_orders()[0]
    broker.close(o, 60000, "manual")  # 나머지 절반은 본전 청산
    final = broker.store.recent_orders(1)[0]
    assert final["status"] == "closed"
    assert final["pnl"] > 0  # 부분 청산 이익이 누적 반영되어 총 pnl은 양수
