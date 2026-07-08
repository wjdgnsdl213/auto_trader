"""모델 비교 백테스트 — 동일 과거 시점 데이터로 여러 모델(haiku/sonnet/opus)의 성과를 비교한다.

ai_backtest의 배치 제출/채점을 모델별로 반복 실행한다. 각 모델은 별도 배치이므로 완료 시점이
다를 수 있다 — submit은 즉시 반환하고, compare는 모델별로 완료된 것만 채점해 보여준다.

사용:
  python -m src.backtest.model_compare submit BTC/USDT --models claude-haiku-4-5,claude-sonnet-5
  python -m src.backtest.model_compare compare <group_id>
"""
from __future__ import annotations

import copy
import json
import time

from ..config import db_path, load_config
from .ai_backtest import collect, submit


def _group_path(group_id: str):
    return db_path().parent / f"model_compare_{group_id}.json"


def submit_group(cfg: dict, symbol: str, models: list[str], timeframe: str = "4h",
                 lookback: int = 200, points: int = 30, eval_after: int = 12,
                 candles_limit: int = 1500) -> str:
    """모델별로 배치를 제출하고, batch_id들을 묶은 group_id를 반환."""
    group_id = f"{symbol.replace('/', '_')}-{int(time.time())}"
    batches = {}
    for m in models:
        c = copy.deepcopy(cfg)
        c["ai"]["model"] = m
        batch_id, n = submit(c, symbol, timeframe, lookback, points, eval_after, candles_limit)
        batches[m] = {"batch_id": batch_id, "requests": n}
    _group_path(group_id).write_text(json.dumps(batches, ensure_ascii=False), encoding="utf-8")
    return group_id


def compare_group(group_id: str) -> dict:
    """그룹 내 각 모델 배치를 채점 (완료 안 된 모델은 status만 담아 반환)."""
    path = _group_path(group_id)
    if not path.exists():
        raise FileNotFoundError(f"그룹 없음: {group_id}")
    batches = json.loads(path.read_text(encoding="utf-8"))
    return {model: collect(info["batch_id"]) for model, info in batches.items()}


def main():
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("submit", help="여러 모델로 동일 시점 배치 제출")
    sp.add_argument("symbol")
    sp.add_argument("--models", required=True,
                    help="쉼표구분 모델 목록 (예: claude-haiku-4-5,claude-sonnet-5,claude-opus-4-8)")
    sp.add_argument("--tf", default="4h")
    sp.add_argument("--lookback", type=int, default=200)
    sp.add_argument("--points", type=int, default=30)
    sp.add_argument("--eval-after", type=int, default=12)
    sp.add_argument("--candles-limit", type=int, default=1500)

    cp = sub.add_parser("compare", help="그룹 결과 비교")
    cp.add_argument("group_id")

    args = p.parse_args()
    cfg = load_config()

    if args.cmd == "submit":
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        group_id = submit_group(cfg, args.symbol, models, args.tf, args.lookback,
                                args.points, args.eval_after, args.candles_limit)
        print(f"그룹 제출됨: {group_id} (모델 {len(models)}개)")
        print(f"완료 후 확인: python -m src.backtest.model_compare compare {group_id}")
    else:
        result = compare_group(args.group_id)
        for model, r in result.items():
            print(f"\n=== {model} ===")
            if not r["done"]:
                print(f"  아직 처리 중: {r['status']}")
                continue
            s = r["stats"]
            print(f"  거래 {s['trades']}건, 승률 {s['win_rate']}%, "
                  f"평균수익률 {s['avg_return_pct']}%, 관망적중 {s['hold_accuracy']}%")


if __name__ == "__main__":
    main()
