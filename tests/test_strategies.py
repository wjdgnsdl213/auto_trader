"""매매 전략 선택 검증 (API 호출 없음 — AIAnalyst 생성자만 확인)."""
import copy

import pytest

from src.analysis.ai_analyst import AIAnalyst
from src.analysis.strategies import STRATEGIES, get_strategy


def test_at_least_two_strategies_registered():
    assert len(STRATEGIES) >= 2
    assert "default" in STRATEGIES
    assert "ict" in STRATEGIES


def test_get_strategy_unknown_raises():
    with pytest.raises(ValueError, match="알 수 없는"):
        get_strategy("no-such-strategy")


def test_analyst_uses_default_strategy(cfg):
    c = copy.deepcopy(cfg)
    c["ai"]["strategy"] = "default"
    analyst = AIAnalyst(c)
    assert analyst.strategy_name == "default"
    assert analyst.prompt_version == "default"
    assert analyst.system_prompt == STRATEGIES["default"]["system"]


def test_analyst_uses_ict_strategy(cfg):
    c = copy.deepcopy(cfg)
    c["ai"]["strategy"] = "ict"
    analyst = AIAnalyst(c)
    assert analyst.strategy_name == "ict"
    assert analyst.prompt_version == "ict"
    assert analyst.system_prompt == STRATEGIES["ict"]["system"]
    assert analyst.system_prompt != STRATEGIES["default"]["system"]


def test_analyst_defaults_to_default_strategy_when_unset(cfg):
    c = copy.deepcopy(cfg)
    c["ai"].pop("strategy", None)
    analyst = AIAnalyst(c)
    assert analyst.strategy_name == "default"


def test_analyst_unknown_strategy_raises(cfg):
    c = copy.deepcopy(cfg)
    c["ai"]["strategy"] = "no-such-strategy"
    with pytest.raises(ValueError, match="알 수 없는"):
        AIAnalyst(c)
