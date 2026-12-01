# stock-league-feed

미국주식 모의투자 리그용 시세 피드와 매매 엔진.

- `feed-live` (GitHub Actions): 미국 프리마켓부터 애프터마켓까지 1분마다 시세(프리/애프터 포함), 5분봉, 환율, VIX, 공포탐욕지수를 받아 `data` 브랜치에 저장
- `feed-daily`: 2년치 일봉, 거래량, 종목 뉴스 헤드라인, 공포탐욕지수 히스토리를 `daily` 브랜치에 저장
- `league/`: 회계(broker), 차트 지표(indicators), 투자자별 규칙(strategies), 백테스트(backtest)

저장소에는 공개 시세와 뉴스 제목만 들어간다. 개인 계좌 정보는 커밋하지 않는다.

```
python -m league.backtest --history history.csv --start 2026-06-01
python -m league.backtest --synthetic 7
```
