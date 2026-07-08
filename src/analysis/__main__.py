"""CLI: python -m src.analysis BTC/USDT [--no-ai]

--no-ai: Claude 호출 없이 지표/S-R 후보만 출력 (API 키 불필요).
"""
import argparse
import json
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from ..config import db_path, load_config
from ..data.exchange import Exchange
from ..data.store import Store
from . import indicators as ind


def main():
    p = argparse.ArgumentParser()
    p.add_argument("symbol")
    p.add_argument("--no-ai", action="store_true", help="지표만 출력 (Claude 호출 안 함)")
    p.add_argument("--tf", default=None, help="타임프레임 (예: 15m, 1h, 4h, 1d) — 기본은 config.yaml")
    args = p.parse_args()

    cfg = load_config()
    if args.tf:
        cfg["timeframe"] = args.tf
    x = Exchange(cfg["exchange"])
    df = x.ohlcv(args.symbol, cfg["timeframe"], cfg["candles_limit"])

    print(f"# {args.symbol} {cfg['timeframe']} 캔들 {len(df)}개")
    print("지표:", json.dumps(ind.snapshot(df), ensure_ascii=False, indent=2))
    print("\nS/R 후보:")
    for lv in ind.sr_candidates(df):
        print(f"  {lv['price']:.8g}  {lv['kind']:<10} 터치 {lv['touches']}회")

    if args.no_ai:
        return

    from .ai_analyst import AIAnalyst, htf_context
    analyst = AIAnalyst(cfg)
    htf = htf_context(x, args.symbol, cfg["timeframe"], cfg)
    analysis = analyst.analyze(args.symbol, cfg["timeframe"], df, htf)
    print("\n=== AI 분석 ===")
    print(analysis.market_summary)
    print("\n작도:")
    for d in analysis.drawings:
        print(f"  [{d.type}] {d.label} ({d.role}/{d.strength})",
              d.price or d.points or (d.price_bottom, d.price_top))
    tp = analysis.trade_plan
    print(f"\n매매계획: {tp.action} (확신도 {tp.confidence:.2f})")
    if tp.action != "hold":
        print(f"  진입 {tp.entry} / 손절 {tp.stop_loss} / 목표 {tp.take_profit}")
    print(f"  근거: {tp.rationale}")

    store = Store(db_path())
    aid = store.save_analysis(args.symbol, cfg["timeframe"], analyst.model,
                              [d.model_dump() for d in analysis.drawings],
                              tp.model_dump(),
                              price_at_analysis=float(df["close"].iloc[-1]))
    print(f"\n분석 저장됨 (id={aid}) → 대시보드에서 확인 가능")


if __name__ == "__main__":
    main()
