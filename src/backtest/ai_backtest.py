"""AI 실호출 백테스트 — 과거 시점 캔들만 잘라 실제 Claude에게 판단시켜 채점한다.

`backtester.py`는 AI의 "지지선 반등" 로직을 규칙으로 근사한 것이라, AI 판단 자체의
성과는 검증하지 못한다(ROADMAP §3-1의 한계). 이 모듈은 과거 여러 시점에서 그 시점까지의
캔들만 보여주고(룩어헤드 없음) 실제로 분석시킨 뒤, evaluator와 동일한 규칙으로 채점한다.

Message Batches API를 사용해 여러 시점을 한 번에 제출한다 (비용 50% 절감, 완료까지 최대 24시간).
구조화 출력은 tool-use 강제 방식으로 받는다 (배치 API는 아직 client.messages.parse의
output_format 헬퍼를 지원하지 않음).

사용:
  python -m src.backtest.ai_backtest submit BTC/USDT --tf 4h --points 30 --lookback 200 --eval-after 12
  python -m src.backtest.ai_backtest collect <batch_id>
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import anthropic
import numpy as np
import pandas as pd

from ..analysis.ai_analyst import Analysis, build_prompt
from ..analysis.evaluator import _score_directional, _score_hold, compute_stats
from ..analysis.strategies import get_strategy
from ..config import db_path, load_config
from ..data.exchange import Exchange

log = logging.getLogger("ai_backtest")

TOOL_NAME = "submit_analysis"


def _context_path(batch_id: str) -> Path:
    return db_path().parent / f"ai_backtest_{batch_id}.json"


def build_batch_requests(cfg: dict, symbol: str, timeframe: str, df: pd.DataFrame,
                         lookback: int, points: int, eval_after: int) -> tuple[list[dict], dict]:
    """과거 df에서 시점 여러 개를 뽑아 배치 요청 목록 + 채점용 컨텍스트를 만든다.

    반환: (requests, context) — context[custom_id] = {symbol, entry, time, future(캔들 목록)}
    """
    ai_cfg = cfg["ai"]
    system_prompt = get_strategy(ai_cfg.get("strategy", "default"))["system"]
    tool = {
        "name": TOOL_NAME,
        "description": "차트 분석(작도+매매계획) 결과를 제출한다.",
        "input_schema": Analysis.model_json_schema(),
    }

    n = len(df)
    last_idx = n - eval_after - 1
    if last_idx <= lookback:
        raise ValueError(
            f"데이터 부족: 캔들 {n}개로는 lookback={lookback}, eval_after={eval_after}를 만족할 시점이 없음")

    count = min(points, last_idx - lookback + 1)
    idxs = sorted(set(int(i) for i in np.linspace(lookback, last_idx, num=count)))

    requests: list[dict] = []
    context: dict[str, dict] = {}
    for i in idxs:
        window = df.iloc[i - lookback + 1: i + 1].reset_index(drop=True)
        prompt = build_prompt(symbol, timeframe, window)
        custom_id = f"{symbol.replace('/', '_')}-{timeframe}-{int(df.iloc[i]['time'])}"
        requests.append({
            "custom_id": custom_id,
            "params": {
                "model": ai_cfg["model"],
                "max_tokens": ai_cfg.get("max_tokens", 2000),
                "system": system_prompt,
                "messages": [{"role": "user", "content": prompt}],
                "tools": [tool],
                "tool_choice": {"type": "tool", "name": TOOL_NAME},
            },
        })
        future = df.iloc[i + 1: i + 1 + eval_after][["high", "low", "close"]].to_dict("records")
        context[custom_id] = {
            "symbol": symbol,
            "entry": float(df.iloc[i]["close"]),
            "time": int(df.iloc[i]["time"]),
            "future": future,
        }
    return requests, context


def submit(cfg: dict, symbol: str, timeframe: str = "4h", lookback: int = 200,
          points: int = 30, eval_after: int = 12, candles_limit: int = 1500) -> tuple[str, int]:
    """과거 캔들을 받아 배치를 제출하고 (batch_id, 요청 건수)를 반환. 컨텍스트는 로컬에 저장."""
    exchange = Exchange(cfg["exchange"])
    df = exchange.ohlcv(symbol, timeframe, candles_limit)
    requests, context = build_batch_requests(cfg, symbol, timeframe, df, lookback, points, eval_after)

    client = anthropic.Anthropic()
    batch = client.messages.batches.create(requests=requests)

    _context_path(batch.id).write_text(json.dumps({
        "model": cfg["ai"]["model"],
        "eval_after": eval_after,
        "hold_band_pct": cfg.get("performance", {}).get("hold_band_pct", 3.0),
        "context": context,
    }, ensure_ascii=False), encoding="utf-8")
    return batch.id, len(requests)


def collect(batch_id: str) -> dict:
    """배치가 완료됐으면 결과를 채점해 통계를 반환. 미완료면 {"done": False, "status": ...}."""
    client = anthropic.Anthropic()
    batch = client.messages.batches.retrieve(batch_id)
    if batch.processing_status != "ended":
        return {"done": False, "status": batch.processing_status}

    path = _context_path(batch_id)
    if not path.exists():
        raise FileNotFoundError(f"로컬 컨텍스트 없음: {path} (다른 머신/세션에서 제출한 배치?)")
    saved = json.loads(path.read_text(encoding="utf-8"))
    context, eval_after, band = saved["context"], saved["eval_after"], saved["hold_band_pct"]

    rows = []
    errors = 0
    for item in client.messages.batches.results(batch_id):
        c = context.get(item.custom_id)
        if not c:
            continue
        if item.result.type != "succeeded":
            errors += 1
            continue
        tool_input = next(
            (b.input for b in item.result.message.content if b.type == "tool_use"), None)
        if tool_input is None:
            errors += 1
            continue
        try:
            analysis = Analysis.model_validate(tool_input)
        except Exception:
            errors += 1
            continue

        future = c["future"]
        if not future:
            continue
        plan = analysis.trade_plan.model_dump()
        entry = c["entry"]
        if plan["action"] == "hold":
            outcome, ret = _score_hold(entry, float(future[-1]["close"]), band)
        else:
            outcome, ret = _score_directional(plan, entry, future)
        rows.append({"model": saved["model"], "outcome": outcome, "return_pct": ret,
                    "action": plan["action"], "confidence": plan["confidence"]})

    return {"done": True, "n": len(rows), "errors": errors, "stats": compute_stats(rows)}


def main():
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("submit", help="과거 시점들을 배치로 제출")
    sp.add_argument("symbol")
    sp.add_argument("--tf", default="4h")
    sp.add_argument("--lookback", type=int, default=200, help="각 시점에 보여줄 과거 캔들 수")
    sp.add_argument("--points", type=int, default=30, help="분석시킬 과거 시점 수")
    sp.add_argument("--eval-after", type=int, default=12, help="채점에 쓸 이후 캔들 수")
    sp.add_argument("--candles-limit", type=int, default=1500, help="거래소에서 받아올 전체 캔들 수")

    cp = sub.add_parser("collect", help="완료된 배치를 채점")
    cp.add_argument("batch_id")

    args = p.parse_args()
    cfg = load_config()

    if args.cmd == "submit":
        batch_id, n = submit(cfg, args.symbol, args.tf, args.lookback, args.points,
                             args.eval_after, args.candles_limit)
        print(f"배치 제출됨: {batch_id} ({n}건)")
        print(f"완료까지 최대 24시간 소요될 수 있음. 확인:\n"
              f"  python -m src.backtest.ai_backtest collect {batch_id}")
    else:
        result = collect(args.batch_id)
        if not result["done"]:
            print(f"아직 처리 중: {result['status']}")
            return
        print(f"# 채점 완료: {result['n']}건 (실패/스킵 {result['errors']}건)")
        print(json.dumps(result["stats"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
