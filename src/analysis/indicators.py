"""결정적 지표 계산 — RSI/MA/ATR, 스윙 포인트 기반 지지/저항 후보.

AI는 이 결과를 입력으로 받아 '판단'만 한다 (역할 분리 원칙).
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift()
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, min_periods=period).mean()


def swing_points(df: pd.DataFrame, window: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """프랙탈 방식 스윙 하이/로우: 좌우 window개 캔들보다 높은 고점 / 낮은 저점."""
    h, l = df["high"], df["low"]
    is_high = pd.Series(True, index=df.index)
    is_low = pd.Series(True, index=df.index)
    for k in range(1, window + 1):
        is_high &= (h > h.shift(k)) & (h > h.shift(-k))
        is_low &= (l < l.shift(k)) & (l < l.shift(-k))
    return df[is_high.fillna(False)], df[is_low.fillna(False)]


def sr_candidates(df: pd.DataFrame, window: int = 3, max_levels: int = 10) -> list[dict]:
    """스윙 포인트를 가격 근접도(0.5*ATR)로 클러스터링해 지지/저항 후보 산출.

    반환: [{price, touches, kind, last_touch_time}] — touches 내림차순.
    """
    highs, lows = swing_points(df, window)
    tol = float(atr(df).iloc[-1]) * 0.5
    if not np.isfinite(tol) or tol <= 0:
        tol = float(df["close"].iloc[-1]) * 0.005

    points = [(float(r["high"]), int(r["time"])) for _, r in highs.iterrows()]
    points += [(float(r["low"]), int(r["time"])) for _, r in lows.iterrows()]
    points.sort()

    clusters: list[list[tuple[float, int]]] = []
    for p in points:
        if clusters and p[0] - clusters[-1][-1][0] <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])

    last_close = float(df["close"].iloc[-1])
    levels = []
    for c in clusters:
        price = float(np.mean([p[0] for p in c]))
        levels.append({
            "price": round(price, 8),
            "touches": len(c),
            "kind": "support" if price < last_close else "resistance",
            "last_touch_time": max(p[1] for p in c),
        })
    levels.sort(key=lambda x: (-x["touches"], abs(x["price"] - last_close)))
    return levels[:max_levels]


def snapshot(df: pd.DataFrame) -> dict:
    """AI 프롬프트/스크리너용 최신 지표 요약."""
    close = df["close"]
    vol = df["volume"]
    last = df.iloc[-1]
    ma50 = sma(close, 50).iloc[-1]
    ma200 = sma(close, 200).iloc[-1]
    vol_ma20 = sma(vol, 20).iloc[-1]
    return {
        "close": float(last["close"]),
        "rsi14": round(float(rsi(close).iloc[-1]), 2),
        "atr14": float(atr(df).iloc[-1]),
        "ma50": None if pd.isna(ma50) else float(ma50),
        "ma200": None if pd.isna(ma200) else float(ma200),
        "volume_ratio": None if (pd.isna(vol_ma20) or vol_ma20 == 0)
                        else round(float(vol.iloc[-1] / vol_ma20), 2),
        "change_24h_pct": round(float(close.iloc[-1] / close.iloc[-7] - 1) * 100, 2)
                          if len(close) >= 7 else None,
    }
