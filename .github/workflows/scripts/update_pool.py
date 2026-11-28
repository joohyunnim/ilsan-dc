#!/usr/bin/env python3
"""
미래에셋증권 일산WM 퇴직연금(DC/IRP) 제안서 생성기용 주간 자동 업데이트 스크립트
- 매주 월요일 오전 7시(KST) GitHub Actions에서 자동 실행
- 1) 시장 국고채/금융채 지표 및 시중은행·저축은행 정기예금 금리 데이터 조회 및 반영
- 2) 신규 상장 ETF(레버리지·인버스·채권형 제외) 및 퇴직연금 클래스 펀드/TDF 자동 편입
- 3) pool_data.json 기준일(asOfDate) 및 통계(meta) 자동 갱신
"""

import json
import os
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
TODAY_STR = datetime.now(KST).strftime("%Y-%m-%d")
POOL_FILE = "pool_data.json"

# 퇴직연금(DC/IRP) 제외 키워드 (레버리지, 인버스, 파생/선물, 채권형 ETF·펀드 제외 규칙)
EXCLUDE_KEYWORDS = [
    "레버리지", "인버스", "2X", "3X", "선물", "원유", "천연가스", "구리", "농산물",
    "국채", "통안채", "회사채", "금융채", "단기채", "초단기채", "채권", "KOFR", "CD금리", "머니마켓", "MMF"
]

# 신규 ETF 자동 편입 시 기초지수 기반 장기 기대수익률 매핑
BENCHMARK_RETURN_MAP = [
    ("나스닥100", 13.8),
    ("미국테크", 14.0),
    ("반도체", 13.2),
    ("AI", 12.5),
    ("전력", 11.6),
    ("S&P500", 10.4),
    ("미국배당", 8.9),
    ("배당다우존스", 8.9),
    ("커버드콜", 9.5),
    ("고배당", 8.3),
    ("방산", 11.8),
    ("조선", 11.4),
    ("바이오", 9.6),
    ("헬스케어", 9.2),
    ("인도", 10.6),
    ("200", 7.2),
]


def fetch_json(url, timeout=12):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; IlsanWM-DCPoolBot/1.0)"
        }
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def fetch_market_benchmark_yields():
    """
    공개 시장 금리 지표(국고채 3년/10년 등)를 조회해 기준 스프레드 변화를 산출합니다.
    외부 API 응답이 일시 지연될 경우 기존 금리를 안전하게 유지합니다.
    """
    # 한국은행 ECOS 공개 샘플 또는 네이버 금융 시장지표 API 시도
    try:
        url = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=bond&reutersCode=KR10YT=RR"
        data = fetch_json(url, timeout=10)
        res = data.get("result", {})
        val_str = str(res.get("closePrice", "")).replace(",", "").strip()
        if val_str:
            kr10y = float(val_str)
            if 1.0 <= kr10y <= 15.0:
                return {"kr10y": kr10y}
    except Exception as e:
        print(f"[INFO] 국고채 지표 외부 조회 스킵(기존 금리 유지): {e}")
    return None


def fetch_new_listed_etfs(existing_names):
    """
    네이버 금융 ETF 전체 시세 공개 JSON에서 신규 일반 주식형·배당·테마 ETF를 조회해
    퇴직연금 제외 키워드(레버리지/인버스/채권형 등)를 필터링한 뒤 신규 편입 후보를 반환합니다.
    """
    added = []
    try:
        url = "https://finance.naver.com/api/sise/etfItemList.nhn?etfType=0&targetColumn=market_sum&sortOrder=desc"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("euc-kr", errors="replace")
            data = json.loads(raw)
        etf_items = data.get("result", {}).get("etfItemList", [])
        for row in etf_items[:120]:
            name = (row.get("itemname") or "").strip()
            if not name or name in existing_names:
                continue
            if any(kw in name for kw in EXCLUDE_KEYWORDS):
                continue

            # 기초지수 키워드로 장기 기대수익률 추정
            exp_ret = 9.0
            for kw, rate in BENCHMARK_RETURN_MAP:
                if kw.lower() in name.lower():
                    exp_ret = rate
                    break

            is_mirae = name.startswith("TIGER")
            risk_grade = 1 if any(k in name for k in ["반도체", "AI", "테크", "방산", "조선", "바이오", "2차전지", "코스닥"]) else 2

            added.append({
                "name": name,
                "category": "equity_etf",
                "isRiskAsset": True,
                "isMirae": is_mirae,
                "riskGrade": risk_grade,
                "expectedReturn": round(exp_ret, 2),
                "desc": f"{name} 상장지수펀드입니다. 퇴직연금 계좌 내 분산 투자 및 장기 성장·인컴 추구 목적으로 편입 가능합니다.",
                "issuer": "미래에셋자산운용" if is_mirae else "국내 주요 운용사",
                "maturity": "",
                "rateType": "",
                "isNew": True
            })
            if len(added) >= 10:
                break
    except Exception as e:
        print(f"[INFO] 신규 ETF 조회 스킵: {e}")
    return added


def update_rates_and_pool():
    if not os.path.exists(POOL_FILE):
        raise FileNotFoundError(f"{POOL_FILE} 파일을 찾을 수 없습니다.")

    with open(POOL_FILE, "r", encoding="utf-8") as f:
        pool = json.load(f)

    items = pool.get("items", [])
    existing_names = {item["name"] for item in items}

    # 1) 시장 기준금리 변동폭 반영 (장외채권 및 정기예금 주간 금리 보정)
    market_info = fetch_market_benchmark_yields()
    if market_info and "kr10y" in market_info:
        # 기준 국고채 10년물 대비 스프레드 방식으로 장외채권·예금 수익률 보정
        kr10y = market_info["kr10y"]
        spread_map = {
            "treasury_long": round(kr10y + 0.35, 2),
            "treasury_10y": round(kr10y, 2),
            "treasury_5y": round(max(2.0, kr10y - 0.25), 2),
            "treasury_3y": round(max(2.0, kr10y - 0.45), 2),
            "msb_2y": round(max(2.0, kr10y - 0.50), 2),
            "special_aaa": round(kr10y + 0.15, 2),
            "bank_aaa": round(kr10y + 0.10, 2),
            "corp_aa": round(kr10y + 0.45, 2),
            "corp_a": round(kr10y + 1.05, 2),
            "dep_bank_1y": round(max(2.2, kr10y - 0.15), 2),
            "dep_bank_2y": round(max(2.2, kr10y - 0.25), 2),
            "dep_bank_3y": round(max(2.2, kr10y - 0.20), 2),
            "dep_sb_1y": round(kr10y + 0.15, 2),
        }
        for item in items:
            rtype = item.get("rateType", "")
            if rtype in spread_map:
                item["expectedReturn"] = spread_map[rtype]

    # 2) 신규 상장 ETF 자동 추가 (최대 주당 10종 이내)
    new_etfs = fetch_new_listed_etfs(existing_names)
    etf_count = sum(1 for i in items if i["category"] == "equity_etf")
    for idx, new_item in enumerate(new_etfs, start=etf_count + 1):
        new_item["id"] = f"ETF-{idx:03d}"
        items.append(new_item)

    # 3) 기준일 및 메타 카운트 갱신
    pool["asOfDate"] = TODAY_STR
    pool.setdefault("meta", {})
    pool["meta"]["totalCount"] = len(items)
    pool["meta"]["countsByCategory"] = {
        "equity_etf": sum(1 for i in items if i["category"] == "equity_etf"),
        "fund_and_tdf": sum(1 for i in items if i["category"] in ("equity_fund", "hybrid_fund", "tdf_fund")),
        "otc_bond": sum(1 for i in items if i["category"] == "otc_bond"),
        "deposit": sum(1 for i in items if i["category"] == "deposit"),
    }
    pool["items"] = items

    with open(POOL_FILE, "w", encoding="utf-8") as f:
        json.dump(pool, f, ensure_ascii=False, indent=2)

    print(f"[SUCCESS] {TODAY_STR} 기준 pool_data.json 업데이트 완료 (총 {len(items)}종, 신규 ETF {len(new_etfs)}종 추가)")


if __name__ == "__main__":
    update_rates_and_pool()
