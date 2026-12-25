"""전 종목 스크리너(src/screener.py · src/screen_excel.py · screen.py) 테스트 — 네트워크 없음."""

from __future__ import annotations

import datetime as dt

import pytest
from openpyxl import load_workbook

import screen
from src import screener
from src.models import SubCheck
from src.screen_excel import write_excel
from src.screener import NEAR, PASS, UniverseItem
from tests.conftest import (
    SAMSUNG_A_EPS, SAMSUNG_A_PERIODS, SAMSUNG_A_REVENUE, SAMSUNG_A_ROE,
    SAMSUNG_Q_EPS, SAMSUNG_Q_PERIODS, SAMSUNG_Q_REVENUE, SAMSUNG_Q_ROE, make_finance,
)

ITEM = UniverseItem("005930", "삼성전자", "KOSPI", 15_375_713.0 * 1e8)


def stock(code, name, end="stock", cap="1,000"):
    return {"itemCode": code, "stockName": name, "stockEndType": end, "marketValue": cap}


def finance_payloads(q_roe=None, q_revenue=None):
    q = make_finance(SAMSUNG_Q_PERIODS, {"매출액": q_revenue or SAMSUNG_Q_REVENUE,
                                         "EPS": SAMSUNG_Q_EPS, "ROE": q_roe or SAMSUNG_Q_ROE})
    a = make_finance(SAMSUNG_A_PERIODS, {"매출액": SAMSUNG_A_REVENUE, "EPS": SAMSUNG_A_EPS,
                                         "ROE": SAMSUNG_A_ROE})
    return {"quarter": q, "annual": a}


@pytest.fixture
def fake_finance(monkeypatch):
    def install(**kw):
        payloads = finance_payloads(**kw)
        monkeypatch.setattr(screener.naver, "finance", lambda code, period: payloads[period])
    return install


class Test대상종목:
    def test_ETF_우선주_스팩은_뺀다(self):
        payload = {"stocks": [
            stock("005930", "삼성전자"), stock("069500", "KODEX 200", end="etf"),
            stock("005935", "삼성전자우"), stock("123450", "엔에이치스팩34호"),
            stock("000660", "SK하이닉스", cap="12,316,101"),
        ]}
        items = screener.parse_universe(payload, "KOSPI")
        assert [i.name for i in items] == ["삼성전자", "SK하이닉스"]
        assert items[1].cap == 12_316_101.0 * 1e8   # 억원 → 원
        assert items[0].ref.market == "코스피" and items[0].ref.region == "KR"

    def test_이름에_우가_들어가도_보통주면_남긴다(self):
        items = screener.parse_universe({"stocks": [stock("093240", "에코글로우")]}, "KOSDAQ")
        assert len(items) == 1

    def test_페이지를_끝까지_받는다(self, monkeypatch):
        pages = {1: [stock("000010", "가")], 2: [stock("000020", "나")], 3: []}
        calls = []

        def market_list(market, page, size):
            calls.append((market, page))
            return {"stocks": pages[page]}
        monkeypatch.setattr(screener.naver, "market_list", market_list)
        monkeypatch.setattr(screener, "fetch_kr_sectors", lambda: {"000010": "반도체와반도체장비"})
        items, notes = screener.fetch_universe(("KOSDAQ",))
        assert notes == []
        assert [i.name for i in items] == ["가", "나"]
        assert calls == [("KOSDAQ", 1), ("KOSDAQ", 2), ("KOSDAQ", 3)]
        assert [i.sector for i in items] == ["반도체와반도체장비", ""]   # 업종에 없으면 빈칸


class Test한국섹터:
    def test_업종별_종목을_모두_받아_코드로_묶는다(self, monkeypatch):
        groups = {"groups": [{"no": 278, "name": "반도체와반도체장비", "totalCount": 3},
                             {"no": 25, "name": "기타", "totalCount": 1}]}
        stocks = {(278, 1): [stock("000660", "SK하이닉스"), stock("005930", "삼성전자")],
                  (278, 2): [stock("042700", "한미반도체")],
                  (25, 1): [stock("069500", "KODEX 200", end="etf")]}
        monkeypatch.setattr(screener.naver, "industries", lambda: groups)
        monkeypatch.setattr(screener.naver, "industry_stocks", lambda no, page, size=100: {
            "stocks": stocks.get((no, page), []), "totalCount": groups["groups"][0 if no == 278 else 1]["totalCount"]})
        monkeypatch.setattr(screener, "PAGE_SIZE", 2)
        sectors = screener.fetch_kr_sectors()
        assert sectors == {"000660": "반도체와반도체장비", "005930": "반도체와반도체장비",
                           "042700": "반도체와반도체장비", "069500": "기타"}

    def test_업종_조회가_실패해도_스크리닝은_계속(self, monkeypatch):
        def boom():
            raise screener.naver.NaverFetchError("HTTP 500")
        monkeypatch.setattr(screener.naver, "industries", boom)
        assert screener.fetch_kr_sectors() == {}


class Test상태분류:
    def check(self, code, passed):
        return SubCheck(code, code, "", passed)

    def test_C2_판단불가는_통과를_막지_않는다(self):
        status, failed, unknown = screener.classify(
            [self.check("C1", True), self.check("C2", None), self.check("A1", True)])
        assert status == PASS and unknown == []

    def test_다른_조건의_판단불가는_근접(self):
        status, _, unknown = screener.classify([self.check("C1", True), self.check("A1", None)])
        assert status == NEAR and unknown == ["A1"]

    def test_불합격_1개는_근접_2개는_탈락(self):
        assert screener.classify([self.check("C4", False), self.check("A1", True)])[0] == NEAR
        assert screener.classify([self.check("C4", False), self.check("A3", False)])[0] == screener.FAIL


class Test1차판정:
    def test_삼성_fixture_는_통과(self, fake_finance):
        fake_finance()
        r = screener.screen_ca(ITEM)
        assert r.status == PASS, r.detail
        assert r.latest_quarter == "2026.03"
        assert round(r.eps_yoy, 1) == round((6993 / 1186 - 1) * 100, 1)
        assert round(r.revenue_yoy, 1) == round((1_338_734 / 791_405 - 1) * 100, 1)
        assert r.roe == 19.16
        assert "C1" in r.detail and "A3" in r.detail

    def test_ROE_미달_하나면_근접(self, fake_finance):
        fake_finance(q_roe={**SAMSUNG_Q_ROE, "202603": "10.00"})
        r = screener.screen_ca(ITEM)
        assert r.status == NEAR and r.failed == ["A3"]

    def test_매출도_정체면_탈락(self, fake_finance):
        fake_finance(q_roe={**SAMSUNG_Q_ROE, "202603": "10.00"},
                     q_revenue={**SAMSUNG_Q_REVENUE, "202603": "800,000"})
        r = screener.screen_ca(ITEM)
        assert r.status == screener.FAIL and set(r.failed) == {"C4", "A3"}

    def test_조회_실패는_오류로_기록하고_계속(self, monkeypatch):
        def boom(code, period):
            raise RuntimeError("HTTP 500")
        monkeypatch.setattr(screener.naver, "finance", boom)
        r = screener.screen_ca(ITEM)
        assert r.status == screener.ERROR and "500" in r.error


class Test실행:
    def universe(self):
        return [UniverseItem(f"{i:05d}0", f"종목{i}", "KOSPI", cap) for i, cap in enumerate([900, 500, 100])]

    def test_시총_하한과_개수_제한(self, fake_finance):
        fake_finance()
        r = screener.run(universe=self.universe(), min_cap=200, limit=1, deep=False, progress=lambda m: None)
        assert r.universe == 1 and [x.item.name for x in r.ca] == ["종목0"]

    def test_2차는_통과_종목만(self, fake_finance, monkeypatch):
        fake_finance()
        seen = []
        monkeypatch.setattr(screener, "deep_check",
                            lambda item: seen.append(item.code) or screener.DeepResult(item, summary="미충족"))
        r = screener.run(universe=self.universe(), deep=True, progress=lambda m: None)
        assert len(seen) == len(r.by_status(PASS)) == 3

    def test_중단하면_그때까지_결과를_돌려준다(self, monkeypatch):
        calls = {"n": 0}

        def screen_ca(item):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
            return screener.CaResult(item, PASS)
        monkeypatch.setattr(screener, "screen_ca", screen_ca)
        r = screener.run(universe=self.universe(), deep=False, progress=lambda m: None)
        assert r.interrupted and len(r.ca) == 1


class Test엑셀:
    def test_시트와_행(self, tmp_path, fake_finance, monkeypatch):
        fake_finance()
        items = [ITEM, UniverseItem("000660", "SK하이닉스", "KOSPI", 1.0, sector="반도체와반도체장비")]
        verdicts = dict.fromkeys("CANSLIM", "합격")
        monkeypatch.setattr(screener, "deep_check", lambda item: screener.DeepResult(
            item, summary="CANSLIM 충족", tally="합격 7", qualified=item.code == "005930",
            verdicts=verdicts, opinion="🟢 매수", base_gap=12.3))
        result = screener.run(universe=items, deep=True, progress=lambda m: None)
        path = write_excel(result, tmp_path / "out.xlsx")

        wb = load_workbook(path)
        assert wb.sheetnames == ["요약", "CANSLIM 충족", "C·A 통과", "C·A 근접"]
        qualified = list(wb["CANSLIM 충족"].iter_rows(min_row=2, values_only=True))
        assert [row[1] for row in qualified] == ["삼성전자"]
        passed = wb["C·A 통과"]
        assert passed.max_row == 3                     # 머리글 + 2종목
        head = [c.value for c in passed[1]]
        c_col = head.index("C") + 1
        assert passed.cell(row=2, column=c_col).fill.fgColor.rgb.endswith("D7F2DF")  # 합격 초록
        assert head[:4] == ["시장", "종목명", "코드", "섹터"]
        rows = {r[1]: r for r in passed.iter_rows(min_row=2, values_only=True)}
        assert rows["SK하이닉스"][3] == "반도체와반도체장비"
        eps_col = head.index("C1 분기 EPS 전년비") + 1
        assert passed.cell(row=2, column=eps_col).number_format.startswith("+#,##0.0")  # % 서식이 밀리지 않음
        near_head = [c.value for c in wb["C·A 근접"][1]]
        assert "섹터" in near_head
        summary = {r[0]: r[1] for r in wb["요약"].iter_rows(values_only=True)}
        assert summary["2차 CANSLIM 충족"].startswith("1개")
        assert "+17%" in summary["1차 기준 (웹앱과 같음)"]


class Test실행파일:
    def test_같은_날_파일은_덮어쓰지_않는다(self, tmp_path, monkeypatch):
        monkeypatch.setattr(screen, "OUT_DIR", tmp_path)
        day = dt.date(2026, 10, 9)
        first = screen.output_path(day)
        first.write_bytes(b"x")
        assert screen.output_path(day).name == "CANSLIM_스크리닝_KR_2026-10-09_2.xlsx"

    def test_한국_파일_이름에도_KR_이_붙는다(self, tmp_path, monkeypatch):
        monkeypatch.setattr(screen, "OUT_DIR", tmp_path)
        assert screen.output_path(dt.date(2026, 10, 9)).name == "CANSLIM_스크리닝_KR_2026-10-09.xlsx"

    def test_미국_명단을_못_받으면_한국어로_알리고_엑셀은_만들지_않는다(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(screen, "OUT_DIR", tmp_path)

        def fail(**kw):
            raise screener.UsListError("야후가 응답하지 않아 미국 종목 명단을 받지 못했습니다.")
        monkeypatch.setattr(screener, "run", fail)
        assert screen.main(["--market", "US", "--no-open"]) == 1
        out = capsys.readouterr().out
        assert "야후가 응답하지 않아" in out and "Traceback" not in out
        assert list(tmp_path.iterdir()) == []

    def test_옵션(self):
        args = screen.parse_args(["--market", "KOSDAQ", "--limit", "5", "--min-cap", "1000", "--no-deep"])
        assert (args.market, args.limit, args.min_cap, args.no_deep) == ("KOSDAQ", 5, 1000.0, True)


# ------------------------------------------------------------------ 미국

def us_quote(symbol, name, cap=5e9, kind="EQUITY"):
    return {"symbol": symbol, "longName": name, "marketCap": cap, "quoteType": kind}


class Test미국대상:
    def test_보통주만_시총순(self):
        quotes = [
            us_quote("AAPL", "Apple Inc.", 3e12), us_quote("TSM", "Taiwan Semiconductor", 9e11),
            us_quote("BRK-B", "Berkshire Hathaway Inc.", 1e12),
            us_quote("JPM-PC", "JPMorgan Chase & Co."),          # 우선주
            us_quote("ACHR-WT", "Archer Aviation Inc."),         # 워런트
            us_quote("JPC", "Nuveen Preferred & Income Opportunities Fund"),
            us_quote("AACIU", "Some Acquisition", None),         # 시가총액 없음
            us_quote("SPY", "SPDR S&P 500", 6e11, kind="ETF"),
            us_quote("U", "Unity Software Inc."),
        ]
        items = screener.parse_universe_us(quotes, {})
        assert [i.code for i in items] == ["AAPL", "BRK-B", "TSM", "U"]
        assert items[0].region == "US" and items[0].currency == "USD"
        assert items[0].ref.region == "US" and items[0].cap == 3e12

    def test_긴_이름이_없으면_짧은_이름이나_기호를_쓴다(self):
        quotes = [{"symbol": "AAA", "shortName": "Aaa Inc", "marketCap": 2.0, "quoteType": "EQUITY"},
                  {"symbol": "BBB", "marketCap": 1.0, "quoteType": "EQUITY"}]
        assert [i.name for i in screener.parse_universe_us(quotes, {})] == ["Aaa Inc", "BBB"]

    def test_섹터는_한국어로(self):
        quotes = [us_quote("AAPL", "Apple Inc.", 3e12), us_quote("JPM", "JPMorgan", 2e12), us_quote("NEW", "New", 1e12)]
        items = screener.parse_universe_us(quotes, {"AAPL": "Technology", "JPM": "Financial Services"})
        assert [i.sector for i in items] == ["기술", "금융", ""]

    def test_시총_하한은_억달러_단위(self):
        assert screen.min_cap_base("US", None) == 20e8        # 기본 20억 달러
        assert screen.min_cap_base("US", 100) == 100e8
        assert screen.min_cap_base("ALL", None) == 0.0
        assert screen.min_cap_base("KOSPI", 1000) == 1000e8   # 1,000억원

    def test_결과_파일_이름(self, tmp_path, monkeypatch):
        monkeypatch.setattr(screen, "OUT_DIR", tmp_path)
        assert screen.output_path(dt.date(2026, 10, 9), us=True).name == "CANSLIM_스크리닝_US_2026-10-09.xlsx"


class Test미국판정:
    def test_야후_재무로_1차(self, monkeypatch, quarterly, annual):
        monkeypatch.setattr(screener.yahoo, "load_financials", lambda code: (quarterly, annual))
        r = screener.screen_ca(UniverseItem("NVDA", "NVIDIA", "US", 4e12))
        assert r.status == PASS and "$" in r.detail     # 금액이 달러로 표시된다

    def test_I만_판단불가면_조건부_충족(self):
        from src.models import CanslimItem, CanslimResult, Verdict
        items = [CanslimItem(L, L, "", "", Verdict.PASS) for L in "CANSLM"]
        items.insert(5, CanslimItem("I", "I", "", "", Verdict.UNKNOWN))
        assert screener._qualified_ex_i(CanslimResult(items=items))
        items[0] = CanslimItem("C", "C", "", "", Verdict.FAIL)
        assert not screener._qualified_ex_i(CanslimResult(items=items))

    def test_엑셀은_달러_단위와_조건부_충족(self, tmp_path, monkeypatch, quarterly, annual):
        monkeypatch.setattr(screener.yahoo, "load_financials", lambda code: (quarterly, annual))
        monkeypatch.setattr(screener, "US_INTERVAL", 0)
        monkeypatch.setattr(screener, "deep_check", lambda item: screener.DeepResult(
            item, summary="미충족 (자료 부족)", qualified=False, qualified_ex_i=True))
        result = screener.run(universe=[UniverseItem("NVDA", "NVIDIA", "US", 4.2e12)],
                              progress=lambda m: None)
        wb = load_workbook(write_excel(result, tmp_path / "us.xlsx", currency="USD"))
        head = [c.value for c in wb["C·A 통과"][1]]
        assert "시가총액(백만$)" in head
        assert wb["C·A 통과"].cell(row=2, column=head.index("시가총액(백만$)") + 1).value == 4_200_000
        assert [r[1] for r in wb["CANSLIM 충족"].iter_rows(min_row=2, values_only=True)] == ["NVIDIA"]
        summary = {r[0]: r[1] for r in wb["요약"].iter_rows(values_only=True)}
        assert "I 기관 수급을 뺀" in summary["2차 CANSLIM 충족"]


class Test야후재무저장:
    def test_저장본이_있으면_야후를_부르지_않는다(self, tmp_path, monkeypatch, quarterly, annual):
        import json
        from src import yahoo
        path = tmp_path / "NVDA.json"
        path.write_text(json.dumps({"q": yahoo._table_to_dict(quarterly), "a": yahoo._table_to_dict(annual)}),
                        encoding="utf-8")
        import yfinance
        monkeypatch.setattr(yfinance, "Ticker", lambda s: (_ for _ in ()).throw(AssertionError("호출됨")))
        q, a = yahoo.load_financials("NVDA", cache_dir=tmp_path)
        assert [p.key for p in q.periods] == [p.key for p in quarterly.periods]
        assert q.rows == quarterly.rows and a.money_unit == annual.money_unit


class Test야후재무_빈값:
    def test_매출과_EPS가_통째로_비면_오류로_보고_저장하지_않는다(self, tmp_path, monkeypatch):
        """2026-12 야후 변경 때 기간만 있고 매출·EPS 줄이 빠진 표가 와서 전 종목이 '근접'으로 나왔다."""
        import pandas as pd
        import yfinance
        from src import yahoo
        frame = pd.DataFrame({pd.Timestamp("2026-09-30"): [1.0], pd.Timestamp("2026-06-30"): [1.0]},
                             index=["Net Income"])

        class FakeTicker:
            quarterly_income_stmt = income_stmt = quarterly_balance_sheet = frame

            def __init__(self, symbol):
                pass
        monkeypatch.setattr(yfinance, "Ticker", FakeTicker)
        with pytest.raises(yahoo.YahooFetchError, match="매출"):
            yahoo.load_financials("AAPL", cache_dir=tmp_path)
        assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------ 미국 명단: 재시도 · 저장본

US_QUOTES = [us_quote("AAPL", "Apple Inc.", 3e12), us_quote("NVDA", "NVIDIA Corporation", 4e12)]


def fake_yahoo(monkeypatch, outcomes, sector_error=None):
    """전체 명단 요청에 outcomes 를 차례로 돌려준다 — 예외면 던진다. 섹터 요청은 기술=NVDA 만."""
    calls = []

    def us_quotes(sector=None):
        if sector:
            if sector_error:
                raise sector_error
            return [US_QUOTES[1]] if sector == "Technology" else []
        calls.append(1)
        out = outcomes[min(len(calls), len(outcomes)) - 1]
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(screener.yahoo, "us_quotes", us_quotes)
    return calls


def no_sleep(seconds):
    pass


@pytest.fixture
def saved_list(tmp_path, monkeypatch):
    """12월 5일에 한 번 성공해 저장된 명단."""
    import os
    cache = tmp_path / "us.json"
    fake_yahoo(monkeypatch, [US_QUOTES])
    screener.fetch_universe_us(cache_path=cache, sleep=no_sleep)
    stamp = dt.datetime(2026, 12, 5, 7, 30).timestamp()
    os.utime(cache, (stamp, stamp))
    return cache


class Test미국명단:
    def test_받으면_저장해_두고_주의사항은_없다(self, tmp_path, monkeypatch):
        fake_yahoo(monkeypatch, [US_QUOTES])
        cache = tmp_path / "us.json"
        items, note = screener.fetch_universe_us(cache_path=cache, sleep=no_sleep)
        assert [(i.code, i.sector) for i in items] == [("NVDA", "기술"), ("AAPL", "")] and note == ""
        assert cache.exists()

    def test_무응답이면_다시_시도한다(self, tmp_path, monkeypatch):
        calls = fake_yahoo(monkeypatch, [TimeoutError("t"), TimeoutError("t"), US_QUOTES])
        items, note = screener.fetch_universe_us(cache_path=tmp_path / "us.json", sleep=no_sleep)
        assert len(calls) == 3 and len(items) == 2 and note == ""

    def test_섹터만_실패하면_섹터를_비우고_계속(self, tmp_path, monkeypatch):
        fake_yahoo(monkeypatch, [US_QUOTES], sector_error=TimeoutError("t"))
        items, note = screener.fetch_universe_us(cache_path=tmp_path / "us.json", sleep=no_sleep)
        assert [i.sector for i in items] == ["", ""]

    def test_끝내_실패하면_저장본을_쓰고_날짜를_알린다(self, saved_list, monkeypatch):
        calls = fake_yahoo(monkeypatch, [ConnectionError("끊김")])
        items, note = screener.fetch_universe_us(cache_path=saved_list, sleep=no_sleep)
        assert len(calls) == screener.US_LIST_ATTEMPTS
        assert [(i.code, i.name, i.cap, i.sector) for i in items] == [
            ("NVDA", "NVIDIA Corporation", 4e12, "기술"), ("AAPL", "Apple Inc.", 3e12, "")]
        assert "2026-12-05" in note and "야후" in note

    def test_저장본도_없으면_한국어_오류(self, tmp_path, monkeypatch):
        fake_yahoo(monkeypatch, [TimeoutError("t")])
        with pytest.raises(screener.UsListError, match="야후"):
            screener.fetch_universe_us(cache_path=tmp_path / "us.json", sleep=no_sleep)

    def test_저장본이_깨졌으면_한국어_오류(self, tmp_path, monkeypatch):
        cache = tmp_path / "us.json"
        cache.write_text('[{"엉뚱": 1}]', encoding="utf-8")
        fake_yahoo(monkeypatch, [TimeoutError("t")])
        with pytest.raises(screener.UsListError):
            screener.fetch_universe_us(cache_path=cache, sleep=no_sleep)

    def test_빈_명단은_저장본을_덮어쓰지_않는다(self, saved_list, monkeypatch):
        before = saved_list.read_bytes()
        fake_yahoo(monkeypatch, [[]])
        items, note = screener.fetch_universe_us(cache_path=saved_list, sleep=no_sleep)
        assert len(items) == 2 and note
        assert saved_list.read_bytes() == before

    def test_주의사항은_결과와_엑셀_요약에_남는다(self, tmp_path, monkeypatch, quarterly, annual):
        monkeypatch.setattr(screener.yahoo, "load_financials", lambda code: (quarterly, annual))
        monkeypatch.setattr(screener, "US_INTERVAL", 0)
        note = "야후가 응답하지 않아 2026-12-05 에 받아 둔 명단을 썼습니다."
        monkeypatch.setattr(screener, "fetch_universe",
                            lambda markets: ([UniverseItem("NVDA", "NVIDIA", "US", 4.2e12)], [note]))
        result = screener.run(markets=("US",), deep=False, progress=lambda m: None)
        assert result.notes == [note]
        wb = load_workbook(write_excel(result, tmp_path / "us.xlsx", currency="USD"))
        summary = {r[0]: r[1] for r in wb["요약"].iter_rows(values_only=True)}
        assert summary["종목 명단"] == note


class Test야후명단:
    def fake_screen(self, monkeypatch, pages, total):
        import yfinance
        offsets = []

        def screen_(query, size, offset, **kw):
            offsets.append(offset)
            return {"total": total, "quotes": pages.get(offset, [])}
        monkeypatch.setattr(yfinance, "screen", screen_)
        return offsets

    def test_페이지를_끝까지_받는다(self, monkeypatch):
        from src import yahoo
        monkeypatch.setattr(yahoo, "US_PAGE_SIZE", 2)
        pages = {0: [us_quote("A", "A"), us_quote("B", "B")], 2: [us_quote("C", "C")]}
        offsets = self.fake_screen(monkeypatch, pages, total=3)
        assert [q["symbol"] for q in yahoo.us_quotes()] == ["A", "B", "C"]
        assert offsets == [0, 2]

    def test_중간에_끊긴_명단은_오류로_본다(self, monkeypatch):
        from src import yahoo
        monkeypatch.setattr(yahoo, "US_PAGE_SIZE", 2)
        self.fake_screen(monkeypatch, {0: [us_quote("A", "A"), us_quote("B", "B")]}, total=100)
        with pytest.raises(ValueError):
            yahoo.us_quotes()
