# 개선 로드맵

> 2026-07-08 기준. 현재 시스템의 한계와 발전 방향 정리.
> 우선순위는 ★(높음) ~ ☆(아이디어) 표기.
> **2026-07-08 추가 세션에서 §2·§3·§5의 구현 가능한 항목을 모두 완료.** §4(실거래 체크리스트)는
> 시간 경과가 필요한 운영 항목이라 진행 불가, §6(아이디어)은 스펙이 없어 보류 — 아래 각 항목 참조.

## 현재 상태

동작함: 스크리닝(프리셋 선택 가능) → AI 분석(작도+매매계획, haiku, 프롬프트 캐싱 적용) →
리스크 검증 → 모의 체결(트레일링 스탑/부분 익절 옵션) → 대시보드(설정 편집 UI 포함) →
백테스트(규칙 근사 + AI 실호출 배치 + 워크포워드) → 단위테스트 79개.

## 1. 알려진 한계 (정직한 평가)

| 한계 | 내용 |
|---|---|
| 백테스트 ≠ AI 검증 | ~~해결~~ §3-2 `src/backtest/ai_backtest.py`로 실제 AI 판단 배치 백테스트 가능해짐(아직 실행 안 함 — 배치 제출은 API 비용 발생하므로 사용자가 직접 실행) |
| 캔들 실시간 갱신 없음 | ~~해결~~ 봉 마감 자동 감지로 재선택 없이 신규 캔들 이어짐 (§2) |
| 청산 감시 주기 | 손절/익절 체크가 오케스트레이터 주기(기본 60분)에 묶여 있어 급락 시 손절가보다 나쁜 가격에 청산될 수 있음 (`--watch-only` 3분 주기 모드로 완화 가능, 근본 해결은 아님) |
| 체결 모델 단순 | 고정 슬리피지 %, 부분체결 없음(트레일링/부분익절은 추가됨), 숏은 증거금 근사(현물 계정엔 실제 숏 없음) |
| 스크리너 = 단일 조건셋 | ~~해결~~ 프리셋 4종(default/breakout/pullback/oversold_bounce) 선택 가능 |
| 대시보드 무인증 | ~~해결~~ `DASHBOARD_USER`/`DASHBOARD_PASS` 설정 시 Basic Auth 활성화 (HTTPS는 별도 리버스 프록시 필요) |
| SQLite 동시성 | 오케스트레이터와 대시보드가 같은 DB를 써도 되지만, 다중 프로세스 대량 쓰기엔 부적합 (미해결) |
| 오케스트레이터 중복 실행 방지 없음 | ~~해결~~ PID 파일 락(`PidLock`)으로 같은 모드 중복 실행 차단 |

## 2. 단기 개선 — 전부 완료

- ✅ 에쿼티 커브 미니 차트 (사이드바)
- ✅ 청산 감시 분리 모드 (`--watch-only`, 3분 주기)
- ✅ 텔레그램 알림 (`.env` 토큰 설정 시 자동 활성화, `src/notify.py`)
- ✅ 실시간 캔들 갱신 (WebSocket 현재가로 마지막 캔들 update)
- ✅ 분석 히스토리 뷰 (과거 분석 선택 → 당시 작도 차트 표시)
- ✅ 대시보드 스크리너 실행 버튼 + 최근 체결 내역 패널
- ✅ 다중 타임프레임 분석 (상위 TF 지표를 프롬프트에 포함, `htf_context`)
- ✅ **스크리너 프리셋** (`config.yaml screener.presets`: default/breakout/pullback/oversold_bounce,
  대시보드 select + `/api/screen?preset=` + CLI `--preset`)
- ✅ **트레일링 스탑 / 부분 익절** (`paper.trailing_pct`, `paper.partial_tp_pct` — 기본 0=비활성)
- ✅ **새 캔들 폐합 감지** (WS 틱에서 타임프레임 경과 감지 → 재선택 없이 신규 캔들 추가)
- ✅ **분석 성과 배지** (히스토리 select에 ✓/✗/수익률 표시 — 이전 세션에 이미 구현되어 있었음)

## 3. 중기 개선

1. ✅ **AI 판단 성과 추적** — 확장 완료: `performance.eval_windows`(예 [12, 48])로 단기/중기
   분리 채점(`evaluations` 테이블, `evaluate_multi_window`), `/api/performance/windows`.
   `prompt_version`을 analyses에 기록해 프롬프트 버전별 승률(`by_prompt_version`) 비교 가능.
2. ✅ **AI 실호출 백테스트** — `src/backtest/ai_backtest.py`. Message Batches API로 과거 여러
   시점을 룩어헤드 없이 분석시켜 evaluator 규칙으로 채점.
   `python -m src.backtest.ai_backtest submit/collect`. **아직 실제로 실행해보지 않음** —
   배치 제출 시 API 과금이 발생하므로 사용자가 직접 원할 때 돌릴 것.
3. ✅ **프롬프트 캐싱** — `ai_analyst.py` 시스템 프롬프트에 `cache_control: ephemeral` 적용.
   **주의**: 현재 SYSTEM 프롬프트 길이가 짧아(haiku 최소 캐시 길이 2048 토큰 미만) 실질적인
   캐시 히트가 발생하지 않을 가능성이 높음 — 프롬프트가 커지거나 sonnet/opus(최소 1024 토큰)로
   전환할 때 효과가 나타남. 구조는 준비됐고, 무해하게 동작(짧으면 조용히 무시).
4. ✅ **모델 업그레이드 실험** — `src/backtest/model_compare.py`로 여러 모델을 동일 과거 시점에
   배치 제출/비교 (`submit`/`compare`). ai_backtest 재사용.
5. **Upbit(원화) 지원** — 부분 완료. `risk.min_order_value`를 config로 분리해 KRW 최소주문
   금액(5,000원) 설정 가능해짐. **미검증**: ccxt upbit의 `fetch_tickers()` 전체 조회 동작이나
   심볼 표기가 실제로 기대대로 동작하는지는 네트워크 접근 없이 확인 불가 — 전환 시 실사용 확인 필요.
6. ✅ **워크포워드 백테스트** — `src/backtest/backtester.py::walk_forward`. 구간을 N+1개로
   나눠 학습 구간에서 `min_risk_reward` 그리드서치 → 다음 구간에 적용해 검증.
   CLI: `python -m src.backtest <symbol> --walk-forward --folds 4`.
7. ✅ **웹 설정 UI** — `/api/config/full` GET/PUT으로 리스크 한도·스크리너 조건/프리셋 편집,
   대시보드 사이드바에 저장 버튼 추가. **주의**: 이미 실행 중인 오케스트레이터 프로세스는
   재시작 전까지 반영 안 됨(각자 시작 시 config를 한 번만 로드).

## 4. 실거래 전환 전 필수 체크리스트

> 순서대로 전부 통과 전에는 실계좌 연결 금지. **이번 세션에서 진행하지 않음** — 시간 경과가
> 필요한 운영 항목(1~3개월 모의투자)과 사용자의 자금/키 관련 결정이 필요해 코드 작업으로
> 대신할 수 없음.

- [ ] 모의투자 **최소 1~3개월** 운영, 성과 기준 정의 (예: MDD < 15%, 수익률 > 0)
- [ ] §3-1 성과 추적으로 AI 판단의 통계적 우위 확인
- [ ] `LiveBroker` 구현 (`broker_base.Broker` → ccxt `create_order`)
  - 거래소 최소주문단위/가격 정밀도 (`amount_to_precision`, `cost` 최소치)
  - 주문 실패/타임아웃 재시도, 잔고 실시간 동기화 (로컬 상태 ≠ 거래소 상태 대비)
  - 지정가 vs 시장가 전략, 미체결 주문 취소 로직
- [ ] **킬스위치**: 일일 손실 한도 도달 시 전 포지션 청산 + 프로세스 정지, 수동 긴급정지 명령
- [ ] API 키 권한 최소화 (출금 권한 절대 금지), IP 화이트리스트
- [ ] 소액(전체 자본의 5% 이하)으로 첫 1개월 운영

## 5. 기술 부채 / 운영 — 전부 완료

- ✅ 오케스트레이터 **중복 실행 방지 락** (`PidLock`, PID 파일 — Windows에서 `os.kill(pid,0)`이
  실제로 프로세스를 종료시키는 함정을 피해 `OpenProcess`/`TerminateProcess` 대신 핸들 존재
  여부로 생존 확인)
- ✅ 로그 파일 저장(`src/logging_setup.py`, `logs/<name>.log`, 자정 로테이션 14일 보관) + 콘솔 동시 출력
- ✅ DB 마이그레이션 도구 (`python -m src.data.migrate` — 컬럼 추가를 로그로 보여주며 idempotent)
- ✅ Windows 작업 스케줄러 등록 스크립트 (`scripts/register_scheduled_tasks.ps1` /
  `unregister_scheduled_tasks.ps1`) — **작성만 하고 실행하지 않음**, 실제 등록은 시스템 변경이라
  사용자가 직접 실행할 것
- ✅ 대시보드 서버 엔드포인트 테스트 (`tests/test_server.py`, `tests/test_dashboard_auth.py` — 16+4건)
- ✅ 대시보드 외부 접근 시 인증 (`DASHBOARD_USER`/`DASHBOARD_PASS` Basic Auth, HTTPS는 리버스
  프록시에서 별도 구성 필요)
- ✅ ccxt 레이트리밋 초과 대비 백오프 (`Exchange._retry` — RateLimitExceeded/NetworkError/
  ExchangeNotAvailable에 지수 백오프 재시도)

## 6. 아이디어 (☆ 장기) — 진행하지 않음 (스펙 미정)

- 뉴스/공포탐욕지수 등 보조 데이터를 AI 프롬프트에 추가
- 여러 전략(스크리너 프리셋 × 리스크 설정)을 가상 계좌 여러 개로 병렬 운영해 비교
- AI에게 자신의 과거 분석·결과 요약을 함께 제공 (자기 성과 피드백 루프)
- 포트폴리오 수준 판단: 개별 코인이 아니라 "지금 시장에 노출을 늘릴 때인가"를 상위 판단으로 추가
