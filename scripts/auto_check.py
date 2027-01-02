#!/usr/bin/env python3
"""A2A Labs 비교 가이드 — 매일 07:00 KST 무료 자동 점검(1단계 · 읽기 전용).

이 스크립트가 새로 쓰는 파일은 `feeds/auto_check_report.json` 과
`feeds/auto_check_state.json` 두 개뿐입니다. 가이드 HTML·`feeds/catalog.json`·
`feeds/review_queue.json` 은 읽기만 하고 절대 수정하지 않습니다.
(실제 반영은 08:00 KST 정기 배포 때 사람/지니가 리포트를 확인한 뒤 합니다.)

점검 내용
1) 차단 없이 접근 가능한 공식 URL(링크) 상태: 2xx(ok) / 404·410(broken) / 403·429·400·타임아웃·연결 실패·5xx(blocked) 구분
   — 페이지가 없어졌다는 증거인 404·410 만 broken 으로 세고, 봇 차단·요청 거부(400·403·429 등)·타임아웃·연결 실패·5xx 는
     blocked 로 분리해 판정 URL·HTTP 상태·사유를 함께 기록합니다(2027-01-02).
2) `catalog.json` 데이터 정합성 스캔(외부 요청 0회)
   - is_lowest 표시와 실제 최저가 불일치
   - 가격 누락 · 0 이하 이상치
   - 통화 혼재(가격이 있는 offer 끼리 비교 · USD·KRW·EUR·GBP 공식 통화끼리의 차이는 허용)
   - 등급별 기한 초과(S 7일·A 14일·B 30일·C 60일) · 프로모션 만료 임박
3) 접근 가능한 AI·SaaS 공식 요금 페이지의 달러($) 수치 스냅샷 추출 → 직전 상태와
   달라진 경우에만 `price_changes` 로 보고

봇 차단이 심한 몰(쿠팡·클룩·트립닷컴·마이리얼트립·네이버 쇼핑커넥트 등)은
요청하지 않고 `blocked_skipped` 에 기록만 합니다.
표준 라이브러리만 사용합니다(별도 의존성 없음).
"""

from __future__ import annotations

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import gzip
import html as html_lib
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import zlib
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlsplit, urlunsplit

# 같은 폴더의 가격 이력·검증 상태 모듈(2027-01-01)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import price_history  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FEEDS_DIR = ROOT / "feeds"
CATALOG_PATH = FEEDS_DIR / "catalog.json"
REVIEW_QUEUE_PATH = FEEDS_DIR / "review_queue.json"
REPORT_PATH = FEEDS_DIR / "auto_check_report.json"
STATE_PATH = FEEDS_DIR / "auto_check_state.json"

SCHEMA_VERSION = "1.0"
KST = dt.timezone(dt.timedelta(hours=9))
OWN_DOMAIN = "a2alabs.dev"

# polite User-Agent — 서비스 주소를 밝히고, 'Pickle' 같은 제품 이름은 넣지 않는다.
USER_AGENT = (
    "Mozilla/5.0 (compatible; A2ALabsGeoAutoCheck/1.0; "
    "+https://a2alabs.dev/about.html)"
)

AI_CATEGORIES = {"AI·SaaS 툴", "AI & SaaS Tools"}
# is_lowest=null 이 정상인 '비교 불가' compare_group (build_catalog.py 의 NON_LOWEST_COMPARE_GROUPS 와 동일)
NON_LOWEST_COMPARE_GROUPS = {"unknown", "lowest_option", "other_pass_type", "entry_only", "substitute_product", "other_grade"}
# 공식 오퍼 통화 허용 목록(2027-01-02): 가이드 기본 통화(USD·KRW)가 아니더라도 판매처 공식 요금 페이지가
# EUR·GBP·KRW 로 표시한 가격(예: AI·SaaS EUR/GBP 요금, eSIM USD 요금)은 정상입니다 → currency_mismatch 오류로 잡지 않습니다.
OFFICIAL_PRICE_CURRENCIES = {"USD", "KRW", "EUR", "GBP"}
DEFAULT_TIER_INTERVALS = {"S": 7, "A": 14, "B": 30, "C": 60}
DEFAULT_PROMO_NOTICE_DAYS = 14
DEFAULT_OVERDUE_DAYS = 7

REQUEST_TIMEOUT_S = 8.0
REQUEST_ATTEMPTS = 2
RETRY_BACKOFF_S = 1.0
RETRY_HTTP_STATUS = {429, 500, 502, 503, 504}
# broken = 페이지가 없어졌다는 증거(404·410)만. 나머지 차단·요청 거부·타임아웃·연결 실패·5xx 는 blocked(2027-01-02).
BROKEN_HTTP_STATUS = {404, 410}
BLOCKED_HTTP_STATUS = {400, 401, 403, 405, 406, 408, 409, 418, 429, 451, 999}
POLITE_DELAY_S = 0.25
MAX_BODY_BYTES = 3 * 1024 * 1024
# 호스트별로는 한 번에 1개 요청(+0.25초 간격)만 보내고, 서로 다른 호스트는 병렬로 점검한다.
# (가이드가 561편으로 늘어 점검 URL 이 773개가 되어도 몇 분 안에 끝나도록)
MAX_WORKERS = 16

SSL_CONTEXT = ssl.create_default_context()

# 봇 차단이 심한 몰 · 제휴 리다이렉트 · OTA 제휴 링크 — 요청하지 않고 기록만 한다.
# (host suffix, 서비스 이름, 스킵 사유)
SKIP_HOST_RULES: list[tuple[str, str, str]] = [
    ("coupang.com", "쿠팡", "봇 차단(Akamai) — 요청하지 않고 스킵"),
    ("klook.com", "클룩", "봇 차단(DataDome) — 요청하지 않고 스킵"),
    ("trip.com", "트립닷컴", "봇 차단 — 요청하지 않고 스킵"),
    ("myrealt.rip", "마이리얼트립", "봇 차단 — 요청하지 않고 스킵"),
    ("myrealtrip.com", "마이리얼트립", "봇 차단 — 요청하지 않고 스킵"),
    ("naver.me", "네이버 쇼핑커넥트", "봇 차단 — 요청하지 않고 스킵"),
    ("tp.media", "Travelpayouts 제휴", "제휴 리다이렉트 — 요청하지 않고 스킵"),
    ("kkday.com", "KKday", "OTA 봇 차단 — 요청하지 않고 스킵"),
    ("tiqets.com", "Tiqets", "OTA 제휴 링크(1단계 대상 외) — 요청하지 않고 스킵"),
    ("gocity.com", "Go City", "OTA 봇 차단(403) — 요청하지 않고 스킵"),
]

# 무료 티어를 뜻하는 대표 가격 표기 (0 달러 이상치 판별용)
FREE_PRICE_HINT_RE = re.compile(
    r"(무료|free|\$0(?!\d)|€\s?0(?!\d)|£\s?0(?!\d)|KRW\s?0(?![\d,])|(?<![\d,.])0\s*(?:원|유로)|\bN/A\b|별도\s*견적|custom|quote|견적|문의)",
    re.I,
)

PRICING_PATH_RE = re.compile(r"(^|/)(pricing|plans?)(/|\.|$)", re.I)
USD_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?!\d)")
BLOCK_TAG_RE = re.compile(r"<(script|style|noscript|template)\b[^>]*>.*?</\1\s*>", re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def iso_kst(moment: dt.datetime) -> str:
    return moment.astimezone(KST).isoformat(timespec="seconds")


def iso_utc(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(value) -> dt.date | None:
    """'2026-12-30', '2026-12-30T06:00:00+09:00', '...Z' → date (KST 기준)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(KST)
        return parsed.date()
    except ValueError:
        try:
            return dt.date.fromisoformat(text[:10])
        except ValueError:
            return None


def normalize_url(url: str) -> str | None:
    """스킴·호스트 소문자, 조각(#) 제거. 잘못된 URL 이면 None."""
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text.startswith(("http://", "https://")):
        return None
    parts = urlsplit(text)
    if not parts.netloc:
        return None
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def canonical_for_redirect(url: str) -> str:
    """리다이렉트 '의미 있는 변화' 판별용 — www.·끝 슬래시·조각 차이는 무시."""
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), host, path, parts.query, ""))


def host_of(url: str) -> str:
    return urlsplit(url).netloc.lower().split("@")[-1].split(":")[0]


# 등록 도메인(registrable domain) 판별용 2단계 공개 접미사(주요 국가 도메인만 수록).
TWO_LEVEL_PUBLIC_SUFFIXES = frozenset({
    "co.kr", "ne.kr", "or.kr", "go.kr", "ac.kr", "re.kr", "pe.kr",
    "co.jp", "ne.jp", "or.jp", "go.jp", "ac.jp", "ed.jp", "gr.jp",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk",
    "com.tw", "org.tw", "net.tw", "edu.tw",
    "com.hk", "org.hk", "edu.hk",
    "com.sg", "com.my", "com.ph", "com.vn", "co.th", "co.id",
    "com.br", "com.mx", "co.in", "com.cn", "com.tr", "com.ar", "co.nz",
})


def registrable_domain(host: str) -> str:
    """호스트에서 등록 도메인(registrable domain)을 반환 — 예: docs.grok.com → grok.com, www.a.co.kr → a.co.kr."""
    host = (host or "").strip().lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    labels = host.split(".")
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in TWO_LEVEL_PUBLIC_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def match_skip_rule(host: str):
    for suffix, service, reason in SKIP_HOST_RULES:
        if host == suffix or host.endswith("." + suffix):
            return {"host_suffix": suffix, "service": service, "reason": reason}
    return None


def is_own_host(host: str) -> bool:
    return host == OWN_DOMAIN or host.endswith("." + OWN_DOMAIN)


def is_pricing_page(url: str) -> bool:
    return bool(PRICING_PATH_RE.search(urlsplit(url).path))


# ---------------------------------------------------------------------------
# 카탈로그 URL 수집 · 분류
# ---------------------------------------------------------------------------


def collect_catalog_urls(catalog: dict) -> dict[str, dict]:
    """catalog.json 의 모든 외부 URL 을 모아 (guide, kind, provider) 출처를 붙인다."""
    refs: dict[str, dict] = {}

    def add(url, item, kind, provider=None):
        key = normalize_url(url)
        if not key:
            return
        ref = refs.get(key)
        if ref is None:
            ref = {
                "url": url.strip(),
                "key": key,
                "host": host_of(key),
                "guides": set(),
                "guide_urls": set(),
                "categories": set(),
                "kinds": set(),
                "providers": set(),
            }
            refs[key] = ref
        ref["guides"].add(item.get("id") or "(unknown)")
        if item.get("url"):
            ref["guide_urls"].add(item.get("url"))
        if item.get("category"):
            ref["categories"].add(item.get("category"))
        ref["kinds"].add(kind)
        if provider:
            ref["providers"].add(str(provider))

    for item in catalog.get("items") or []:
        add(item.get("url"), item, "guide_url")
        for src in item.get("sources") or []:
            if isinstance(src, dict):
                add(src.get("url"), item, "source_url", src.get("provider"))
        for product in item.get("products") or []:
            add(product.get("url"), item, "product_url")
            for offer in product.get("offers") or []:
                add(offer.get("url"), item, "offer_url", offer.get("provider"))
    return refs


def partition_urls(refs: dict[str, dict]):
    """대상 URL / 스킵한 몰(blocked_skipped) / 자체 사이트(internal) 로 나눈다."""
    targets: list[dict] = []
    skipped_by_host: dict[str, dict] = {}
    internal: dict[str, dict] = {}

    for key in sorted(refs):
        ref = refs[key]
        host = ref["host"]
        if is_own_host(host):
            entry = internal.setdefault(
                host,
                {
                    "host": host,
                    "catalog_url_count": 0,
                    "guide_count": 0,
                    "reason": "자체 사이트(a2alabs.dev) — 이 스크립트 점검 범위 외",
                    "sample_urls": [],
                    "_guides": set(),
                },
            )
            entry["catalog_url_count"] += 1
            entry["_guides"].update(ref["guides"])
            if len(entry["sample_urls"]) < 3:
                entry["sample_urls"].append(ref["url"])
            continue

        rule = match_skip_rule(host)
        if rule:
            entry = skipped_by_host.setdefault(
                host,
                {
                    "host": host,
                    "service": rule["service"],
                    "reason": rule["reason"],
                    "catalog_url_count": 0,
                    "guide_count": 0,
                    "sample_urls": [],
                    "_guides": set(),
                },
            )
            entry["catalog_url_count"] += 1
            entry["_guides"].update(ref["guides"])
            if len(entry["sample_urls"]) < 3:
                entry["sample_urls"].append(ref["url"])
            continue

        targets.append(ref)

    blocked_skipped = []
    for host in sorted(skipped_by_host):
        entry = skipped_by_host[host]
        guides = entry.pop("_guides")
        entry["guide_count"] = len(guides)
        blocked_skipped.append(entry)
    blocked_skipped.sort(key=lambda e: (-e["catalog_url_count"], e["host"]))

    internal_list = []
    for host in sorted(internal):
        entry = internal[host]
        guides = entry.pop("_guides")
        entry["guide_count"] = len(guides)
        internal_list.append(entry)

    return targets, blocked_skipped, internal_list


# ---------------------------------------------------------------------------
# HTTP 점검
# ---------------------------------------------------------------------------


def _decompress(data: bytes, encoding: str) -> bytes:
    enc = (encoding or "").lower().strip()
    if enc == "gzip":
        try:
            return gzip.decompress(data)
        except OSError:
            return data
    if enc == "deflate":
        try:
            return zlib.decompress(data)
        except zlib.error:
            try:
                return zlib.decompress(data, -zlib.MAX_WBITS)
            except zlib.error:
                return data
    return data


def probe_url(
    url: str,
    *,
    want_body: bool,
    timeout: float = REQUEST_TIMEOUT_S,
    attempts: int = REQUEST_ATTEMPTS,
) -> dict:
    """GET 요청 한 번(+재시도)으로 상태·최종 URL·(필요 시) 본문을 얻는다."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    }
    started = time.monotonic()
    for attempt in range(1, attempts + 1):
        try:
            req = urlrequest.Request(url, headers=headers, method="GET")
            with urlrequest.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
                status = int(resp.status)
                final_url = resp.geturl() or url
                encoding = resp.headers.get("Content-Encoding", "")
                body = b""
                truncated = False
                if want_body:
                    body = resp.read(MAX_BODY_BYTES + 1)
                    truncated = len(body) > MAX_BODY_BYTES
                    if truncated:
                        body = body[:MAX_BODY_BYTES]
                    body = _decompress(body, encoding)
                return {
                    "status": status,
                    "final_url": final_url,
                    "error": None,
                    "attempts": attempt,
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "truncated": truncated,
                    "html": body.decode("utf-8", "replace") if want_body else None,
                }
        except urlerror.HTTPError as exc:
            status = int(exc.code)
            final_url = getattr(exc, "url", None) or url
            retry_after = None
            try:
                raw_retry_after = exc.headers.get("Retry-After") if exc.headers else None
                if raw_retry_after and str(raw_retry_after).strip().isdigit():
                    retry_after = min(float(raw_retry_after), 30.0)
            except Exception:
                retry_after = None
            try:
                exc.read(4096)
            except Exception:
                pass
            try:
                exc.close()
            except Exception:
                pass
            if status in RETRY_HTTP_STATUS and attempt < attempts:
                delay = RETRY_BACKOFF_S * attempt
                if status in (429, 503):
                    delay *= 3
                if retry_after is not None:
                    delay = max(delay, retry_after)
                time.sleep(delay)
                continue
            return {
                "status": status,
                "final_url": final_url,
                "error": f"HTTP {status}",
                "attempts": attempt,
                "elapsed_s": round(time.monotonic() - started, 2),
                "truncated": False,
                "html": None,
            }
        except (urlerror.URLError, TimeoutError, socket.timeout, ssl.SSLError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            last_error = f"{type(exc).__name__}: {str(reason)[:200]}"
            if attempt < attempts:
                time.sleep(RETRY_BACKOFF_S * attempt)
                continue
            return {
                "status": None,
                "final_url": url,
                "error": last_error,
                "attempts": attempt,
                "elapsed_s": round(time.monotonic() - started, 2),
                "truncated": False,
                "html": None,
            }
    # 도달하지 않지만 안전망
    return {
        "status": None,
        "final_url": url,
        "error": "unknown_error",
        "attempts": attempts,
        "elapsed_s": round(time.monotonic() - started, 2),
        "truncated": False,
        "html": None,
    }


_HOST_STATE_LOCK = threading.Lock()
_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LAST_HIT: dict[str, float] = {}


def _host_lock(host: str) -> threading.Lock:
    with _HOST_STATE_LOCK:
        lock = _HOST_LOCKS.get(host)
        if lock is None:
            lock = threading.Lock()
            _HOST_LOCKS[host] = lock
        return lock


def probe_target(target: dict) -> dict:
    """URL 하나를 점검한다. 같은 호스트 요청은 직렬화하고 호스트별 최소 간격(POLITE_DELAY_S)을 지킨다."""
    host = target["host"]
    with _host_lock(host):
        with _HOST_STATE_LOCK:
            last = _HOST_LAST_HIT.get(host, 0.0)
        wait = POLITE_DELAY_S - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        try:
            res = probe_url(target["url"], want_body=is_pricing_page(target["url"]))
        except Exception as exc:  # 안전망 — 한 URL 의 예기치 않은 오류가 전체 점검을 멈추지 않게
            res = {
                "status": None,
                "final_url": target["url"],
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "attempts": 0,
                "elapsed_s": 0.0,
                "truncated": False,
                "html": None,
            }
        finally:
            with _HOST_STATE_LOCK:
                _HOST_LAST_HIT[host] = time.monotonic()
        return res


def classify_probe(res: dict) -> tuple[str, str]:
    """(bucket, reason) — bucket: ok | broken(404·410) | blocked(차단·타임아웃·연결 실패·5xx).

    2027-01-02: 404·410 만 broken 으로 셉니다. 400·403·429 등 봇 차단·요청 거부, 타임아웃·연결 실패,
    5xx 서버 오류는 페이지가 없어졌다는 증거가 아니므로 blocked 로 분리합니다(리포트에는 URL·상태·사유를 남김).
    """
    status = res.get("status")
    error = str(res.get("error") or "")
    if status is None:
        low = error.lower()
        if "timeout" in low or "timed out" in low:
            return "blocked", "timeout"
        return "blocked", "connection_error"
    if 200 <= status < 300:
        return "ok", "ok"
    if status in BROKEN_HTTP_STATUS:
        return "broken", f"http_{status}"
    if status in BLOCKED_HTTP_STATUS:
        return "blocked", f"http_{status}"
    if status >= 500:
        return "blocked", "server_error"
    return "blocked", f"http_{status}"


# ---------------------------------------------------------------------------
# 가격 스냅샷(달러 수치)
# ---------------------------------------------------------------------------


def extract_usd_values(page_html: str | None) -> collections.Counter:
    if not page_html:
        return collections.Counter()
    text = BLOCK_TAG_RE.sub(" ", page_html)
    text = TAG_RE.sub(" ", text)
    text = html_lib.unescape(text)
    out: collections.Counter = collections.Counter()
    for int_part, frac_part in USD_RE.findall(text):
        raw = int_part.replace(",", "") + (("." + frac_part) if frac_part else "")
        try:
            value = Decimal(raw)
        except InvalidOperation:
            continue
        if value < 0:
            continue
        normalized = format(value.normalize(), "f")
        if "." in normalized:
            normalized = normalized.rstrip("0").rstrip(".")
        out[normalized or "0"] += 1
    return out


def snapshot_sort_key(value: str):
    try:
        return Decimal(value)
    except InvalidOperation:
        return Decimal(0)


# ---------------------------------------------------------------------------
# catalog.json 정합성 스캔(외부 요청 0회)
# ---------------------------------------------------------------------------


def _new_anomaly(anomalies, type_, severity, message, *, item=None, product=None, offer=None, details=None):
    entry = {
        "type": type_,
        "severity": severity,
        "guide_id": (item or {}).get("id"),
        "guide_url": (item or {}).get("url"),
    }
    if product is not None:
        entry["product_anchor"] = product.get("anchor")
        entry["product_name"] = product.get("name")
    if offer is not None:
        entry["provider"] = offer.get("provider")
    entry["message"] = message
    if details:
        entry["details"] = details
    anomalies.append(entry)


def scan_catalog(catalog: dict, review_queue: dict, run_now: dt.datetime) -> list[dict]:
    anomalies: list[dict] = []
    run_date = run_now.date()
    items = catalog.get("items") or []

    tier_intervals = dict(DEFAULT_TIER_INTERVALS)
    if isinstance(review_queue.get("tier_intervals_days"), dict):
        for k, v in review_queue["tier_intervals_days"].items():
            if isinstance(v, (int, float)) and v > 0:
                tier_intervals[str(k)] = int(v)
    promo_notice_days = review_queue.get("promo_expiry_notice_days", DEFAULT_PROMO_NOTICE_DAYS)
    if not isinstance(promo_notice_days, (int, float)):
        promo_notice_days = DEFAULT_PROMO_NOTICE_DAYS
    overdue_threshold = review_queue.get("overdue_threshold_days", DEFAULT_OVERDUE_DAYS)
    if not isinstance(overdue_threshold, (int, float)):
        overdue_threshold = DEFAULT_OVERDUE_DAYS

    # ---- 카탈로그 전체 구조 ----
    declared_count = catalog.get("count")
    if isinstance(declared_count, int) and declared_count != len(items):
        _new_anomaly(
            anomalies, "catalog_count_mismatch", "error",
            f"catalog.json count={declared_count} 인데 items={len(items)}건",
            details={"declared": declared_count, "actual": len(items)},
        )
    locale_counts = catalog.get("locale_counts")
    if isinstance(locale_counts, dict):
        actual_locales = collections.Counter(i.get("locale") for i in items)
        if dict(actual_locales) != {k: v for k, v in locale_counts.items() if v}:
            _new_anomaly(
                anomalies, "locale_counts_mismatch", "error",
                f"locale_counts={locale_counts} ≠ 실제 {dict(actual_locales)}",
                details={"declared": locale_counts, "actual": dict(actual_locales)},
            )
    id_counter = collections.Counter(i.get("id") for i in items)
    for gid, cnt in id_counter.items():
        if cnt > 1:
            _new_anomaly(
                anomalies, "duplicate_guide_id", "error",
                f"가이드 id 중복: {gid} ×{cnt}",
                item={"id": gid, "url": None}, details={"count": cnt},
            )

    allowed_currencies = {"KRW", "USD"}

    for item in items:
        gid = item.get("id")
        tier = item.get("freshness_tier")
        interval = tier_intervals.get(tier)
        if interval is None:
            _new_anomaly(
                anomalies, "unknown_freshness_tier", "warn",
                f"알 수 없는 freshness_tier: {tier!r}", item=item,
                details={"freshness_tier": tier},
            )

        # ---- 상품 수 ----
        products = item.get("products") or []
        pc = item.get("product_count")
        if isinstance(pc, int) and pc != len(products):
            _new_anomaly(
                anomalies, "product_count_mismatch", "error",
                f"product_count={pc} ≠ products={len(products)}", item=item,
                details={"declared": pc, "actual": len(products)},
            )

        # ---- 통화 ----
        item_currency = item.get("currency")
        if item_currency not in allowed_currencies:
            _new_anomaly(
                anomalies, "currency_unknown", "warn",
                f"가이드 통화가 허용 목록(KRW·USD) 밖: {item_currency!r}", item=item,
                details={"currency": item_currency},
            )

        # ---- 신선도(등급별 기한) ----
        last_checked = parse_date(item.get("last_checked_at"))
        next_review = parse_date(item.get("next_review_at"))
        effective_review = parse_date(item.get("effective_review_at"))
        status_flag = item.get("freshness_status")
        overdue_flagged = False

        if last_checked is None:
            _new_anomaly(
                anomalies, "freshness_unknown", "error",
                "last_checked_at 없음 — 신선도 기준일을 확인할 수 없음", item=item,
                details={"freshness_status": status_flag},
            )
        else:
            age_days = (run_date - last_checked).days
            if interval is not None and age_days > interval:
                overdue_flagged = True
                _new_anomaly(
                    anomalies, "freshness_overdue", "error",
                    f"마지막 확인 {last_checked.isoformat()} → {age_days}일 경과 "
                    f"(등급 {tier} 기준 {interval}일 초과, next_review_at {item.get('next_review_at')})",
                    item=item,
                    details={
                        "freshness_tier": tier, "interval_days": interval,
                        "last_checked_at": item.get("last_checked_at"),
                        "age_days": age_days, "next_review_at": item.get("next_review_at"),
                    },
                )
        if not overdue_flagged:
            if status_flag == "overdue":
                _new_anomaly(
                    anomalies, "freshness_overdue", "error",
                    f"freshness_status=overdue (next_review_at {item.get('next_review_at')})",
                    item=item,
                    details={"freshness_tier": tier, "next_review_at": item.get("next_review_at")},
                )
            elif status_flag == "due":
                _new_anomaly(
                    anomalies, "freshness_due", "warn",
                    f"재점검 기한 도래 (freshness_status=due, next_review_at {item.get('next_review_at')})",
                    item=item,
                    details={"freshness_tier": tier, "next_review_at": item.get("next_review_at")},
                )
            elif next_review is not None and next_review < run_date:
                _new_anomaly(
                    anomalies, "freshness_due", "warn",
                    f"next_review_at {next_review.isoformat()} 경과 "
                    f"({(run_date - next_review).days}일)",
                    item=item,
                    details={"freshness_tier": tier, "next_review_at": next_review.isoformat()},
                )
        if status_flag not in ("fresh", "due", "overdue", "expired"):
            if last_checked is not None:
                _new_anomaly(
                    anomalies, "freshness_unknown", "warn",
                    f"freshness_status={status_flag!r}", item=item,
                )
        if effective_review is not None and effective_review < run_date:
            _new_anomaly(
                anomalies, "review_due", "warn",
                f"effective_review_at {effective_review.isoformat()} 경과 "
                f"({(run_date - effective_review).days}일)",
                item=item,
                details={"effective_review_at": effective_review.isoformat(),
                         "review_reason": item.get("review_reason")},
            )

        # ---- 프로모션 만료 임박 ----
        promo_raw = item.get("promo_expires_at")
        promo_date = parse_date(promo_raw)
        if promo_date is not None:
            days_left = (promo_date - run_date).days
            if days_left < 0:
                _new_anomaly(
                    anomalies, "promo_expired", "error",
                    f"프로모션 만료일 {promo_date.isoformat()} 경과 ({-days_left}일)",
                    item=item,
                    details={"promo_expires_at": promo_date.isoformat(),
                             "days_until_promo_expiry": days_left,
                             "promo_note": item.get("promo_note")},
                )
            elif days_left <= promo_notice_days:
                _new_anomaly(
                    anomalies, "promo_expiring", "warn",
                    f"프로모션 만료 D-{days_left} ({promo_date.isoformat()})",
                    item=item,
                    details={"promo_expires_at": promo_date.isoformat(),
                             "days_until_promo_expiry": days_left,
                             "promo_note": item.get("promo_note")},
                )

        # ---- 상품·오퍼 단위 ----
        for product in products:
            offers = product.get("offers") or []
            if not offers:
                # 2027-01-02: build_catalog.py 가 오퍼가 없는 상품에 offers_empty_reason 을 명시합니다
                # (official_only · informational · platform_blocked · link_unconfirmed).
                # 사유가 적힌 빈 오퍼는 의도된 것이라 오류로 잡지 않습니다.
                if product.get("offers_empty_reason"):
                    continue
                _new_anomaly(
                    anomalies, "product_without_offers", "error",
                    "offers 가 비어 있음", item=item, product=product,
                )
                continue

            # 통화 혼재 — 가격이 있는 offer 끼리만 봅니다(가격 null 링크는 가이드 기본 통화로 남아 있음).
            currencies = sorted(
                {str(o.get("currency")) for o in offers if o.get("price") is not None and o.get("currency") is not None}
            )
            if len(currencies) > 1:
                _new_anomaly(
                    anomalies, "currency_mixed", "error",
                    f"한 제품 offer 통화 혼재: {', '.join(currencies)}",
                    item=item, product=product, details={"currencies": currencies},
                )
            for offer in offers:
                cur = offer.get("currency")
                if cur and item_currency and cur != item_currency:
                    # 공식 통화(USD·KRW·EUR·GBP)끼리의 차이는 오류가 아닙니다(2027-01-02 허용 규칙).
                    if cur in OFFICIAL_PRICE_CURRENCIES and item_currency in OFFICIAL_PRICE_CURRENCIES:
                        continue
                    _new_anomaly(
                        anomalies, "currency_mismatch", "error",
                        f"offer 통화 {cur} ≠ 가이드 통화 {item_currency}",
                        item=item, product=product, offer=offer,
                        details={"offer_currency": cur, "guide_currency": item_currency},
                    )
                # 오퍼 단위 checked_at 기한
                offer_checked = parse_date(offer.get("checked_at"))
                if offer_checked is not None and interval is not None:
                    offer_age = (run_date - offer_checked).days
                    if offer_age > interval:
                        _new_anomaly(
                            anomalies, "offer_checked_at_stale", "warn",
                            f"offer checked_at {offer_checked.isoformat()} → {offer_age}일 경과 "
                            f"(등급 {tier} 기준 {interval}일 초과)",
                            item=item, product=product, offer=offer,
                            details={"checked_at": offer.get("checked_at"), "age_days": offer_age},
                        )

            # 가격 이상치
            product_price_text = str(product.get("price") or "")
            for offer in offers:
                price = offer.get("price")
                if price is None:
                    if offer.get("is_lowest") is not None:
                        _new_anomaly(
                            anomalies, "price_missing", "error",
                            "가격이 비어 있는데 최저가 비교에 참여(is_lowest!=null)",
                            item=item, product=product, offer=offer,
                            details={"is_lowest": offer.get("is_lowest"),
                                     "product_price_text": product_price_text},
                        )
                    continue
                if isinstance(price, bool) or not isinstance(price, (int, float)):
                    _new_anomaly(
                        anomalies, "price_not_numeric", "warn",
                        f"offer 가격이 숫자가 아님: {price!r}",
                        item=item, product=product, offer=offer,
                        details={"price": price},
                    )
                    continue
                if price < 0:
                    _new_anomaly(
                        anomalies, "price_invalid", "error",
                        f"offer 가격 {price} — 0 미만",
                        item=item, product=product, offer=offer,
                        details={"price": price},
                    )
                elif price == 0 and not FREE_PRICE_HINT_RE.search(product_price_text):
                    _new_anomaly(
                        anomalies, "price_zero_unexplained", "warn",
                        f"offer 가격 0 — product 가격 표기 '{product_price_text}' 에 무료 표시가 없음",
                        item=item, product=product, offer=offer,
                        details={"price": price, "product_price_text": product_price_text},
                    )
                unit_price = offer.get("unit_price")
                if unit_price is not None:
                    if isinstance(unit_price, bool) or not isinstance(unit_price, (int, float)) or unit_price <= 0:
                        _new_anomaly(
                            anomalies, "unit_price_invalid", "warn",
                            f"unit_price 이상치: {unit_price!r}",
                            item=item, product=product, offer=offer,
                            details={"unit_price": unit_price},
                        )

            # is_lowest 표시 vs 실제 최저가
            groups: dict[str, list[dict]] = collections.defaultdict(list)
            for offer in offers:
                groups[str(offer.get("compare_group") or "_default")].append(offer)
            for group_name, group_offers in groups.items():
                if group_name in NON_LOWEST_COMPARE_GROUPS:
                    # 비교 불가 그룹(미끼 최저 옵션·다른 권종·대체 상품·다른 등급 등) — is_lowest=null 이 정상
                    for offer in group_offers:
                        if offer.get("is_lowest") is True:
                            _new_anomaly(
                                anomalies, "is_lowest_in_compare_excluded_group", "error",
                                f"비교 불가 그룹 '{group_name}' 의 offer 에 is_lowest=true",
                                item=item, product=product, offer=offer,
                                details={"compare_group": group_name, "price": offer.get("price")},
                            )
                    continue
                priced = [
                    o for o in group_offers
                    if isinstance(o.get("price"), (int, float)) and not isinstance(o.get("price"), bool)
                ]
                flagged = [o for o in group_offers if o.get("is_lowest") is True]
                if not priced:
                    for offer in flagged:
                        _new_anomaly(
                            anomalies, "is_lowest_without_price", "error",
                            "is_lowest=true 인데 가격이 없음",
                            item=item, product=product, offer=offer,
                        )
                    continue
                min_price = min(o["price"] for o in priced)
                if len(flagged) == 0:
                    _new_anomaly(
                        anomalies, "is_lowest_missing", "error",
                        f"가격이 있는 offer {len(priced)}개인데 is_lowest=true 가 없음 "
                        f"(최저 {min_price})",
                        item=item, product=product,
                        details={
                            "compare_group": group_name,
                            "min_price": min_price,
                            "offers": [
                                {"provider": o.get("provider"), "price": o.get("price"),
                                 "is_lowest": o.get("is_lowest")}
                                for o in group_offers
                            ],
                        },
                    )
                elif len(flagged) > 1:
                    _new_anomaly(
                        anomalies, "is_lowest_multiple", "error",
                        f"is_lowest=true 가 {len(flagged)}개: "
                        + ", ".join(f"{o.get('provider')}({o.get('price')})" for o in flagged),
                        item=item, product=product,
                        details={
                            "compare_group": group_name,
                            "min_price": min_price,
                            "offers": [
                                {"provider": o.get("provider"), "price": o.get("price"),
                                 "is_lowest": o.get("is_lowest")}
                                for o in group_offers
                            ],
                        },
                    )
                else:
                    low = flagged[0]
                    low_price = low.get("price")
                    if not isinstance(low_price, (int, float)) or low_price != min_price:
                        _new_anomaly(
                            anomalies, "is_lowest_mismatch", "error",
                            f"is_lowest=true '{low.get('provider')}' 가격 {low_price} ≠ 실제 최저가 {min_price}",
                            item=item, product=product, offer=low,
                            details={
                                "compare_group": group_name,
                                "flagged_price": low_price,
                                "min_price": min_price,
                                "offers": [
                                    {"provider": o.get("provider"), "price": o.get("price"),
                                     "is_lowest": o.get("is_lowest")}
                                    for o in group_offers
                                ],
                            },
                        )

    # ---- review_queue 프로모션 감시 목록과 대조 ----
    items_by_id = {i.get("id"): i for i in items}
    for watch in review_queue.get("promo_watch") or []:
        if not isinstance(watch, dict):
            continue
        wid = watch.get("id")
        if wid not in items_by_id:
            _new_anomaly(
                anomalies, "promo_watch_missing", "warn",
                f"review_queue promo_watch 의 '{wid}' 가 catalog.json 에 없음",
                item={"id": wid, "url": watch.get("url")},
            )
            continue
        cat_expiry = items_by_id[wid].get("promo_expires_at")
        rq_expiry = watch.get("promo_expires_at")
        if cat_expiry and rq_expiry and cat_expiry != rq_expiry:
            _new_anomaly(
                anomalies, "promo_expiry_mismatch", "warn",
                f"promo_expires_at 불일치: catalog {cat_expiry} ≠ review_queue {rq_expiry}",
                item=items_by_id[wid],
                details={"catalog": cat_expiry, "review_queue": rq_expiry},
            )

    severity_rank = {"error": 0, "warn": 1}
    anomalies.sort(key=lambda a: (severity_rank.get(a["severity"], 9), a["type"],
                                  str(a.get("guide_id") or ""), str(a.get("product_anchor") or "")))
    return anomalies


# ---------------------------------------------------------------------------
# 직전 상태 · 리포트
# ---------------------------------------------------------------------------


def load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"WARN: 이전 상태 파일을 읽지 못했습니다({exc}) — 기준선을 새로 만듭니다.", file=sys.stderr)
        return {}


def compare_price_snapshots(
    captured: dict[str, collections.Counter],
    prev_state: dict,
    moment: dt.datetime,
    targets_by_url: dict[str, dict],
) -> tuple[list[dict], list[dict], int]:
    """직전 스냅샷과 비교 → (price_changes, price_snapshot_pages, baseline_count)."""
    prev_snaps = prev_state.get("price_snapshots") if isinstance(prev_state.get("price_snapshots"), dict) else {}
    now_str = iso_kst(moment)
    changes: list[dict] = []
    pages: list[dict] = []
    baseline_count = 0

    for url in sorted(captured):
        current = captured[url]
        ref = targets_by_url.get(url) or {}
        prev = prev_snaps.get(url) if isinstance(prev_snaps.get(url), dict) else None
        prev_values = prev.get("values") if prev and isinstance(prev.get("values"), dict) else None

        page_entry = {
            "url": url,
            "captured_at_kst": now_str,
            "total_tokens": int(sum(current.values())),
            "distinct_values": len(current),
            "baseline": prev_values is None,
            "changed": False,
        }

        if prev_values is None:
            baseline_count += 1
        else:
            added = {v: int(c) for v, c in current.items() if v not in prev_values}
            removed = {v: int(c) for v, c in prev_values.items() if v not in current}
            count_changed = {
                v: {"before": int(prev_values[v]), "after": int(current[v])}
                for v in current
                if v in prev_values and int(prev_values[v]) != int(current[v])
            }
            if added or removed or count_changed:
                page_entry["changed"] = True
                changes.append(
                    {
                        "url": url,
                        "guides": sorted(ref.get("guides") or []),
                        "providers": sorted(ref.get("providers") or []),
                        "added": [{"value": v, "count": added[v]}
                                  for v in sorted(added, key=snapshot_sort_key)],
                        "removed": [{"value": v, "count": removed[v]}
                                    for v in sorted(removed, key=snapshot_sort_key)],
                        "count_changed": [
                            {"value": v, **count_changed[v]}
                            for v in sorted(count_changed, key=snapshot_sort_key)
                        ],
                        "previous_captured_at_kst": prev.get("captured_at_kst"),
                        "detected_at_kst": now_str,
                    }
                )
        pages.append(page_entry)

    return changes, pages, baseline_count


# ---------------------------------------------------------------------------
# GitHub Actions Step Summary (Markdown)
# ---------------------------------------------------------------------------


def _fmt_guides(guides, limit=4) -> str:
    if not guides:
        return "-"
    guides = list(guides)
    if len(guides) <= limit:
        return ", ".join(f"`{g}`" for g in guides)
    return ", ".join(f"`{g}`" for g in guides[:limit]) + f" 외 {len(guides) - limit}편"


def render_step_summary(report: dict) -> str:
    s = report["summary"]
    lines: list[str] = []
    attention = s.get("needs_attention")
    lines.append("## ⏰ 07:00 KST 자동 체크 리포트 (1단계 · 읽기 전용)")
    lines.append("")
    lines.append(f"- 실행 시각: **{report['checked_at_kst']}** (KST) · 트리거: `{report.get('trigger') or 'local'}`")
    run_url = report.get("workflow_run_url")
    if run_url:
        lines.append(f"- 워크플로 실행: {run_url}")
    lines.append(
        f"- 카탈로그: 가이드 **{s['guides']}편 · 제품 {s['products']}개** "
        f"(updated_at `{report.get('catalog_updated_at')}`)"
    )
    if attention:
        lines.append("- 판정: **🚨 이상 신호 있음 — 08:00 KST 정기 배포에서 확인·반영 필요**")
    else:
        lines.append("- 판정: **✅ 이상 신호 없음**")
    lines.append("")
    lines.append("| 항목 | 결과 |")
    lines.append("|---|---|")
    lines.append(
        f"| 링크 점검 | 대상 {s['links_targeted']} · 정상 {s['links_ok']} · "
        f"리다이렉트 {s['links_redirected']} (⚠️ **타 도메인 이동 주의 {s.get('redirect_needs_attention', 0)}**) · "
        f"**깨짐(404·410) {s['broken_links']}** · 차단·접속실패 {s['blocked_links']} |"
    )
    lines.append(
        f"| 스킵한 몰(요청 안 함) | 호스트 {s['blocked_skipped_hosts']}곳 · 카탈로그 URL "
        f"{s['blocked_skipped_catalog_urls']}개 · 자체 사이트 URL {s['internal_urls_skipped']}개 |"
    )
    lines.append(
        f"| 카탈로그 이상치 | **{s['catalog_anomalies']}건** "
        f"(error {s['catalog_anomalies_error']} · warn {s['catalog_anomalies_warn']}) |"
    )
    lines.append(
        f"| 가격 변동 | **{s['price_snapshot_changes']}건** "
        f"(스냅샷 {s['price_snapshots_captured']}페이지 · 기준선 신규 {s['price_baseline_created']} · 스킵 {s['price_snapshots_skipped']}) |"
    )
    lines.append("")

    # 깨진 링크
    lines.append(f"### 🚨 깨진 링크 ({len(report['broken_links'])})")
    lines.append("")
    if report["broken_links"]:
        for b in report["broken_links"]:
            flag = " 🆕" if b.get("newly_broken") else ""
            lines.append(
                f"- **{b.get('http_status') or 'ERR'}** {b['url']} — {b.get('reason')}"
                f"{flag} · 가이드 {_fmt_guides(b.get('guides'))}"
                + (f" · 오류 `{b.get('error')}`" if b.get("error") else "")
            )
    else:
        lines.append("- 없음")
    lines.append("")

    # 403 / 429 / 400 · 타임아웃 · 연결 실패 · 5xx
    lines.append(f"### ⛔ 차단·접속 실패 추정 (깨진 링크 아님, 403·429·400·타임아웃·연결 오류·5xx, {len(report['blocked_links'])})")
    lines.append("")
    if report["blocked_links"]:
        for b in report["blocked_links"]:
            lines.append(
                f"- **{b.get('http_status') or 'ERR'}** {b['url']} — {b.get('reason')}"
                + (f" · 오류 `{b.get('error')}`" if b.get("error") else "")
                + f" · 가이드 {_fmt_guides(b.get('guides'))}"
            )
    else:
        lines.append("- 없음")
    lines.append("")

    # 스킵한 몰
    lines.append("### 🚫 스킵한 몰 (차단 회피 원칙 · 요청하지 않음)")
    lines.append("")
    lines.append("| 호스트 | 서비스 | 스킵 사유 | 카탈로그 URL | 가이드 |")
    lines.append("|---|---|---|---:|---:|")
    for e in report["blocked_skipped"]:
        lines.append(
            f"| `{e['host']}` | {e.get('service') or '-'} | {e.get('reason')} | "
            f"{e['catalog_url_count']} | {e['guide_count']} |"
        )
    if not report["blocked_skipped"]:
        lines.append("| - | - | - | 0 | 0 |")
    lines.append("")

    # 카탈로그 이상치
    anomalies = report["catalog_anomalies"]
    lines.append(f"### ⚠️ 카탈로그 이상치 ({len(anomalies)})")
    lines.append("")
    if anomalies:
        breakdown = s.get("catalog_anomaly_breakdown") or {}
        lines.append("유형별: " + " · ".join(f"`{k}` {v}" for k, v in breakdown.items()))
        lines.append("")
        for a in anomalies[:40]:
            loc = f"`{a.get('guide_id')}`"
            if a.get("product_anchor"):
                loc += f" › `{a['product_anchor']}`"
            lines.append(f"- [{a['severity']}] `{a['type']}` {loc} — {a['message']}")
        if len(anomalies) > 40:
            lines.append(f"- … 외 {len(anomalies) - 40}건 (전체는 `feeds/auto_check_report.json`)")
    else:
        lines.append("- 없음")
    lines.append("")

    # 가격 변동
    lines.append(f"### 💰 가격 변동 ({len(report['price_changes'])})")
    lines.append("")
    if report["price_changes"]:
        for c in report["price_changes"]:
            lines.append(f"- {c['url']} · 가이드 {_fmt_guides(c.get('guides'))}")
            if c.get("added"):
                lines.append("  - 새 값: " + ", ".join(f"${a['value']}×{a['count']}" for a in c["added"]))
            if c.get("removed"):
                lines.append("  - 사라진 값: " + ", ".join(f"${r['value']}×{r['count']}" for r in c["removed"]))
            if c.get("count_changed"):
                lines.append(
                    "  - 빈도 변화: "
                    + ", ".join(f"${x['value']} {x['before']}→{x['after']}" for x in c["count_changed"])
                )
    else:
        lines.append("- 없음")
    lines.append("")

    # 가격 스냅샷 요약
    lines.append("### ℹ️ 가격 스냅샷")
    lines.append("")
    lines.append(
        f"- 달러 수치 포착: {s['price_snapshots_captured']}페이지 / 가격 페이지 {s['price_pages_detected']}곳"
    )
    if report.get("price_snapshot_skipped"):
        reasons = collections.Counter(x["reason"] for x in report["price_snapshot_skipped"])
        lines.append("- 스냅샷 스킵: " + " · ".join(f"`{k}` {v}" for k, v in reasons.items()))
        for x in report["price_snapshot_skipped"]:
            lines.append(f"  - `{x['reason']}` {x['url']}")
    lines.append("")
    if report.get("redirect_notes"):
        cross = [r for r in report["redirect_notes"] if r.get("needs_attention")]
        lines.append(f"### 🔀 리다이렉트 메모 ({len(report['redirect_notes'])}건 · ⚠️ 타 도메인 이동 주의 {len(cross)}건)")
        lines.append("")
        for r in report["redirect_notes"]:
            line = f"- {r['url']} → {r['final_url']} (`{r.get('http_status')}`)"
            if r.get("needs_attention"):
                line += (
                    f" — ⚠️ **타 도메인 이동 주의**: `{r.get('from_domain')}` → `{r.get('to_domain')}`"
                    f" (브랜드 공식 변경인지 확인 · 링크는 삭제하지 않음)"
                )
            lines.append(line)
        lines.append("")
    if report.get("price_history"):
        lines.extend(price_history.render_step_summary_section(report["price_history"]))
    lines.append(
        "> 이 스크립트는 가이드 HTML·`catalog.json` 을 수정하지 않았습니다. "
        "다음 **08:00 KST 정기 배포**에서 `feeds/auto_check_report.json` 을 읽어 "
        "작은 변동·확정 404는 반영하고, 큰 변동·품절·단종은 확인 후 처리합니다."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 메인
# ---------------------------------------------------------------------------


def _stage_for_actions(paths: list[Path]) -> None:
    """GitHub Actions 에서만: 커밋 단계가 이 파일들도 함께 커밋하도록 git add 합니다.

    .github/workflows/daily-auto-check.yml 의 `git add` 목록은 GitHub App 에 workflows 권한이 없어
    직접 고칠 수 없기 때문에, Actions 실행 중일 때 스크립트가 스스로 스테이징합니다.
    (워크플로에 목록이 추가되면 이 스테이징은 같은 파일을 다시 add 하는 무해한 동작이 됩니다.)
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        rel = [str(p.relative_to(ROOT)) for p in paths]
        res = subprocess.run(["git", "add", "--"] + rel, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        if res.returncode == 0:
            print(f"INFO: GitHub Actions 커밋용으로 스테이징: {', '.join(rel)}")
        else:
            print(f"WARN: git add 실패({res.stderr.strip()[:200]}) — 워크플로 커밋 단계가 이 파일들을 놓칠 수 있습니다.", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: git add 예외({exc}) — 워크플로 커밋 단계가 이 파일들을 놓칠 수 있습니다.", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A2A Labs GEO 비교 가이드 — 07:00 KST 일일 자동 체크(1단계)")
    parser.add_argument("--trigger", default=os.environ.get("AUTO_CHECK_TRIGGER") or "local",
                        help="실행 트리거 라벨 (예: schedule, workflow_dispatch, local)")
    parser.add_argument("--no-network", action="store_true",
                        help="외부 HTTP 요청 없이 catalog.json 정합성 스캔만 수행 (상태 파일은 갱신하지 않음)")
    parser.add_argument("--dry-run", action="store_true",
                        help="파일을 쓰지 않고 요약만 출력")
    parser.add_argument("--quiet", action="store_true", help="URL 별 진행 로그를 출력하지 않음")
    parser.add_argument("--no-coupang", action="store_true",
                        help="쿠팡 파트너스 API 가격 확인을 건너뜀(가격 이력은 경과 기간만 반영)")
    parser.add_argument("--coupang-max", type=int, default=None,
                        help="쿠팡 API 가격 확인을 이 횟수까지만 수행(시험용)")
    parser.add_argument("--reuse-link-state", action="store_true",
                        help="링크 점검을 건너뛰고 직전 auto_check_state.json 의 링크 결과를 재사용(가격 이력·쿠팡 확인만 다시 돌릴 때)")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    moment = now_kst()
    now_s = iso_kst(moment)
    utc_s = iso_utc(moment)

    if not CATALOG_PATH.exists():
        print(f"ERROR: {CATALOG_PATH} 가 없습니다.", file=sys.stderr)
        return 1
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    review_queue: dict = {}
    if REVIEW_QUEUE_PATH.exists():
        try:
            review_queue = json.loads(REVIEW_QUEUE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"WARN: review_queue.json 파싱 실패({exc}) — 기본값 사용.", file=sys.stderr)
    prev_state = load_state(STATE_PATH)

    refs = collect_catalog_urls(catalog)
    targets, blocked_skipped, internal_list = partition_urls(refs)
    targets_by_url = {t["key"]: t for t in targets}

    anomalies = scan_catalog(catalog, review_queue, moment)

    broken_links: list[dict] = []
    blocked_links: list[dict] = []
    redirect_notes: list[dict] = []
    price_snapshot_skipped: list[dict] = []
    captured: dict[str, collections.Counter] = {}
    links_state: dict[str, dict] = {}
    prev_links = prev_state.get("links") if isinstance(prev_state.get("links"), dict) else {}

    n_ok = 0
    n_pricing_pages = sum(1 for t in targets if is_pricing_page(t["url"]))

    reuse_link_state = bool(args.reuse_link_state and not args.no_network and prev_links)

    if args.no_network:
        print("INFO: --no-network — 외부 HTTP 점검과 가격 스냅샷은 건너뜁니다.")
        for t in targets:
            if is_pricing_page(t["url"]):
                price_snapshot_skipped.append({"url": t["url"], "reason": "no_network_mode", "http_status": None})
    else:
        results: list[dict | None] = [None] * len(targets)
        if reuse_link_state:
            # 링크 점검을 건너뛰고 직전 상태(auto_check_state.json 의 links)를 그대로 재사용합니다.
            # 점검 시각(checked_at_kst)도 직전 상태의 값을 그대로 유지합니다.
            print("INFO: --reuse-link-state — 링크 점검을 건너뛰고 직전 auto_check_state.json 의 링크 결과를 재사용합니다.")
            for i, t in enumerate(targets):
                e = prev_links.get(t["key"]) if isinstance(prev_links.get(t["key"]), dict) else None
                if e:
                    results[i] = {
                        "status": e.get("http_status"), "final_url": e.get("final_url") or t["url"],
                        "error": (e.get("error") or e.get("reason") if e.get("bucket") in ("broken", "blocked") else None),
                        "attempts": 0, "elapsed_s": 0.0, "truncated": False, "html": None,
                    }
                else:
                    results[i] = {
                        "status": 200, "final_url": t["url"], "error": None,
                        "attempts": 0, "elapsed_s": 0.0, "truncated": False, "html": None,
                        "reused_missing": True,
                    }
        else:
            # 1) 호스트별 직렬 + 호스트 간 병렬로 모든 대상 URL 을 먼저 점검한다.
            workers = max(1, min(MAX_WORKERS, len(targets)))
            print(f"INFO: URL {len(targets)}개 병렬 점검 시작 (workers={workers}, host별 직렬·간격 {POLITE_DELAY_S}s)", flush=True)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="autocheck") as pool:
                future_to_idx = {pool.submit(probe_target, t): i for i, t in enumerate(targets)}
                for fut in as_completed(future_to_idx):
                    results[future_to_idx[fut]] = fut.result()

        # 2) 결과 리포트는 대상 순서 그대로 결정적으로 만든다.
        for idx, t in enumerate(targets):
            url = t["url"]
            key = t["key"]
            pricing = is_pricing_page(url)
            res = results[idx] or {
                "status": None, "final_url": url, "error": "probe_result_missing",
                "attempts": 0, "elapsed_s": 0.0, "truncated": False, "html": None,
            }
            bucket, reason = classify_probe(res)
            status = res.get("status")
            final_url = res.get("final_url") or url
            prev_entry = prev_links.get(key) if isinstance(prev_links.get(key), dict) else None
            prev_bucket = prev_entry.get("bucket") if prev_entry else None

            if not args.quiet:
                flag = f" -> {final_url}" if final_url != url else ""
                print(f"[{status if status is not None else 'ERR'}] {url}{flag} ({res.get('elapsed_s')}s, {bucket})", flush=True)

            links_state[key] = {
                "url": url,
                "bucket": bucket,
                "reason": reason,
                "http_status": status,
                "error": res.get("error"),
                "final_url": final_url,
                # 재사용 모드에서는 직전 상태의 점검 시각을 그대로 유지합니다(오늘 점검한 것처럼 보이지 않게).
                "checked_at_kst": ((prev_entry or {}).get("checked_at_kst") if reuse_link_state else None) or now_s,
            }

            base = {
                "url": url,
                "final_url": final_url,
                "http_status": status,
                "reason": reason,
                "guides": sorted(t["guides"]),
                "providers": sorted(t["providers"]),
                "kinds": sorted(t["kinds"]),
                "elapsed_s": res.get("elapsed_s"),
                "attempts": res.get("attempts"),
            }

            if bucket == "ok":
                n_ok += 1
                if canonical_for_redirect(final_url) != canonical_for_redirect(url):
                    from_domain = registrable_domain(host_of(url))
                    to_domain = registrable_domain(host_of(final_url))
                    cross_domain = bool(from_domain and to_domain and from_domain != to_domain)
                    redirect_notes.append({
                        "url": url,
                        "final_url": final_url,
                        "http_status": status,
                        "guides": sorted(t["guides"]),
                        "from_domain": from_domain,
                        "to_domain": to_domain,
                        # 등록 도메인이 다른 브랜드로 넘어간 리다이렉트 = 주의 대상(삭제하지 말고 확인만)
                        "needs_attention": cross_domain,
                    })
                if pricing and not reuse_link_state:
                    counter = extract_usd_values(res.get("html"))
                    if counter:
                        captured[url] = counter
                    else:
                        price_snapshot_skipped.append({
                            "url": url, "reason": "no_usd_values", "http_status": status,
                        })
            elif bucket == "broken":
                base["error"] = res.get("error")
                base["status"] = "broken"
                base["newly_broken"] = bool(prev_bucket == "ok")
                base["previous_status"] = (prev_entry or {}).get("http_status")
                broken_links.append(base)
                if pricing:
                    price_snapshot_skipped.append({
                        "url": url, "reason": f"http_{status}" if status is not None else "connection_error",
                        "http_status": status,
                    })
            else:  # blocked (400/401/403/429/451 · 타임아웃 · 연결 실패 · 5xx)
                base["status"] = "blocked"
                base["error"] = res.get("error")
                base["previous_status"] = (prev_entry or {}).get("http_status")
                blocked_links.append(base)
                if pricing:
                    price_snapshot_skipped.append({
                        "url": url, "reason": f"blocked_{reason}", "http_status": status,
                    })

    recovered_links: list[dict] = []
    for key, entry in links_state.items():
        prev_entry = prev_links.get(key)
        if isinstance(prev_entry, dict) and prev_entry.get("bucket") == "broken" and entry["bucket"] == "ok":
            ref = refs.get(key) or {}
            recovered_links.append({
                "url": (ref.get("url") or key),
                "previous_status": prev_entry.get("http_status"),
                "http_status": entry.get("http_status"),
                "guides": sorted(ref.get("guides") or []),
            })

    price_changes, price_snapshot_pages, baseline_count = compare_price_snapshots(
        captured, prev_state, moment, targets_by_url
    )

    # ---- 가격 이력·검증 상태 (2027-01-01) ----
    # feeds/price_history.json · feeds/price_status.json 을 갱신합니다(변동분만 기록·90일 롤링·월별 압축).
    # 가이드 HTML·catalog.json 가격은 수정하지 않으며, 쿠팡 API 로 실제 확인된 오퍼만 Verified/Updated 가 됩니다.
    price_history_result = None
    if args.no_network:
        print("INFO: --no-network — 가격 이력·검증 상태 파일(price_history.json·price_status.json)은 갱신하지 않습니다.")
    else:
        try:
            price_history_result = price_history.update(
                catalog, moment, links_state=links_state, normalize_url=normalize_url,
                coupang=not args.no_coupang, coupang_max=args.coupang_max,
                write=not args.dry_run, log=lambda m: print(m, flush=True),
            )
        except Exception as exc:  # noqa: BLE001 - 이력 갱신 실패가 자동 체크 전체를 깨지 않게
            print(f"WARN: 가격 이력·검증 상태 갱신 실패({type(exc).__name__}: {exc}) — 기존 파일 유지.", file=sys.stderr)
            price_history_result = None

    # ---- 요약 ----
    anomaly_breakdown = collections.Counter(a["type"] for a in anomalies)
    anomaly_breakdown_sorted = dict(sorted(anomaly_breakdown.items(), key=lambda kv: (-kv[1], kv[0])))
    n_error = sum(1 for a in anomalies if a["severity"] == "error")
    n_warn = sum(1 for a in anomalies if a["severity"] == "warn")
    blocked_skipped_urls = sum(e["catalog_url_count"] for e in blocked_skipped)
    internal_urls = sum(e["catalog_url_count"] for e in internal_list)
    products_total = sum(len(i.get("products") or []) for i in catalog.get("items") or [])

    redirect_needs_attention = sum(1 for r in redirect_notes if r.get("needs_attention"))
    needs_attention = bool(
        broken_links or n_error or n_warn or price_changes or blocked_links
    )
    # blocked_links(403)는 봇 차단 추정이라 '이상 신호' 로 세지 않되 참고용으로 남긴다.
    needs_attention = bool(
        broken_links or n_error or n_warn or price_changes or redirect_needs_attention
    )

    summary = {
        "guides": len(catalog.get("items") or []),
        "products": products_total,
        "links_targeted": len(targets),
        "links_ok": n_ok,
        "links_redirected": len(redirect_notes),
        "redirect_needs_attention": redirect_needs_attention,
        "broken_links": len(broken_links),
        "newly_broken_links": sum(1 for b in broken_links if b.get("newly_broken")),
        "recovered_links": len(recovered_links),
        "blocked_links": len(blocked_links),
        "blocked_skipped_hosts": len(blocked_skipped),
        "blocked_skipped_catalog_urls": blocked_skipped_urls,
        "internal_urls_skipped": internal_urls,
        "catalog_anomalies": len(anomalies),
        "catalog_anomalies_error": n_error,
        "catalog_anomalies_warn": n_warn,
        "catalog_anomaly_breakdown": anomaly_breakdown_sorted,
        "price_pages_detected": n_pricing_pages,
        "price_snapshots_captured": len(captured),
        "price_snapshots_skipped": len(price_snapshot_skipped),
        "price_snapshot_changes": len(price_changes),
        "price_baseline_created": baseline_count,
        "needs_attention": needs_attention,
        "mode": "no_network" if args.no_network else "full",
        "price_history": (price_history_result or {}).get("summary"),
    }

    report = {
        "schema_version": SCHEMA_VERSION,
        "name": "A2A Labs 비교 가이드 — 07:00 KST 일일 자동 체크 (1단계 · 읽기 전용)",
        "checked_at_kst": now_s,
        "checked_at_utc": utc_s,
        "trigger": args.trigger,
        "link_probe_mode": "reused_previous_state" if reuse_link_state else ("no_network" if args.no_network else "live"),
        "workflow_run_url": os.environ.get("AUTO_CHECK_RUN_URL") or None,
        "catalog_updated_at": catalog.get("updated_at"),
        "catalog_count": catalog.get("count"),
        "summary": summary,
        "broken_links": broken_links,
        "recovered_links": recovered_links,
        "blocked_links": blocked_links,
        "redirect_notes": redirect_notes,
        "blocked_skipped": blocked_skipped,
        "internal_skipped": internal_list,
        "catalog_anomalies": anomalies,
        "price_changes": price_changes,
        "price_history": (price_history_result or {}).get("summary"),
        "price_snapshot_pages": price_snapshot_pages,
        "price_snapshot_skipped": price_snapshot_skipped,
        "notes": [
            "읽기 전용: 이 스크립트는 가이드 HTML·feeds/catalog.json·feeds/review_queue.json 을 수정하지 않습니다.",
            "실제 수정은 08:00 KST 정기 배포에서 이 리포트(feeds/auto_check_report.json)를 확인한 뒤 반영합니다.",
            "쿠팡·클룩·트립닷컴·마이리얼트립·네이버 쇼핑커넥트 등 봇 차단 몰은 blocked_skipped 로만 기록하고 요청하지 않습니다.",
            "broken 은 HTTP 404·410(페이지 없음)만 셉니다. 400·403·429 등 봇 차단·요청 거부, 타임아웃·연결 실패, 5xx 서버 오류는 blocked 로 분리하며 각 항목에 판정 URL·HTTP 상태·사유(error)를 기록합니다.",
            "가격 이력·검증 상태(feeds/price_history.json·feeds/price_status.json)는 변동분만 기록하고 최근 90일 상세 이력 + 월별 최저·평균·최고로 압축합니다. 쿠팡 파트너스 API 로 실제 확인된 오퍼만 Verified/Updated 이며, 다른 플랫폼은 Verified 가 아닌 Unconfirmed/Stale/Unavailable 로만 표기합니다.",
        ],
    }

    # ---- 상태 파일 (직전 스냅샷 유지 + 이번 스냅샷 갱신) ----
    new_state: dict | None = None
    if not args.no_network:
        prev_snaps = prev_state.get("price_snapshots") if isinstance(prev_state.get("price_snapshots"), dict) else {}
        merged_snaps: dict[str, dict] = {}
        for url, snap in prev_snaps.items():
            if isinstance(snap, dict):
                merged_snaps[url] = snap
        for url, counter in captured.items():
            ref = targets_by_url.get(url) or {}
            merged_snaps[url] = {
                "captured_at_kst": now_s,
                "providers": sorted(ref.get("providers") or []),
                "guides": sorted(ref.get("guides") or []),
                "values": {v: int(counter[v]) for v in sorted(counter, key=snapshot_sort_key)},
                "total_tokens": int(sum(counter.values())),
            }
        try:
            prev_runs = int(prev_state.get("runs_recorded") or 0)
        except (TypeError, ValueError):
            prev_runs = 0
        new_state = {
            "schema_version": SCHEMA_VERSION,
            "last_run_at_kst": now_s,
            "last_run_at_utc": utc_s,
            "trigger": args.trigger,
            "workflow_run_url": report["workflow_run_url"],
            "runs_recorded": prev_runs + 1,
            "price_snapshots": merged_snaps,
            "links": links_state,
            "last_summary": summary,
        }

    summary_md = render_step_summary(report)

    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(summary_md)
        return 0

    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if new_state is not None:
        STATE_PATH.write_text(json.dumps(new_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if new_state is not None and price_history_result is not None:
        # 07:00 GitHub Actions 커밋 단계(git add 는 리포트·상태 2개만)가 이 파일들도 함께 커밋하도록 스테이징합니다.
        _stage_for_actions([price_history.HISTORY_PATH, price_history.STATUS_PATH])

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fp:
                fp.write(summary_md)
        except OSError as exc:
            print(f"WARN: GITHUB_STEP_SUMMARY 기록 실패: {exc}", file=sys.stderr)

    print(summary_md)
    print(
        f"\n완료: report={REPORT_PATH.relative_to(ROOT)} state="
        f"{STATE_PATH.relative_to(ROOT) if new_state is not None else '(미갱신)'}"
    )
    # 이상치·깨진 링크가 있어도 exit 0 — 리포트로 남기고 요약에만 표시한다.
    return 0


if __name__ == "__main__":
    sys.exit(main())
