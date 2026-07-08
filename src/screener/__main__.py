"""CLI: python -m src.screener — 조건 통과 후보를 표로 출력."""
import logging
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글 깨짐 방지

from ..config import load_config
from ..data.exchange import Exchange
from .screener import Screener

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


def main():
    cfg = load_config()
    results = Screener(cfg, Exchange(cfg["exchange"])).run()
    if not results:
        print("조건을 통과한 종목이 없습니다.")
        return
    print(f"\n{'심볼':<14}{'종가':>14}{'RSI':>7}{'거래량비':>9}{'24h%':>8}  통과 사유")
    for r in results:
        print(f"{r.symbol:<14}{r.close:>14,.6g}{r.rsi:>7.1f}{(r.volume_ratio or 0):>9.2f}"
              f"{(r.change_24h_pct or 0):>8.2f}  {', '.join(r.reasons)}")


if __name__ == "__main__":
    main()
