import pytest

from src.analysis.ai_analyst import TradePlan
from src.trading.risk import RiskValidator


def plan(**kw):
    base = dict(action="buy", entry=100.0, stop_loss=95.0, take_profit=110.0,
                confidence=0.7, rationale="test")
    base.update(kw)
    return TradePlan(**base)


@pytest.fixture
def risk(cfg):
    return RiskValidator(cfg)


def base_kwargs():
    return dict(equity=10000, open_positions=0, position_value=0, daily_pnl=0)


def test_approves_good_plan(risk):
    d = risk.validate(plan(), **base_kwargs())
    assert d.approved
    assert d.risk_reward == pytest.approx(2.0)
    # 1% 리스크(100) / 단위 리스크(5) = 20개, 상한(20% 배분=2000/100=20)과 동일
    assert d.qty == pytest.approx(20.0)


def test_rejects_hold(risk):
    assert not risk.validate(plan(action="hold", entry=None, stop_loss=None,
                                  take_profit=None), **base_kwargs()).approved


def test_rejects_low_confidence(risk):
    assert not risk.validate(plan(confidence=0.3), **base_kwargs()).approved


def test_rejects_bad_rr(risk):
    # R:R = 0.5 < 1.5
    d = risk.validate(plan(take_profit=102.5), **base_kwargs())
    assert not d.approved and "R:R" in d.reason


def test_rejects_max_positions(risk, cfg):
    kw = base_kwargs() | {"open_positions": cfg["risk"]["max_open_positions"]}
    assert not risk.validate(plan(), **kw).approved


def test_rejects_daily_loss_limit(risk):
    kw = base_kwargs() | {"daily_pnl": -600}  # 6% > 5% 한도
    d = risk.validate(plan(), **kw)
    assert not d.approved and "일일 손실" in d.reason


def test_position_cap_reduces_qty(risk):
    kw = base_kwargs() | {"existing_position_value": 1500}  # 남은 배분 500
    d = risk.validate(plan(), **kw)
    assert d.approved and d.qty == pytest.approx(5.0)


def test_min_order_value_configurable(cfg):
    """Upbit(KRW) 등 quote 통화가 다른 거래소는 최소주문금액을 config로 올려야 한다."""
    import copy
    c = copy.deepcopy(cfg)
    c["risk"]["min_order_value"] = 5000  # 예: Upbit 최소주문금액(원)
    kw = base_kwargs() | {"existing_position_value": 1500}  # 남은 배분 500 → 5.0개(500원 상당)
    d = RiskValidator(c).validate(plan(), **kw)
    assert not d.approved and "최소치" in d.reason
