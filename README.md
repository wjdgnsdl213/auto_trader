# AI 암호화폐 자동매매 시스템 (모의투자)

조건 스크리닝 → Claude AI 차트 분석(지지/저항 작도 + 매매계획) → 리스크 검증 → 모의 체결
전 과정을 자동 실행하고, 자체 웹 차트(TradingView lightweight-charts)에서 AI 작도를 확인한다.
**실시간 시세는 실제 데이터(ccxt/Binance 공개 API)를 쓰지만, 체결은 전부 가상(paper
trading)이다 — 실제 주문은 나가지 않는다.**

![시스템 아키텍처](docs/architecture.svg)

## 설치 및 설정

```bash
pip install -r requirements.txt
copy .env.example .env     # ANTHROPIC_API_KEY 입력 (console.anthropic.com)
```

- 거래소 API 키 불필요 (공개 시세만 사용). 설정은 `config.yaml`에서 변경.
- 모의 초기 자본, 리스크 한도, 스크리닝 조건/프리셋, 성과 채점창 모두 `config.yaml`.
- Windows에서 `uvicorn ...`이 "명령을 찾을 수 없음"으로 뜨면 `python -m uvicorn ...`으로 실행할 것.

## 사용법

| 명령 | 설명 |
|---|---|
| `python -m uvicorn src.server.app:app --reload` | 대시보드 → http://localhost:8000 |
| `python -m src.orchestrator --once --no-trade` | 1사이클 드라이런 (주문 없이 분석까지만) |
| `python -m src.orchestrator` | 전체 파이프라인 주기 자동 실행 (기본 60분) |
| `python -m src.orchestrator --watch-only` | 손절/익절 감시만 짧은 주기(3분)로 실행 |
| `python -m src.orchestrator --preset breakout` | 스크리너 프리셋 지정 실행 |
| `python -m src.screener` | 조건 통과 코인 목록 출력 |
| `python -m src.analysis BTC/USDT --no-ai` | 지표 + 지지/저항 후보만 (키 불필요) |
| `python -m src.analysis BTC/USDT [--tf 1h]` | Claude AI 분석 실행 + DB 저장 |
| `python -m src.backtest BTC/USDT --limit 1000 [--tf 1d]` | 규칙 기반 백테스트 (승률/MDD/수익률) |
| `python -m src.backtest BTC/USDT --walk-forward --folds 4` | 워크포워드(구간 분할 학습/검증) 백테스트 |
| `python -m src.backtest.ai_backtest submit BTC/USDT --points 20` | AI 실호출 배치 백테스트 제출 (Batches API, 과금 발생) |
| `python -m src.backtest.ai_backtest collect <batch_id>` | 위 배치 결과 채점 (완료까지 최대 24시간) |
| `python -m src.backtest.model_compare submit BTC/USDT --models claude-haiku-4-5,claude-sonnet-5` | 여러 모델 동일 시점 비교 제출 |
| `python -m src.backtest.model_compare compare <group_id>` | 모델별 비교 결과 출력 |
| `python -m src.performance` | 지난 분석을 실제 결과로 채점하고 AI 성과 통계 출력 |
| `python -m src.data.migrate` | DB 스키마 마이그레이션 수동 실행 (평소엔 자동) |
| `python -m pytest -q` | 단위 테스트 (79개) |

## 대시보드

- 종목 선택 → 캔들 + AI 작도(지지선·저항선·추세선·존) + 진입/손절/목표 라인 표시
- 타임프레임 선택(15분~1주) — 분석도 타임프레임별로 따로 저장됨
- "AI 분석 실행" 버튼으로 즉시 분석 (상위 타임프레임 추세를 함께 참고)
- **분석 히스토리**: 과거 분석을 골라 당시 작도를 차트에서 다시 확인, 결과 ✓/✗ 배지
- **에쿼티 커브** 미니 차트, 보유 포지션·최근 체결 내역, 미실현/실현 손익
- **스크리너 실행** — 프리셋(default/breakout/pullback/oversold_bounce) 선택 후 즉시 스캔
- **AI 판단 성과** 패널 — 매매 승률·평균 수익률·관망 적중률·확신도별 승률
- **리스크 설정 편집** — R:R 최소치, 포지션 사이징, 한도를 대시보드에서 바로 저장(`config.yaml` 갱신)
- 체결 마커(진입/청산), 실시간 현재가 + 봉 마감 자동 감지(재선택 없이 신규 캔들 이어짐, WebSocket)
- 외부에 노출할 경우 `.env`에 `DASHBOARD_USER`/`DASHBOARD_PASS`를 설정하면 Basic Auth 자동 활성화

## 트레이딩 기능

- **트레일링 스탑**: `config.yaml paper.trailing_pct` (기본 0=비활성) — 진입 후 유리한 방향
  극값 대비 이 %만큼 되돌리면 손절 발동
- **부분 익절**: `paper.partial_tp_pct` (기본 0=비활성) — 목표가 도달 시 이 비율만 청산하고
  손절을 본전으로 이동, 잔여 물량은 트레일링/수동 청산까지 유지
- **스크리너 프리셋**: `screener.presets`에 조건셋 여러 개 정의, `active_preset` 또는
  `--preset`/`?preset=`으로 선택 실행

## AI 판단 성과 추적

각 분석은 저장 시 그 시점 가격과 프롬프트 버전을 함께 기록하고, `performance.eval_after_candles`
(기본 12)개의 캔들이 지나면 자동으로 채점됩니다. 추가로 `performance.eval_windows`(예 `[12, 48]`)를
설정하면 단기/중기 성과를 별도(`evaluations` 테이블)로 채점해 `/api/performance/windows`에서
비교할 수 있습니다.

- **buy/sell**: 채점 구간에서 목표가·손절가 중 어디에 먼저 닿았는지로 승패 판정
  (한 캔들에서 둘 다 닿으면 보수적으로 손절 우선)
- **hold**: 가격 변동이 `hold_band_pct`(기본 3%) 이내면 관망 적중, 넘으면 놓친 움직임
- 확신도 구간별·모델별·**프롬프트 버전별** 승률을 집계 → "haiku로 충분한가", "프롬프트를
  바꾼 게 실제로 나아졌나"를 감이 아닌 데이터로 판단하는 근거가 됩니다.
- `src/backtest/ai_backtest.py`로 과거 시점에 실제 Claude 판단을 시켜(룩어헤드 없음) 검증하는
  것도 가능합니다 (Message Batches API, 별도 과금).

## 안전장치 (config.yaml `risk`)

AI 매매계획은 아래를 모두 통과해야 주문된다. 거부 사유는 DB에 기록되어 대시보드에 표시.

- 최소 확신도 0.6, 최소 R:R 1.5
- 1회 손실 허용 = 자본의 1% (포지션 사이징 자동 계산)
- 종목당 최대 20% 배분, 최대 5개 포지션, 일일 손실 5% 초과 시 신규 진입 중단
- 최소 주문 금액(`min_order_value`, 기본 10 — Upbit 등 KRW 거래소는 5000 이상 권장)

## 알림 (선택)

`.env`에 `TELEGRAM_BOT_TOKEN`과 `TELEGRAM_CHAT_ID`를 넣으면 주문 체결·청산 시
텔레그램 메시지가 자동 발송됩니다. 미설정 시 조용히 비활성화됩니다.
(봇 생성: 텔레그램 @BotFather / chat_id 확인: 봇에 메시지 후 `getUpdates` API)

## 운영

- **로그**: 콘솔 + `logs/<프로세스명>.log`에 자정 로테이션(14일 보관)으로 저장됩니다.
- **중복 실행 방지**: 오케스트레이터는 PID 파일 락을 사용 — 같은 모드(사이클/`--watch-only`)를
  실수로 두 번 띄우면 두 번째 프로세스는 즉시 종료됩니다.
- **재부팅 후 자동 시작(Windows)**: `scripts/register_scheduled_tasks.ps1`을 관리자 권한
  PowerShell에서 실행하면 오케스트레이터/대시보드가 작업 스케줄러에 등록되어 로그온 시
  자동 시작됩니다. 해제는 `scripts/unregister_scheduled_tasks.ps1`.

## 실거래 전환 (주의)

`src/trading/broker_base.py`의 `Broker` 인터페이스를 ccxt 주문 API로 구현한
`LiveBroker`를 만들어 오케스트레이터에 주입하면 된다. **백테스트와 장기간 모의투자로
검증하기 전에는 절대 실계좌를 연결하지 말 것.** 백테스트 결과가 보여주듯
단순 규칙은 시장 구간에 따라 손실이 날 수 있다. 체크리스트는 [ROADMAP.md](ROADMAP.md) §4 참고.

## 개선 계획

알려진 한계와 발전 방향은 [ROADMAP.md](ROADMAP.md) 참고.

## 구조

```
src/
├─ config.py             # config.yaml + .env 로더/저장
├─ logging_setup.py       # 콘솔 + 로테이션 파일 로그
├─ data/
│  ├─ exchange.py         # ccxt 래퍼 (레이트리밋/네트워크 오류 백오프 재시도)
│  ├─ store.py            # SQLite (분석·작도·주문·에쿼티·다중채점창)
│  └─ migrate.py          # DB 마이그레이션 CLI
├─ screener/               # 조건식 스크리너 (프리셋: default/breakout/pullback/oversold_bounce)
├─ analysis/
│  ├─ indicators.py       # RSI/MA/ATR, 스윙 클러스터링 지지/저항 후보
│  ├─ ai_analyst.py       # Claude 구조화 출력(작도+매매계획) + 프롬프트 캐싱 + sanity check
│  └─ evaluator.py        # AI 판단 성과 채점 (다중 채점창, 모델/프롬프트버전별 집계)
├─ trading/
│  ├─ risk.py             # R:R·사이징·한도 검증
│  ├─ paper_broker.py     # 모의 체결/청산/PnL, 트레일링 스탑, 부분 익절
│  └─ broker_base.py      # 실거래 전환용 인터페이스
├─ backtest/
│  ├─ backtester.py       # 규칙 기반 백테스트 + 워크포워드
│  ├─ ai_backtest.py      # AI 실호출 배치 백테스트 (Message Batches API)
│  └─ model_compare.py    # 모델 간 성과 비교
├─ orchestrator.py         # 주기 실행 루프, PID 락
└─ server/                 # FastAPI + lightweight-charts 대시보드 (설정 UI, Basic Auth)

scripts/                   # Windows 작업 스케줄러 등록/해제 스크립트
```
