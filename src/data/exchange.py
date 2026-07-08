"""ccxt 래퍼 — 공개 시세 API만 사용 (키 불필요)."""
from __future__ import annotations

import logging
import time

import ccxt
import pandas as pd

log = logging.getLogger("exchange")

# 스크리닝에서 제외할 스테이블/래핑 기초자산
_EXCLUDED_BASES = {
    "USDC", "FDUSD", "TUSD", "DAI", "USDP", "EUR", "EURI", "USDE",
    "WBTC", "WBETH", "PAXG", "XUSD", "USD1", "BUSD",
}

# enableRateLimit는 클라이언트가 요청 간격을 미리 조절할 뿐, 거래소가 실제로 레이트리밋을
# 걸거나 일시적으로 응답 불가 상태일 때는 예외가 그대로 올라온다 — 지수 백오프로 재시도.
_RETRYABLE = (ccxt.RateLimitExceeded, ccxt.NetworkError, ccxt.ExchangeNotAvailable)


class Exchange:
    def __init__(self, exchange_id: str = "binance", max_retries: int = 3, retry_base_delay: float = 1.0):
        self.id = exchange_id
        self._x = getattr(ccxt, exchange_id)({"enableRateLimit": True})
        self._markets = None
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay

    def _retry(self, fn, *args, **kwargs):
        for attempt in range(self.max_retries + 1):
            try:
                return fn(*args, **kwargs)
            except _RETRYABLE as e:
                if attempt == self.max_retries:
                    raise
                delay = self.retry_base_delay * (2 ** attempt)
                log.warning("%s 실패(%s) — %.1fs 후 재시도 (%d/%d)",
                           getattr(fn, "__name__", fn), e, delay, attempt + 1, self.max_retries)
                time.sleep(delay)

    def _load_markets(self):
        if self._markets is None:
            self._markets = self._retry(self._x.load_markets)
        return self._markets

    def top_symbols(self, quote: str, top_n: int, min_quote_volume: float) -> list[dict]:
        """quote 마켓의 24h 거래대금 상위 심볼. [{symbol, quote_volume, last}] 반환."""
        self._load_markets()
        tickers = self._retry(self._x.fetch_tickers)
        rows = []
        for sym, t in tickers.items():
            m = self._markets.get(sym)
            if not m or not m.get("spot") or not m.get("active", True):
                continue
            if m.get("quote") != quote or m.get("base") in _EXCLUDED_BASES:
                continue
            qv = t.get("quoteVolume") or 0
            if qv < min_quote_volume:
                continue
            rows.append({"symbol": sym, "quote_volume": qv, "last": t.get("last")})
        rows.sort(key=lambda r: r["quote_volume"], reverse=True)
        return rows[:top_n]

    def ohlcv(self, symbol: str, timeframe: str = "4h", limit: int = 300) -> pd.DataFrame:
        """time(초, UTC)/open/high/low/close/volume 컬럼의 DataFrame."""
        raw = self._retry(self._x.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)
        df = pd.DataFrame(raw, columns=["time", "open", "high", "low", "close", "volume"])
        df["time"] = df["time"] // 1000  # ms -> s (lightweight-charts 형식)
        return df

    def last_price(self, symbol: str) -> float:
        return float(self._retry(self._x.fetch_ticker, symbol)["last"])

    def timeframe_seconds(self, timeframe: str) -> int:
        return int(self._x.parse_timeframe(timeframe))

    def ohlcv_since(self, symbol: str, timeframe: str, since_sec: int,
                    limit: int = 30) -> pd.DataFrame:
        """since_sec(초, UTC) 이후의 캔들. 성과 평가에서 분석 이후 구간 조회에 사용."""
        raw = self._retry(self._x.fetch_ohlcv, symbol, timeframe=timeframe,
                          since=since_sec * 1000, limit=limit)
        df = pd.DataFrame(raw, columns=["time", "open", "high", "low", "close", "volume"])
        df["time"] = df["time"] // 1000
        return df
