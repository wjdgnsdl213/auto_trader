"""Claude 기반 차트 분석 — 작도(지지/저항/추세선) + 매매계획을 구조화 출력으로 받는다.

Python이 계산한 지표/S-R 후보를 입력으로 주고, Claude는 판단만 한다.
출력은 Pydantic 스키마로 검증되며, 가격 sanity check를 통과해야 저장된다.
"""
from __future__ import annotations

from typing import Literal

import anthropic
import pandas as pd
from pydantic import BaseModel, Field

from . import indicators as ind
from .strategies import get_strategy


# ── 출력 스키마 (대시보드가 그대로 렌더링하는 단일 소스) ─────────
class LinePoint(BaseModel):
    time: int          # unix seconds
    price: float


class Drawing(BaseModel):
    type: Literal["horizontal_line", "trend_line", "zone"]
    label: str
    role: Literal["support", "resistance", "trend", "other"] = "other"
    strength: Literal["weak", "moderate", "strong"] = "moderate"
    price: float | None = None            # horizontal_line
    points: list[LinePoint] | None = None  # trend_line (2점)
    price_top: float | None = None         # zone
    price_bottom: float | None = None      # zone


class TradePlan(BaseModel):
    action: Literal["buy", "sell", "hold"]
    entry: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    confidence: float = Field(ge=0, le=1)
    rationale: str


class WatchLevel(BaseModel):
    """hold 판단 시 AI가 지목한 재진입 후보가 — 가격이 여기 도달하면 재분석 트리거 대상."""
    price: float
    note: str


class Analysis(BaseModel):
    market_summary: str
    drawings: list[Drawing]
    trade_plan: TradePlan
    watch_levels: list[WatchLevel] = Field(default_factory=list)


def _candles_text(df: pd.DataFrame, n: int = 80) -> str:
    rows = df.tail(n)
    return "\n".join(
        f"{int(r.time)},{r.open:.8g},{r.high:.8g},{r.low:.8g},{r.close:.8g},{r.volume:.6g}"
        for r in rows.itertuples()
    )


def htf_context(exchange, symbol: str, timeframe: str, cfg: dict) -> dict | None:
    """상위 타임프레임 추세 요약. 분석 TF와 같거나 조회 실패 시 None."""
    htf = cfg["ai"].get("htf_timeframe")
    if not htf or htf == timeframe:
        return None
    try:
        df = exchange.ohlcv(symbol, htf, 220)
        return {"timeframe": htf, "snapshot": ind.snapshot(df)}
    except Exception:
        return None


def build_prompt(symbol: str, timeframe: str, df: pd.DataFrame,
                 htf: dict | None = None) -> str:
    snap = ind.snapshot(df)
    levels = ind.sr_candidates(df)
    levels_text = "\n".join(
        f"- {lv['price']:.8g} ({lv['kind']}, 터치 {lv['touches']}회)" for lv in levels
    )
    htf_text = ""
    if htf:
        htf_text = f"\n## 상위 타임프레임({htf['timeframe']}) 지표 — 큰 추세 참고\n{htf['snapshot']}\n"
    return f"""심볼: {symbol} / 타임프레임: {timeframe}

## 최신 지표
{snap}
{htf_text}
## 지지/저항 후보 (스윙 포인트 클러스터링, 강도순)
{levels_text}

## 최근 캔들 (time,open,high,low,close,volume — 오래된 것부터)
{_candles_text(df)}

위 데이터를 분석해 작도(지지/저항/추세선/존)와 매매계획을 제시하세요."""


# $ / 1M 토큰 (입력/출력). 실제 청구 금액의 근사치 계산용 — console.anthropic.com/pricing 기준.
PRICING = {
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    "claude-sonnet-5": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-opus-4-8": {"input": 5.00, "output": 25.00},
    "claude-opus-4-7": {"input": 5.00, "output": 25.00},
    "claude-opus-4-6": {"input": 5.00, "output": 25.00},
    "claude-fable-5": {"input": 10.00, "output": 50.00},
}


def estimate_cost_usd(model: str, usage) -> float | None:
    """API 응답의 usage로 호출 비용(달러) 추정. 요금표에 없는 모델이면 None.

    캐시 쓰기는 입력가의 1.25배(5분 TTL), 캐시 읽기는 0.1배로 근사한다.
    """
    price = PRICING.get(model)
    if not price or usage is None:
        return None
    input_tokens = getattr(usage, "input_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cost = (
        input_tokens * price["input"]
        + cache_write * price["input"] * 1.25
        + cache_read * price["input"] * 0.1
        + output_tokens * price["output"]
    ) / 1_000_000
    return round(cost, 6)


class AIAnalyst:
    def __init__(self, cfg: dict):
        self.cfg = cfg["ai"]
        self.client = anthropic.Anthropic()
        self.model = self.cfg["model"]
        self.last_usage = None  # 가장 최근 analyze() 호출의 usage (토큰/비용 추적용)

        # 매매 전략(시스템 프롬프트) 선택 — 전략 이름을 그대로 prompt_version으로 써서
        # 성과 추적(evaluator.compute_stats의 by_prompt_version)이 전략별 승률 비교가 되게 한다.
        self.strategy_name = self.cfg.get("strategy", "default")
        strategy = get_strategy(self.strategy_name)
        self.system_prompt = strategy["system"]
        self.prompt_version = self.strategy_name

    def analyze(self, symbol: str, timeframe: str, df: pd.DataFrame,
                htf: dict | None = None) -> Analysis:
        # 시스템 프롬프트는 호출마다 동일 — cache_control로 표시해 반복 호출(오케스트레이터
        # 사이클당 여러 종목) 시 캐시 히트 비용을 절감한다. (단, 모델별 최소 캐시 길이
        # 미만이면 API가 조용히 무시하고 일반 호출로 처리한다)
        response = self.client.messages.parse(
            model=self.model,
            max_tokens=self.cfg.get("max_tokens", 2000),
            system=[{"type": "text", "text": self.system_prompt,
                    "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user",
                       "content": build_prompt(symbol, timeframe, df, htf)}],
            output_format=Analysis,
        )
        self.last_usage = response.usage
        analysis: Analysis = response.parsed_output
        self._sanity_check(analysis, df)
        return analysis

    @staticmethod
    def _sanity_check(a: Analysis, df: pd.DataFrame):
        """AI가 제시한 가격이 실제 데이터 범위(±20% 여유) 안인지 검증."""
        lo = float(df["low"].min()) * 0.8
        hi = float(df["high"].max()) * 1.2

        def ok(p: float | None) -> bool:
            return p is None or lo <= p <= hi

        for d in a.drawings:
            prices = [d.price, d.price_top, d.price_bottom]
            prices += [p.price for p in (d.points or [])]
            if not all(ok(p) for p in prices):
                raise ValueError(f"작도 가격이 데이터 범위를 벗어남: {d}")
        if not all(ok(w.price) for w in a.watch_levels):
            raise ValueError(f"감시 레벨 가격이 데이터 범위를 벗어남: {a.watch_levels}")
        tp = a.trade_plan
        if tp.action != "hold":
            if not all([tp.entry, tp.stop_loss, tp.take_profit]):
                raise ValueError("buy/sell 계획에 entry/stop_loss/take_profit 누락")
            if not all(ok(p) for p in [tp.entry, tp.stop_loss, tp.take_profit]):
                raise ValueError("매매계획 가격이 데이터 범위를 벗어남")
            if tp.action == "buy" and not (tp.stop_loss < tp.entry < tp.take_profit):
                raise ValueError("buy 계획의 가격 순서 오류 (SL < entry < TP 필요)")
            if tp.action == "sell" and not (tp.take_profit < tp.entry < tp.stop_loss):
                raise ValueError("sell 계획의 가격 순서 오류 (TP < entry < SL 필요)")
