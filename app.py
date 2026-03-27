"""
한국 주식 차트 분석 시스템 - Flask 백엔드
지원: KOSPI (.KS), KOSDAQ (.KQ) 종목
기능: 캔들차트, 기술적 지표, 매매신호, 캔들패턴, 투자기간별 전략
"""

import sys, io
# Windows 콘솔 인코딩 오류 방지 (한글·특수문자 print 가능)
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from flask import Flask, jsonify, request, send_file
import yfinance as yf
import json, os, threading
from datetime import datetime, timedelta
import pandas as pd
import numpy as np

app = Flask(__name__)

PORTFOLIO_FILE   = 'portfolio.json'
ALERTS_FILE      = 'alerts.json'
STOCK_CACHE_FILE = 'stock_cache.json'
RECO_CACHE_FILE  = 'reco_cache.json'
RECO_HISTORY_FILE = 'reco_history.json'

# ════════════════════════════════════════════════
# 섹터 정의 (섹터명 → [(티커, 한글명), ...])
# ════════════════════════════════════════════════
SECTOR_STOCKS = {
    '반도체': [('005930.KS','삼성전자'),('000660.KS','SK하이닉스'),('042700.KS','한미반도체')],
    '자동차': [('005380.KS','현대차'),('000270.KS','기아'),('012330.KS','현대모비스')],
    '2차전지': [('373220.KS','LG에너지솔루션'),('006400.KS','삼성SDI'),('247540.KQ','에코프로비엠')],
    '바이오': [('207940.KS','삼성바이오로직스'),('068270.KS','셀트리온'),('000100.KS','유한양행')],
    'IT·인터넷': [('035420.KS','NAVER'),('035720.KS','카카오'),('259960.KS','크래프톤')],
    '금융·보험': [('105560.KS','KB금융'),('055550.KS','신한지주'),('086790.KS','하나금융지주')],
    '조선': [('009540.KS','HD한국조선해양'),('329180.KS','HD현대중공업'),('010140.KS','삼성중공업')],
    '철강·소재': [('005490.KS','POSCO홀딩스'),('004020.KS','현대제철'),('051910.KS','LG화학')],
    '방산·항공': [('012450.KS','한화에어로스페이스'),('064350.KS','현대로템'),('047050.KS','포스코인터내셔널')],
    '유통·소비': [('069960.KS','현대백화점'),('004170.KS','신세계'),('139480.KS','이마트')],
}

# 섹터 캐시 (period → {data, timestamp})
_sector_cache = {}

# ════════════════════════════════════════════════
# 선물/지수/환율 종목 정의
# ════════════════════════════════════════════════
FUTURES_GROUPS = [
    {'id': 'kr_index', 'name': '🇰🇷 국내 지수', 'items': [
        ('^KS11',    'KOSPI'),
        ('^KQ11',    'KOSDAQ'),
    ]},
    {'id': 'us_future', 'name': '📊 미국 선물', 'items': [
        ('ES=F',     'S&P500 선물'),
        ('NQ=F',     'NASDAQ 선물'),
        ('YM=F',     'DOW 선물'),
        ('RTY=F',    '러셀2000 선물'),
    ]},
    {'id': 'global', 'name': '🌍 해외 주요 지수', 'items': [
        ('^GSPC',    'S&P 500'),
        ('^IXIC',    'NASDAQ'),
        ('^DJI',     '다우존스'),
        ('^N225',    '니케이225'),
        ('^HSI',     '항셍'),
        ('^GDAXI',   'DAX'),
        ('^FTSE',    'FTSE100'),
        ('^STI',     '싱가포르STI'),
    ]},
    {'id': 'commodity', 'name': '🛢️ 원자재', 'items': [
        ('CL=F',     'WTI 원유'),
        ('BZ=F',     '브렌트유'),
        ('GC=F',     '금'),
        ('SI=F',     '은'),
        ('NG=F',     '천연가스'),
        ('HG=F',     '구리'),
    ]},
    {'id': 'forex', 'name': '💱 환율', 'items': [
        ('KRW=X',    'USD/KRW'),
        ('JPY=X',    'USD/JPY'),
        ('EURUSD=X', 'EUR/USD'),
        ('GBPUSD=X', 'GBP/USD'),
        ('CNY=X',    'USD/CNY'),
    ]},
    {'id': 'bond', 'name': '📋 미국 채권', 'items': [
        ('^TNX',     '미국 10년 국채'),
        ('^TYX',     '미국 30년 국채'),
        ('^FVX',     '미국 5년 국채'),
        ('ZB=F',     '미국채30Y 선물'),
    ]},
    {'id': 'crypto', 'name': '🪙 암호화폐', 'items': [
        ('BTC-USD',  '비트코인'),
        ('ETH-USD',  '이더리움'),
        ('XRP-USD',  '리플'),
    ]},
]

# 선물 캐시 (2분)
_futures_cache = {'data': None, 'ts': 0}

# ════════════════════════════════════════════════
# 전종목 DB  (KOSPI + KOSDAQ + ETF)
# ════════════════════════════════════════════════
_stock_list = []
_db_ready   = False

# ── KRX OpenAPI 직접 호출 (FinanceDataReader Python 3.12 호환 문제 우회) ──
def _krx_fetch_stocks(market: str) -> list:
    """KRX OpenAPI → KOSPI/KOSDAQ 종목 목록 (requests만 사용)"""
    import requests as _req
    mkt_id = 'STK' if market == 'KOSPI' else 'KSQ'
    suffix = '.KS' if market == 'KOSPI' else '.KQ'
    url = 'http://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd'
    payload = {
        'bld':          'dbms/MDC/STAT/standard/MDCSTAT01901',
        'locale':       'ko_KR',
        'mktId':        mkt_id,
        'trdDd':        datetime.now().strftime('%Y%m%d'),
        'money':        '1',
        'csvxls_isNo':  'false',
    }
    headers = {
        'Referer':    'http://data.krx.co.kr/contents/MDC/MDI/mdMain/10060/MDCMDI10060.cmd',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    }
    resp = _req.post(url, data=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    rows = resp.json().get('OutBlock_1', [])
    result = []
    for it in rows:
        code = str(it.get('ISU_SRT_CD', '')).strip()
        name = str(it.get('ISU_ABBRV', '')).strip()
        if len(code) == 6 and name:
            result.append({'code': code, 'name': name,
                           'ticker': code + suffix, 'market': market,
                           'marcap': float(it.get('MKTCAP', 0) or 0)})
    return result


def _krx_fetch_etf() -> list:
    """KRX OpenAPI → ETF 목록"""
    import requests as _req
    url = 'http://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd'
    payload = {
        'bld':         'dbms/MDC/STAT/standard/MDCSTAT04301',
        'locale':      'ko_KR',
        'trdDd':       datetime.now().strftime('%Y%m%d'),
        'money':       '1',
        'csvxls_isNo': 'false',
    }
    headers = {
        'Referer':    'http://data.krx.co.kr/contents/MDC/MDI/mdMain/10060/MDCMDI10060.cmd',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    }
    resp = _req.post(url, data=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    rows = resp.json().get('OutBlock_1', [])
    result = []
    for it in rows:
        code = str(it.get('ISU_SRT_CD', '')).strip()
        name = str(it.get('ISU_ABBRV', '')).strip()
        if len(code) == 6 and name:
            result.append({'code': code, 'name': name,
                           'ticker': code + '.KS', 'market': 'ETF',
                           'marcap': float(it.get('MKTCAP', 0) or 0)})
    return result


def _load_cache():
    """stock_cache.json에서 종목 목록 로드"""
    global _stock_list, _db_ready
    if os.path.exists(STOCK_CACHE_FILE):
        try:
            with open(STOCK_CACHE_FILE, 'r', encoding='utf-8') as f:
                _stock_list = json.load(f)
            print(f'[종목DB] 캐시 로드: {len(_stock_list)}개')
            _db_ready = True
            return True
        except Exception as e:
            print(f'[종목DB] 캐시 로드 실패: {e}')
    return False


def _refresh_from_fdr():
    """KRX API(우선) → FinanceDataReader(폴백) 으로 전종목+ETF 갱신"""
    global _stock_list, _db_ready
    try:
        result = []
        # ── 1차: KRX OpenAPI ──
        for market in ['KOSPI', 'KOSDAQ']:
            try:
                items = _krx_fetch_stocks(market)
                result.extend(items)
                print(f'[종목DB] {market} {len(items)}개 (KRX API)')
            except Exception as e1:
                print(f'[종목DB] {market} KRX API 실패: {e1} → FDR 폴백')
                # 2차: FinanceDataReader 폴백
                try:
                    import FinanceDataReader as fdr
                    suffix = '.KS' if market == 'KOSPI' else '.KQ'
                    df = fdr.StockListing(market)
                    df = df.dropna(subset=['Code', 'Name'])
                    df['Code'] = df['Code'].astype(str).str.strip()
                    df['Name'] = df['Name'].astype(str).str.strip()
                    df = df[df['Code'].str.len() == 6]
                    for _, row in df.iterrows():
                        result.append({'code': row['Code'], 'name': row['Name'],
                                       'ticker': row['Code'] + suffix, 'market': market,
                                       'marcap': float(row.get('Marcap') or 0)})
                    print(f'[종목DB] {market} {len(df)}개 (FDR 폴백)')
                except Exception as e2:
                    print(f'[종목DB] {market} FDR 폴백도 실패: {e2}')

        # ── ETF: KRX API → FDR 폴백 ──
        try:
            etf_items = _krx_fetch_etf()
            existing_codes = {s['code'] for s in result}
            added = [e for e in etf_items if e['code'] not in existing_codes]
            result.extend(added)
            print(f'[종목DB] ETF {len(added)}개 (KRX API)')
        except Exception as e1:
            print(f'[종목DB] ETF KRX API 실패: {e1} → FDR 폴백')
            try:
                import FinanceDataReader as fdr
                etf_df = fdr.StockListing('ETF/KR')
                if 'Symbol' in etf_df.columns and 'Code' not in etf_df.columns:
                    etf_df = etf_df.rename(columns={'Symbol': 'Code'})
                etf_df = etf_df.dropna(subset=['Code', 'Name'])
                etf_df['Code'] = etf_df['Code'].astype(str).str.zfill(6).str.strip()
                etf_df['Name'] = etf_df['Name'].astype(str).str.strip()
                etf_df = etf_df[etf_df['Code'].str.len() == 6]
                existing_codes = {s['code'] for s in result}
                added = 0
                for _, row in etf_df.iterrows():
                    if row['Code'] not in existing_codes:
                        result.append({'code': row['Code'], 'name': row['Name'],
                                       'ticker': row['Code'] + '.KS', 'market': 'ETF',
                                       'marcap': 0})
                        added += 1
                print(f'[종목DB] ETF {added}개 (FDR 폴백)')
            except Exception as e2:
                print(f'[종목DB] ETF FDR 폴백도 실패: {e2}')

        if result:
            _stock_list = result
            with open(STOCK_CACHE_FILE, 'w', encoding='utf-8') as f:
                json.dump(result, f, ensure_ascii=False)
            print(f'[종목DB] 갱신 완료: {len(result)}개 (KOSPI+KOSDAQ+ETF)')
        else:
            print('[종목DB] 갱신 실패 — 기존 캐시 유지')
    except Exception as e:
        print(f'[종목DB] 갱신 오류: {e}')
    finally:
        _db_ready = True

def _init_stock_db():
    """캐시 즉시 로드 → 24시간 이상 지났으면 백그라운드 갱신"""
    loaded = _load_cache()
    if not loaded:
        _refresh_from_fdr()
        return
    # 24시간 이상 지난 캐시는 백그라운드 갱신
    mtime = os.path.getmtime(STOCK_CACHE_FILE)
    if (datetime.now().timestamp() - mtime) >= 86400:
        print('[종목DB] 캐시 만료 — 백그라운드 갱신 시작')
        threading.Thread(target=_refresh_from_fdr, daemon=True).start()

threading.Thread(target=_init_stock_db, daemon=True).start()

# ════════════════════════════════════════════════
# 유틸리티
# ════════════════════════════════════════════════

def load_json(filepath, default):
    if os.path.exists(filepath):
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    return default

def save_json(filepath, data):
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def safe_v(val, n=2):
    try:
        v = float(val)
        return None if (np.isnan(v) or np.isinf(v)) else round(v, n)
    except:
        return None

def safe_int(val):
    try:
        v = float(val)
        return None if (np.isnan(v) or np.isinf(v)) else int(v)
    except:
        return None

def get_current_price(ticker_str):
    t = yf.Ticker(ticker_str)
    if _is_market_hours_kst():
        h1m = t.history(period='1d', interval='1m')
        if not h1m.empty:
            cur = float(h1m['Close'].iloc[-1])
            # 전일 종가: 일봉으로 별도 조회
            hd = t.history(period='5d', interval='1d')
            prev = float(hd['Close'].iloc[-2]) if len(hd) >= 2 else cur
            chg = cur - prev
            return cur, chg, (chg / prev * 100) if prev else 0
    hist = t.history(period='2d')
    if hist.empty:
        return None, None, None
    cur  = float(hist['Close'].iloc[-1])
    prev = float(hist['Close'].iloc[-2]) if len(hist) > 1 else cur
    chg  = cur - prev
    return cur, chg, (chg / prev * 100) if prev else 0

# ════════════════════════════════════════════════
# 기술적 분석 함수
# ════════════════════════════════════════════════

def find_support_resistance(hist, window=10):
    if len(hist) < window * 2 + 1:
        return [], []
    highs = hist['High'].values.astype(float)
    lows  = hist['Low'].values.astype(float)
    cur   = float(hist['Close'].iloc[-1])
    res_raw, sup_raw = [], []
    for i in range(window, len(hist) - window):
        if highs[i] >= max(highs[i-window:i+window+1]):
            res_raw.append(highs[i])
        if lows[i] <= min(lows[i-window:i+window+1]):
            sup_raw.append(lows[i])
    def cluster(levels, thr=0.015):
        if not levels: return []
        levels = sorted(levels)
        out, grp = [], [levels[0]]
        for lv in levels[1:]:
            if (lv - grp[0]) / max(grp[0], 1) < thr:
                grp.append(lv)
            else:
                out.append(round(float(np.mean(grp)), 0))
                grp = [lv]
        out.append(round(float(np.mean(grp)), 0))
        return out
    res = sorted([r for r in cluster(res_raw) if r > cur * 1.001])[:3]
    sup = sorted([s for s in cluster(sup_raw) if s < cur * 0.999], reverse=True)[:3]
    return [int(s) for s in sup], [int(r) for r in res]

def detect_candle_patterns(hist):
    """최근 캔들패턴 감지 (최근 5일 기준)"""
    patterns = []
    if len(hist) < 5:
        return patterns

    def body(o, c): return abs(c - o)
    def upper_shadow(o, c, h): return h - max(o, c)
    def lower_shadow(o, c, l): return min(o, c) - l

    tail = hist.tail(5)
    for i in range(len(tail)):
        o  = float(tail['Open'].iloc[i])
        c  = float(tail['Close'].iloc[i])
        h  = float(tail['High'].iloc[i])
        l  = float(tail['Low'].iloc[i])
        bd = body(o, c)
        us = upper_shadow(o, c, h)
        ls = lower_shadow(o, c, l)
        total_range = h - l if h != l else 0.0001
        date = tail.index[i].strftime('%m/%d')
        is_bullish = c > o
        is_bearish = c < o

        # 장대양봉/장대음봉 (봉 크기 > 전체 범위의 80%)
        if bd / total_range > 0.8:
            if is_bullish:
                patterns.append({'date': date, 'pattern': '장대양봉', 'type': 'bull',
                                  'desc': '강한 매수세 — 거래량 수반 시 신뢰도 상승'})
            else:
                patterns.append({'date': date, 'pattern': '장대음봉', 'type': 'bear',
                                  'desc': '강한 매도세 — 다음 지지선 확인 필요'})

        # 도지 (시가≈종가, 몸통 < 전체 범위의 5%)
        elif bd / total_range < 0.05:
            patterns.append({'date': date, 'pattern': '도지(Doji)', 'type': 'neutral',
                              'desc': '매수·매도 세력 균형 — 추세 전환 가능성 주시'})

        # 망치형 (아래꼬리 ≥ 몸통의 2배, 위꼬리 짧음)
        elif ls >= bd * 2 and us < bd * 0.5:
            ptype = 'bull'
            patterns.append({'date': date, 'pattern': '망치형(Hammer)', 'type': ptype,
                              'desc': '하락 중 강한 매수 지지 — 반등 신호'})

        # 역망치/유성형 (위꼬리 ≥ 몸통의 2배, 아래꼬리 짧음)
        elif us >= bd * 2 and ls < bd * 0.5:
            if i > 0:
                prev_c = float(tail['Close'].iloc[i-1])
                if c > prev_c:  # 상승 중 → 유성형 (매도 신호)
                    patterns.append({'date': date, 'pattern': '유성형(Shooting Star)', 'type': 'bear',
                                     'desc': '상승 고점에서 매도 압력 — 하락 전환 경계'})
                else:           # 하락 중 → 역망치 (매수 신호)
                    patterns.append({'date': date, 'pattern': '역망치형', 'type': 'bull',
                                     'desc': '하락 중 매수 시도 — 다음 봉 확인 필요'})

    # 장악형 패턴 (마지막 2봉)
    if len(tail) >= 2:
        po = float(tail['Open'].iloc[-2]); pc = float(tail['Close'].iloc[-2])
        co = float(tail['Open'].iloc[-1]); cc = float(tail['Close'].iloc[-1])
        date = tail.index[-1].strftime('%m/%d')
        if pc < po and cc > co and co < pc and cc > po:  # 상승장악
            patterns.append({'date': date, 'pattern': '상승장악형', 'type': 'bull',
                              'desc': '전일 하락을 완전히 덮는 강한 반등 — 추세 전환 신호'})
        elif pc > po and cc < co and co > pc and cc < po:  # 하락장악
            patterns.append({'date': date, 'pattern': '하락장악형', 'type': 'bear',
                              'desc': '전일 상승을 완전히 삼키는 매도 — 추세 전환 경계'})

    return patterns[-5:]  # 최근 5개만

def analyze_volume(hist):
    """거래량 분석"""
    if len(hist) < 20:
        return {}
    vol   = hist['Volume'].values.astype(float)
    close = hist['Close'].values.astype(float)
    vol_ma5  = float(np.mean(vol[-5:]))
    vol_ma20 = float(np.mean(vol[-20:]))
    cur_vol  = float(vol[-1])
    ratio    = cur_vol / vol_ma20 if vol_ma20 > 0 else 1

    # 최근 5일 가격 방향 & 거래량
    price_up   = sum(1 for i in range(-5, 0) if close[i] > close[i-1])
    vol_on_up  = float(np.mean([vol[i] for i in range(-5, 0) if close[i] > close[i-1]] or [0]))
    vol_on_dn  = float(np.mean([vol[i] for i in range(-5, 0) if close[i] < close[i-1]] or [0]))

    if ratio > 2.0:
        vol_signal = '거래량 급증'
    elif ratio > 1.5:
        vol_signal = '거래량 증가'
    elif ratio < 0.5:
        vol_signal = '거래량 감소'
    else:
        vol_signal = '거래량 보통'

    strength = '상승 신뢰도 높음' if vol_on_up > vol_on_dn else '하락 신뢰도 높음'

    return {
        'curVol':      safe_int(cur_vol),
        'ma20Vol':     safe_int(vol_ma20),
        'ratio':       round(ratio, 2),
        'signal':      vol_signal,
        'strength':    strength,
        'priceUpDays': price_up,
    }

def analyze_trend(close, ma20, ma60, ma120):
    """추세 방향 분석"""
    n = len(close)
    if n < 5:
        return {'short': '분석불가', 'mid': '분석불가', 'long': '분석불가', 'overall': '분석불가'}

    # 단기: 최근 5일 이동평균 기울기
    slope5 = (float(close.iloc[-1]) - float(close.iloc[-5])) / float(close.iloc[-5]) * 100
    short = '상승' if slope5 > 1 else ('하락' if slope5 < -1 else '횡보')

    # 중기: MA20 기울기
    if len(ma20.dropna()) >= 10:
        ma20_slope = (float(ma20.dropna().iloc[-1]) - float(ma20.dropna().iloc[-10])) / float(ma20.dropna().iloc[-10]) * 100
        mid = '상승' if ma20_slope > 1 else ('하락' if ma20_slope < -1 else '횡보')
    else:
        mid = '분석불가'

    # 장기: MA60 기울기
    if len(ma60.dropna()) >= 20:
        ma60_slope = (float(ma60.dropna().iloc[-1]) - float(ma60.dropna().iloc[-20])) / float(ma60.dropna().iloc[-20]) * 100
        long_ = '상승' if ma60_slope > 1 else ('하락' if ma60_slope < -1 else '횡보')
    else:
        long_ = '분석불가'

    up_cnt  = [short, mid, long_].count('상승')
    dn_cnt  = [short, mid, long_].count('하락')
    overall = '강한 상승추세' if up_cnt == 3 else \
              '상승추세'      if up_cnt == 2 else \
              '강한 하락추세' if dn_cnt == 3 else \
              '하락추세'      if dn_cnt == 2 else '횡보/불명확'

    return {'short': short, 'mid': mid, 'long': long_, 'overall': overall}

# ════════════════════════════════════════════════
# 상세 지표 분석 함수
# ════════════════════════════════════════════════

def analyze_ma_detail(close, ma5, ma20, ma60, ma120):
    """이동평균선 상세 분석: 정배열/역배열, 골든/데드크로스"""
    cur      = float(close.iloc[-1])
    v_ma5    = float(ma5.iloc[-1])
    v_ma20   = float(ma20.iloc[-1])
    v_ma60   = float(ma60.iloc[-1])   if not np.isnan(ma60.iloc[-1])   else None
    v_ma120  = float(ma120.iloc[-1])  if not np.isnan(ma120.iloc[-1])  else None

    # 골든/데드 크로스 (MA5 vs MA20)
    prev_ma5  = float(ma5.iloc[-2])  if len(ma5) > 1  else v_ma5
    prev_ma20 = float(ma20.iloc[-2]) if len(ma20) > 1 else v_ma20
    golden_cross = (prev_ma5 <= prev_ma20) and (v_ma5 > v_ma20)
    dead_cross   = (prev_ma5 >= prev_ma20) and (v_ma5 < v_ma20)

    # 정배열/역배열 판정
    levels = [cur, v_ma5, v_ma20]
    if v_ma60:  levels.append(v_ma60)
    if v_ma120: levels.append(v_ma120)
    sorted_desc = sorted(levels, reverse=True)
    sorted_asc  = sorted(levels)
    if levels == sorted_desc:
        alignment = '완전 정배열'
        align_score = 2
        align_desc  = '주가>MA5>MA20>MA60 순서 — 강한 상승 추세 유지 중'
    elif cur > v_ma5 > v_ma20:
        alignment = '정배열'
        align_score = 1
        align_desc  = '주가>MA5>MA20 — 단기·중기 상승 추세'
    elif levels == sorted_asc:
        alignment = '완전 역배열'
        align_score = -2
        align_desc  = 'MA60>MA20>MA5>주가 순서 — 강한 하락 추세 지속 중'
    elif cur < v_ma5 < v_ma20:
        alignment = '역배열'
        align_score = -1
        align_desc  = '주가<MA5<MA20 — 단기·중기 하락 추세'
    else:
        alignment = '혼조'
        align_score = 0
        align_desc  = '이평선 혼조 — 방향성 불명확, 눌림목 또는 조정 구간'

    # 크로스 신호
    if golden_cross:
        cross_type  = '골든크로스'
        cross_score = 2
        cross_desc  = 'MA5가 MA20을 돌파 상승 — 단기 추세 전환! 거래량 동반 시 신뢰도 상승'
    elif dead_cross:
        cross_type  = '데드크로스'
        cross_score = -2
        cross_desc  = 'MA5가 MA20 아래로 하락 돌파 — 단기 하락 전환 신호, 손절 고려'
    else:
        cross_type  = '없음'
        cross_score = 0
        cross_desc  = '크로스 신호 없음'

    # MA 위치 (각 이평선 대비 현재가)
    ma_positions = {
        'ma5':  {'val': safe_v(v_ma5),  'diff': safe_v((cur-v_ma5)/v_ma5*100, 1),   'above': cur > v_ma5},
        'ma20': {'val': safe_v(v_ma20), 'diff': safe_v((cur-v_ma20)/v_ma20*100, 1), 'above': cur > v_ma20},
        'ma60': {'val': safe_v(v_ma60), 'diff': safe_v((cur-v_ma60)/v_ma60*100, 1) if v_ma60 else None, 'above': (cur > v_ma60) if v_ma60 else None},
        'ma120':{'val': safe_v(v_ma120),'diff': safe_v((cur-v_ma120)/v_ma120*100,1) if v_ma120 else None,'above': (cur > v_ma120) if v_ma120 else None},
    }

    total_score = align_score + cross_score
    return {
        'alignment':   alignment,
        'alignScore':  align_score,
        'alignDesc':   align_desc,
        'crossType':   cross_type,
        'crossScore':  cross_score,
        'crossDesc':   cross_desc,
        'totalScore':  total_score,
        'positions':   ma_positions,
    }

def analyze_rsi_detail(close, rsi_series):
    """RSI 상세 분석: 과매수/과매도 반전, 다이버전스"""
    rsi_vals  = rsi_series.dropna().values
    close_arr = close.values.astype(float)
    if len(rsi_vals) < 10:
        return {'score': 0, 'zone': '분석불가', 'divergence': 'none', 'desc': '데이터 부족'}

    cur_rsi  = float(rsi_vals[-1])
    prev_rsi = float(rsi_vals[-2])

    # 구간 판별
    if cur_rsi <= 30:
        zone = '과매도'
        zone_score = 2
        zone_desc  = f'RSI {cur_rsi:.1f} — 과매도 구간. 반등 기회를 노려볼 수 있음'
    elif cur_rsi <= 40:
        zone = '저점 근접'
        zone_score = 1
        zone_desc  = f'RSI {cur_rsi:.1f} — 저점 근접, 저가 매수 기회 탐색'
    elif cur_rsi >= 70:
        zone = '과매수'
        zone_score = -2
        zone_desc  = f'RSI {cur_rsi:.1f} — 과매수 구간. 단기 조정 가능성 높음'
    elif cur_rsi >= 60:
        zone = '고점 근접'
        zone_score = -1
        zone_desc  = f'RSI {cur_rsi:.1f} — 고점 근접, 분할 매도 고려'
    else:
        zone = '중립'
        zone_score = 0
        zone_desc  = f'RSI {cur_rsi:.1f} — 중립 구간 (40~60)'

    # RSI 반전 감지 (과매도에서 상승 전환)
    reversal = False
    reversal_desc = ''
    if prev_rsi < 30 and cur_rsi > prev_rsi:
        reversal = True
        reversal_desc = f'RSI가 과매도 구간({prev_rsi:.1f})에서 반등 중 ({cur_rsi:.1f}) — 매수 타이밍!'
        zone_score = min(zone_score + 1, 2)
    elif prev_rsi > 70 and cur_rsi < prev_rsi:
        reversal = True
        reversal_desc = f'RSI가 과매수 구간({prev_rsi:.1f})에서 하락 전환 ({cur_rsi:.1f}) — 매도 타이밍!'
        zone_score = max(zone_score - 1, -2)

    # 불리시 다이버전스 감지 (최근 20봉 내 저점 비교)
    divergence = 'none'
    div_desc   = ''
    n = min(20, len(rsi_vals))
    if n >= 5:
        close_n  = close_arr[-n:]
        rsi_n    = rsi_vals[-n:]
        # 가격 저점 vs RSI 저점 비교
        price_min_idx = int(np.argmin(close_n[:-1]))
        rsi_at_pmin   = float(rsi_n[price_min_idx])
        if close_n[-1] < close_n[price_min_idx] and rsi_n[-1] > rsi_at_pmin + 5:
            divergence = 'bullish'
            div_desc   = '강력 신호! 가격은 신저점인데 RSI는 상승 — 불리시 다이버전스 (조만간 반등 가능성)'
            zone_score = min(zone_score + 1, 2)
        elif close_n[-1] > close_n[price_min_idx]:
            price_max_idx = int(np.argmax(close_n[:-1]))
            rsi_at_pmax   = float(rsi_n[price_max_idx])
            if close_n[-1] > close_n[price_max_idx] and rsi_n[-1] < rsi_at_pmax - 5:
                divergence = 'bearish'
                div_desc   = '경고! 가격은 신고점인데 RSI는 하락 — 베어리시 다이버전스 (조정 가능성)'
                zone_score = max(zone_score - 1, -2)

    return {
        'score':        zone_score,
        'current':      safe_v(cur_rsi, 1),
        'zone':         zone,
        'zoneDesc':     zone_desc,
        'reversal':     reversal,
        'reversalDesc': reversal_desc,
        'divergence':   divergence,
        'divDesc':      div_desc,
    }

def analyze_macd_detail(macd, macd_sig, macd_h):
    """MACD 상세 분석: 크로스, 0선, 히스토그램 추세"""
    if len(macd.dropna()) < 3:
        return {'score': 0, 'desc': '데이터 부족'}

    cur_m  = float(macd.iloc[-1])
    prev_m = float(macd.iloc[-2])
    cur_s  = float(macd_sig.iloc[-1])
    prev_s = float(macd_sig.iloc[-2])
    cur_h  = float(macd_h.iloc[-1])
    prev_h = float(macd_h.iloc[-2])
    score  = 0

    # 골든/데드크로스
    if prev_m <= prev_s and cur_m > cur_s:
        cross_type  = '골든크로스'
        cross_score = 2
        cross_desc  = 'MACD가 시그널 선을 상향 돌파 — 강한 매수 신호!'
    elif prev_m >= prev_s and cur_m < cur_s:
        cross_type  = '데드크로스'
        cross_score = -2
        cross_desc  = 'MACD가 시그널 선을 하향 돌파 — 강한 매도 신호!'
    elif cur_m > cur_s:
        cross_type  = '상승 우위'
        cross_score = 1
        cross_desc  = 'MACD > 시그널 — 상승 모멘텀 유지 중'
    else:
        cross_type  = '하락 우위'
        cross_score = -1
        cross_desc  = 'MACD < 시그널 — 하락 모멘텀 유지 중'
    score += cross_score

    # 0선 기준
    if cur_m > 0:
        zero_desc  = 'MACD 0선 상방 — 중기 상승 추세'
        zero_score = 1
    else:
        zero_desc  = 'MACD 0선 하방 — 중기 하락 추세'
        zero_score = -1
    score += zero_score

    # 히스토그램 추세 (최근 3봉 비교)
    if len(macd_h.dropna()) >= 3:
        h_vals = [float(macd_h.iloc[-3]), float(macd_h.iloc[-2]), float(macd_h.iloc[-1])]
        if h_vals[0] < h_vals[1] < h_vals[2]:
            hist_trend = '연속 증가'
            hist_desc  = '히스토그램 3봉 연속 증가 — 매수 모멘텀 강화 중'
        elif h_vals[0] > h_vals[1] > h_vals[2]:
            hist_trend = '연속 감소'
            hist_desc  = '히스토그램 3봉 연속 감소 — 매도 압력 강화 중'
        elif cur_h > 0 and cur_h > prev_h:
            hist_trend = '증가'
            hist_desc  = '히스토그램 증가 — 상승 모멘텀 확대'
        elif cur_h < 0 and cur_h < prev_h:
            hist_trend = '감소'
            hist_desc  = '히스토그램 감소(음수) — 하락 모멘텀 확대'
        else:
            hist_trend = '혼조'
            hist_desc  = '히스토그램 방향 불명확'
    else:
        hist_trend = '분석불가'
        hist_desc  = ''

    return {
        'score':      score,
        'crossType':  cross_type,
        'crossScore': cross_score,
        'crossDesc':  cross_desc,
        'aboveZero':  cur_m > 0,
        'zeroDesc':   zero_desc,
        'zeroScore':  zero_score,
        'histTrend':  hist_trend,
        'histDesc':   hist_desc,
        'macdVal':    safe_v(cur_m, 2),
        'signalVal':  safe_v(cur_s, 2),
        'histVal':    safe_v(cur_h, 2),
    }

def analyze_bb_detail(close, bb_upper, bb_lower, bb_mid):
    """볼린저밴드 상세 분석: 밴드 위치, 스퀴즈, 돌파"""
    cur     = float(close.iloc[-1])
    cur_bpu = float(bb_upper.iloc[-1])
    cur_bpl = float(bb_lower.iloc[-1])
    cur_bpm = float(bb_mid.iloc[-1])
    cur_bpp = (cur - cur_bpl) / (cur_bpu - cur_bpl + 1e-9)
    score   = 0

    # 밴드 폭 (수렴/확산)
    bw_series = (bb_upper - bb_lower) / (bb_mid + 1e-9)
    cur_bw    = float(bw_series.iloc[-1])
    avg_bw    = float(bw_series.rolling(20).mean().iloc[-1])
    prev_bw   = float(bw_series.iloc[-5]) if len(bw_series) >= 5 else cur_bw

    squeeze   = cur_bw < avg_bw * 0.75
    expanding = cur_bw > prev_bw * 1.2

    if squeeze:
        squeeze_desc = '밴드 수렴(스퀴즈) — 곧 큰 방향성 움직임 예고!'
    elif expanding:
        squeeze_desc = '밴드 급격히 확대 — 추세 시작! 방향 확인 필수'
    else:
        squeeze_desc = '밴드 폭 정상 구간'

    # 위치 판별
    if cur_bpp <= 0.05:
        position   = '하단 이탈'
        pos_score  = 2
        pos_desc   = f'주가가 볼린저 하단({cur_bpl:,.0f}) 이탈 — 강한 반등 자리!'
    elif cur_bpp <= 0.2:
        position   = '하단 근접'
        pos_score  = 1
        pos_desc   = f'볼린저 하단 근접 ({cur_bpp*100:.0f}%) — 매수 고려'
    elif cur_bpp >= 0.95:
        position   = '상단 이탈'
        pos_score  = -2
        pos_desc   = f'주가가 볼린저 상단({cur_bpu:,.0f}) 이탈 — 단기 과열!'
    elif cur_bpp >= 0.8:
        position   = '상단 근접'
        pos_score  = -1
        pos_desc   = f'볼린저 상단 근접 ({cur_bpp*100:.0f}%) — 분할 매도 고려'
    else:
        position   = '중간 구간'
        pos_score  = 0
        pos_desc   = f'볼린저 중간 구간 ({cur_bpp*100:.0f}%) — 중립'
    score += pos_score

    # 스퀴즈 후 확산 (상단 돌파) → 강한 상승 신호
    breakout_up = squeeze and expanding and cur > cur_bpm
    if breakout_up:
        score += 1
        pos_desc += ' + 스퀴즈 후 상방 돌파 — 랠리 시작 가능!'

    return {
        'score':       score,
        'position':    position,
        'posScore':    pos_score,
        'posDesc':     pos_desc,
        'positionPct': safe_v(cur_bpp * 100, 1),
        'squeeze':     squeeze,
        'expanding':   expanding,
        'squeezeDesc': squeeze_desc,
        'upper':       safe_v(cur_bpu),
        'mid':         safe_v(cur_bpm),
        'lower':       safe_v(cur_bpl),
        'bwRatio':     safe_v(cur_bw / avg_bw * 100, 1),
    }

def build_strategy(score, ma_d, rsi_d, macd_d, bb_d, close, cur_rsi, cur_stk, cur_ma20, cur_mac, cur_mas, trend):
    """단기·중기 종합 전략 수립"""
    strategies = {}

    # ── 단기 전략 (RSI + 스토캐스틱 + 볼린저밴드) ──
    short_score = rsi_d['score'] + bb_d['score']
    short_conditions = []
    short_met = 0

    # 조건 1: RSI 30 이하 과매도
    if cur_rsi < 30:
        short_conditions.append({'text': f'RSI {cur_rsi:.0f} — 과매도 구간 진입', 'met': True})
        short_met += 1
    else:
        short_conditions.append({'text': f'RSI {cur_rsi:.0f} — 과매도(30 이하) 미충족', 'met': False})

    # 조건 2: 스토캐스틱 골든크로스 또는 과매도
    if cur_stk < 20:
        short_conditions.append({'text': f'스토캐스틱 {cur_stk:.0f} — 과매도 구간', 'met': True})
        short_met += 1
    else:
        short_conditions.append({'text': f'스토캐스틱 {cur_stk:.0f} — 과매도(20 이하) 미충족', 'met': False})

    # 조건 3: 볼린저 하단 근접
    if bb_d['positionPct'] <= 20:
        short_conditions.append({'text': f'볼린저밴드 하단 근접 ({bb_d["positionPct"]}%) — 반등 자리', 'met': True})
        short_met += 1
    else:
        short_conditions.append({'text': f'볼린저밴드 하단 근접 미충족 ({bb_d["positionPct"]}%)', 'met': False})

    # 단기 액션
    if short_met >= 3:
        short_action = '적극 매수'
        short_color  = 'buy-strong'
        short_timing = '3가지 조건 충족 — 즉시 분할 매수 진입 권장'
    elif short_met == 2:
        short_action = '매수 고려'
        short_color  = 'buy'
        short_timing = '2가지 조건 충족 — 소량 선매수 후 추가 하락 시 분할 매수'
    elif score <= -3:
        short_action = '관망'
        short_color  = 'sell'
        short_timing = '하락 추세 지속 중 — 바닥 확인 후 진입, 섣부른 매수 금지'
    else:
        short_action = '관망'
        short_color  = 'neutral'
        short_timing = '조건 미충족 — RSI 30 이하, 스토캐 골든크로스 확인 후 진입'

    strategies['short'] = {
        'period':     '단기 (1~4주)',
        'tools':      'RSI + 스토캐스틱 + 볼린저밴드',
        'action':     short_action,
        'color':      short_color,
        'timing':     short_timing,
        'conditions': short_conditions,
        'metCount':   short_met,
    }

    # ── 중기 전략 (MACD + MA20 + 추세) ──
    mid_conditions = []
    mid_met = 0

    # 조건 1: MACD 골든크로스
    if macd_d['crossType'] in ('골든크로스', '상승 우위'):
        mid_conditions.append({'text': f'MACD {macd_d["crossType"]} — 상승 모멘텀 확인', 'met': True})
        mid_met += 1
    else:
        mid_conditions.append({'text': f'MACD {macd_d["crossType"]} — 상승 전환 미확인', 'met': False})

    # 조건 2: 주가 MA20 위 안착
    cur_close = float(close.iloc[-1])
    ma20_above = cur_close > cur_ma20
    if ma20_above:
        mid_conditions.append({'text': f'주가({cur_close:,.0f}) MA20({cur_ma20:,.0f}) 상회 — 안착 확인', 'met': True})
        mid_met += 1
    else:
        mid_conditions.append({'text': f'주가({cur_close:,.0f}) MA20({cur_ma20:,.0f}) 하회 — 회복 필요', 'met': False})

    # 조건 3: 중기 추세 상승
    if trend['mid'] == '상승':
        mid_conditions.append({'text': '중기 추세 상승 확인 — MA20 기울기 우상향', 'met': True})
        mid_met += 1
    else:
        mid_conditions.append({'text': f'중기 추세 {trend["mid"]} — 상승 추세 미확인', 'met': False})

    # 조건 4: MACD 0선 상방
    if macd_d['aboveZero']:
        mid_conditions.append({'text': 'MACD 0선 상방 — 중기 상승 구조', 'met': True})
        mid_met += 1
    else:
        mid_conditions.append({'text': 'MACD 0선 하방 — 중기 하락 구조', 'met': False})

    if mid_met >= 4:
        mid_action = '강력 매수'
        mid_color  = 'buy-strong'
        mid_timing = '4가지 조건 모두 충족 — 비중 확대 진입 권장'
    elif mid_met >= 3:
        mid_action = '매수'
        mid_color  = 'buy'
        mid_timing = 'MACD 골든크로스 + MA20 안착 확인 후 매수 진입'
    elif mid_met >= 2:
        mid_action = '부분 매수'
        mid_color  = 'watch'
        mid_timing = '일부 조건 충족 — 소량 진입 후 MA20 안착 확인 시 추가 매수'
    elif score <= -3:
        mid_action = '매도/비중 축소'
        mid_color  = 'sell'
        mid_timing = '역배열 + MACD 하락 — MA20 이탈 또는 MACD 데드크로스 시 매도'
    else:
        mid_action = '관망'
        mid_color  = 'neutral'
        mid_timing = 'MACD 골든크로스 + MA20 상회 동시 확인 후 진입'

    strategies['mid'] = {
        'period':     '중기 (1~6개월)',
        'tools':      'MACD + MA20 + 추세분석',
        'action':     mid_action,
        'color':      mid_color,
        'timing':     mid_timing,
        'conditions': mid_conditions,
        'metCount':   mid_met,
    }

    return strategies

# ════════════════════════════════════════════════
# 추천 종목 엔진
# ════════════════════════════════════════════════

_reco_running = False

def _get_candidates_by_market(n=100):
    """시장별 시가총액 상위 N개 후보 반환 → {'KOSPI':[], 'KOSDAQ':[], 'ETF':[]}"""
    result = {'KOSPI': [], 'KOSDAQ': [], 'ETF': []}

    # KOSPI / KOSDAQ: KRX API → 캐시 폴백
    for market in ['KOSPI', 'KOSDAQ']:
        try:
            items = _krx_fetch_stocks(market)
            items.sort(key=lambda x: x.get('marcap', 0), reverse=True)
            result[market] = [{'code': s['code'], 'name': s['name'],
                               'ticker': s['ticker'], 'market': market}
                              for s in items[:n]]
        except Exception as e:
            print(f'[추천] {market} KRX API 실패: {e} → 캐시 사용')
            result[market] = [s for s in _stock_list if s['market'] == market][:n]

    # ETF: KRX API → 캐시 폴백
    try:
        etf_items = _krx_fetch_etf()
        etf_items.sort(key=lambda x: x.get('marcap', 0), reverse=True)
        result['ETF'] = [{'code': s['code'], 'name': s['name'],
                          'ticker': s['ticker'], 'market': 'ETF'}
                         for s in etf_items[:n]]
    except Exception as e:
        print(f'[추천] ETF KRX API 실패: {e} → 캐시 사용')
        result['ETF'] = [s for s in _stock_list if s['market'] == 'ETF'][:n]

    return result

def _get_fundamentals(ticker):
    """기업 실적 데이터 가져오기 (PER, EPS성장률, 매출성장률, ROE 등)"""
    try:
        t    = yf.Ticker(ticker)
        info = t.info
        def _pct(v):
            try:
                f = float(v)
                return round(f * 100, 1) if not np.isnan(f) else None
            except:
                return None
        def _val(v):
            try:
                f = float(v)
                return round(f, 1) if not np.isnan(f) else None
            except:
                return None
        return {
            'per':       _val(info.get('trailingPE')),
            'fwdPer':    _val(info.get('forwardPE')),
            'epsGrowth': _pct(info.get('earningsGrowth')),    # YoY EPS 성장률
            'revGrowth': _pct(info.get('revenueGrowth')),     # 매출 성장률
            'roe':       _pct(info.get('returnOnEquity')),     # ROE
            'opMargin':  _pct(info.get('operatingMargins')),   # 영업이익률
            'debtEq':    _val(info.get('debtToEquity')),       # 부채비율
        }
    except:
        return {}

def _fundamental_score(fund):
    """기본적 분석 점수 계산 — 실적 성장·PER·ROE 반영"""
    if not fund:
        return 0, []
    score   = 0
    signals = []
    per        = fund.get('per')
    eps_growth = fund.get('epsGrowth')
    rev_growth = fund.get('revGrowth')
    roe        = fund.get('roe')
    op_margin  = fund.get('opMargin')

    # ── PER (주가수익비율) ──
    if per is not None and per > 0:
        if per < 8:
            score += 2; signals.append(f'PER {per} (강력저평가)')
        elif per < 15:
            score += 1; signals.append(f'PER {per} (저평가)')
        elif per > 35:
            score -= 1  # 고평가 패널티

    # ── EPS 성장률 (순이익 성장) ──
    if eps_growth is not None:
        if eps_growth >= 30:
            score += 3; signals.append(f'순이익 +{eps_growth}% 급성장')
        elif eps_growth >= 15:
            score += 2; signals.append(f'순이익 +{eps_growth}% 성장')
        elif eps_growth >= 5:
            score += 1; signals.append(f'순이익 +{eps_growth}% 증가')
        elif eps_growth < -15:
            score -= 2  # 실적 급감 패널티
        elif eps_growth < 0:
            score -= 1  # 실적 감소 패널티

    # ── 매출 성장률 ──
    if rev_growth is not None:
        if rev_growth >= 20:
            score += 2; signals.append(f'매출 +{rev_growth}% 급성장')
        elif rev_growth >= 10:
            score += 1; signals.append(f'매출 +{rev_growth}% 성장')
        elif rev_growth < -10:
            score -= 1

    # ── ROE (자기자본이익률) ──
    if roe is not None:
        if roe >= 20:
            score += 2; signals.append(f'ROE {roe}% (우수)')
        elif roe >= 10:
            score += 1; signals.append(f'ROE {roe}%')

    # ── 영업이익률 ──
    if op_margin is not None and op_margin >= 15:
        score += 1; signals.append(f'영업이익률 {op_margin}%')

    return score, signals[:3]   # 최대 3개 신호만 반환


def _quick_score(hist):
    """빠른 매수 점수 계산 — 골든크로스·RSI·MACD·BB·거래량"""
    if hist is None or hist.empty or len(hist) < 20:
        return None
    try:
        close  = hist['Close'].astype(float)
        volume = hist['Volume'].astype(float)
        high   = hist['High'].astype(float)
        low    = hist['Low'].astype(float)
        cur    = float(close.iloc[-1])
        if cur <= 0:
            return None

        score   = 0
        signals = []

        # ── 이동평균 ──
        ma5   = close.rolling(5).mean()
        ma20  = close.rolling(20).mean()
        ma60  = close.rolling(60).mean()
        v5    = float(ma5.iloc[-1]);  p5  = float(ma5.iloc[-2]) if len(ma5) > 1 else v5
        v20   = float(ma20.iloc[-1]); p20 = float(ma20.iloc[-2]) if len(ma20) > 1 else v20

        if p5 <= p20 and v5 > v20:          # MA5/MA20 골든크로스
            score += 3; signals.append('MA 골든크로스')
        elif cur > v5 > v20:
            if not np.isnan(ma60.iloc[-1]) and v20 > float(ma60.iloc[-1]):
                score += 2; signals.append('완전 정배열')
            else:
                score += 1; signals.append('정배열')

        # ── RSI ──
        d    = close.diff()
        gain = d.where(d > 0, 0).rolling(14).mean()
        loss = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi_s = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
        rsi   = float(rsi_s.iloc[-1])
        prev_rsi = float(rsi_s.iloc[-2]) if len(rsi_s) > 1 else rsi

        if rsi < 30 and rsi > prev_rsi:  # 과매도 반등
            score += 3; signals.append('RSI 과매도 반등')
        elif rsi < 30:
            score += 2; signals.append('RSI 과매도')
        elif rsi < 40:
            score += 1; signals.append('RSI 저점')
        elif rsi > 75:
            score -= 2  # 과매수 패널티

        # ── MACD ──
        ema12  = close.ewm(span=12, adjust=False).mean()
        ema26  = close.ewm(span=26, adjust=False).mean()
        macd   = ema12 - ema26
        m_sig  = macd.ewm(span=9, adjust=False).mean()
        cm, pm = float(macd.iloc[-1]), float(macd.iloc[-2]) if len(macd) > 1 else 0
        cs, ps = float(m_sig.iloc[-1]), float(m_sig.iloc[-2]) if len(m_sig) > 1 else 0

        if pm <= ps and cm > cs:          # MACD 골든크로스
            score += 3; signals.append('MACD 골든크로스')
        elif cm > cs and cm > 0:
            score += 1; signals.append('MACD 상승')
        elif pm >= ps and cm < cs:        # 데드크로스 패널티
            score -= 2

        # ── 볼린저밴드 ──
        bb_mid = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_up  = bb_mid + 2 * bb_std
        bb_lo  = bb_mid - 2 * bb_std
        bbu, bbl = float(bb_up.iloc[-1]), float(bb_lo.iloc[-1])
        bb_pct = (cur - bbl) / (bbu - bbl + 1e-9)

        if bb_pct < 0.1:
            score += 2; signals.append('BB 하단 이탈')
        elif bb_pct < 0.2:
            score += 1; signals.append('BB 하단 근접')
        elif bb_pct > 0.9:
            score -= 1  # 상단 근접 패널티

        # ── 스토캐스틱 ──
        low14  = low.rolling(14).min()
        high14 = high.rolling(14).max()
        stk    = 100 * (close - low14) / (high14 - low14 + 1e-9)
        stk_d  = stk.rolling(3).mean()
        ck, pk = float(stk.iloc[-1]), float(stk.iloc[-2]) if len(stk) > 1 else 0
        cd, pd_ = float(stk_d.iloc[-1]), float(stk_d.iloc[-2]) if len(stk_d) > 1 else 0

        if pk <= pd_ and ck > cd and ck < 40:   # 스토캐 골든크로스 (과매도)
            score += 2; signals.append('스토캐 골든크로스')
        elif ck < 20:
            score += 1; signals.append('스토캐 과매도')

        # ── 거래량 급증 + 상승 ──
        vol_ma20 = float(volume.rolling(20).mean().iloc[-1])
        cur_vol  = float(volume.iloc[-1])
        if vol_ma20 > 0 and cur_vol > vol_ma20 * 2 and cur > float(close.iloc[-2]):
            score += 1; signals.append('거래량 급증')

        # ── 최근 5일 등락 ──
        if len(close) >= 5:
            chg5 = (cur - float(close.iloc[-5])) / float(close.iloc[-5]) * 100
        else:
            chg5 = 0

        prev_close = float(close.iloc[-2]) if len(close) > 1 else cur
        change_pct = (cur - prev_close) / prev_close * 100 if prev_close else 0

        return {
            'score':     score,
            'signals':   signals[:4],       # 상위 4개 신호만
            'rsi':       round(rsi, 1),
            'bbPct':     round(bb_pct * 100, 1),
            'price':     safe_int(cur),
            'changePct': round(change_pct, 2),
            'chg5':      round(chg5, 2),
        }
    except Exception as e:
        return None

def _build_reason(signals, rsi=None, bbPct=None):
    """추천 사유 한 줄 요약 생성"""
    parts = []
    sigs = signals or []
    # RSI
    if any('RSI 과매도 반등' in s for s in sigs):
        parts.append(f'RSI 과매도 반등({rsi:.0f})' if rsi else 'RSI 과매도 반등')
    elif any('RSI 과매도' in s for s in sigs):
        parts.append(f'RSI 과매도({rsi:.0f})' if rsi else 'RSI 과매도')
    elif any('RSI 저점' in s for s in sigs):
        parts.append(f'RSI 저점({rsi:.0f})' if rsi else 'RSI 저점')
    # BB
    if any('BB 하단 이탈' in s for s in sigs):
        parts.append('BB 하단 이탈')
    elif any('BB 하단 근접' in s for s in sigs):
        parts.append('BB 하단 근접')
    # MACD
    if any('MACD 골든크로스' in s for s in sigs):
        parts.append('MACD 골든크로스')
    elif any('MACD 상승' in s for s in sigs):
        parts.append('MACD 상승')
    # 이평선
    if any('완전 정배열' in s for s in sigs):
        parts.append('완전 정배열')
    elif any('MA 골든크로스' in s for s in sigs):
        parts.append('MA 골든크로스')
    # 스토캐스틱
    if any('스토캐 골든크로스' in s for s in sigs):
        parts.append('스토캐 반등')
    elif any('스토캐 과매도' in s for s in sigs):
        parts.append('스토캐 과매도')
    # 거래량
    if any('거래량 급증' in s for s in sigs):
        parts.append('거래량 급증')
    # 실적 신호
    for s in sigs:
        if any(k in s for k in ['EPS','ROE','매출','흑자','배당']):
            parts.append(s); break
    if not parts and sigs:
        parts = sigs[:2]
    return ' · '.join(parts[:3]) or '기술적 매수 신호'

def _scan_market_candidates(candidates, n=100):
    """후보 종목 배치 다운로드 → 점수 계산 → 전체 결과 반환 (score 내림차순)"""
    results = []
    tickers = [c['ticker'] for c in candidates]
    BATCH   = 50
    for i in range(0, len(tickers), BATCH):
        batch_tickers = tickers[i:i + BATCH]
        batch_cands   = candidates[i:i + BATCH]
        try:
            raw = yf.download(
                batch_tickers, period='6mo',
                auto_adjust=True, progress=False,
                group_by='ticker', threads=True
            )
            for cand in batch_cands:
                tk = cand['ticker']
                try:
                    hist = raw if len(batch_tickers) == 1 else (
                        raw[tk].dropna(how='all')
                        if tk in raw.columns.get_level_values(0) else None)
                    if hist is None: continue
                    sc = _quick_score(hist)
                    if sc:
                        results.append({**cand, **sc})
                except Exception:
                    pass
        except Exception as e:
            print(f'[추천] 배치 오류: {e}')
        print(f'[추천] {min(i+BATCH, len(tickers))}/{len(tickers)} 처리 중...')
    results.sort(key=lambda x: (x['score'], x.get('rsi', 50) * -1), reverse=True)
    return results

def _run_recommendation(force=False):
    """추천 종목 계산 — 코스피/코스닥/ETF 각 5종목 (백그라운드 실행)"""
    global _reco_running
    if _reco_running:
        return
    _reco_running = True
    try:
        print('[추천] 스캔 시작: 코스피/코스닥/ETF 각 100종목...')
        by_market = _get_candidates_by_market(100)

        # ① 기술적 분석 1차 필터 — min_score 없이 전체 스캔 후 상위 15개 확보
        kospi_cand  = _scan_market_candidates(by_market['KOSPI'])[:15]
        kosdaq_cand = _scan_market_candidates(by_market['KOSDAQ'])[:15]
        etf_cand    = _scan_market_candidates(by_market['ETF'])[:15]

        # ② 상위 후보에 실적 데이터 반영 (개별 API 호출)
        def _enrich_with_fundamentals(candidates):
            enriched = []
            for item in candidates:
                try:
                    fund = _get_fundamentals(item['ticker'])
                    f_score, f_signals = _fundamental_score(fund)
                    combined_score = item['score'] + f_score
                    all_signals = (item.get('signals') or []) + f_signals
                    enriched.append({
                        **item,
                        'score':        combined_score,
                        'techScore':    item['score'],
                        'fundScore':    f_score,
                        'fundSignals':  f_signals,
                        'signals':      all_signals,
                        'reason':       _build_reason(all_signals, item.get('rsi'), item.get('bbPct')),
                        'per':          fund.get('per'),
                        'epsGrowth':    fund.get('epsGrowth'),
                        'revGrowth':    fund.get('revGrowth'),
                        'roe':          fund.get('roe'),
                    })
                except:
                    sigs = item.get('signals') or []
                    enriched.append({
                        **item,
                        'reason': _build_reason(sigs, item.get('rsi'), item.get('bbPct'))
                    })
            # 종합 점수 기준 재정렬
            enriched.sort(key=lambda x: x['score'], reverse=True)
            return enriched

        print('[추천] 실적 데이터 반영 중...')
        kospi_res  = _enrich_with_fundamentals(kospi_cand)[:5]
        kosdaq_res = _enrich_with_fundamentals(kosdaq_cand)[:5]
        etf_res    = _enrich_with_fundamentals(etf_cand)[:5]

        total_scanned = (len(by_market['KOSPI']) +
                         len(by_market['KOSDAQ']) + len(by_market['ETF']))
        all_items = kospi_res + kosdaq_res + etf_res

        cache = {
            'updated': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'date':    datetime.now().strftime('%Y-%m-%d'),
            'items':   all_items,           # 하위 호환
            'kospi':   kospi_res,
            'kosdaq':  kosdaq_res,
            'etf':     etf_res,
            'scanned': total_scanned,
        }
        # 이전 캐시를 히스토리로 저장 (날짜가 다를 때만)
        if os.path.exists(RECO_CACHE_FILE):
            try:
                with open(RECO_CACHE_FILE, 'r', encoding='utf-8') as f:
                    old_cache = json.load(f)
                old_date = old_cache.get('date', '')
                today_str = datetime.now().strftime('%Y-%m-%d')
                if old_date and old_date != today_str:
                    print(f'[추천 히스토리] {old_date} 추천 성과 계산 중...')
                    updated_items = []
                    for item in old_cache.get('items', []):
                        ticker = item.get('ticker', '')
                        prev_price = item.get('price', 0)
                        try:
                            cur_price, cur_chg, _ = get_current_price(ticker)
                            perf = round((cur_price - prev_price) / prev_price * 100, 2) if (cur_price and prev_price) else None
                        except Exception:
                            cur_price, perf = None, None
                        updated_items.append({**item, 'prevPrice': prev_price, 'curPrice': cur_price, 'perfPct': perf})
                    history = {
                        'date': old_date,
                        'savedOn': today_str,
                        'items': updated_items,
                        'kospi':  [i for i in updated_items if i.get('market') == 'KOSPI'],
                        'kosdaq': [i for i in updated_items if i.get('market') == 'KOSDAQ'],
                        'etf':    [i for i in updated_items if i.get('market') == 'ETF'],
                    }
                    with open(RECO_HISTORY_FILE, 'w', encoding='utf-8') as f:
                        json.dump(history, f, ensure_ascii=False, indent=2)
                    print(f'[추천 히스토리] 저장 완료')
            except Exception as e:
                print(f'[추천 히스토리] 저장 오류: {e}')

        with open(RECO_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        print(f'[추천] 완료 → 코스피:{len(kospi_res)} 코스닥:{len(kosdaq_res)} ETF:{len(etf_res)}')
    except Exception as e:
        print(f'[추천] 오류: {e}')
    finally:
        _reco_running = False

def _reco_needed():
    """오늘 날짜 추천이 필요한지 확인 (오전 8시 이후만)"""
    now = datetime.now()
    if now.hour < 8:
        return False
    today = now.strftime('%Y-%m-%d')
    if os.path.exists(RECO_CACHE_FILE):
        try:
            with open(RECO_CACHE_FILE, 'r', encoding='utf-8') as f:
                cache = json.load(f)
            if cache.get('date') == today:
                return False   # 오늘 이미 완료
        except Exception:
            pass
    return True

def _auto_start_reco():
    """앱 시작 시 오늘 추천 없으면 바로 실행"""
    if _reco_needed():
        print('[추천] 오늘 추천 없음 → 백그라운드 분석 시작')
        threading.Thread(target=_run_recommendation, daemon=True).start()
    else:
        print('[추천] 오늘 캐시 존재 또는 8시 이전 — 갱신 생략')

def _daily_reco_loop():
    """매일 오전 8시 이후 날짜 변경 감지 → 자동 갱신 (10분마다 체크)"""
    import time as _time
    while True:
        _time.sleep(600)   # 10분 대기
        try:
            if _reco_needed() and not _reco_running:
                print('[추천] 새 날짜 감지 → 자동 갱신 시작')
                threading.Thread(target=_run_recommendation, daemon=True).start()
        except Exception as e:
            print(f'[추천 루프] 오류: {e}')

threading.Thread(target=_auto_start_reco,  daemon=True).start()
threading.Thread(target=_daily_reco_loop,  daemon=True).start()

# ════════════════════════════════════════════════
# 투자 유형별 추천: 단기 / 중기 / 장기
# ════════════════════════════════════════════════

RECO_TYPED_FILE = 'reco_typed.json'
_typed_reco_running = False

# 장기 성장 섹터 키워드
LONG_GROWTH_KEYWORDS = [
    '반도체','하이닉스','한미반도체','DB하이텍','HPSP','피에스케이',
    '에너지솔루션','삼성SDI','에코프로','포스코퓨처','엘앤에프',
    '바이오로직스','셀트리온','한미약품','HLB','알테오젠','오스코텍',
    '에어로스페이스','방산','항공우주','로템','LIG넥스원',
    '한국조선','현대중공업','삼성중공업','한화오션','두산에너빌리티',
    'NAVER','카카오','크래프톤','넥슨','NHN',
]

def _score_short(hist):
    """단기(1~4주) 점수: RSI·MACD·BB 즉각 반등 신호 중심"""
    if hist is None or hist.empty or len(hist) < 20:
        return None
    try:
        close  = hist['Close'].astype(float)
        volume = hist['Volume'].astype(float)
        high   = hist['High'].astype(float)
        low    = hist['Low'].astype(float)
        cur    = float(close.iloc[-1])
        if cur <= 0: return None
        score, signals = 0, []

        # MA5/MA20 골든크로스
        ma5  = close.rolling(5).mean()
        ma20 = close.rolling(20).mean()
        v5   = float(ma5.iloc[-1]);  p5  = float(ma5.iloc[-2])  if len(ma5)  > 1 else v5
        v20  = float(ma20.iloc[-1]); p20 = float(ma20.iloc[-2]) if len(ma20) > 1 else v20
        if p5 <= p20 and v5 > v20:
            score += 4; signals.append('MA5/20 골든크로스')
        elif cur > v5 > v20:
            score += 1; signals.append('단기 정배열')

        # RSI 과매도 강조
        d     = close.diff()
        gain  = d.where(d > 0, 0).rolling(14).mean()
        loss  = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi_s = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
        rsi   = float(rsi_s.iloc[-1])
        prev_rsi = float(rsi_s.iloc[-2]) if len(rsi_s) > 1 else rsi
        if rsi < 30 and rsi > prev_rsi:
            score += 5; signals.append(f'RSI 과매도 반등({rsi:.0f})')
        elif rsi < 30:
            score += 3; signals.append(f'RSI 극과매도({rsi:.0f})')
        elif rsi < 40:
            score += 2; signals.append(f'RSI 저점({rsi:.0f})')
        elif rsi > 75:
            score -= 3

        # MACD 골든크로스
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd  = ema12 - ema26
        sig   = macd.ewm(span=9, adjust=False).mean()
        cm, pm = float(macd.iloc[-1]), float(macd.iloc[-2]) if len(macd) > 1 else 0
        cs, ps = float(sig.iloc[-1]),  float(sig.iloc[-2])  if len(sig)  > 1 else 0
        if pm <= ps and cm > cs:
            score += 5; signals.append('MACD 골든크로스')
        elif cm > cs and cm > 0:
            score += 2; signals.append('MACD 상승 중')
        elif pm >= ps and cm < cs:
            score -= 3

        # BB 하단 반등
        bb_mid = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_lo  = bb_mid - 2 * bb_std
        bb_up  = bb_mid + 2 * bb_std
        bbl, bbu = float(bb_lo.iloc[-1]), float(bb_up.iloc[-1])
        bb_pct = (cur - bbl) / (bbu - bbl + 1e-9)
        if bb_pct < 0.1:
            score += 4; signals.append('BB 하단 이탈')
        elif bb_pct < 0.25:
            score += 2; signals.append('BB 하단 근접')
        elif bb_pct > 0.9:
            score -= 2

        # 스토캐스틱 극과매도 반등
        low14  = low.rolling(14).min()
        high14 = high.rolling(14).max()
        stk    = 100 * (close - low14) / (high14 - low14 + 1e-9)
        stk_d  = stk.rolling(3).mean()
        ck, pk  = float(stk.iloc[-1]),   float(stk.iloc[-2])   if len(stk)   > 1 else 0
        cd, pd_ = float(stk_d.iloc[-1]), float(stk_d.iloc[-2]) if len(stk_d) > 1 else 0
        if pk <= pd_ and ck > cd and ck < 30:
            score += 4; signals.append('스토캐 극과매도 반등')
        elif pk <= pd_ and ck > cd and ck < 45:
            score += 2; signals.append('스토캐 골든크로스')
        elif ck < 20:
            score += 2; signals.append('스토캐 극과매도')

        # 거래량 폭발적 급증
        vol_ma  = float(volume.rolling(20).mean().iloc[-1])
        cur_vol = float(volume.iloc[-1])
        if vol_ma > 0 and cur_vol > vol_ma * 2.5 and cur > float(close.iloc[-2]):
            score += 3; signals.append('거래량 폭발적 급증')
        elif vol_ma > 0 and cur_vol > vol_ma * 1.5 and cur > float(close.iloc[-2]):
            score += 1; signals.append('거래량 증가')

        prev_close = float(close.iloc[-2]) if len(close) > 1 else cur
        chg = (cur - prev_close) / prev_close * 100 if prev_close else 0
        chg5 = (cur - float(close.iloc[-5])) / float(close.iloc[-5]) * 100 if len(close) >= 5 else 0
        return {'score': score, 'signals': signals[:4],
                'rsi': round(rsi, 1), 'bbPct': round(bb_pct * 100, 1),
                'price': safe_int(cur), 'changePct': round(chg, 2), 'chg5': round(chg5, 2)}
    except Exception:
        return None


def _score_mid(hist):
    """중기(1~6개월) 점수: MA 추세 정배열 + 안정적 모멘텀"""
    if hist is None or hist.empty or len(hist) < 60:
        return None
    try:
        close = hist['Close'].astype(float)
        cur   = float(close.iloc[-1])
        if cur <= 0: return None
        score, signals = 0, []

        # MA 정배열 (중기 핵심)
        ma5  = close.rolling(5).mean()
        ma20 = close.rolling(20).mean()
        ma60 = close.rolling(60).mean()
        v5  = float(ma5.iloc[-1])
        v20 = float(ma20.iloc[-1]); p20 = float(ma20.iloc[-2]) if len(ma20) > 1 else v20
        v60_raw = ma60.iloc[-1]
        v60 = float(v60_raw) if not np.isnan(v60_raw) else None
        if v60:
            p60 = float(ma60.iloc[-2]) if len(ma60) > 1 else v60
            if p20 <= p60 and v20 > v60:
                score += 5; signals.append('MA20/60 골든크로스')
            elif cur > v5 > v20 > v60:
                score += 4; signals.append('완전 정배열')
            elif v20 > v60 and cur > v20:
                score += 2; signals.append('중기 상승 추세')
            elif v20 < v60:
                score -= 3

        # RSI 중간 구간 선호
        d     = close.diff()
        gain  = d.where(d > 0, 0).rolling(14).mean()
        loss  = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi_s = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
        rsi   = float(rsi_s.iloc[-1])
        if 40 <= rsi <= 62:
            score += 2; signals.append(f'RSI 안정 구간({rsi:.0f})')
        elif rsi < 40:
            score += 1; signals.append(f'RSI 저점({rsi:.0f})')
        elif rsi > 70:
            score -= 2

        # MACD 상방 유지
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd  = ema12 - ema26
        sig   = macd.ewm(span=9, adjust=False).mean()
        cm = float(macd.iloc[-1])
        cs, ps = float(sig.iloc[-1]), float(sig.iloc[-2]) if len(sig) > 1 else 0
        if cm > 0 and cm > cs:
            score += 3; signals.append('MACD 상방 유지')
        elif cm > cs:
            score += 1; signals.append('MACD 상승 전환')
        elif cm < cs and cm < 0:
            score -= 2

        # BB 하단~중간 선호 (상승 여력)
        bb_mid = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_lo  = bb_mid - 2 * bb_std
        bb_up  = bb_mid + 2 * bb_std
        bbl, bbu = float(bb_lo.iloc[-1]), float(bb_up.iloc[-1])
        bb_pct = (cur - bbl) / (bbu - bbl + 1e-9)
        if 0.2 <= bb_pct <= 0.55:
            score += 2; signals.append('BB 중하단 안정')
        elif bb_pct < 0.2:
            score += 1; signals.append('BB 하단 (매수 기회)')
        elif bb_pct > 0.85:
            score -= 1

        # 52주 저점 대비 위치
        if len(close) >= 120:
            low52  = float(close.rolling(120).min().iloc[-1])
            high52 = float(close.rolling(120).max().iloc[-1])
            pos52  = (cur - low52) / (high52 - low52 + 1e-9)
            if pos52 < 0.35:
                score += 2; signals.append('52주 저점 부근 (상승 여력)')
            elif pos52 > 0.85:
                score -= 1

        prev_close = float(close.iloc[-2]) if len(close) > 1 else cur
        chg  = (cur - prev_close) / prev_close * 100 if prev_close else 0
        chg5 = (cur - float(close.iloc[-5])) / float(close.iloc[-5]) * 100 if len(close) >= 5 else 0
        return {'score': score, 'signals': signals[:4],
                'rsi': round(rsi, 1), 'bbPct': round(bb_pct * 100, 1),
                'price': safe_int(cur), 'changePct': round(chg, 2), 'chg5': round(chg5, 2)}
    except Exception:
        return None


def _score_long(hist, name=''):
    """장기(6개월+) 점수: 성장 섹터 + 장기 MA 추세 (펀더멘털은 _enrich_typed에서 가중 반영)"""
    if hist is None or hist.empty or len(hist) < 60:
        return None
    try:
        close = hist['Close'].astype(float)
        cur   = float(close.iloc[-1])
        if cur <= 0: return None
        score, signals = 0, []

        # 성장 섹터 키워드 매칭
        if any(k in name for k in LONG_GROWTH_KEYWORDS):
            score += 4; signals.append('미래 성장 섹터')

        # 장기 MA (MA60, MA120)
        ma20  = close.rolling(20).mean()
        ma60  = close.rolling(60).mean()
        ma120 = close.rolling(min(120, len(close))).mean()
        v20   = float(ma20.iloc[-1])
        v60_r = ma60.iloc[-1];  v60  = float(v60_r)  if not np.isnan(v60_r)  else None
        v120_r= ma120.iloc[-1]; v120 = float(v120_r) if not np.isnan(v120_r) else None
        if v60 and v120:
            p60  = float(ma60.iloc[-2])  if len(ma60)  > 1 else v60
            p120 = float(ma120.iloc[-2]) if len(ma120) > 1 else v120
            if p60 <= p120 and v60 > v120:
                score += 5; signals.append('장기 MA 골든크로스')
            elif cur > v20 > v60 > v120:
                score += 4; signals.append('장기 완전 정배열')
            elif v60 > v120:
                score += 2; signals.append('장기 상승 추세')
            else:
                score -= 2

        # 52주 저점 부근 (매수 기회)
        if len(close) >= 120:
            low52  = float(close.rolling(120).min().iloc[-1])
            high52 = float(close.rolling(120).max().iloc[-1])
            pos52  = (cur - low52) / (high52 - low52 + 1e-9)
            if pos52 < 0.25:
                score += 3; signals.append('장기 저점 구간 (매수 적기)')
            elif pos52 < 0.40:
                score += 2; signals.append('52주 하단 40%')
            elif pos52 > 0.90:
                score -= 1

        # RSI
        d     = close.diff()
        gain  = d.where(d > 0, 0).rolling(14).mean()
        loss  = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi_s = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))
        rsi   = float(rsi_s.iloc[-1])
        if 45 <= rsi <= 65:
            score += 1; signals.append(f'RSI 장기 안정({rsi:.0f})')

        bb_mid = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_lo  = bb_mid - 2 * bb_std
        bb_up  = bb_mid + 2 * bb_std
        bbl, bbu = float(bb_lo.iloc[-1]), float(bb_up.iloc[-1])
        bb_pct = (cur - bbl) / (bbu - bbl + 1e-9)

        prev_close = float(close.iloc[-2]) if len(close) > 1 else cur
        chg  = (cur - prev_close) / prev_close * 100 if prev_close else 0
        chg5 = (cur - float(close.iloc[-5])) / float(close.iloc[-5]) * 100 if len(close) >= 5 else 0
        return {'score': score, 'signals': signals[:4],
                'rsi': round(rsi, 1), 'bbPct': round(bb_pct * 100, 1),
                'price': safe_int(cur), 'changePct': round(chg, 2), 'chg5': round(chg5, 2)}
    except Exception:
        return None


def _build_reason_typed(signals, horizon, rsi=None, fund=None):
    """투자 유형별 추천 사유 생성"""
    parts = []
    sigs  = signals or []
    if horizon == 'short':
        priority = ['골든크로스','과매도 반등','BB 하단','거래량 폭발','스토캐 극과매도']
    elif horizon == 'mid':
        priority = ['정배열','골든크로스','RSI 안정','MACD 상방','저점']
    else:
        priority = ['성장 섹터','장기 MA','저점 구간','정배열','장기 상승']
    for kw in priority:
        for s in sigs:
            if kw in s and s not in parts:
                parts.append(s); break
    if fund:
        if horizon in ('mid', 'long') and fund.get('epsGrowth') and fund['epsGrowth'] >= 10:
            parts.append(f'EPS +{fund["epsGrowth"]}%')
        if horizon == 'long' and fund.get('roe') and fund['roe'] >= 15:
            parts.append(f'ROE {fund["roe"]}% 우수')
        if horizon in ('mid', 'long') and fund.get('per') and 0 < fund['per'] < 15:
            parts.append(f'PER {fund["per"]:.1f} 저평가')
    if not parts and sigs:
        parts = sigs[:2]
    default = {'short': '단기 기술적 매수 신호', 'mid': '중기 상승 추세 형성', 'long': '장기 성장 기대'}
    return ' · '.join(parts[:3]) or default.get(horizon, '매수 신호')


def _run_typed_reco(force=False):
    """단기/중기/장기 추천 종목 동시 스캔 (백그라운드)"""
    global _typed_reco_running
    if _typed_reco_running:
        return
    _typed_reco_running = True
    try:
        print('[타입별 추천] 스캔 시작 (단기/중기/장기)...')
        by_market = _get_candidates_by_market(100)

        def _scan_typed_market(candidates):
            """1년치 데이터 한 번 다운로드 → 3가지 점수 동시 계산 (무조건 5종목 보장)"""
            res = {'short': [], 'mid': [], 'long': []}
            tickers = [c['ticker'] for c in candidates]
            BATCH = 50
            for i in range(0, len(tickers), BATCH):
                bt = tickers[i:i+BATCH]; bc = candidates[i:i+BATCH]
                try:
                    raw = yf.download(bt, period='1y', auto_adjust=True,
                                      progress=False, group_by='ticker', threads=True)
                    # yfinance MultiIndex 안전 접근
                    try:
                        top_lvl = set(raw.columns.get_level_values(0).unique())
                    except Exception:
                        top_lvl = set()
                    for cand in bc:
                        tk = cand['ticker']
                        try:
                            if len(bt) == 1:
                                hist = raw
                            elif tk in top_lvl:
                                hist = raw[tk].dropna(how='all')
                            else:
                                continue
                            if hist is None or hist.empty: continue
                            nm = cand.get('name', '')
                            for hz, fn in [
                                ('short', lambda h: _score_short(h)),
                                ('mid',   lambda h: _score_mid(h)),
                                ('long',  lambda h, n=nm: _score_long(h, n)),
                            ]:
                                sc = fn(hist)
                                if sc is not None:          # score=0도 포함
                                    res[hz].append({**cand, **sc})
                        except Exception:
                            pass
                except Exception as e:
                    print(f'[타입별 추천] 배치 오류: {e}')
                print(f'[타입별 추천] {min(i+BATCH,len(tickers))}/{len(tickers)}')

            # ── 각 유형별로 상위 정렬 후, 5개 미만이면 나머지 후보로 채우기 ──
            for hz in res:
                res[hz].sort(key=lambda x: x.get('score', 0), reverse=True)
                if len(res[hz]) < 5:
                    scored_tk = {x['ticker'] for x in res[hz]}
                    for cand in candidates:
                        if len(res[hz]) >= 5:
                            break
                        if cand['ticker'] not in scored_tk:
                            res[hz].append({
                                **cand,
                                'score': -99, 'signals': ['데이터 부족'],
                                'rsi': None, 'bbPct': None,
                                'price': None, 'changePct': 0, 'chg5': 0,
                            })
                            scored_tk.add(cand['ticker'])
            return res

        def _enrich_typed_market(res_by_horizon):
            """상위 15개에 펀더멘털 반영 → 무조건 5종목 반환"""
            out = {}
            weights = {'short': 1.0, 'mid': 1.5, 'long': 2.0}
            for hz, cands in res_by_horizon.items():
                enriched = []
                pool = cands[:15] if len(cands) >= 15 else cands  # 있는 만큼 사용
                for item in pool:
                    try:
                        fund = _get_fundamentals(item['ticker'])
                        f_score, f_sigs = _fundamental_score(fund)
                        w = weights[hz]
                        combined  = item['score'] + round(f_score * w)
                        all_sigs  = (item.get('signals') or []) + f_sigs
                        enriched.append({
                            **item, 'score': combined,
                            'techScore': item['score'], 'fundScore': f_score,
                            'signals': all_sigs,
                            'reason': _build_reason_typed(all_sigs, hz, item.get('rsi'), fund),
                            'per': fund.get('per'), 'pbr': fund.get('pbr'),
                            'epsGrowth': fund.get('epsGrowth'),
                            'revGrowth': fund.get('revGrowth'),
                            'roe': fund.get('roe'),
                        })
                    except Exception:
                        sigs = item.get('signals') or []
                        enriched.append({**item,
                            'reason': _build_reason_typed(sigs, hz, item.get('rsi'))})
                enriched.sort(key=lambda x: x.get('score', 0), reverse=True)
                top5 = enriched[:5]
                # 5개 미만이면 나머지 pool(점수 낮은 것)로 채우기
                if len(top5) < 5:
                    used = {x['ticker'] for x in top5}
                    for item in cands[15:]:
                        if len(top5) >= 5: break
                        if item['ticker'] not in used:
                            sigs = item.get('signals') or []
                            top5.append({**item,
                                'reason': _build_reason_typed(sigs, hz, item.get('rsi'))})
                            used.add(item['ticker'])
                out[hz] = top5
            return out

        print('[타입별 추천] KOSPI 분석...')
        kospi_r  = _enrich_typed_market(_scan_typed_market(by_market['KOSPI']))
        print('[타입별 추천] KOSDAQ 분석...')
        kosdaq_r = _enrich_typed_market(_scan_typed_market(by_market['KOSDAQ']))
        print('[타입별 추천] ETF 분석...')
        etf_r    = _enrich_typed_market(_scan_typed_market(by_market['ETF']))

        cache = {
            'date': datetime.now().strftime('%Y-%m-%d'),
            'updated': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'short': {'kospi': kospi_r['short'],  'kosdaq': kosdaq_r['short'],  'etf': etf_r['short']},
            'mid':   {'kospi': kospi_r['mid'],    'kosdaq': kosdaq_r['mid'],    'etf': etf_r['mid']},
            'long':  {'kospi': kospi_r['long'],   'kosdaq': kosdaq_r['long'],   'etf': etf_r['long']},
        }
        with open(RECO_TYPED_FILE, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        print(f'[타입별 추천] 완료 → {cache["updated"]}')
    except Exception as e:
        print(f'[타입별 추천] 오류: {e}')
    finally:
        _typed_reco_running = False


def _typed_reco_needed():
    now = datetime.now()
    today = now.strftime('%Y-%m-%d')
    # 캐시 파일 자체가 없으면 시간 무관하게 실행 필요
    if not os.path.exists(RECO_TYPED_FILE):
        return True
    try:
        with open(RECO_TYPED_FILE, 'r', encoding='utf-8') as f:
            c = json.load(f)
        if c.get('date') == today: return False   # 오늘 캐시 있음 → 불필요
    except Exception:
        return True   # 파일 깨짐 → 재생성 필요
    # 파일은 있지만 날짜 다름 → 오전 8시 이후에만 갱신
    if now.hour < 8: return False
    return True


def _auto_start_typed_reco():
    import time as _time
    _time.sleep(60)   # 기존 추천 실행 후 시작
    if _typed_reco_needed():
        print('[타입별 추천] 캐시 없음 또는 갱신 필요 → 백그라운드 분석 시작')
        threading.Thread(target=_run_typed_reco, daemon=True).start()
    else:
        print('[타입별 추천] 오늘 캐시 존재 → 갱신 생략')


def _daily_typed_reco_loop():
    import time as _time
    while True:
        _time.sleep(600)
        try:
            if _typed_reco_needed() and not _typed_reco_running:
                print('[타입별 추천] 날짜 변경 감지 → 자동 갱신')
                threading.Thread(target=_run_typed_reco, daemon=True).start()
        except Exception as e:
            print(f'[타입별 추천 루프] 오류: {e}')


threading.Thread(target=_auto_start_typed_reco,  daemon=True).start()
threading.Thread(target=_daily_typed_reco_loop,   daemon=True).start()


@app.route('/api/recommendations/typed')
def get_typed_recommendations():
    """단기/중기/장기 추천 종목 반환"""
    if os.path.exists(RECO_TYPED_FILE):
        try:
            with open(RECO_TYPED_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            data['running'] = _typed_reco_running
            return jsonify(data)
        except Exception as e:
            return jsonify({'error': str(e)}), 500
    return jsonify({'running': _typed_reco_running,
                    'short': {}, 'mid': {}, 'long': {}})


@app.route('/api/recommendations/typed/refresh', methods=['POST'])
def refresh_typed_recommendations():
    if _typed_reco_running:
        return jsonify({'status': 'already_running'})
    threading.Thread(target=_run_typed_reco, args=(True,), daemon=True).start()
    return jsonify({'status': 'started'})


def _preload_futures():
    """서버 시작 시 선물/지수 데이터 미리 로드 (첫 요청 타임아웃 방지)"""
    import time as _time
    _time.sleep(8)  # 서버 완전 시작 대기
    print('[선물] 초기 데이터 로드 시작...')
    try:
        name_map = {t: n for grp in FUTURES_GROUPS for t, n in grp['items']}
        price_map = {}
        for grp in FUTURES_GROUPS:
            tickers = [t for t, _ in grp['items']]
            batch_result = _fetch_group_batch(tickers)
            for tk in tickers:
                if tk in batch_result:
                    price_map[tk] = batch_result[tk]
                else:
                    result = _fetch_ticker_data(tk)
                    if result:
                        price_map[tk] = result
        groups_out = []
        for grp in FUTURES_GROUPS:
            items_out = [{'ticker': tk, 'name': name_map[tk], **price_map[tk]}
                         for tk, _ in grp['items'] if tk in price_map]
            if items_out:
                groups_out.append({'id': grp['id'], 'name': grp['name'], 'items': items_out})
        now_ts = datetime.now().timestamp()
        _futures_cache['data'] = {
            'groups':    groups_out,
            'updatedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'fetchedTs': now_ts,
        }
        _futures_cache['ts'] = now_ts
        print(f'[선물] 초기 로드 완료: {len(groups_out)}개 그룹')
    except Exception as e:
        print(f'[선물] 초기 로드 오류: {e}')

threading.Thread(target=_preload_futures, daemon=True).start()

# ════════════════════════════════════════════════
# 라우트: 종목 검색 (내장 DB)
# ════════════════════════════════════════════════

@app.route('/api/search')
def search_stocks():
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({'results': [], 'ready': _db_ready})
    if not _stock_list:
        # DB 아직 로딩 중이면 kr_stocks 폴백
        from kr_stocks import search as kr_search
        return jsonify({'results': kr_search(q), 'ready': False})

    qu = q.upper()
    exact, starts, contains = [], [], []
    for item in _stock_list:
        nm, cd = item['name'], item['code']
        if nm == q or cd == qu:
            exact.append(item)
        elif nm.startswith(q) or cd.startswith(qu):
            starts.append(item)
        elif q in nm or qu in cd:
            contains.append(item)
    return jsonify({'results': (exact + starts + contains)[:20], 'ready': True})

@app.route('/api/db-status')
def db_status():
    return jsonify({'ready': _db_ready, 'count': len(_stock_list)})

@app.route('/api/recommendations')
def get_recommendations():
    if os.path.exists(RECO_CACHE_FILE):
        try:
            with open(RECO_CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            data['running'] = _reco_running
            return jsonify(data)
        except Exception:
            pass
    return jsonify({'items': [], 'running': _reco_running,
                    'updated': None, 'scanned': 0})

_hist_live_cache = {'data': None, 'ts': 0}   # 5분 캐시

@app.route('/api/recommendations/history')
def get_reco_history():
    """전날 추천 종목을 불러온 후, 오늘 현재가로 수익률을 실시간 재계산"""
    if not os.path.exists(RECO_HISTORY_FILE):
        return jsonify({'items': [], 'kospi': [], 'kosdaq': [], 'etf': [], 'date': None})

    try:
        with open(RECO_HISTORY_FILE, 'r', encoding='utf-8') as f:
            hist_data = json.load(f)
    except Exception:
        return jsonify({'items': [], 'kospi': [], 'kosdaq': [], 'etf': [], 'date': None})

    items = hist_data.get('items', [])
    if not items:
        return jsonify(hist_data)

    # 5분 캐시 확인
    now_ts = datetime.now().timestamp()
    if _hist_live_cache['data'] and (now_ts - _hist_live_cache['ts']) < 300:
        return jsonify(_hist_live_cache['data'])

    # 배치로 현재가 조회 (period='2d' → 어제 종가 + 오늘 현재가)
    tickers = [item['ticker'] for item in items]
    price_map = {}  # ticker → (현재가, 어제종가)
    try:
        raw = yf.download(tickers, period='2d', auto_adjust=True,
                          progress=False, group_by='ticker', threads=True)
        for tk in tickers:
            try:
                hist = raw[tk] if len(tickers) > 1 else raw
                hist = hist.dropna(subset=['Close'])
                if len(hist) >= 1:
                    today_close = float(hist['Close'].iloc[-1])
                    prev_close  = float(hist['Close'].iloc[-2]) if len(hist) >= 2 else today_close
                    price_map[tk] = (today_close, prev_close)
            except Exception:
                pass
    except Exception as e:
        print(f'[히스토리 현재가] 배치 조회 오류: {e}')

    # prevPrice(추천일 종가) 대비 오늘 현재가로 수익률 재계산
    updated_items = []
    for item in items:
        tk         = item['ticker']
        prev_price = item.get('prevPrice') or item.get('price') or 0
        cur_price, today_prev = price_map.get(tk, (None, None))

        # 오늘 일간 등락 (어제 종가 → 오늘 현재가)
        day_chg = round((cur_price - today_prev) / today_prev * 100, 2) \
                  if (cur_price and today_prev) else None

        # 추천일 종가 대비 오늘 현재가 수익률
        perf_pct = round((cur_price - prev_price) / prev_price * 100, 2) \
                   if (cur_price and prev_price) else None

        updated_items.append({
            **item,
            'curPrice':  round(cur_price) if cur_price else None,
            'dayChgPct': day_chg,
            'perfPct':   perf_pct,
        })

    result = {
        **hist_data,
        'items':  updated_items,
        'kospi':  [i for i in updated_items if i.get('market') == 'KOSPI'],
        'kosdaq': [i for i in updated_items if i.get('market') == 'KOSDAQ'],
        'etf':    [i for i in updated_items if i.get('market') == 'ETF'],
        'fetchedAt': datetime.now().strftime('%H:%M:%S'),
    }

    _hist_live_cache['data'] = result
    _hist_live_cache['ts']   = now_ts
    return jsonify(result)

# ── 실시간 가격 캐시 (장 중 30초 / 장 외 5분 TTL) ──────────────────────
_price_cache: dict = {}          # ticker → {price, changePct, ts}
_prev_close_daily: dict = {}     # ticker → (date_str, float)  ← 하루 1회만 갱신

def _is_market_hours_kst() -> bool:
    """KST 08:00~20:00 평일 여부 (장 전·중·후 모두 포함)"""
    kst = datetime.utcnow() + timedelta(hours=9)
    return kst.weekday() < 5 and 8 <= kst.hour < 20


def _prev_close_for(tickers: list) -> dict:
    """전일 종가 일괄 조회 (하루에 한 번만 다운로드, 이후 캐시 반환)"""
    today = (datetime.utcnow() + timedelta(hours=9)).strftime('%Y-%m-%d')
    stale = [t for t in tickers if _prev_close_daily.get(t, ('', 0))[0] != today]
    if stale:
        try:
            if len(stale) == 1:
                h = yf.Ticker(stale[0]).history(period='5d', interval='1d')
                if len(h) >= 2:
                    _prev_close_daily[stale[0]] = (today, float(h['Close'].iloc[-2]))
            else:
                raw = yf.download(stale, period='5d', interval='1d',
                                  auto_adjust=True, progress=False,
                                  group_by='ticker', threads=True)
                for t in stale:
                    try:
                        h = raw[t] if len(stale) > 1 else raw
                        if len(h) >= 2:
                            _prev_close_daily[t] = (today, float(h['Close'].iloc[-2]))
                    except Exception:
                        pass
        except Exception as e:
            print(f'[prices] 전일종가 조회 오류: {e}')
    return {t: _prev_close_daily[t][1] for t in tickers if t in _prev_close_daily}


@app.route('/api/prices')
def get_batch_prices():
    """여러 종목 현재가 일괄 조회 (장 중 분봉 / 장 외 일봉, 서버 캐시 포함)"""
    raw     = request.args.get('tickers', '')
    tickers = [t.strip() for t in raw.split(',') if t.strip()]
    if not tickers:
        return jsonify({})

    now_ts      = datetime.now().timestamp()
    market_open = _is_market_hours_kst()
    ttl         = 30 if market_open else 300   # 장 중 30초 / 장 외 5분

    # 캐시 유효한 것은 그대로, 만료된 것만 재조회
    result: dict = {}
    stale:  list = []
    for t in tickers:
        c = _price_cache.get(t)
        if c and (now_ts - c['ts']) < ttl:
            result[t] = {'price': c['price'], 'changePct': c['changePct']}
        else:
            stale.append(t)

    if not stale:
        return jsonify(result)

    try:
        if market_open:
            # ── 장 중: 1분봉으로 현재가 ──────────────────────────────────
            prev_map = _prev_close_for(stale)      # 전일 종가 (캐시)
            if len(stale) == 1:
                h1m = yf.Ticker(stale[0]).history(period='1d', interval='1m')
                if not h1m.empty:
                    cur  = float(h1m['Close'].iloc[-1])
                    prev = prev_map.get(stale[0], cur)
                    chg  = round((cur - prev) / prev * 100, 2) if prev else 0
                    result[stale[0]] = {'price': round(cur), 'changePct': chg}
                    _price_cache[stale[0]] = {**result[stale[0]], 'ts': now_ts}
            else:
                d1m = yf.download(stale, period='1d', interval='1m',
                                  auto_adjust=True, progress=False,
                                  group_by='ticker', threads=True)
                for tk in stale:
                    try:
                        h = d1m[tk] if len(stale) > 1 else d1m
                        if h.empty:
                            continue
                        cur  = float(h['Close'].iloc[-1])
                        prev = prev_map.get(tk, cur)
                        chg  = round((cur - prev) / prev * 100, 2) if prev else 0
                        result[tk] = {'price': round(cur), 'changePct': chg}
                        _price_cache[tk] = {**result[tk], 'ts': now_ts}
                    except Exception:
                        pass
        else:
            # ── 장 외: 일봉 2일치 ─────────────────────────────────────────
            if len(stale) == 1:
                h = yf.Ticker(stale[0]).history(period='2d')
                if not h.empty:
                    cur  = float(h['Close'].iloc[-1])
                    prev = float(h['Close'].iloc[-2]) if len(h) >= 2 else cur
                    chg  = round((cur - prev) / prev * 100, 2) if prev else 0
                    result[stale[0]] = {'price': round(cur), 'changePct': chg}
                    _price_cache[stale[0]] = {**result[stale[0]], 'ts': now_ts}
            else:
                data = yf.download(stale, period='2d', auto_adjust=True,
                                   progress=False, group_by='ticker', threads=True)
                for tk in stale:
                    try:
                        h = data[tk] if len(stale) > 1 else data
                        if h.empty:
                            continue
                        cur  = float(h['Close'].iloc[-1])
                        prev = float(h['Close'].iloc[-2]) if len(h) >= 2 else cur
                        chg  = round((cur - prev) / prev * 100, 2) if prev else 0
                        result[tk] = {'price': round(cur), 'changePct': chg}
                        _price_cache[tk] = {**result[tk], 'ts': now_ts}
                    except Exception:
                        pass
    except Exception as e:
        print(f'[prices] 오류: {e}')
    return jsonify(result)

@app.route('/api/sectors')
def get_sectors():
    """섹터별 주가 추이 (캐시 30분)"""
    period = request.args.get('period', '3mo')
    now_ts = datetime.now().timestamp()

    # 캐시 유효 확인 (30분)
    cached = _sector_cache.get(period)
    if cached and (now_ts - cached['ts']) < 1800:
        return jsonify(cached['data'])

    result = []
    for sector_name, ticker_list in SECTOR_STOCKS.items():
        tickers   = [t for t, _ in ticker_list]
        name_map  = {t: n for t, n in ticker_list}
        try:
            if len(tickers) == 1:
                raw_hist = {tickers[0]: yf.Ticker(tickers[0]).history(period=period)}
            else:
                raw = yf.download(tickers, period=period, auto_adjust=True,
                                  progress=False, group_by='ticker', threads=True)
                # yfinance 버전에 따라 MultiIndex 접근 방식이 다름 → 안전하게 처리
                raw_hist = {}
                try:
                    top_lvl = raw.columns.get_level_values(0).unique().tolist()
                except Exception:
                    top_lvl = []
                for t in tickers:
                    try:
                        if t in top_lvl:
                            raw_hist[t] = raw[t]
                        elif hasattr(raw, 'columns') and t in raw.columns:
                            raw_hist[t] = raw[[t]]
                        else:
                            # 폴백: 개별 조회
                            raw_hist[t] = yf.Ticker(t).history(period=period)
                    except Exception:
                        try:
                            raw_hist[t] = yf.Ticker(t).history(period=period)
                        except Exception:
                            raw_hist[t] = pd.DataFrame()

            stocks_data = []
            sector_norm = None   # 정규화 합계

            for ticker in tickers:
                try:
                    hist = raw_hist[ticker].dropna(subset=['Close'])
                    if len(hist) < 2:
                        continue
                    closes = hist['Close']
                    cur    = float(closes.iloc[-1])
                    prev   = float(closes.iloc[-2])
                    start  = float(closes.iloc[0])
                    chg    = round((cur - prev) / prev * 100, 2) if prev else 0
                    perf   = round((cur - start) / start * 100, 2) if start else 0

                    stocks_data.append({
                        'ticker':    ticker,
                        'name':      name_map.get(ticker) or _kr_name(ticker) or ticker.split('.')[0],
                        'price':     round(cur),
                        'changePct': chg,
                        'perfPct':   perf,
                    })
                    norm = (closes / start).rename(ticker)
                    sector_norm = norm if sector_norm is None else sector_norm.add(norm, fill_value=0)
                except Exception:
                    pass

            if not stocks_data:
                continue

            if sector_norm is not None:
                sector_norm   = sector_norm / len(stocks_data)
                closes_list   = [round(float(v), 4) for v in sector_norm.values]
                dates_list    = sector_norm.index.strftime('%m/%d').tolist()
                sector_perf   = round((closes_list[-1] - closes_list[0]) / closes_list[0] * 100, 2) if closes_list[0] else 0
            else:
                closes_list, dates_list, sector_perf = [], [], 0

            result.append({
                'sector':  sector_name,
                'stocks':  stocks_data,
                'perfPct': sector_perf,
                'closes':  closes_list,
                'dates':   dates_list,
            })
        except Exception as e:
            print(f'[섹터] {sector_name} 오류: {e}')

    out = {'sectors': result, 'period': period,
           'updated': datetime.now().strftime('%Y-%m-%d %H:%M')}
    _sector_cache[period] = {'data': out, 'ts': now_ts}
    return jsonify(out)

def _fetch_ticker_data(tk):
    """단일 티커 5일 데이터 조회 → dict 반환, 실패 시 None"""
    try:
        hist = yf.Ticker(tk).history(period='5d', auto_adjust=False)
        if hist.empty:
            return None
        # Close 컬럼 확보 (auto_adjust=False → 'Close' 존재)
        col = 'Close' if 'Close' in hist.columns else hist.columns[0]
        closes = hist[col].dropna()
        if len(closes) < 1:
            return None
        cur  = float(closes.iloc[-1])
        prev = float(closes.iloc[-2]) if len(closes) >= 2 else cur
        chg  = cur - prev
        chg_pct = round(chg / prev * 100, 2) if prev else 0
        high = float(hist['High'].iloc[-1]) if 'High' in hist.columns else cur
        low  = float(hist['Low'].iloc[-1])  if 'Low'  in hist.columns else cur
        spark_closes = [round(float(v), 4) for v in closes.values]
        spark_dates  = [d.strftime('%m/%d') for d in closes.index]
        return {
            'price':     cur,
            'prevClose': prev,
            'change':    round(chg, 4),
            'changePct': chg_pct,
            'high':      high,
            'low':       low,
            'closes':    spark_closes,
            'dates':     spark_dates,
        }
    except Exception:
        return None

def _fetch_group_batch(tickers):
    """그룹 내 티커를 배치 다운로드 → {ticker: data} 반환"""
    price_map = {}
    if not tickers:
        return price_map
    try:
        if len(tickers) == 1:
            raw = yf.download(tickers[0], period='5d', auto_adjust=False,
                              progress=False)
            hist = raw.dropna(subset=['Close']) if 'Close' in raw.columns else raw.dropna()
            if not hist.empty:
                closes = hist['Close']
                cur  = float(closes.iloc[-1])
                prev = float(closes.iloc[-2]) if len(closes) >= 2 else cur
                chg  = cur - prev
                price_map[tickers[0]] = {
                    'price': cur, 'prevClose': prev,
                    'change': round(chg, 4),
                    'changePct': round(chg / prev * 100, 2) if prev else 0,
                    'high': float(hist['High'].iloc[-1]) if 'High' in hist.columns else cur,
                    'low':  float(hist['Low'].iloc[-1])  if 'Low'  in hist.columns else cur,
                    'closes': [round(float(v), 4) for v in closes.values],
                    'dates':  [d.strftime('%m/%d') for d in closes.index],
                }
            return price_map

        raw = yf.download(tickers, period='5d', auto_adjust=False,
                          progress=False, group_by='ticker', threads=True)
        for tk in tickers:
            try:
                if tk in raw.columns.get_level_values(0):
                    h = raw[tk].dropna(subset=['Close'])
                else:
                    continue
                if h.empty:
                    continue
                closes = h['Close']
                cur  = float(closes.iloc[-1])
                prev = float(closes.iloc[-2]) if len(closes) >= 2 else cur
                chg  = cur - prev
                price_map[tk] = {
                    'price': cur, 'prevClose': prev,
                    'change': round(chg, 4),
                    'changePct': round(chg / prev * 100, 2) if prev else 0,
                    'high': float(h['High'].iloc[-1]) if 'High' in h.columns else cur,
                    'low':  float(h['Low'].iloc[-1])  if 'Low'  in h.columns else cur,
                    'closes': [round(float(v), 4) for v in closes.values],
                    'dates':  [d.strftime('%m/%d') for d in closes.index],
                }
            except Exception:
                pass
    except Exception as e:
        print(f'[선물 배치] 오류: {e}')
    return price_map

@app.route('/api/futures')
def get_futures():
    """선물/지수/환율 실시간 현재가 (캐시 2분)"""
    now_ts = datetime.now().timestamp()
    if _futures_cache['data'] and (now_ts - _futures_cache['ts']) < 120:
        return jsonify(_futures_cache['data'])

    name_map = {t: n for grp in FUTURES_GROUPS for t, n in grp['items']}

    # 그룹별로 배치 다운로드 → 실패 시 개별 폴백
    price_map = {}
    for grp in FUTURES_GROUPS:
        tickers = [t for t, _ in grp['items']]
        batch_result = _fetch_group_batch(tickers)
        # 실패한 티커는 개별 조회로 폴백
        for tk in tickers:
            if tk in batch_result:
                price_map[tk] = batch_result[tk]
            else:
                result = _fetch_ticker_data(tk)
                if result:
                    price_map[tk] = result
                    print(f'[선물 개별] {tk} OK')
                else:
                    print(f'[선물 개별] {tk} 실패')

    # 그룹별 조립
    groups_out = []
    for grp in FUTURES_GROUPS:
        items_out = []
        for tk, _ in grp['items']:
            p = price_map.get(tk)
            if not p:
                continue
            items_out.append({'ticker': tk, 'name': name_map[tk], **p})
        if items_out:
            groups_out.append({'id': grp['id'], 'name': grp['name'], 'items': items_out})

    out = {
        'groups':    groups_out,
        'updatedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'fetchedTs': now_ts,
    }
    _futures_cache['data'] = out
    _futures_cache['ts']   = now_ts
    return jsonify(out)

@app.route('/api/recommendations/refresh', methods=['POST'])
def refresh_recommendations():
    if _reco_running:
        return jsonify({'status': 'already_running'})
    threading.Thread(target=_run_recommendation, args=(True,), daemon=True).start()
    return jsonify({'status': 'started'})

# ════════════════════════════════════════════════
# 라우트: 메인 페이지
# ════════════════════════════════════════════════

@app.route('/')
def index():
    return send_file('index.html')

# ════════════════════════════════════════════════
# 라우트: 주식 현재 정보
# ════════════════════════════════════════════════

@app.route('/api/stock/<path:ticker>')
def get_stock(ticker):
    try:
        t    = yf.Ticker(ticker)
        info = t.info
        hist = t.history(period='5d')
        if hist.empty:
            return jsonify({'error': '종목 데이터를 찾을 수 없습니다.'}), 404
        cur  = hist['Close'].iloc[-1]
        prev = hist['Close'].iloc[-2] if len(hist) > 1 else cur
        chg  = cur - prev
        return jsonify({
            'ticker': ticker,
            'name':      info.get('longName') or info.get('shortName') or ticker,
            'price':     safe_v(cur),
            'change':    safe_v(chg),
            'changePct': safe_v((chg / prev * 100) if prev else 0),
            'volume':    info.get('volume', 0),
            'marketCap': info.get('marketCap', 0),
            'high52':    safe_v(info.get('fiftyTwoWeekHigh')),
            'low52':     safe_v(info.get('fiftyTwoWeekLow')),
            'currency':  info.get('currency', 'KRW'),
            'per':       safe_v(info.get('trailingPE'), 1),
            'pbr':       safe_v(info.get('priceToBook'), 2),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ════════════════════════════════════════════════
# 라우트: 히스토리 + 기술적 지표
# ════════════════════════════════════════════════

@app.route('/api/history/<path:ticker>')
def get_history(ticker):
    period = request.args.get('period', '3mo')
    try:
        t    = yf.Ticker(ticker)
        hist = t.history(period=period)
        if hist.empty:
            return jsonify({'error': '히스토리 데이터 없음'}), 404

        close = hist['Close']
        high  = hist['High']
        low   = hist['Low']

        # 이동평균선
        ma5   = close.rolling(5).mean()
        ma20  = close.rolling(20).mean()
        ma60  = close.rolling(60).mean()
        ma120 = close.rolling(120).mean()

        # RSI
        d     = close.diff()
        gain  = d.where(d > 0, 0).rolling(14).mean()
        loss  = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi   = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))

        # MACD
        ema12    = close.ewm(span=12, adjust=False).mean()
        ema26    = close.ewm(span=26, adjust=False).mean()
        macd     = ema12 - ema26
        macd_sig = macd.ewm(span=9, adjust=False).mean()

        # 볼린저밴드
        bb_mid   = close.rolling(20).mean()
        bb_std   = close.rolling(20).std()
        bb_upper = bb_mid + 2 * bb_std
        bb_lower = bb_mid - 2 * bb_std

        # 스토캐스틱
        low14   = low.rolling(14).min()
        high14  = high.rolling(14).max()
        stoch_k = 100 * (close - low14) / (high14 - low14 + 1e-9)
        stoch_d = stoch_k.rolling(3).mean()

        dates = [d.strftime('%Y-%m-%d') for d in hist.index]
        return jsonify({
            'dates':      dates,
            'close':      [safe_v(x) for x in close],
            'open':       [safe_v(x) for x in hist['Open']],
            'high':       [safe_v(x) for x in high],
            'low':        [safe_v(x) for x in low],
            'volume':     [safe_int(x) for x in hist['Volume']],
            'ma5':        [safe_v(x) for x in ma5],
            'ma20':       [safe_v(x) for x in ma20],
            'ma60':       [safe_v(x) for x in ma60],
            'ma120':      [safe_v(x) for x in ma120],
            'rsi':        [safe_v(x) for x in rsi],
            'macd':       [safe_v(x, 4) for x in macd],
            'macdSignal': [safe_v(x, 4) for x in macd_sig],
            'macdHist':   [safe_v(x, 4) for x in (macd - macd_sig)],
            'bbUpper':    [safe_v(x) for x in bb_upper],
            'bbMid':      [safe_v(x) for x in bb_mid],
            'bbLower':    [safe_v(x) for x in bb_lower],
            'stochK':     [safe_v(x, 1) for x in stoch_k],
            'stochD':     [safe_v(x, 1) for x in stoch_d],
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ════════════════════════════════════════════════
# 라우트: 종합 분석
# ════════════════════════════════════════════════

@app.route('/api/analysis/<path:ticker>')
def get_analysis(ticker):
    period = request.args.get('period', '6mo')
    try:
        t    = yf.Ticker(ticker)
        hist = t.history(period=period)
        info = t.info
        if hist.empty or len(hist) < 20:
            return jsonify({'error': '분석을 위한 데이터가 부족합니다.'}), 404

        close = hist['Close']
        high  = hist['High']
        low   = hist['Low']

        # ── 지표 계산 ──
        ma5   = close.rolling(5).mean()
        ma20  = close.rolling(20).mean()
        ma60  = close.rolling(60).mean()
        ma120 = close.rolling(120).mean()

        d      = close.diff()
        gain   = d.where(d > 0, 0).rolling(14).mean()
        loss   = (-d.where(d < 0, 0)).rolling(14).mean()
        rsi    = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))

        ema12    = close.ewm(span=12, adjust=False).mean()
        ema26    = close.ewm(span=26, adjust=False).mean()
        macd     = ema12 - ema26
        macd_sig = macd.ewm(span=9, adjust=False).mean()
        macd_h   = macd - macd_sig

        bb_mid   = close.rolling(20).mean()
        bb_std   = close.rolling(20).std()
        bb_upper = bb_mid + 2 * bb_std
        bb_lower = bb_mid - 2 * bb_std
        bb_pct   = (close - bb_lower) / (bb_upper - bb_lower + 1e-9)

        low14   = low.rolling(14).min()
        high14  = high.rolling(14).max()
        stoch_k = 100 * (close - low14) / (high14 - low14 + 1e-9)

        # ── 현재값 ──
        cur     = float(close.iloc[-1])
        cur_rsi = float(rsi.iloc[-1])
        cur_mh  = float(macd_h.iloc[-1])
        prev_mh = float(macd_h.iloc[-2]) if len(macd_h) > 1 else 0
        cur_mac = float(macd.iloc[-1])
        cur_mas = float(macd_sig.iloc[-1])
        cur_bpu = float(bb_upper.iloc[-1])
        cur_bpl = float(bb_lower.iloc[-1])
        cur_bpm = float(bb_mid.iloc[-1])
        cur_bpp = float(bb_pct.iloc[-1])
        cur_stk = float(stoch_k.iloc[-1])
        cur_ma5 = float(ma5.iloc[-1])
        cur_ma20= float(ma20.iloc[-1])
        cur_ma60= float(ma60.iloc[-1]) if not np.isnan(ma60.iloc[-1]) else None
        cur_ma120 = float(ma120.iloc[-1]) if not np.isnan(ma120.iloc[-1]) else None

        # ── 상세 지표 분석 ──
        ma_d   = analyze_ma_detail(close, ma5, ma20, ma60, ma120)
        rsi_d  = analyze_rsi_detail(close, rsi)
        macd_d = analyze_macd_detail(macd, macd_sig, macd_h)
        bb_d   = analyze_bb_detail(close, bb_upper, bb_lower, bb_mid)

        # ── 종합 점수 (각 분석 점수 합산) ──
        score = ma_d['totalScore'] + rsi_d['score'] + macd_d['score'] + bb_d['score']
        # 스토캐스틱 추가
        if   cur_stk < 20: score += 2
        elif cur_stk < 30: score += 1
        elif cur_stk > 80: score -= 2
        elif cur_stk > 70: score -= 1

        score = max(-10, min(10, score))

        # ── 종합 추천 ──
        if   score >= 6:  rec = '강력매수'
        elif score >= 2:  rec = '매수'
        elif score >= -1: rec = '중립/관망'
        elif score >= -5: rec = '매도'
        else:             rec = '강력매도'

        # ── 하위 호환 signals (기존 UI용) ──
        signals = {
            'ma':    {'label':'이동평균', 'signal': '강력매수' if ma_d['alignScore']==2 else '매수' if ma_d['alignScore']==1 else '강력매도' if ma_d['alignScore']==-2 else '매도' if ma_d['alignScore']==-1 else '중립',
                      'score': ma_d['totalScore'], 'value': ma_d['alignment'], 'desc': ma_d['alignDesc']},
            'rsi':   {'label':'RSI',      'signal': '강력매수' if rsi_d['score']>=2 else '매수' if rsi_d['score']==1 else '강력매도' if rsi_d['score']<=-2 else '매도' if rsi_d['score']==-1 else '중립',
                      'score': rsi_d['score'], 'value': f"{rsi_d['current']}", 'desc': rsi_d['zoneDesc']},
            'macd':  {'label':'MACD',     'signal': '강력매수' if macd_d['crossScore']==2 else '매수' if macd_d['crossScore']==1 else '강력매도' if macd_d['crossScore']==-2 else '매도' if macd_d['crossScore']==-1 else '중립',
                      'score': macd_d['score'], 'value': macd_d['crossType'], 'desc': macd_d['crossDesc']},
            'bb':    {'label':'볼린저밴드','signal': '강력매수' if bb_d['posScore']==2 else '매수' if bb_d['posScore']==1 else '강력매도' if bb_d['posScore']==-2 else '매도' if bb_d['posScore']==-1 else '중립',
                      'score': bb_d['score'], 'value': bb_d['position'], 'desc': bb_d['posDesc']},
            'stoch': {'label':'스토캐스틱','signal': '강력매수' if cur_stk<20 else '매수' if cur_stk<30 else '강력매도' if cur_stk>80 else '매도' if cur_stk>70 else '중립',
                      'score': 2 if cur_stk<20 else 1 if cur_stk<30 else -2 if cur_stk>80 else -1 if cur_stk>70 else 0,
                      'value': f'{cur_stk:.1f}', 'desc': f'스토캐스틱 {cur_stk:.1f}'},
        }

        # ── 캔들패턴 ──
        patterns = detect_candle_patterns(hist)

        # ── 거래량 분석 ──
        vol_analysis = analyze_volume(hist)

        # ── 추세 분석 ──
        trend = analyze_trend(close, ma20, ma60, ma120)

        # ── 투자 전략 (단기·중기) ──
        strategies = build_strategy(score, ma_d, rsi_d, macd_d, bb_d,
                                    close, cur_rsi, cur_stk, cur_ma20,
                                    cur_mac, cur_mas, trend)

        # ── 지지/저항 ──
        support, resistance = find_support_resistance(hist)

        # ── 52주 위치 ──
        h52 = safe_v(info.get('fiftyTwoWeekHigh'))
        l52 = safe_v(info.get('fiftyTwoWeekLow'))
        pos52 = round((cur - l52) / (h52 - l52) * 100, 1) if (h52 and l52 and h52 != l52) else None

        def pdiff(t):
            return round((t - cur) / cur * 100, 1) if t else None

        return jsonify({
            'ticker': ticker, 'price': safe_v(cur),
            'score': score, 'maxScore': 10, 'recommendation': rec,
            'signals': signals,
            'maDetail':   ma_d,
            'rsiDetail':  rsi_d,
            'macdDetail': macd_d,
            'bbDetail':   bb_d,
            'patterns': patterns,
            'trend': trend,
            'volumeAnalysis': vol_analysis,
            'strategies': strategies,
            'priceTargets': {
                'bbUpper': {'price': safe_v(cur_bpu), 'pct': pdiff(cur_bpu)},
                'bbMid':   {'price': safe_v(cur_bpm), 'pct': pdiff(cur_bpm)},
                'bbLower': {'price': safe_v(cur_bpl), 'pct': pdiff(cur_bpl)},
                'ma20':    {'price': safe_v(cur_ma20), 'pct': pdiff(cur_ma20)},
                'ma60':    {'price': safe_v(cur_ma60), 'pct': pdiff(cur_ma60)},
            },
            'support': support, 'resistance': resistance,
            'yearRange': {'high': h52, 'low': l52, 'positionPct': pos52},
            'indicators': {
                'rsi': safe_v(cur_rsi, 1), 'macd': safe_v(cur_mac, 4),
                'stochK': safe_v(cur_stk, 1), 'bbPct': safe_v(cur_bpp * 100, 1),
                'ma5': safe_v(cur_ma5), 'ma20': safe_v(cur_ma20),
                'ma60': safe_v(cur_ma60), 'ma120': safe_v(cur_ma120),
            },
            'valuation': {
                'per':     safe_v(info.get('trailingPE'), 1),
                'pbr':     safe_v(info.get('priceToBook'), 2),
                'per_fwd': safe_v(info.get('forwardPE'), 1),
            }
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ════════════════════════════════════════════════
# 라우트: 포트폴리오
# ════════════════════════════════════════════════

def _ensure_folders(data):
    """구버전 데이터 호환: folders 없으면 기본 폴더 생성, stocks에 folder 필드 추가"""
    if 'folders' not in data:
        data['folders'] = [{'id': 'default', 'name': '내종목'}]
    if not data['folders']:
        data['folders'] = [{'id': 'default', 'name': '내종목'}]
    # 기본 폴더 없으면 맨 앞에 추가
    if not any(f['id'] == 'default' for f in data['folders']):
        data['folders'].insert(0, {'id': 'default', 'name': '내종목'})
    # '기본' 이름을 '내종목'으로 자동 업그레이드
    for f in data['folders']:
        if f['id'] == 'default' and f['name'] == '기본':
            f['name'] = '내종목'
    for s in data.get('stocks', []):
        if 'folder' not in s:
            s['folder'] = 'default'
    return data

@app.route('/api/portfolio/folders', methods=['GET', 'POST', 'PUT', 'DELETE'])
def portfolio_folders():
    data = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
    if request.method == 'GET':
        return jsonify({'folders': data['folders']})
    elif request.method == 'POST':
        name = (request.json or {}).get('name', '').strip()
        if not name:
            return jsonify({'error': '폴더명을 입력하세요'}), 400
        fid = str(int(datetime.now().timestamp() * 1000))
        data['folders'].append({'id': fid, 'name': name})
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True, 'id': fid, 'name': name})
    elif request.method == 'PUT':
        fid  = request.args.get('id')
        name = (request.json or {}).get('name', '').strip()
        if not name:
            return jsonify({'error': '폴더명을 입력하세요'}), 400
        for f in data['folders']:
            if f['id'] == fid:
                f['name'] = name
                break
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True})
    elif request.method == 'DELETE':
        fid = request.args.get('id')
        if fid == 'default':
            return jsonify({'error': '기본 폴더는 삭제할 수 없습니다'}), 400
        data['folders'] = [f for f in data['folders'] if f['id'] != fid]
        for s in data.get('stocks', []):
            if s.get('folder') == fid:
                s['folder'] = 'default'
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True})

def _kr_name(ticker):
    """stock_cache 에서 한글 종목명 조회. 없으면 None."""
    code = ticker.split('.')[0]
    for item in _stock_list:
        if item['code'] == code or item['ticker'] == ticker:
            return item['name']
    return None

@app.route('/api/portfolio', methods=['GET', 'POST', 'PUT', 'DELETE'])
def portfolio():
    if request.method == 'GET':
        data = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
        enriched = []
        ti, tv = 0, 0
        for s in data.get('stocks', []):
            try:
                # 한글 종목명 우선 적용
                kr = _kr_name(s['ticker'])
                if kr:
                    s = {**s, 'name': kr}
                cur, chg, chgp = get_current_price(s['ticker'])
                if cur is not None:
                    avg   = s.get('avgPrice') or 0
                    shrs  = s.get('shares') or 0
                    inv   = avg * shrs
                    val   = cur * shrs
                    ti += inv; tv += val
                    enriched.append({**s,
                        'currentPrice': safe_v(cur), 'dayChangePct': safe_v(chgp),
                        'totalValue': safe_v(val) if shrs else None,
                        'profit':     safe_v(val - inv) if shrs else None,
                        'profitPct':  safe_v((val - inv) / inv * 100 if inv else 0) if shrs else None})
                else:
                    enriched.append(s)
            except:
                enriched.append(s)
        tp = tv - ti
        return jsonify({'stocks': enriched, 'folders': data['folders'], 'summary': {
            'totalInvested': safe_v(ti), 'totalValue': safe_v(tv),
            'totalProfit': safe_v(tp), 'totalProfitPct': safe_v(tp / ti * 100 if ti else 0)
        }})
    elif request.method == 'POST':
        data = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
        ns   = request.json
        folder = ns.get('folder', 'default')
        ex   = next((s for s in data['stocks'] if s['ticker'] == ns['ticker']), None)
        if ex:
            old_avg   = ex.get('avgPrice') or 0
            old_shrs  = ex.get('shares') or 0
            new_avg   = ns.get('avgPrice') or 0
            new_shrs  = ns.get('shares') or 0
            total_shrs = old_shrs + new_shrs
            if total_shrs > 0:
                tc = old_avg * old_shrs + new_avg * new_shrs
                ex['avgPrice'] = round(tc / total_shrs, 2)
            ex['shares'] = total_shrs
            if folder != 'default': ex['folder'] = folder
        else:
            data['stocks'].append({'ticker': ns['ticker'], 'name': ns.get('name', ns['ticker']),
                                   'avgPrice': ns.get('avgPrice') or 0,
                                   'shares':   ns.get('shares') or 0,
                                   'folder':   folder})
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True})
    elif request.method == 'PUT':
        ticker  = request.args.get('ticker')
        updates = request.json
        data    = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
        for s in data['stocks']:
            if s['ticker'] == ticker:
                if 'avgPrice' in updates: s['avgPrice'] = float(updates['avgPrice'])
                if 'shares'   in updates: s['shares']   = float(updates['shares'])
                if 'folder'   in updates: s['folder']   = updates['folder']
                break
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True})
    elif request.method == 'DELETE':
        ticker = request.args.get('ticker')
        data   = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
        data['stocks'] = [s for s in data['stocks'] if s['ticker'] != ticker]
        save_json(PORTFOLIO_FILE, data)
        return jsonify({'success': True})

# ════════════════════════════════════════════════
# 라우트: 가격 알림
# ════════════════════════════════════════════════

@app.route('/api/alerts', methods=['GET', 'POST', 'DELETE'])
def alerts():
    if request.method == 'GET':
        data = load_json(ALERTS_FILE, {'alerts': []})
        out  = []
        for a in data.get('alerts', []):
            try:
                cur, _, _ = get_current_price(a['ticker'])
                triggered = cur and (
                    (a['type'] == 'target' and cur >= a['price']) or
                    (a['type'] == 'stop'   and cur <= a['price']))
                out.append({**a, 'currentPrice': safe_v(cur), 'triggered': bool(triggered)})
            except:
                out.append({**a, 'triggered': False})
        return jsonify({'alerts': out})
    elif request.method == 'POST':
        data  = load_json(ALERTS_FILE, {'alerts': []})
        alert = request.json
        alert['id'] = str(datetime.now().timestamp())
        data['alerts'].append(alert)
        save_json(ALERTS_FILE, data)
        return jsonify({'success': True})
    elif request.method == 'DELETE':
        aid  = request.args.get('id')
        data = load_json(ALERTS_FILE, {'alerts': []})
        data['alerts'] = [a for a in data['alerts'] if a.get('id') != aid]
        save_json(ALERTS_FILE, data)
        return jsonify({'success': True})

# ════════════════════════════════════════════════
# 내 종목 매도/추가매수 분석
# ════════════════════════════════════════════════

@app.route('/api/portfolio/analysis')
def portfolio_analysis():
    """내 종목 전체에 대해 단기/중기/장기 기준으로 매도·추가매수 추천"""
    data   = _ensure_folders(load_json(PORTFOLIO_FILE, {'folders': [], 'stocks': []}))
    stocks = data.get('stocks', [])
    if not stocks:
        return jsonify({'items': [], 'analysedAt': None})

    tickers = list({s['ticker'] for s in stocks})   # 중복 제거

    # 일괄 1년치 다운로드
    try:
        if len(tickers) == 1:
            raw = yf.download(tickers[0], period='1y',
                              auto_adjust=True, progress=False)
            raw_map = {tickers[0]: raw}
        else:
            raw = yf.download(tickers, period='1y', auto_adjust=True,
                              progress=False, group_by='ticker', threads=True)
            raw_map = {}
            lvl = raw.columns.get_level_values(0)
            for tk in tickers:
                if tk in lvl:
                    h = raw[tk].dropna(how='all')
                    if not h.empty:
                        raw_map[tk] = h
    except Exception as e:
        return jsonify({'error': f'가격 데이터 로드 오류: {e}'}), 500

    # 폴더 이름 맵
    folder_map = {f['id']: f['name'] for f in data.get('folders', [])}

    results = []
    for stock in stocks:
        ticker = stock['ticker']
        hist   = raw_map.get(ticker)
        if hist is None or hist.empty:
            continue

        name     = stock.get('name', ticker)
        avg      = float(stock.get('avgPrice') or 0)
        shares   = float(stock.get('shares')   or 0)
        folder_id = stock.get('folder', 'default')

        try:
            cur       = float(hist['Close'].iloc[-1])
            prev      = float(hist['Close'].iloc[-2]) if len(hist) > 1 else cur
            chg_pct   = (cur - prev) / prev * 100 if prev else 0
            profit_pct = (cur - avg) / avg * 100 if avg > 0 else None
            profit_amt = (cur - avg) * shares   if (avg > 0 and shares > 0) else None

            # 세 타입 점수
            ss = _score_short(hist)
            ms = _score_mid(hist)
            ls = _score_long(hist, name)
            short_sc = ss['score'] if ss else 0
            mid_sc   = ms['score'] if ms else 0
            long_sc  = ls['score'] if ls else 0
            total    = short_sc + mid_sc + long_sc

            # 전체 신호 수집
            all_sigs = []
            for sc in (ss, ms, ls):
                if sc:
                    all_sigs.extend(sc.get('signals', []))

            # ── 기본 추천 (점수 기반) ──
            if   total >= 14: rec, rec_cls = '강력 추가매수', 'strong-buy'
            elif total >=  7: rec, rec_cls = '추가매수',     'buy'
            elif total >= -3: rec, rec_cls = '보유',         'hold'
            elif total >= -9: rec, rec_cls = '매도 검토',    'sell'
            else:             rec, rec_cls = '강력 매도',    'strong-sell'

            # ── P&L 문맥 보정 ──
            note = ''
            if profit_pct is not None:
                if profit_pct >= 30 and total < 8:
                    rec, rec_cls = '익절 매도', 'sell'
                    note = f'+{profit_pct:.1f}% 수익 달성 · 신호 약화 → 매도 검토'
                elif profit_pct >= 20 and total < 3:
                    rec, rec_cls = '익절 고려', 'sell'
                    note = f'+{profit_pct:.1f}% 수익 중 · 추가 상승 동력 약함'
                elif profit_pct <= -15 and total < 0:
                    rec, rec_cls = '손절 검토', 'strong-sell'
                    note = f'{profit_pct:.1f}% 손실 · 기술적 회복 신호 없음 → 손절 검토'
                elif profit_pct < -5 and total >= 8:
                    note = f'{profit_pct:.1f}% 손실 구간 · 강한 매수 신호 → 분할 추가매수 기회'
                elif profit_pct > 0 and total >= 7:
                    note = f'+{profit_pct:.1f}% 수익 유지 중 · 상승 신호 지속 → 추가 보유 유리'

            # 사유
            dominant = 'short' if abs(short_sc) >= abs(mid_sc) else ('mid' if abs(mid_sc) >= abs(long_sc) else 'long')
            reason = _build_reason_typed(all_sigs, dominant,
                                         ss['rsi'] if ss else None) if all_sigs else '-'

            results.append({
                'ticker':     ticker,
                'name':       name,
                'market':     stock.get('market', ''),
                'folder':     folder_id,
                'folderName': folder_map.get(folder_id, '내종목'),
                'avgPrice':   safe_int(avg)  if avg > 0  else None,
                'shares':     int(shares)    if shares   else None,
                'curPrice':   safe_int(cur),
                'changePct':  round(chg_pct, 2),
                'profitPct':  round(profit_pct, 2) if profit_pct is not None else None,
                'profitAmt':  safe_int(profit_amt) if profit_amt is not None else None,
                'shortScore': short_sc,
                'midScore':   mid_sc,
                'longScore':  long_sc,
                'totalScore': total,
                'recommendation': rec,
                'recClass':       rec_cls,
                'reason':  reason,
                'note':    note,
                'rsi':     round(ss['rsi'], 1) if ss else None,
            })
        except Exception as e:
            print(f'[포폴 분석] {ticker} 오류: {e}')

    # 정렬: 강력매도 → 매도 → 보유 → 추가매수 → 강력추가매수
    order_map = {'strong-sell': 0, 'sell': 1, 'hold': 2, 'buy': 3, 'strong-buy': 4}
    results.sort(key=lambda x: (order_map.get(x['recClass'], 2),
                                 -(x.get('profitPct') or 0)))
    return jsonify({
        'items':      results,
        'analysedAt': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'count':      len(results),
    })


if __name__ == '__main__':
    print("=" * 55)
    print("  한국 주식 차트 분석 시스템 시작")
    print("  브라우저에서 http://localhost:5000 접속")
    print("=" * 55)
    app.run(debug=False, port=5000, host='0.0.0.0')
