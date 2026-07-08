"""AI 출력 스키마·sanity check 검증 (API 호출 없음)."""
import pytest

from src.analysis.ai_analyst import AIAnalyst, Analysis, Drawing, TradePlan


def make_analysis(**plan_kw):
    plan = dict(action="buy", entry=100.0, stop_loss=95.0, take_profit=110.0,
                confidence=0.7, rationale="지지선 반등")
    plan.update(plan_kw)
    return Analysis(
        market_summary="테스트",
        drawings=[Drawing(type="horizontal_line", label="지지", role="support", price=95.0)],
        trade_plan=TradePlan(**plan),
    )


def test_valid_analysis_passes(ohlcv_df):
    AIAnalyst._sanity_check(make_analysis(), ohlcv_df)


def test_out_of_range_drawing_fails(ohlcv_df):
    a = make_analysis()
    a.drawings[0].price = 99999.0
    with pytest.raises(ValueError, match="범위"):
        AIAnalyst._sanity_check(a, ohlcv_df)


def test_buy_price_order_enforced(ohlcv_df):
    with pytest.raises(ValueError, match="순서"):
        AIAnalyst._sanity_check(make_analysis(stop_loss=105.0), ohlcv_df)


def test_missing_levels_fails(ohlcv_df):
    with pytest.raises(ValueError, match="누락"):
        AIAnalyst._sanity_check(make_analysis(take_profit=None), ohlcv_df)


def test_hold_needs_no_levels(ohlcv_df):
    a = make_analysis(action="hold", entry=None, stop_loss=None, take_profit=None)
    AIAnalyst._sanity_check(a, ohlcv_df)
