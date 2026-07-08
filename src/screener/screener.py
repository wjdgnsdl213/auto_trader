"""조건식 스크리너 — 유니버스에서 AI 분석 후보를 선별한다."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pandas as pd

from ..analysis import indicators as ind
from ..data.exchange import Exchange

log = logging.getLogger(__name__)


@dataclass
class ScreenResult:
    symbol: str
    close: float
    quote_volume: float
    rsi: float | None = None
    volume_ratio: float | None = None
    change_24h_pct: float | None = None
    passed: bool = False
    reasons: list[str] = field(default_factory=list)


class Screener:
    def __init__(self, cfg: dict, exchange: Exchange):
        self.cfg = cfg
        self.x = exchange

    def run(self, preset: str | None = None) -> list[ScreenResult]:
        sc = self.cfg["screener"]
        presets = sc["presets"]
        name = preset or sc.get("active_preset", "default")
        if name not in presets:
            raise ValueError(f"알 수 없는 스크리너 프리셋: {name} (가능: {list(presets)})")
        cond = presets[name]
        universe = self.x.top_symbols(
            quote=self.cfg["quote_currency"],
            top_n=sc["top_by_volume"],
            min_quote_volume=sc["min_quote_volume"],
        )
        log.info("universe: %d symbols", len(universe))

        results: list[ScreenResult] = []
        for u in universe:
            r = ScreenResult(symbol=u["symbol"], close=u["last"], quote_volume=u["quote_volume"])
            try:
                df = self.x.ohlcv(u["symbol"], self.cfg["timeframe"], self.cfg["candles_limit"])
                if len(df) < 60:
                    continue
                snap = ind.snapshot(df)
                r.close = snap["close"]
                r.rsi = snap["rsi14"]
                r.volume_ratio = snap["volume_ratio"]
                r.change_24h_pct = snap["change_24h_pct"]
                r.passed = self._check(snap, df, cond, r.reasons)
            except Exception as e:  # 개별 심볼 실패는 전체를 막지 않는다
                log.warning("%s skipped: %s", u["symbol"], e)
                continue
            results.append(r)

        passed = [r for r in results if r.passed]
        passed.sort(key=lambda r: (r.volume_ratio or 0), reverse=True)
        return passed[: sc["max_candidates"]]

    @staticmethod
    def _check(snap: dict, df, cond: dict, reasons: list[str]) -> bool:
        ok = True
        vr = snap["volume_ratio"]
        if vr is not None and vr >= cond["volume_surge_ratio"]:
            reasons.append(f"거래량 급증 x{vr}")
        else:
            ok = False
        if cond["rsi_min"] <= snap["rsi14"] <= cond["rsi_max"]:
            reasons.append(f"RSI {snap['rsi14']}")
        else:
            ok = False
        ma_n = cond.get("above_ma", 0)
        if ma_n:
            ma = ind.sma(df["close"], ma_n).iloc[-1]
            if pd.notna(ma) and snap["close"] > float(ma):
                reasons.append(f"MA{ma_n} 상회")
            else:
                ok = False
        return ok
