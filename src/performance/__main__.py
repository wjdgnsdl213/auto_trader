"""CLI: python -m src.performance

평가 가능한 분석을 채점하고 성과 통계를 출력한다.
--no-eval: 새 채점 없이 기존 통계만 출력.
"""
import argparse
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from ..analysis.evaluator import compute_stats, evaluate_pending
from ..config import db_path, load_config
from ..data.exchange import Exchange
from ..data.store import Store


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--no-eval", action="store_true", help="새 채점 없이 통계만")
    args = p.parse_args()

    cfg = load_config()
    store = Store(db_path())

    if not args.no_eval:
        n = evaluate_pending(cfg, store, Exchange(cfg["exchange"]))
        print(f"새로 채점한 분석: {n}건\n")

    stats = compute_stats(store.performance_rows())
    if not stats["total_evaluated"]:
        print("아직 평가된 분석이 없습니다. 분석 후 "
              f"{cfg['performance']['eval_after_candles']}개 캔들이 지나면 채점됩니다.")
        return

    print("=== AI 판단 성과 ===")
    print(f"  평가 완료: {stats['total_evaluated']}건 "
          f"(매매 판단 {stats['trades']}건 / 관망 {stats['holds']}건)")
    if stats["trades"]:
        print(f"  승률: {stats['win_rate']}% ({stats['wins']}승 {stats['losses']}패)")
        print(f"  평균 수익률(계획 기준): {stats['avg_return_pct']}%")
    if stats["hold_accuracy"] is not None:
        print(f"  관망 적중률: {stats['hold_accuracy']}% (움직임 없음을 맞춤)")
    if stats["by_confidence"]:
        print("\n  확신도 구간별 승률:")
        for b, v in stats["by_confidence"].items():
            print(f"    {b}: {v['win_rate']}% ({v['trades']}건)")
    if len(stats["by_model"]) > 0:
        print("\n  모델별 승률:")
        for m, v in stats["by_model"].items():
            print(f"    {m}: {v['win_rate']}% ({v['trades']}건)")


if __name__ == "__main__":
    main()
