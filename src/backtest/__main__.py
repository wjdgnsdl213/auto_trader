"""CLI: python -m src.backtest BTC/USDT [--limit 1000]"""
import argparse
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from ..config import load_config
from ..data.exchange import Exchange
from .backtester import Backtester, walk_forward


def main():
    p = argparse.ArgumentParser()
    p.add_argument("symbol")
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--tf", default=None, help="타임프레임 (예: 1h, 4h, 1d)")
    p.add_argument("--walk-forward", action="store_true",
                   help="구간 분할 학습/검증(워크포워드)으로 과최적화 여부 확인")
    p.add_argument("--folds", type=int, default=4, help="워크포워드 폴드 수")
    args = p.parse_args()

    cfg = load_config()
    if args.tf:
        cfg["timeframe"] = args.tf
    df = Exchange(cfg["exchange"]).ohlcv(args.symbol, cfg["timeframe"], args.limit)

    if args.walk_forward:
        result = walk_forward(cfg, df, n_folds=args.folds)
        print(f"# {args.symbol} {cfg['timeframe']} 캔들 {len(df)}개 워크포워드 백테스트"
              f" ({args.folds}폴드)")
        for f in result["folds"]:
            print(f"  폴드 {f['fold']}: rr={f['chosen_rr']} → "
                  f"학습 {f['train'].get('total_return_pct', '-')}% / "
                  f"검증 {f['test'].get('total_return_pct', '-')}%"
                  f" (검증 거래 {f['test'].get('trades', 0)}건)")
        print(f"\n검증 구간 평균 수익률: {result['avg_test_return_pct']}%"
              f" / 평균 승률: {result['avg_test_win_rate_pct']}%")
        return

    r = Backtester(cfg).run(df)
    detail = r.pop("detail", [])
    print(f"# {args.symbol} {cfg['timeframe']} 캔들 {len(df)}개 백테스트")
    for k, v in r.items():
        print(f"  {k}: {v}")
    if detail:
        print(f"\n최근 거래 5건:")
        for t in detail[-5:]:
            print(f"  진입 {t['entry']:.6g} → 청산 {t['exit']:.6g} ({t['result']}, {t['pnl_pct']:+.2f}%)")


if __name__ == "__main__":
    main()
