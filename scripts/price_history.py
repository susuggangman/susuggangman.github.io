#!/usr/bin/env python3
"""A2A Labs 비교 가이드 — 가격 이력·검증 상태 자동 축적 (2027-01-01).

매일 07:00 KST `scripts/auto_check.py` 가 이 모듈을 불러 두 파일을 갱신합니다.

  feeds/price_history.json — 상품(offer) 단위 가격 이력 + 검증 상태
  feeds/price_status.json  — 가이드별·플랫폼별 상태 요약(상태 개수·오늘 변동·검토 필요)

원칙
- **기존 가격은 그대로 둡니다.** 가이드 HTML·feeds/catalog.json 은 수정하지 않고, 각 가이드의
  기존 조사 기준일(price_checked_at, 네이버 offer 는 checked_at)을 이력의 출발점으로 씁니다.
- **가벼운 저장(10만 건 대비)**: 가격이 어제와 같으면 이력 줄을 추가하지 않고(변동분만 기록)
  `last_checked` 만 갱신합니다. 상세 이력은 최근 90일만 롤링 보관하고, 90일을 넘긴 값은
  월별 최저·평균·최고(+개수)로 자동 압축합니다. 레코드는 한 줄에 하나씩(JSON Lines 스타일) 써서
  파일 크기와 git diff 를 작게 유지합니다.
- **정직한 상태 구분**(허위 Verified 금지):
    Verified     오늘 쿠팡 파트너스 API(products/search)로 실제 확인했고 카탈로그 가격과 같음
    Updated      오늘 실제 확인했고 가격이 다름(관측가를 history 에 기록, ±10% 초과는 needs_review)
    Unconfirmed  재확인 수단이 없는 플랫폼(네이버·여행사·AI/SaaS 공식가 등)이거나 오늘 미확인
                 — 기준일에서 60일 이내
    Stale        재확인하지 못했고 기준일에서 60일 초과 경과 — 가격이 바뀌었을 수 있음
    Unavailable  가격 없음·접근 차단(링크 403 등)·링크 깨짐(404)로 확인 불가
- 큰 변동(> ±10%)·미검색(품절·단종 가능성)은 자동으로 고치지 않고 `review_needed` 로 보고만 합니다.
- 쿠팡 파트너스 API 키(환경변수 COUPANG_PARTNERS_ACCESS_KEY·COUPANG_PARTNERS_SECRET_KEY)가
  없으면(예: GitHub Actions 시크릿 미등록) 네트워크를 호출하지 않고 조용히 건너뜁니다
  (coupang_api.status = "skipped", 상태는 경과 기간에 따라 Unconfirmed/Stale).

표준 라이브러리만 사용합니다.
"""

from __future__ import annotations

import collections
import concurrent.futures
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
FEEDS_DIR = ROOT / "feeds"
HISTORY_PATH = FEEDS_DIR / "price_history.json"
STATUS_PATH = FEEDS_DIR / "price_status.json"

SCHEMA_VERSION = "1.0"
SITE_URL = "https://a2alabs.dev/"

ROLLING_DAYS = 90          # 상세 이력 롤링 보관 기간(일)
STALE_AFTER_DAYS = 60      # 재확인 불가 플랫폼: 기준일에서 이 기간을 넘기면 Stale
LARGE_CHANGE_PCT = 10.0    # 이 비율을 넘는 가격 변동은 자동 반영하지 않고 검토 대상으로 보고

# 쿠팡 파트너스 API (products/search) — 2026-12-31 개통 확인
COUPANG_HOST = "https://api-gateway.coupang.com"
COUPANG_SEARCH_PATH = "/v2/providers/affiliate_open_api/apis/openapi/products/search"
COUPANG_KEYWORDS = ("COUPANG_PARTNERS_ACCESS_KEY", "COUPANG_PARTNERS_SECRET_KEY")
COUPANG_WORKERS = 2
COUPANG_DELAY_S = 0.8        # 워커당 호출 간격 — 검색 API 호출 한도를 지키려고 느리게(하루 예산만큼만)
COUPANG_DAILY_BUDGET = 0      # 2027-01-02 06:40 해제 전 2회 초과 보호용 임시 0(3회 초과 시 파트너스 이용 제한) — 해제 후 사용자 확인 뒤 5~10으로 재개. 2027-01-01 한도 초과 대응으로 60→10 이었음(하루 1회씩 돌려 모든 오퍼를 며칠에 걸쳐 확인)
COUPANG_MAX_KEYWORDS = 1      # 오퍼 1건당 검색어 시도 횟수 상한(2027-01-01 2→1 — 1회 실행 HTTP 호출을 예산 10회 이하로 묶음)
COUPANG_TIMEOUT_S = 20
COUPANG_MATCH_THRESHOLD = 70  # 이름 유사도 점수(0~100)가 이 이상일 때만 같은 상품으로 인정
COUPANG_SEARCH_LIMIT = 10

STATUS_VOCABULARY = {
    "Verified": "쿠팡 파트너스 API(products/search)로 실제 확인한 가격이 카탈로그 가격과 같음 — verified_at 이 마지막 실제 확인일이며 60일 이내",
    "Updated": "실제 확인한 가격이 카탈로그와 다름 — 관측가를 history 에 기록만 하고 카탈로그는 수정하지 않음(±10% 초과는 needs_review, verified_at 60일 이내)",
    "Unconfirmed": "확인된 적이 없음(재확인 수단이 없는 네이버·여행사·AI/SaaS 공식가 등) 또는 기준일에서 60일 이내라 아직 신선함 — Verified 아님",
    "Stale": "마지막 실제 확인(verified_at) 또는 조사 기준일에서 60일 초과 경과 — 가격이 바뀌었을 수 있음",
    "Unavailable": "가격 없음·접근 차단(링크 403 등)·링크 깨짐(404)으로 확인 불가",
}

REASON_LABELS = {
    "api_price_match": "쿠팡 API 가격 일치 확인",
    "api_price_changed": "쿠팡 API 가격 변동 관측(카탈로그 미수정)",
    "api_option_ambiguous": "쿠팡 API 검색 결과에 같은 이름·다른 가격 옵션이 여러 개라 어느 값인지 확정 못 함",
    "api_no_match": "쿠팡 API 검색 결과에서 같은 상품을 찾지 못함(품절·단종 가능성 — 미확인으로 둠)",
    "api_error": "쿠팡 API 호출 실패 — 확인 불가",
    "api_rate_limited": "쿠팡 API 호출 제한(429) — 확인 불가",
    "coupang_api_skipped_no_credentials": "쿠팡 API 키가 없어 오늘 확인을 건너뜀(경과 기간만 반영)",
    "no_recheck_source": "재확인 API 없음 — 조사 기준일만 기준",
    "link_blocked_403": "공식 링크가 봇 차단(401/403/429/451) 응답 — 확인 불가",
    "link_broken_404": "공식 링크가 깨짐(404 등) — 확인 불가",
    "no_price_listed": "카탈로그에 가격이 없음(별도 견적·문의 등) — 확인 불가",
    "stale_over_60d": "재확인하지 못한 채 60일 초과",
}

FLAG_LABELS = {
    "price_changed": "오늘 실제로 가격이 달라짐(관측값 기록)",
    "large_change": "±10% 초과 변동 — 자동 수정하지 않고 검토 대상으로만 보고",
    "not_found_in_search": "API 검색에서 찾지 못함 — 품절·단종 가능성, 검토 필요",
    "api_error": "API 호출 실패",
    "no_price": "가격 표기 없음",
    "link_blocked": "링크 차단 응답",
    "link_broken": "링크 깨짐",
}

# 여행·예약 플랫폼(API 없음·봇 차단) — provider 이름 그대로
TRAVEL_PROVIDERS = frozenset({
    "클룩", "Klook", "KKday", "마이리얼트립", "MyRealTrip", "트립닷컴", "Trip.com",
    "Tiqets", "Go City", "Go City pass", "Go City 패스",
    "Airalo", "Yesim", "Saily", "Holafly", "Ubigi",
})


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------

def _iso_date(value) -> str | None:
    """'2026-12-30', '2026-12-30T06:00:00+09:00' → '2026-12-30' (KST 기준)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) >= 10 and text[4] == "-" and text[7] == "-":
            d = dt.date.fromisoformat(text[:10])
            if "T" in text:
                moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
                if moment.tzinfo is not None:
                    d = moment.astimezone(KST).date()
            return d.isoformat()
    except ValueError:
        return None
    return None


def _date(value) -> dt.date | None:
    s = _iso_date(value)
    return dt.date.fromisoformat(s) if s else None


def platform_of(provider) -> str:
    p = str(provider or "")
    if "쿠팡" in p:
        return "coupang"
    if "네이버" in p:
        return "naver"
    if p in TRAVEL_PROVIDERS:
        return "travel"
    return "official"


def iter_offers(catalog):
    """카탈로그의 모든 offer 를 결정적 순서로 (key, item, product, offer) 로 냅니다."""
    for item in catalog.get("items") or []:
        gid = str(item.get("id") or "")
        for pi, product in enumerate(item.get("products") or []):
            anchor = str(product.get("anchor") or f"product-{pi + 1}")
            occurrence = collections.Counter()
            for offer in product.get("offers") or []:
                provider = str(offer.get("provider") or "")
                occurrence[provider] += 1
                key = f"{gid}|{anchor}|{provider}|{occurrence[provider]}"
                yield key, item, product, offer


def _baseline_date(item: dict, offer: dict) -> str | None:
    for value in (offer.get("checked_at"), item.get("price_checked_at"),
                  item.get("last_checked_at"), item.get("updated_at")):
        d = _iso_date(value)
        if d:
            return d
    return None


def _price_value(offer: dict):
    price = offer.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return None
    return price


def _append_history(record: dict, date_s: str, price) -> bool:
    """이력에 (날짜, 가격) 한 점 추가 — 직전 값과 같으면 추가하지 않습니다(변동분만 기록)."""
    if price is None or not date_s:
        return False
    history = record.get("history") or []
    if history and history[-1][1] == price:
        return False
    history.append([date_s, price])
    record["history"] = history
    return True


def _month_key(date_s: str) -> str:
    return date_s[:7]


def _merge_monthly(monthly: dict, ym: str, price) -> None:
    """90일을 넘긴 이력 한 점을 월별 최저·평균·최고(+개수)로 압축해 합칩니다."""
    m = monthly.get(ym)
    if not isinstance(m, dict) or not m.get("n"):
        monthly[ym] = {"min": price, "max": price, "avg": price, "n": 1}
        return
    n = int(m["n"]) + 1
    m["min"] = min(m["min"], price)
    m["max"] = max(m["max"], price)
    m["avg"] = round((float(m["avg"]) * (n - 1) + float(price)) / n, 2)
    m["n"] = n


def _fold_history(record: dict, today: dt.date) -> int:
    """최근 90일 밖의 이력 점을 월별 요약으로 옮깁니다."""
    cutoff = today - dt.timedelta(days=ROLLING_DAYS)
    history = record.get("history") or []
    keep = []
    monthly = record.get("monthly") if isinstance(record.get("monthly"), dict) else {}
    folded = 0
    for entry in history:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        d = _date(entry[0])
        if d is not None and d < cutoff:
            _merge_monthly(monthly, _month_key(entry[0]), entry[1])
            folded += 1
        else:
            keep.append([entry[0], entry[1]])
    record["history"] = keep
    if monthly:
        record["monthly"] = {k: monthly[k] for k in sorted(monthly)}
    elif "monthly" in record:
        record["monthly"] = {}
    return folded


# ---------------------------------------------------------------------------
# 쿠팡 파트너스 API (products/search) — 실제 확인
# ---------------------------------------------------------------------------

def coupang_credentials() -> tuple[str, str] | None:
    ak = (os.environ.get(COUPANG_KEYWORDS[0]) or "").strip()
    sk = (os.environ.get(COUPANG_KEYWORDS[1]) or "").strip()
    if not ak or not sk:
        return None
    return ak, sk


def _coupang_auth(creds: tuple[str, str], method: str, signed_path: str) -> str:
    ak, sk = creds
    signed_date = dt.datetime.now(dt.timezone.utc).strftime("%y%m%dT%H%M%SZ")
    path, _, query = signed_path.partition("?")
    signature = hmac.new(sk.encode("utf-8"), (signed_date + method + path + query).encode("utf-8"),
                         hashlib.sha256).hexdigest()
    return f"CEA algorithm=HmacSHA256, access-key={ak}, signed-date={signed_date}, signature={signature}"


def _coupang_search(creds: tuple[str, str], keyword: str, limit: int = COUPANG_SEARCH_LIMIT):
    """products/search 1회 호출 → (http_status | None, productData 리스트, error dict | None).

    쿠팡 파트너스 API 는 호출 한도 초과도 HTTP 200 + body rCode(403) + rMessage 로 돌려줍니다.
    (rCode 0 = 성공) rCode 가 0 이 아니면 한도 초과(quota)와 그 밖의 오류(error)로 나눕니다.
    """
    query = urllib.parse.urlencode({"keyword": keyword, "limit": limit}, quote_via=urllib.parse.quote)
    signed = COUPANG_SEARCH_PATH + "?" + query
    req = urllib.request.Request(COUPANG_HOST + signed, method="GET")
    req.add_header("Authorization", _coupang_auth(creds, "GET", signed))
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    try:
        with urllib.request.urlopen(req, timeout=COUPANG_TIMEOUT_S) as res:
            status = res.status
            data = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, [], {"kind": "error", "message": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 - 네트워크 오류는 결과로 기록
        return None, [], {"kind": "error", "message": f"{type(exc).__name__}: {exc}"}
    if not isinstance(data, dict):
        return status, [], {"kind": "error", "message": "unexpected response"}
    rcode = data.get("rCode")
    message = str(data.get("rMessage") or "")
    rows = ((data.get("data") or {}).get("productData")) or []
    if str(rcode) != "0":
        quota = any(k in message for k in ("사용 횟수", "한도", "초과", "제한"))
        return status, [], {"kind": "quota" if quota else "error", "rcode": rcode, "message": message}
    return status, rows, None


def _norm_name(text) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", str(text or "").lower())


def _name_score(catalog_name: str, api_name: str) -> int:
    """상품명 유사도 0~100. 앞부분이 서로 같은 이름(쿠팡이 옵션·꼬리말을 줄여 돌려주는 경우)을 높게 봅니다."""
    a, b = _norm_name(catalog_name), _norm_name(api_name)
    if not a or not b:
        return 0
    if a == b:
        return 100
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if short and long_.startswith(short):
        ratio = len(short) / len(long_)
        if ratio >= 0.6:
            return 70 + int(round((ratio - 0.6) / 0.4 * 25))  # 70~95
    # 낱말 단위 겹침(공백·기호로 나눈 토큰)
    ta = {t for t in re.split(r"[^0-9a-z가-힣]+", str(catalog_name).lower()) if len(t) >= 2}
    tb = {t for t in re.split(r"[^0-9a-z가-힣]+", str(api_name).lower()) if len(t) >= 2}
    if ta and tb:
        overlap = len(ta & tb) / max(1, min(len(ta), len(tb)))
        if overlap >= 0.8:
            return 65
    return 0


def match_coupang_product(catalog_name: str, catalog_price, rows: list[dict]) -> dict:
    """검색 결과에서 같은 상품을 찾고 가격을 대조합니다(자동 수정 없음).

    반환: {"result": "matched"|"ambiguous"|"not_found", "price": 관측가|None, ...}
    """
    scored = []
    for row in rows:
        score = _name_score(catalog_name, row.get("productName"))
        if score > 0:
            price = row.get("productPrice")
            if isinstance(price, bool) or not isinstance(price, (int, float)):
                price = None
            scored.append((score, price, row))
    if not scored:
        return {"result": "not_found"}
    best_score = max(s for s, _, _ in scored)
    if best_score < COUPANG_MATCH_THRESHOLD:
        return {"result": "not_found"}
    group = [x for x in scored if x[0] == best_score]
    base = {"product_name": group[0][2].get("productName"), "product_id": group[0][2].get("productId")}
    exact = [x for x in group if catalog_price is not None and x[1] == catalog_price]
    if exact:
        return {"result": "matched", "price": exact[0][1], "score": best_score,
                "product_name": exact[0][2].get("productName"), "product_id": exact[0][2].get("productId")}
    prices = sorted({x[1] for x in group if x[1] is not None})
    if len(prices) == 1:
        return {"result": "matched", "price": prices[0], "score": best_score, **base}
    # 같은 이름의 옵션 가격이 여러 개인데 카탈로그 가격과 맞는 옵션이 없음 → 어느 값인지 확정하지 않음
    return {"result": "ambiguous", "prices": prices, "score": best_score, **base}


def _keyword_variants(name: str) -> list[str]:
    """검색어 후보: 상품명 전체 → 쉼표 앞부분(브랜드·모델명) → 앞 5낱말."""
    name = str(name or "").strip()
    out = []

    def add(v):
        v = re.sub(r"\s+", " ", v).strip(" ,·-")
        if len(v) >= 4 and v not in out:
            out.append(v)

    add(name)
    first = re.split(r"[,，/|]", name)[0]
    add(first)
    add(" ".join(name.split()[:5]))
    return out


def verify_coupang(meta_list: list[dict], *, max_lookups: int | None = None,
                   delay: float = COUPANG_DELAY_S, workers: int = COUPANG_WORKERS,
                   log=print) -> tuple[dict, dict]:
    """쿠팡 offer 들의 실제 가격을 products/search 로 확인합니다.

    meta_list 항목: {"key", "product_name", "price"}
    반환: (observations: {key: {"result", "price", "keyword", "http", ...}}, api_summary)
    """
    creds = coupang_credentials()
    if creds is None:
        return {}, {
            "status": "skipped",
            "reason": "credentials_missing",
            "note": "환경변수 COUPANG_PARTNERS_ACCESS_KEY·COUPANG_PARTNERS_SECRET_KEY 가 없어 쿠팡 API 확인을 건너뜁니다(상태는 경과 기간으로만 계산).",
            "lookups": 0, "matched": 0, "changed": 0, "not_found": 0, "ambiguous": 0, "errors": 0,
        }
    if not meta_list:
        return {}, {"status": "ok", "reason": None, "lookups": 0, "matched": 0, "changed": 0,
                    "not_found": 0, "ambiguous": 0, "errors": 0}
    if max_lookups is not None:
        meta_list = meta_list[: max(0, int(max_lookups))]

    lock = threading.Lock()
    stop = threading.Event()
    observations: dict[str, dict] = {}
    stats = collections.Counter()
    last_sleep = [0.0]

    def polite():
        with lock:
            wait = delay - (time.monotonic() - last_sleep[0])
            last_sleep[0] = time.monotonic() + max(0.0, wait)
        if wait > 0:
            time.sleep(wait)

    def lookup(meta):
        if stop.is_set():
            return meta["key"], {"result": "error", "reason": "api_rate_limited", "price": None, "http": None}
        catalog_price = meta.get("price")
        last = {"result": "not_found", "price": None, "http": None}
        for keyword in _keyword_variants(meta.get("product_name") or "")[:COUPANG_MAX_KEYWORDS]:
            polite()
            http_status, rows, err = _coupang_search(creds, keyword)
            if http_status == 429 or (isinstance(err, dict) and err.get("kind") == "quota"):
                # 호출 한도 초과 — 더 부르면 경고가 쌓이므로 즉시 멈추고, 남은 오퍼는 '확인 못 함'으로 둡니다.
                stop.set()
                return meta["key"], {"result": "error", "reason": "api_rate_limited", "price": None,
                                     "http": http_status, "keyword": keyword,
                                     "error": (err or {}).get("message")}
            if err is not None or http_status is None or http_status != 200:
                last = {"result": "error", "reason": "api_error", "price": None, "http": http_status,
                        "keyword": keyword, "error": (err or {}).get("message") if isinstance(err, dict) else str(err)}
                continue
            verdict = match_coupang_product(meta.get("product_name") or "", catalog_price, rows)
            verdict["keyword"] = keyword
            verdict["http"] = http_status
            if verdict["result"] == "matched":
                return meta["key"], verdict
            last = verdict
        return meta["key"], last

    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="coupang") as pool:
        futures = [pool.submit(lookup, m) for m in meta_list]
        for fut in concurrent.futures.as_completed(futures):
            key, obs = fut.result()
            observations[key] = obs
            stats[obs["result"]] += 1
    elapsed = round(time.monotonic() - started, 1)
    summary = {
        "status": "ok",
        "reason": "rate_limited" if stop.is_set() else None,
        "lookups": len(meta_list),
        "matched": stats.get("matched", 0),
        "ambiguous": stats.get("ambiguous", 0),
        "not_found": stats.get("not_found", 0),
        "errors": stats.get("error", 0),
        "elapsed_s": elapsed,
        "stop_reason": "api_rate_limited" if stop.is_set() else None,
        "note": (
            "쿠팡 파트너스 products/search 로 상품명을 검색해 같은 상품을 찾은 경우에만 가격을 대조했습니다. "
            "검색 결과에서 찾지 못한 경우(not_found)는 품절·단종 가능성으로만 보고하고 상태를 Verified 로 올리지 않습니다. "
            "검색 API 호출 한도(시간당 사용 횟수 초과)에 걸리면 즉시 중단하고 남은 오퍼는 api_rate_limited(확인 못 함)로 둡니다. "
            "호출 한도를 지키려고 하루 " + str(COUPANG_DAILY_BUDGET) + "개 오퍼만 돌려가며 확인합니다."
        ),
    }
    if log:
        log(f"INFO: 쿠팡 API 확인 {len(meta_list)}건 — matched {summary['matched']} · ambiguous {summary['ambiguous']} · "
            f"not_found {summary['not_found']} · errors {summary['errors']} ({elapsed}s)")
    return observations, summary


# ---------------------------------------------------------------------------
# 레코드 갱신
# ---------------------------------------------------------------------------

def _new_record(key, item, product, offer, baseline: str | None, today_s: str) -> dict:
    provider = str(offer.get("provider") or "")
    price = _price_value(offer)
    record = {
        "guide_id": str(item.get("id") or ""),
        "anchor": str(product.get("anchor") or ""),
        "provider": provider,
        "platform": platform_of(provider),
        "currency": offer.get("currency") or item.get("currency") or "",
        "price": price,
        "status": "Unconfirmed",
        "reason": "no_recheck_source",
        "baseline_at": baseline,
        "verified_at": None,
        "last_checked": today_s,
        "observed": None,
        "observed_at": None,
        "history": [],
        "monthly": {},
        "flags": [],
    }
    _append_history(record, baseline or today_s, price)
    return record


def _status_by_age(record: dict, today: dt.date, reason: str) -> tuple[str, str]:
    """재확인하지 못한 레코드의 정직한 상태 — 60일 이내 Unconfirmed, 넘으면 Stale."""
    ref = record.get("verified_at") or record.get("baseline_at")
    d = _date(ref)
    if d is not None and (today - d).days > STALE_AFTER_DAYS:
        return "Stale", reason + ";stale_over_60d"
    return "Unconfirmed", reason


def update(catalog: dict, moment: dt.datetime, *, links_state: dict | None = None,
           normalize_url=None, coupang: bool = True, coupang_max: int | None = None,
           coupang_skip_reason: str = "coupang_api_skipped_no_credentials",
           coupang_skip_summary: dict | None = None,
           history_path: Path = HISTORY_PATH, status_path: Path = STATUS_PATH,
           write: bool = True, log=print) -> dict:
    """가격 이력·상태를 갱신하고 요약을 돌려줍니다. write=False 이면 파일을 쓰지 않습니다."""
    today = moment.date()
    today_s = today.isoformat()
    now_s = moment.replace(microsecond=0).isoformat(timespec="seconds")

    prev_doc = {}
    if history_path.exists():
        try:
            prev_doc = json.loads(history_path.read_text(encoding="utf-8"))
            if not isinstance(prev_doc, dict):
                prev_doc = {}
        except (OSError, json.JSONDecodeError) as exc:
            print(f"WARN: 이전 {history_path.name} 을 읽지 못했습니다({exc}) — 이력을 새로 만듭니다.", file=sys.stderr)
            prev_doc = {}
    prev_records = prev_doc.get("records") if isinstance(prev_doc.get("records"), dict) else {}

    def bucket_for(url) -> str | None:
        if not links_state or not normalize_url or not url:
            return None
        key = normalize_url(url)
        entry = links_state.get(key) if key else None
        if isinstance(entry, dict):
            return entry.get("bucket")
        return None

    records: dict[str, dict] = {}
    meta: dict[str, dict] = {}
    for key, item, product, offer in iter_offers(catalog):
        provider = str(offer.get("provider") or "")
        price = _price_value(offer)
        baseline = _baseline_date(item, offer)
        prev = prev_records.get(key) if isinstance(prev_records.get(key), dict) else None
        prev_price = prev.get("price") if prev else None
        prev_baseline = prev.get("baseline_at") if prev else None
        record = json.loads(json.dumps(prev)) if prev else _new_record(key, item, product, offer, baseline, today_s)
        # 고정 메타데이터 갱신
        record.update({
            "guide_id": str(item.get("id") or ""),
            "anchor": str(product.get("anchor") or ""),
            "provider": provider,
            "platform": platform_of(provider),
            "currency": offer.get("currency") or item.get("currency") or "",
        })
        record["price"] = price
        old_baseline = record.get("baseline_at")
        if baseline and baseline != old_baseline:
            record["baseline_at"] = baseline
        if record.get("baseline_at") is None:
            record["baseline_at"] = baseline or today_s
        # 카탈로그 기준점: 새 레코드이거나 가이드가 다시 조사되어 기준일·가격이 바뀐 경우에만 이력에 추가합니다.
        # (같은 날 다시 돌려도 이력 줄이 늘지 않아 멱등입니다. 90일을 넘겨 월별로 접힌 기준점도 되풀이되지 않습니다.)
        if price is not None and (prev is None or baseline != prev_baseline or price != prev_price):
            _append_history(record, record["baseline_at"], price)
        records[key] = record
        meta[key] = {
            "key": key,
            "guide_id": record["guide_id"],
            "anchor": record["anchor"],
            "provider": provider,
            "platform": record["platform"],
            "product_name": product.get("name") or "",
            "price": price,
            "offer_url": offer.get("url") or "",
        }

    # ---- 쿠팡: 파트너스 API 로 실제 확인 ----
    # 검색 API 호출 한도(시간당 사용 횟수 초과)를 지키려고 하루 COUPANG_DAILY_BUDGET 건만 돌려가며 확인합니다.
    # 시작 위치를 날짜로 정해 매일 다른 오퍼를 골라(로테이션) 며칠에 걸쳐 모든 오퍼를 확인합니다.
    coupang_meta = sorted((m for m in meta.values() if m["platform"] == "coupang" and m["price"] is not None),
                          key=lambda m: m["key"])
    budget = COUPANG_DAILY_BUDGET if coupang_max is None else max(0, int(coupang_max))
    if coupang and coupang_meta and budget > 0:
        n = len(coupang_meta)
        start = (today.toordinal() * budget) % n
        selected = [coupang_meta[(start + i) % n] for i in range(min(budget, n))]
        observations, api_summary = verify_coupang([{
            "key": m["key"], "product_name": m["product_name"], "price": m["price"],
        } for m in selected], log=log)
        api_summary["budget"] = budget
        api_summary["rotation_start"] = start
        api_summary["coupang_offers_total"] = n
    elif coupang and coupang_meta:
        observations, api_summary = {}, {
            "status": "skipped", "reason": "budget_zero", "lookups": 0, "matched": 0,
            "changed": 0, "not_found": 0, "ambiguous": 0, "errors": 0, "budget": budget,
            "note": "오늘 쿠팡 API 확인 예산이 0이라 건너뜄니다.",
        }
    else:
        observations = {}
        api_summary = dict(coupang_skip_summary) if isinstance(coupang_skip_summary, dict) else {}
        api_summary.update({
            "status": api_summary.get("status") or "skipped",
            "reason": coupang_skip_reason, "lookups": api_summary.get("lookups", 0),
            "matched": api_summary.get("matched", 0), "changed": api_summary.get("changed", 0),
            "not_found": api_summary.get("not_found", 0), "ambiguous": api_summary.get("ambiguous", 0),
            "errors": api_summary.get("errors", 0),
        })
        api_summary.setdefault(
            "note",
            "이번 실행에서는 쿠팡 API 확인을 건너뛰었습니다(상태는 경과 기간과 지난 실제 확인만으로 계산).",
        )

    changes_today: list[dict] = []
    review_needed: list[dict] = []

    for key, record in records.items():
        m = meta[key]
        price = record.get("price")
        platform = record["platform"]
        flags = set(record.get("flags") or [])
        prev_status = record.get("status") or ""
        prev_reason = record.get("reason") or ""
        reason = prev_reason
        # 이전 실행에서 붙은 일시적 플래그는 매 실행 다시 계산합니다.
        flags -= {"price_changed", "large_change", "not_found_in_search", "api_error", "link_blocked", "link_broken", "no_price"}
        status = None

        # 최근 60일 안에 실제 확인(verified_at)이 있으면, 오늘 확인을 못 했거나(키 없음·API 오류·미검색)
        # 그 결과가 나빴다는 이유만으로 Verified/Updated 를 지우지 않습니다(성격: '마지막 실제 확인' 기준).
        # 다만 확인에서 '다름'이 발견되면 Updated 로 바꾸고, 60일을 넘기면 _status_by_age 가 Stale 로 내립니다.
        def keep_verified(reason_code: str) -> tuple[str, str] | None:
            d = _date(record.get("verified_at"))
            if prev_status in ("Verified", "Updated") and d is not None and (today - d).days <= STALE_AFTER_DAYS:
                base_reason = prev_reason.split(";")[0] or reason_code
                return prev_status, base_reason if base_reason == reason_code else f"{base_reason};{reason_code}"
            return None

        if price is None:
            flags.add("no_price")
            status, reason = "Unavailable", "no_price_listed"
        elif platform == "coupang":
            obs = observations.get(key)
            if obs is None:
                code = "coupang_api_skipped_no_credentials" if api_summary.get("status") == "skipped" else "api_no_match"
                kept = keep_verified(code)
                if kept:
                    status, reason = kept
                else:
                    status, reason = _status_by_age(record, today, code)
            elif obs["result"] == "matched":
                observed = obs.get("price")
                record["observed"] = observed
                record["observed_at"] = today_s
                record["verified_at"] = today_s
                changed = observed is not None and observed != price
                if changed:
                    if _append_history(record, today_s, observed):
                        pct = ((observed - price) / price * 100.0) if price else 0.0
                        flags.add("price_changed")
                        if abs(pct) > LARGE_CHANGE_PCT:
                            flags.add("large_change")
                        changes_today.append({
                            "key": key, "guide_id": record["guide_id"], "anchor": record["anchor"],
                            "provider": record["provider"], "from": price, "to": observed,
                            "change_pct": round(pct, 2), "needs_review": abs(pct) > LARGE_CHANGE_PCT,
                            "currency": record.get("currency"),
                        })
                    status, reason = "Updated", "api_price_changed"
                else:
                    status, reason = "Verified", "api_price_match"
            elif obs["result"] in ("ambiguous", "not_found"):
                code = "api_option_ambiguous" if obs["result"] == "ambiguous" else "api_no_match"
                if obs["result"] == "not_found":
                    flags.add("not_found_in_search")
                kept = keep_verified(code)
                if kept:
                    status, reason = kept
                else:
                    status, reason = _status_by_age(record, today, code)
            else:  # error — 오늘 API 호출 실패(429 포함)
                flags.add("api_error")
                code = obs.get("reason") or "api_error"
                kept = keep_verified(code)
                if kept:
                    status, reason = kept
                else:
                    status, reason = _status_by_age(record, today, code)
        else:
            # API 없음·봇 차단 플랫폼 — 절대 Verified 로 올리지 않습니다.
            bucket = bucket_for(m["offer_url"])
            if bucket == "blocked":
                flags.add("link_blocked")
                status, reason = "Unavailable", "link_blocked_403"
            elif bucket == "broken":
                flags.add("link_broken")
                status, reason = "Unavailable", "link_broken_404"
            else:
                status, reason = _status_by_age(record, today, "no_recheck_source")

        record["status"] = status
        record["reason"] = reason
        record["last_checked"] = today_s
        record["flags"] = sorted(flags)
        _fold_history(record, today)

    # ---- 오늘의 가격 변동·검토 목록 (오늘 날짜의 이력 점 기준으로 다시 계산) ----
    # 실제 관측으로 가격이 바뀄 때 history에 [오늘, 관측가] 점이 남습니다. 그것을 기준으로 세면,
    # 같은 날 나중에 다른 실행(예: 07:00 Actions — API 키 없음)을 돌려도 그날의 변동·검토 목록이 사라지지 않습니다.
    changes_today = []
    review_needed = []
    for key, record in records.items():
        history = record.get("history") or []
        price = record.get("price")
        flags = set(record.get("flags") or [])
        if history and price is not None and history[-1][0] == today_s and history[-1][1] != price:
            observed = history[-1][1]
            pct = ((observed - price) / price * 100.0) if price else 0.0
            flags.add("price_changed")
            if abs(pct) > LARGE_CHANGE_PCT:
                flags.add("large_change")
            record["flags"] = sorted(flags)
            changes_today.append({
                "key": key, "guide_id": record["guide_id"], "anchor": record["anchor"],
                "provider": record["provider"], "from": price, "to": observed,
                "change_pct": round(pct, 2), "needs_review": abs(pct) > LARGE_CHANGE_PCT,
                "currency": record.get("currency"),
            })
        if "large_change" in flags or "not_found_in_search" in flags or "api_error" in flags:
            review_needed.append({
                "key": key, "guide_id": record["guide_id"], "anchor": record["anchor"],
                "provider": record["provider"], "status": record.get("status"),
                "reason": record.get("reason"), "flags": record["flags"],
                "catalog_price": price, "observed": record.get("observed"),
            })

    # ---- 문서 ----
    by_status = collections.Counter(r["status"] for r in records.values())
    by_platform: dict[str, dict] = {}
    for r in records.values():
        p = by_platform.setdefault(r["platform"], {"offers": 0, "by_status": collections.Counter()})
        p["offers"] += 1
        p["by_status"][r["status"]] += 1
    by_provider = collections.Counter(r["provider"] for r in records.values())
    provider_status: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in records.values():
        provider_status[r["provider"]][r["status"]] += 1

    all_statuses = ["Verified", "Updated", "Unconfirmed", "Stale", "Unavailable"]
    policy = {
        "rolling_days": ROLLING_DAYS,
        "stale_after_days": STALE_AFTER_DAYS,
        "large_change_pct": LARGE_CHANGE_PCT,
        "record_changes_only": True,
        "catalog_modified": False,
        "verified_requires": "쿠팡 파트너스 products/search 로 오늘 실제 확인된 경우에만 Verified/Updated (다른 플랫폼은 Verified 없음)",
        "note": "관측값은 이력에만 기록하며 가이드 HTML·feeds/catalog.json 가격은 자동 수정하지 않습니다. ±10% 초과 변동·API 미검색은 review_needed 로 보고만 합니다.",
    }

    history_doc = {
        "schema_version": SCHEMA_VERSION,
        "name": "A2A Labs 비교 가이드 — 가격 이력·검증 상태 (상품 단위)",
        "site_url": SITE_URL,
        "status_url": f"{SITE_URL}feeds/price_status.json",
        "updated_at": now_s,
        "checked_date": today_s,
        "description": (
            "가이드의 제품·제휴처(offer)마다 가격 이력과 검증 상태를 쌓는 파일입니다. "
            "가격이 바뀐 날만 history 에 점을 추가하고(변동분만 기록), 최근 90일 상세 이력만 보관하며 "
            "90일을 넘긴 값은 monthly 의 월별 최저·평균·최고(+개수)로 압축합니다. "
            "레코드 키는 '{guide_id}|{anchor}|{provider}|{같은 상품 내 같은 제휴처 순번}' 입니다."
        ),
        "policy": policy,
        "status_vocabulary": STATUS_VOCABULARY,
        "reason_labels": REASON_LABELS,
        "flag_labels": FLAG_LABELS,
        "record_keys": [
            "guide_id", "anchor", "provider", "platform", "currency", "price", "status", "reason",
            "baseline_at", "verified_at", "last_checked", "observed", "observed_at",
            "history", "monthly", "flags",
        ],
        "coupang_api": api_summary,
        "counts": {
            "records": len(records),
            "by_status": {s: by_status.get(s, 0) for s in all_statuses},
            "by_platform": {
                k: {"offers": v["offers"], "by_status": {s: v["by_status"].get(s, 0) for s in all_statuses}}
                for k, v in sorted(by_platform.items())
            },
            "by_provider": dict(sorted(by_provider.items(), key=lambda kv: (-kv[1], kv[0]))),
            "provider_status": {k: dict(v) for k, v in sorted(provider_status.items())},
        },
        "records": records,
    }

    # 가이드별 요약
    guides: dict[str, dict] = {}
    for key, record in records.items():
        g = guides.setdefault(record["guide_id"], {
            "counts": collections.Counter(), "verified_at": None, "baseline_at": None,
            "last_checked": today_s,
        })
        g["counts"][record["status"]] += 1
        if record.get("verified_at") and (g["verified_at"] is None or record["verified_at"] > g["verified_at"]):
            g["verified_at"] = record["verified_at"]
        if record.get("baseline_at") and (g["baseline_at"] is None or record["baseline_at"] > g["baseline_at"]):
            g["baseline_at"] = record["baseline_at"]

    def guide_status(counts: collections.Counter) -> str:
        total = sum(counts.values())
        if total == 0:
            return "Unconfirmed"
        if counts.get("Verified", 0) == total:
            return "Verified"
        if counts.get("Updated", 0) > 0:
            return "Updated"
        if counts.get("Verified", 0) > 0:
            return "Partial"
        if counts.get("Unavailable", 0) == total:
            return "Unavailable"
        if counts.get("Stale", 0) > 0:
            return "Stale"
        if counts.get("Unconfirmed", 0) > 0:
            return "Unconfirmed"
        return "Mixed"

    guide_docs = {}
    for gid in sorted(guides):
        g = guides[gid]
        counts = {s: g["counts"].get(s, 0) for s in all_statuses if g["counts"].get(s, 0)}
        guide_docs[gid] = {
            "status": guide_status(g["counts"]),
            "verified_at": g["verified_at"],
            "last_checked": g["last_checked"],
            "baseline_at": g["baseline_at"],
            "counts": counts,
        }

    status_doc = {
        "schema_version": SCHEMA_VERSION,
        "name": "A2A Labs 비교 가이드 — 가격 검증 상태 요약 (가이드 단위)",
        "site_url": SITE_URL,
        "detail_url": f"{SITE_URL}feeds/price_history.json",
        "updated_at": now_s,
        "checked_date": today_s,
        "description": (
            "가이드별·플랫폼별 가격 검증 상태 요약입니다. 상세 이력·이유 코드는 feeds/price_history.json 에 있습니다. "
            "Verified 는 오늘 쿠팡 파트너스 API 로 실제 확인된 경우에만 붙습니다."
        ),
        "policy": policy,
        "status_vocabulary": STATUS_VOCABULARY,
        "guide_status_rule": "Verified(전체 Verified) > Updated(오늘 가격 변동 확인) > Partial(일부만 Verified) > Unavailable(전체 확인 불가) > Stale > Unconfirmed",
        "coupang_api": api_summary,
        "counts": history_doc["counts"],
        "guides": guide_docs,
        "changes_today": changes_today,
        "review_needed": review_needed,
    }

    if write:
        FEEDS_DIR.mkdir(parents=True, exist_ok=True)
        _write_history_doc(history_path, history_doc)
        status_path.write_text(json.dumps(status_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "history_doc": history_doc,
        "status_doc": status_doc,
        "summary": {
            "records": len(records),
            "by_status": {s: by_status.get(s, 0) for s in all_statuses},
            "by_platform": {k: {"offers": v["offers"], "by_status": {s: v["by_status"].get(s, 0) for s in all_statuses}}
                            for k, v in sorted(by_platform.items())},
            "guides": len(guide_docs),
            "stale_guides": sum(1 for g in guide_docs.values() if g["status"] == "Stale"),
            "changes_today": len(changes_today),
            "review_needed": len(review_needed),
            "coupang_api": api_summary,
            "updated_at": now_s,
            "checked_date": today_s,
        },
    }


def _write_history_doc(path: Path, doc: dict) -> int:
    """records 를 한 줄에 하나씩 쓰는 JSON(유효한 JSON, git diff 친화적)으로 저장합니다."""
    lines = ["{"]
    for k, v in doc.items():
        if k == "records":
            continue
        lines.append(f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)},")
    lines.append('  "records": {')
    keys = sorted(doc.get("records") or {})
    for i, k in enumerate(keys):
        comma = "," if i < len(keys) - 1 else ""
        rec = json.dumps(doc["records"][k], ensure_ascii=False, separators=(",", ":"))
        lines.append(f"    {json.dumps(k, ensure_ascii=False)}: {rec}{comma}")
    lines.append("  }")
    lines.append("}")
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


def render_step_summary_section(summary: dict) -> list[str]:
    """GitHub Actions Step Summary 에 붙일 가격 이력·검증 상태 절."""
    api = summary.get("coupang_api") or {}
    lines = []
    lines.append("### 🏷️ 가격 이력·검증 상태 (feeds/price_history.json · feeds/price_status.json)")
    lines.append("")
    lines.append(
        f"- 오퍼 **{summary['records']}건** · 가이드 {summary['guides']}편 · 확인일 {summary['checked_date']}"
    )
    lines.append(
        "- 상태: " + " · ".join(f"`{k}` {v}" for k, v in (summary.get("by_status") or {}).items())
    )
    for platform, info in (summary.get("by_platform") or {}).items():
        lines.append(
            f"  - `{platform}` {info['offers']}건 — "
            + " · ".join(f"{k} {v}" for k, v in info["by_status"].items() if v)
        )
    if api.get("status") == "ok":
        lines.append(
            f"- 쿠팡 API 확인: 조회 {api.get('lookups')} · 일치 {api.get('matched')} · 미검색 {api.get('not_found')} · "
            f"모호 {api.get('ambiguous')} · 오류 {api.get('errors')} ({api.get('elapsed_s')}s)"
        )
    else:
        lines.append(f"- 쿠팡 API 확인: **건너뜀** ({api.get('reason')}) — {api.get('note') or ''}")
    lines.append(f"- 오늘 가격 변동: **{summary['changes_today']}건** · 검토 필요(±10% 초과·미검색 등): **{summary['review_needed']}건**")
    lines.append(
        "> 가격 이력은 변동분만 기록하고 최근 90일 상세 이력 + 월별 최저·평균·최고로 압축합니다. "
        "가이드 HTML·catalog.json 가격은 자동 수정하지 않습니다."
    )
    lines.append("")
    return lines
