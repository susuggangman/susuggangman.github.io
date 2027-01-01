#!/usr/bin/env python3
"""비교 가이드(feeds/catalog.json)·sitemap.xml·openapi.json 동기화 스크립트.

저장소 루트의 모든 비교 페이지(*.html, index.html 제외)를 읽어
각 페이지의 실제 조사 기준일·제품/옵션명·가격·핵심 특징·제휴 URL을
feeds/catalog.json 으로 정리하고, 같은 내용을 기준으로
sitemap.xml(신뢰 페이지 4종 포함·실제 lastmod)과 openapi.json의
페이지 수·제품 수·예시 응답을 다시 맞춥니다. Python 표준 라이브러리만 사용합니다.

사용법:
    python3 scripts/build_catalog.py

새 비교 페이지를 배포한 뒤 이 스크립트를 한 번 실행하면
feeds/catalog.json·sitemap.xml·openapi.json 이 최신 페이지 기준으로 다시 만들어집니다.
(예: 매일 GEO 루틴의 배포 마무리 단계에서 실행)
"""

from __future__ import annotations

import html as html_lib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "feeds" / "catalog.json"
SITEMAP_PATH = ROOT / "sitemap.xml"
OPENAPI_PATH = ROOT / "openapi.json"
# 신선도(freshness) — 선택 입력 파일과 출력 큐
LINK_STATUS_PATH = ROOT / "feeds" / "link_status.json"            # 자동 링크 체크 결과 캐시(선택)
AUTO_CHECK_STATE_PATH = ROOT / "feeds" / "auto_check_state.json"   # 07:00 KST 자동 링크 체크 URL별 결과(선택)
AUTO_CHECK_REPORT_PATH = ROOT / "feeds" / "auto_check_report.json"  # 같은 점검의 요약 리포트(선택)
FRESHNESS_OVERRIDES_PATH = ROOT / "feeds" / "freshness_overrides.json"  # 수동 등급 오버라이드(선택)
GSC_SIGNALS_PATH = ROOT / "feeds" / "gsc_signals.json"            # GSC 노출/클릭 신호(선택)
REVIEW_QUEUE_PATH = ROOT / "feeds" / "review_queue.json"

# 비교 페이지가 아닌 일반 HTML 페이지(사이트맵에 함께 수록)
SITEMAP_EXTRA_PAGES = [
    ("about.html", "monthly", "0.6"),
    ("methodology.html", "monthly", "0.6"),
    ("terms.html", "yearly", "0.3"),
    ("media-kit.html", "monthly", "0.6"),
]

SITE_NAME = "A2A Labs 비교 가이드"
SITE_URL = "https://a2alabs.dev/"
SCHEMA_VERSION = "1.0"
HUB_DIR = ROOT / "category"
TRAVELPAYOUTS_SCRIPT = (
    "  <!-- Travelpayouts Drive (사이트 소유 확인) -->\n"
    "  <script nowprocket data-noptimize=\"1\" data-cfasync=\"false\" data-wpfc-render=\"false\" "
    "seraph-accel-crit=\"1\" data-no-defer=\"1\" data-cmp-ab=\"2\"> (function () { var script = "
    "document.createElement(\"script\"); script.async = 1; script.setAttribute(\"data-cmp-ab\",\"2\"); "
    "script.src = 'https://emrld.ltd/NjIzOTU3.js?t=623957'; document.head.appendChild(script); })(); </script>"
)

# 영문(/en/) 페이지용 Travelpayouts Drive 스크립트 (영문 가이드 2건·en/index.html 과 문자 단위 동일)
EN_DRIVE_SCRIPT = (
    "  <!-- Travelpayouts Drive (site ownership verification) -->\n"
    "  <script nowprocket data-noptimize=\"1\" data-cfasync=\"false\" data-wpfc-render=\"false\" "
    "seraph-accel-crit=\"1\" data-no-defer=\"1\" data-cmp-ab=\"2\"> (function () { var script = "
    "document.createElement(\"script\"); script.async = 1; script.setAttribute(\"data-cmp-ab\",\"2\"); "
    "script.src = 'https://emrld.ltd/NjIzOTU3.js?t=623957'; document.head.appendChild(script); })(); </script>"
)

LLMS_PATH = ROOT / "llms.txt"
EN_GUIDES_HEADING = "## English Guides"

# MCP Registry 공개 버전 동기화 — 공식 레지스트리에 **실제 게시되어 라이브로 조회되는** 버전
# (mcp-worker/registry_live.json 의 published_version)을 기준으로 llms.txt·about.html·media-kit.html 의
# `bigyo-guide-mcp@X.Y.Z` 표기를 맞춥니다. mcp-worker/server.json 은 다음 게시용 버전이라
# 게시가 성공하기 전에는 이 표기에 쓰지 않습니다(라이브보다 앞선 버전을 표기하지 않음).
MCP_SERVER_JSON_PATH = ROOT / "mcp-worker" / "server.json"
MCP_REGISTRY_LIVE_PATH = ROOT / "mcp-worker" / "registry_live.json"
MCP_REGISTRY_VERSION_FILES = [LLMS_PATH, ROOT / "about.html", ROOT / "media-kit.html"]
MCP_REGISTRY_REF_RE = re.compile(r"(bigyo-guide-mcp@)\d+\.\d+\.\d+")

# Cloudflare Web Analytics (a2alabs.dev, 쿠키 없음) JS 비콘 — scripts/inject_cf_analytics.py 와 동일 토큰.
# 카테고리 허브·영문 홈은 이 스크립트가 다시 생성하므로 템플릿에도 함께 넣습니다.
CF_ANALYTICS_SNIPPET = (
    "  <!-- Cloudflare Web Analytics (무료·쿠키 없는 방문 분석) -->\n"
    "  <script type='module' src='https://static.cloudflareinsights.com/beacon.min.js' "
    "data-cf-beacon='{\"token\": \"9c15e9e9c57b41a5bd6b534f110a11f4\"}'></script>\n"
)

# Google Analytics 4 (a2alabs.dev) gtag.js — scripts/inject_ga4.py 와 같은 측정 ID.
# 카테고리 허브·영문 홈은 이 스크립트가 다시 생성하므로 템플릿에도 함께 넣습니다.
GA4_SNIPPET = (
    "  <!-- Google tag (gtag.js) — Google Analytics 4 (a2alabs.dev) -->\n"
    "  <script async src=\"https://www.googletagmanager.com/gtag/js?id=G-CMKTTQT491\"></script>\n"
    "  <script>\n"
    "    window.dataLayer = window.dataLayer || [];\n"
    "    function gtag(){dataLayer.push(arguments);}\n"
    "    gtag('js', new Date());\n"
    "    gtag('config', 'G-CMKTTQT491');\n"
    "  </script>\n"
)

# ---------------------------------------------------------------------------
# 신선도(freshness) 필드 6종 — 1만 개 규모 대비 자동 계산 규칙
#   catalog.json 각 items[] 에 다음 6개 필드를 자동 부여합니다(HTML·제휴 링크·가격·소유확인 메타는 건드리지 않음).
#     1. last_checked_at  : 가이드에서 확인된 최신 날짜. price_basis.checked_at → updated_at → dateModified
#     2. price_checked_at : 가격 확인일. price_basis.checked_at → 본문 <time datetime> → updated_at, 확인 불가면 null
#                           (임의 추정 금지 — 페이지에 적힌 값만 사용)
#     3. link_status      : feeds/link_status.json 캐시(있으면 최우선) → 없으면 07:00 KST 자동 점검
#                            (feeds/auto_check_state.json + auto_check_report.json)의 URL별 HTTP 결과를 요약:
#                            ok(점검한 링크 모두 2xx 정상) / redirect(2xx 리다이렉트 있음) / blocked(401·403·429·451) /
#                            broken(404·410·5xx·연결 오류) / unchecked(실제 점검한 링크 없음 — 차단 몰 스킵 호스트·미점검).
#                            차단 몰(tp.media·클룩·트립닷컴·마이리얼트립·쿠팡·네이버·KKday 등)은 요청하지 않으므로
#                            blocked 가 아니라 unchecked 로 두고, 가이드별 점검 건수는 link_status_counts 에 함께 남깁니다.
#                           형식 {"links": {"<guide_id> 또는 <url>": "ok" | "broken" | {"status": "..."}}}
#     4. freshness_tier   : 아래 등급 분류 규칙으로 자동 분류
#     5. next_review_at   : last_checked_at 날짜 + 등급별 재점검 주기(ISO 날짜 YYYY-MM-DD)
#     6. freshness_status : 오늘(KST) 기준 next_review_at 경과 여부
#
# 등급 분류 규칙 (freshness_tier)
#   "S" : 확장 포인트 — 아래 선택 파일이 있을 때만 승격(현재 파일 없음 → 0건)
#         · feeds/freshness_overrides.json  {"<guide_id>": {"tier": "S", "reason": "..."}}
#           (또는 {"overrides": {"<guide_id>": {"tier": "A"}}} — 수동 지정은 S/A/B/C 모두 가능)
#         · feeds/gsc_signals.json  {"signals": {"<guide_id> 또는 <url>": {"impressions": N, "clicks": N}}}
#           노출 >= FRESHNESS_GSC_MIN_IMPRESSIONS 또는 클릭 >= FRESHNESS_GSC_MIN_CLICKS 이면 S 로 승격
#   "A" : 현재 영문(/en/, locale "en") 가이드 및 시즌성 높은 여행·티켓·호텔·AI 툴
#         (카테고리 여행·티켓·투어 / 여행·호텔·숙소 / AI·SaaS 툴 / Travel & Tickets)
#   "B" : 일반 가전·생활용품 (카테고리 생활·가전)
#   "C" : 기타 / 보존용 (위에 해당하지 않는 가이드)
#
# 재점검 주기 (next_review_at = last_checked_at 의 날짜 + 등급별 일수)
#   S 7일 · A 14일 · B 30일 · C 60일
#
# freshness_status (오늘 KST 날짜 - next_review_at)
#   "fresh"   : 아직 기한 전 (경과 < 0)
#   "due"     : 기한 당일 ~ 6일 경과 (0 <= 경과 < 7)
#   "overdue" : 7일 이상 경과 (경과 >= 7)
#   "expired" : SEASON_SCHEDULE 에 등록된 시즌성 가이드의 시즌 종료일이 지남(시즌 종료 표기 — 예: lotteworld-everland-christmas)
#   "unknown" : last_checked_at 을 확인할 수 없어 기한을 계산하지 못한 경우(현재 0건)
#
# 시즌 종료 추적(선택) — SEASON_SCHEDULE(가이드 id별)에 종료일을 등록하면 season_ends_at·season_status
#   ("expired" / "active")·season_note 필드를 덧붙입니다. 시즌이 끝난 가이드는 freshness_status="expired" 로 둡니다.
#
# 점검 큐: overdue → due → fresh 순, 같은 무리 안에서는 가장 오래된 last_checked_at 순 상위 5개를
#   catalog.json 최상단 review_queue_top5 와 feeds/review_queue.json 에 함께 출력합니다.
#
# 프로모션 만료 추적(선택) — PROMO_SCHEDULE(가이드 id별)에 만료일을 등록하면 아래 필드를 덧붙입니다
# (기존 키는 그대로 두는 가산적 변경).
#   · promo_expires_at      : 프로모션 만료일 ISO 날짜 YYYY-MM-DD (미등록이면 null)
#   · promo_note            : 코드·혜택·근거 문구 (미등록이면 null)
#   · effective_review_at   : next_review_at 과 promo_expires_at 중 이른 날짜
#   · review_reason         : "promo_expiry"(만료 D-14 이내·이미 만료·또는 next_review_at 보다 이름)
#                             / "scheduled_refresh"(일반 주기) / null(확인일 미확인)
#   review_reason 이 "promo_expiry" 인 항목은 점검 큐 맨 앞에 배치하고, review_queue.json 의
#   promo_watch 에 만료일 순으로 따로 모읍니다.
# ---------------------------------------------------------------------------
FRESHNESS_TIER_INTERVALS_DAYS = {"S": 7, "A": 14, "B": 30, "C": 60}
FRESHNESS_TIER_ORDER = ("S", "A", "B", "C")
FRESHNESS_TIER_A_CATEGORIES = {"여행·티켓·투어", "여행·호텔·숙소", "AI·SaaS 툴", "Travel & Tickets"}
FRESHNESS_TIER_B_CATEGORIES = {"생활·가전"}
FRESHNESS_OVERDUE_DAYS = 7
FRESHNESS_LINK_DEFAULT = "unknown"
FRESHNESS_GSC_MIN_IMPRESSIONS = 100
FRESHNESS_GSC_MIN_CLICKS = 1
REVIEW_QUEUE_SIZE = 5

# 프로모션 만료 알림 기준(D-14)과 가이드별 프로모션 메타(선택 입력).
#   promo_expires_at 은 페이지에 적힌 명시적 날짜, 또는 페이지가 밝힌 잔여 시간과
#   확인 시각으로 계산한 날짜이며 계산 근거는 promo_note 에 남깁니다.
PROMO_EXPIRY_NOTICE_DAYS = 14
PROMO_SCHEDULE = {
    "en-vietnam-esim-7-days": {
        "promo_expires_at": "2027-01-05",
        "promo_note": (
            "Ubigi 15%-off code SNOWY for one-off plans — page states “offer clock about 9 days 9 hours left” "
            "on 2026-12-26 (checked 23:00 KST); derived expiry ≈ 2027-01-05 08:00 KST "
            "(the page shows no calendar date)"
        ),
    },
    "en-thailand-esim-7-days": {
        "promo_expires_at": "2027-01-05",
        "promo_note": (
            "Ubigi 15%-off code SNOWY for one-off plans — page states “offer clock about 8 days 19 hours left” "
            "on 2026-12-27 (checked 12:20 KST); derived expiry ≈ 2027-01-05 07:20 KST "
            "(the page shows no calendar date)"
        ),
    },
}

# 시즌 종료 추적(선택) — 시즌성 가이드의 종료일을 등록하면 catalog.json 각 items[] 에 아래 필드를 덧붙입니다(가산적 변경).
#   · season_ends_at : 시즌 종료일 ISO 날짜 YYYY-MM-DD (미등록이면 null)
#   · season_status  : 오늘(KST) 기준 "expired"(종료일 경과) / "active"(진행 중) / null(미등록)
#   · season_note    : 종료 안내 근거 (미등록이면 null)
#   season_status == "expired" 이면 freshness_status 를 "expired" 로 두고(시즌 종료를 사실대로 표기),
#   점검 큐(review_queue.json) 맨 앞 무리에 넣습니다.
SEASON_SCHEDULE = {
    "lotteworld-everland-christmas": {
        "season_ends_at": "2026-12-25",
        "season_note": (
            "2026 크리스마스 시즌(2026-12-25) 경과 — 페이지 상단에 시즌 종료 안내를 표기함. "
            "조사 기준일 2026-12-20, 페이지 본문의 가격·일정은 시즌 종료 후 달라질 수 있음."
        ),
    },
}

# ---------------------------------------------------------------------------
# 만료 가이드 활성 피드 제외 (2026-12-31)
#   가이드 HTML 에 `data-season-status="expired"` 안내 배너가 붙은 페이지는
#     · HTML 파일과 배너를 그대로 두고(기존 유입·예약 확인자가 열람할 수 있음)
#     · 활성 피드(feeds/catalog.json·catalog-ko/en.json·cat-*.json·feeds/parts/*)와
#       사이트 규모 수치(llms.txt·홈·about·media-kit·feeds/index.html·openapi)에서 뺍니다.
#   제외 사실은 feeds/index.json 의 excluded_expired[], feeds/index.html·llms.txt 에 기록합니다.
# ---------------------------------------------------------------------------
SEASON_EXPIRED_STATUS = "expired"

# ---------------------------------------------------------------------------
# 1MB 이하 자동 분할 (2026-12-31)
#   1,000,000바이트를 넘는 피드는 feeds/parts/<stem>-part-NN.json 조각으로 나눕니다.
#   조각 하나는 목표 850,000바이트(권장 ≤ 900KB), 절대 상한 1,000,000바이트.
#   원본 파일(catalog.json·catalog-ko/en.json·cat-*.json)은 하위 호환을 위해 그대로 유지합니다.
# ---------------------------------------------------------------------------
PART_SPLIT_THRESHOLD_BYTES = 1_000_000
PART_TARGET_BYTES = 850_000
PART_MAX_BYTES = 1_000_000
PART_HEADER_RESERVE_BYTES = 2_500
PARTS_DIR_NAME = "parts"
# 페이지별 JSON(2027-01-01) — 활성 가이드 1개씩 feeds/pages/{id}.json 으로 자동 생성합니다.
# 전체 피드(feeds/catalog.json)를 받지 않고 가이드 하나만 필요할 때 쓰는 경량 JSON이며,
# 각 파일은 1,000,000바이트 이하입니다. 시즌 종료(excluded_expired) 가이드는 생성하지 않습니다.
PAGES_DIR_NAME = "pages"
PAGES_MAX_BYTES = 1_000_000

CATEGORY_ORDER = ["생활·가전", "여행·티켓·투어", "여행·호텔·숙소", "AI·SaaS 툴"]
CATEGORY_DESCRIPTIONS = {
    "생활·가전": "쿠팡 판매 인기 생활·주방·계절 가전을 배송비 포함 실구매가·평점·리뷰 수로 비교",
    "여행·티켓·투어": "마이리얼트립·클룩·트립닷컴·KKday 4사 가격·후기·포함 조건으로 비교하는 입장권·패스·버스투어·온천",
    "여행·호텔·숙소": "마이리얼트립·클룩·트립닷컴·KKday 4사 1박 요금과 객실·조식·취소 조건을 비교하는 도시 호텔",
    "AI·SaaS 툴": "각 사 공식 요금제 페이지의 무료 한도·유료 요금제·기능을 비교하는 AI·업무 자동화 툴",
}

# 카테고리 허브(/category/*.html) — build_catalog.py 실행 시 자동 생성
CATEGORY_HUBS = [
    {
        "slug": "home-appliances",
        "category": "생활·가전",
        "title": "생활·가전 비교 가이드 허브",
        "definition": (
            "쿠팡에서 판매되는 생활·주방·계절 가전을 배송비 포함 실구매가·평점·리뷰 수·핵심 스펙으로 "
            "같은 기준에서 비교하는 가이드 모음입니다. 에어프라이어·전자레인지·무선청소기·로봇청소기·"
            "전기요·온풍기·미니 가습기·음식물처리기처럼 집에서 자주 찾는 품목을 다룹니다."
        ),
        "price_basis": (
            "쿠팡 배송비 포함 실구매가 기준. 쿠폰·와우회원가·카드 즉시할인·정가 대비 할인은 조건부 가격으로 "
            "별도 표기합니다. 평점·리뷰 수는 쿠팡 집계값이며 직접 사용 후기가 아닌 공개 자료 조사 결과입니다."
        ),
        "short": "쿠팡 실구매가 기준 생활·주방·계절 가전 비교",
    },
    {
        "slug": "travel-tickets",
        "category": "여행·티켓·투어",
        "title": "여행·티켓·투어 비교 가이드 허브",
        "definition": (
            "마이리얼트립·클룩·트립닷컴·KKday 4사의 입장권·패스·버스투어·온천·액티비티를 성인 1인 "
            "표시 최저가와 포함·불포함 조건, 운영시간, 취소 규정으로 비교하는 가이드 모음입니다. "
            "도쿄·오사카·방콕·싱가포르·타이베이·다낭 등 인기 여행지와 국내·일본 겨울 시즌 상품을 다룹니다."
        ),
        "price_basis": (
            "마이리얼트립·클룩·트립닷컴·KKday 상품 페이지의 표시 최저가(성인 1인 기준, 선택 날짜·권종·"
            "옵션에 따라 변동). 포함·불포함 조건과 취소 규정은 가이드별로 병기합니다."
        ),
        "short": "입장권·패스·버스투어·온천 4사 표시 최저가 비교",
    },
    {
        "slug": "hotels",
        "category": "여행·호텔·숙소",
        "title": "여행·호텔·숙소 비교 가이드 허브",
        "definition": (
            "마이리얼트립·클룩·트립닷컴·KKday 4사의 도시 호텔·리조트 1박 요금을 성인 2명·세금 포함 "
            "최저가와 객실·전망, 조식 포함 여부, 무료 취소 기한, 평점·후기 수로 비교하는 가이드 모음입니다. "
            "방콕·다낭·싱가포르 등 해외 도시와 서울·부산·제주·경주·여수 등 국내 숙소를 다룹니다."
        ),
        "price_basis": (
            "같은 4개사 1박 요금(성인 2명·세금 포함 등 조건 표기, 평일·주말 구분, 조식·무료 취소 조건 병기). "
            "가이드별 숙박 날짜와 조사 기준일은 각 페이지에 적힌 값을 따릅니다."
        ),
        "short": "도시 호텔·리조트 4사 1박 요금·객실·취소 조건 비교",
    },
    {
        "slug": "ai-tools",
        "category": "AI·SaaS 툴",
        "title": "AI·SaaS 툴 비교 가이드 허브",
        "definition": (
            "각 사 공식 요금제 페이지를 기준으로 무료 한도·유료 요금제·기능을 비교하는 AI·업무 자동화 툴 "
            "가이드 모음입니다. 쇼츠 자동 편집 툴과 업무 자동화 툴을 다룹니다."
        ),
        "price_basis": (
            "각 사 공식 요금제 페이지의 표시 요금(USD/월 등) 기준. 무료 한도·유료 요금제·기능은 공식 "
            "페이지 표기를 따르며, 환율·프로모션에 따라 달라질 수 있습니다."
        ),
        "short": "공식 요금제 기준 AI·업무 자동화 툴 비교",
    },
]

# ---------------------------------------------------------------------------
# 호텔 가이드 일괄 구조화 — 여행·호텔·숙소 18건 (12/26 경주 시범 e430dc4 확대)
#   price_basis·sources(가이드 단위)와 room_type(상품 단위)을 모든 호텔 가이드에 채웁니다.
#   값은 각 HTML 페이지에 실제로 적힌 내용만 옮겼고, 확인되지 않은 값은 null/생략/"unknown"입니다.
#   - 단일 숙박일 가이드: stay_date·check_out (2027-01-16~17, 1박)
#   - 평일·주말 가이드: stay_date·check_out = null, stay_dates = {weekday, weekend}
#     (체크아웃 날짜가 페이지에 명시된 가이드만 check_out_dates 도 함께 기록)
#   - 조식 미포함(룸 온리) 최저가임을 페이지가 명시한 가이드만 breakfast_included=false
# ---------------------------------------------------------------------------
HOTEL_SOURCE_PROVIDERS = ("마이리얼트립", "클룩", "트립닷컴", "KKday")
HOTEL_SOURCE_NOTE = "확인된 최저가·환불 조건 기준"
HOTEL_PRICE_BASIS = {
    'amsterdam-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'athens-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:15:00+09:00', 'checked_at_kst': '2027-01-01 03:15 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'bali-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:40:00+09:00', 'checked_at_kst': '2026-12-31 23:40 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'barcelona-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'bohol-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'budapest-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:55:00+09:00', 'checked_at_kst': '2027-01-01 00:55 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'chiangmai-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'dubai-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'florence-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T02:00:00+09:00', 'checked_at_kst': '2027-01-01 02:00 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'guam-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:15:00+09:00', 'checked_at_kst': '2027-01-01 00:15 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'hanoi-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'hcmc-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'istanbul-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:00:00+09:00', 'checked_at_kst': '2027-01-01 03:00 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'kaohsiung-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T02:45:00+09:00', 'checked_at_kst': '2027-01-01 02:45 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'kuala-lumpur-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:40:00+09:00', 'checked_at_kst': '2026-12-31 23:40 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'lisbon-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T01:15:00+09:00', 'checked_at_kst': '2027-01-01 01:15 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'london-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'macau-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'madrid-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T01:40:00+09:00', 'checked_at_kst': '2027-01-01 01:40 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'milan-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'munich-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T01:30:00+09:00', 'checked_at_kst': '2027-01-01 01:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'new-york-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:20:00+09:00', 'checked_at_kst': '2026-12-31 23:20 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'nice-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:50:00+09:00', 'checked_at_kst': '2027-01-01 03:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'okinawa-naha-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:40:00+09:00', 'checked_at_kst': '2027-01-01 03:40 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'paris-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'porto-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:45:00+09:00', 'checked_at_kst': '2027-01-01 03:45 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'prague-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'rome-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2026-12-31T23:00:00+09:00', 'checked_at_kst': '2026-12-31 23:00 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'sapporo-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T02:50:00+09:00', 'checked_at_kst': '2027-01-01 02:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'seville-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:50:00+09:00', 'checked_at_kst': '2027-01-01 03:50 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'venice-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T01:40:00+09:00', 'checked_at_kst': '2027-01-01 01:40 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'vienna-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T00:55:00+09:00', 'checked_at_kst': '2027-01-01 00:55 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    'zurich-hotels': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)', 'checked_at': '2027-01-01T03:00:00+09:00', 'checked_at_kst': '2027-01-01 03:00 KST', 'stay_date': '2027-01-16', 'check_out': '2027-01-17', 'nights': 1, 'guests': 'adult:2', 'tax_included': True},
    "bangkok-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T21:55:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "busan-oceanview-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T19:00:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "danang-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-25T07:20:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "fukuoka-hakata-tenjin-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함·조식 미포함(룸 온리) 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-23T06:58:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "breakfast_included": False,
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "gangneung-sokcho-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T21:00:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "gyeongju-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-26T07:56:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "incheon-yeongjongdo-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-26T12:16:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "jeju-oceanview-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T22:00:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "jeonju-hanok-stays": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-26T17:51:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "nhatrang-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T21:30:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "osaka-namba-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-12(화)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함·조식 미포함(룸 온리) 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-21T15:30:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-12", "weekend": "2027-01-16"},
        "check_out_dates": {"weekday": "2027-01-13", "weekend": "2027-01-17"},
        "breakfast_included": False,
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "phu-quoc-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-26T07:10:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "check_out_dates": {"weekday": "2027-01-15", "weekend": "2027-01-17"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "sapporo-odori-susukino-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함·조식 미포함(룸 온리) 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-24T07:05:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "breakfast_included": False,
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "seoul-5star-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-25T17:50:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "singapore-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-26T07:30:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "taipei-main-ximending-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-25T07:10:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "tokyo-shinjuku-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-13(수)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함·조식 미포함(룸 온리) 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-22T07:00:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-13", "weekend": "2027-01-16"},
        "check_out_dates": {"weekday": "2027-01-14", "weekend": "2027-01-17"},
        "breakfast_included": False,
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "yeosu-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-25T08:00:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "tongyeong-geoje-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-27T06:35:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "daegu-city-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-27T06:38:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "kyoto-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-27T07:10:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "occupancy_note": "성인 2명 기준 최저가 — 1인 전용 객실 표기(For 1 Person·Casual Single Use)는 대표가에서 제외",
        "excluded_room_labels": ["For 1 Person", "Casual Single Use"],
        "tax_included": True,
    },
    "hongkong-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-27T07:10:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "pyeongchang-jeongseon-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-28T06:45:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "occupancy_note": "성인 2명(adult:2) 기준 — 4곳×4사 최저가 객실은 모두 성인 2명 더블·트윈 객실이며 1인 전용(Single Use·For 1 Person) 객실은 최저가 목록에 없어 제외한 항목 없음",
        "tax_included": True,
    },
    "pohang-ulsan-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-28T06:45:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "occupancy_note": "성인 2명(adult:2) 기준 — 1인 전용(Single Use·For 1 Person·성인 1명) 요금은 대표가에서 제외하고 성인 2명 객실 최저가만 사용(트립닷컴 머큐어 앰배서더 울산 성인 1명 전용 168,249원~ 등 제외)",
        "excluded_room_labels": ["Single Use", "For 1 Person", "성인 1명"],
        "tax_included": True,
    },
    "hakone-ryokan-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-28T07:05:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "occupancy_note": "성인 2명(adult:2) 기준 — 1인 전용·Single Use·For 1 Person 요금은 대표가에서 제외하고 성인 2명 객실 최저가만 사용. 트립닷컴 1인 옵션(674,364원·249,403원·321,493원)은 비고로만 표기",
        "excluded_room_labels": ["1인 전용", "Single Use", "For 1 Person"],
        "tax_included": True,
    },
    "okinawa-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "평일 2027-01-14(목)·주말 2027-01-16(토) 체크인 1박·성인 2명·세금 포함 최저가 기준 (조식 포함 여부 표기, 객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-29T07:25:00+09:00",
        "stay_date": None,
        "check_out": None,
        "stay_dates": {"weekday": "2027-01-14", "weekend": "2027-01-16"},
        "nights": 1,
        "guests": "adult:2",
        "occupancy_note": "성인 2명(adult:2) 기준 — 1인 전용·Single Use·For 1 Person 요금은 대표가에서 제외하고 성인 2명 객실 최저가만 사용. 트립닷컴 1인 옵션(다이와 90,934원·108,308원, 오리온 284,161원, 하얏트 323,621원·386,354원)과 마이리얼트립 다이와 1인 전용 옵션(168,892원·177,875원)은 비고로만 표기",
        "excluded_room_labels": ["1인 전용", "Single Use", "For 1 Person"],
        "tax_included": True,
    },
    "chuncheon-gapyeong-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-29T06:50:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "daejeon-yuseong-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능)",
        "checked_at": "2026-12-29T07:00:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "namhae-sacheon-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능 · 클룩은 조회 시점 403 차단으로 미공개)",
        "checked_at": "2026-12-30T07:30:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "cheonan-asan-dogo-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능 · 클룩은 조회 시점 403 차단으로 미공개)",
        "checked_at": "2026-12-30T07:10:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "nagoya-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능 · 클룩은 조회 시점 403 차단으로 미공개)",
        "checked_at": "2026-12-30T19:05:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
    "cebu-mactan-hotels": {
        "type": "listed_lowest",
        "currency": "KRW",
        "conditions": "2027-01-16(토)~17(일) 1박·성인 2명·세금 포함 최저가 기준 (객실·조건별 가격 변동 가능 · 클룩은 조회 시점 403 차단으로 미공개)",
        "checked_at": "2026-12-30T19:50:00+09:00",
        "stay_date": "2027-01-16",
        "check_out": "2027-01-17",
        "nights": 1,
        "guests": "adult:2",
        "tax_included": True,
    },
}

# ---------------------------------------------------------------------------
# 한국어 투어·티켓 가이드 — 표시 최저가·옵션 등급 비고(price_basis·tier_notes) 구조화
#   스니펫 ⑥ price_basis 초안의 option_notes 를 상품별 tier_notes 로 나눠 옮겼습니다(2026-12-28 신규 2건).
#   페이지의 조사 기준 시각(updated_at)이 checked_at 과 다르면 추측하지 않고 오류로 알립니다.
# ---------------------------------------------------------------------------
KO_TOUR_PRICE_BASIS = {
    'bangkok-3n4d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:25:00+09:00', 'checked_at_kst': '2026-12-31 01:25 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~19(3박)·성인 2명 · KRW(바트·달러 환산) · 항공권 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·Airalo·Yesim·Saily·타이 공항공사·BTS·SRT ARL·그랜드 팰리스 공식(클룩·KKday 오늘 가격은 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'busan-2n3d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:55:00+09:00', 'checked_at_kst': '2026-12-31 01:55 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~18(2박)·성인 2명 · KRW · KTX·식비 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·부산교통공사·비짓부산패스 공식(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'danang-3n4d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:30:00+09:00', 'checked_at_kst': '2026-12-31 01:30 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~19(3박)·성인 2명 · KRW(동·달러 환산) · 항공권 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·KKday·Airalo·Yesim·Saily·공항 공식 요금표(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'danang-airport-to-city-hoi-an-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:00:00+09:00', 'checked_at_kst': '2026-12-31 03:00 KST', 'basis_line': '조사 기준일 2026-12-31 · VND(원화 환산 병기) · 다낭공항(DAD)→한시장·미케비치·호이안 · 성인 1·2·3·4·5인 편도 · 확인처 다낭국제공항·그랩·그린SM·KKday·트립닷컴·마이리얼트립 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'fukuoka-2n3d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:55:00+09:00', 'checked_at_kst': '2026-12-31 01:55 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~18(2박)·성인 2명 · KRW(엔·달러 환산) · 항공권 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·Airalo·Yesim·Saily·후쿠오카시 지하철·후쿠오카 공항·JR규슈·서일본철도(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'fukuoka-airport-to-hakata-tenjin-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:15:00+09:00', 'checked_at_kst': '2026-12-31 03:15 KST', 'basis_line': '조사 기준일 2026-12-31 · JPY(원화 환산 병기) · 후쿠오카공항(FUK) 국제선→하카타·텐진·나카스카와바타 · 성인 1·2·3·4·5인 편도 · 확인처 후쿠오카시 교통국·후쿠오카공항·니시테쓰·후쿠오카시 택시협회·KKday·트립닷컴·마이리얼트립 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'gangneung-2n3d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T02:10:00+09:00', 'checked_at_kst': '2026-12-31 02:10 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~18(2박)·성인 2명 · KRW · 식비·카페 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·강릉 버스정보시스템·강릉시 도시정보센터·한국도로공사·한국석유공사 오피넷·아르떼뮤지엄 강릉·하슬라아트월드·정동진 레일바이크(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'haneda-airport-to-tokyo-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:15:00+09:00', 'checked_at_kst': '2026-12-31 03:15 KST', 'basis_line': '조사 기준일 2026-12-31 · KRW(100엔=819.08원) · 하네다공항 T3→도쿄 3개 거점 · 성인 1·2·4인 편도 · 확인처 게이큐전철·도쿄모노레일·JR동일본·도쿄공항교통·도쿄국제공항·KKday·마이리얼트립·트립닷컴 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'hong-kong-airport-to-city-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:30:00+09:00', 'checked_at_kst': '2026-12-31 03:30 KST', 'basis_line': '조사 기준일 2026-12-31 · HKD(원화 환산 병기) · 홍콩 국제공항(HKG)→센트럴·침사추이·몽콕 · 성인 1·2·3·4·5인 편도 · 확인처 홍콩국제공항·MTR·운수서(TD)·옥토퍼스·시티버스·KKday·트립닷컴·마이리얼트립 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'kansai-airport-to-osaka-kyoto-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T02:20:00+09:00', 'checked_at_kst': '2026-12-31 02:20 KST', 'basis_line': '조사 기준일 2026-12-31 · JPY(원화 환산 병기) · 간사이공항 T1→난바·우메다·교토 · 성인 1·2·3·4·5인 편도 · 확인처 난카이전철·JR서일본·간사이공항교통·공항공사·MK택시·KKday·클룩·마이리얼트립·트립닷컴 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'narita-airport-to-tokyo-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T02:35:00+09:00', 'checked_at_kst': '2026-12-31 02:35 KST', 'basis_line': '조사 기준일 2026-12-31 · KRW(100엔=819.08원) · 나리타공항 T1→도쿄 3개 거점 · 성인 1·2·4인 편도 · 확인처 게이세이전철·JR동일본·도쿄공항교통·TYO-NRT·나리타국제공항·KKday·마이리얼트립·트립닷컴 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'singapore-changi-airport-to-city-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:00:00+09:00', 'checked_at_kst': '2026-12-31 03:00 KST', 'basis_line': '조사 기준일 2026-12-31 · SGD(원화 환산 병기) · 싱가포르 창이공항(SIN)→마리나베이·오차드·센토사 · 성인 1·2·3·4·5인 편도 · 확인처 창이공항·LTA·SimplyGo·ComfortDelGro·센토사·그랩·KKday·트립닷컴·마이리얼트립 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'suvarnabhumi-airport-to-bangkok-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T03:00:00+09:00', 'checked_at_kst': '2026-12-31 03:00 KST', 'basis_line': '조사 기준일 2026-12-31 · THB(원화 환산 병기) · 수완나품공항(BKK)→아속·시암·리버사이드·카오산 · 성인 1·2·3·4·5인 편도 · 확인처 타이공항공사(AOT)·AOT리무진·ARL·MRT(BEM)·BTS·BMTA·Grab·KKday·클룩·마이리얼트립·트립닷컴 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'taipei-3n4d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:56:00+09:00', 'checked_at_kst': '2026-12-31 01:56 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~19(3박)·성인 2명 · KRW(타이완달러·달러 환산) · 항공권 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·Airalo·Yesim·Saily·타이베이 101·국립고궁박물원·타오위안 공항·타오위안 메트로·타이베이 첩운·타이완호우싱 공식(클룩은 접속 차단·KKday는 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    'taoyuan-airport-to-taipei-transport': {'type': 'airport_transport_options', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T02:55:00+09:00', 'checked_at_kst': '2026-12-31 02:55 KST', 'basis_line': '조사 기준일 2026-12-31 · TWD(원화 환산 병기) · 타오위안공항 T1·T2→타이베이 메인역·시먼딩·타이베이101 · 성인 1·2·3·4·5인 편도 · 확인처 타이완 타오위안 공항공사·타오위안 메트로·국광객운·대유버스·타이베이 첩운·타이베이시 공운처·KKday·트립닷컴·마이리얼트립 · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '공항~시내 이동수단별 표시 요금'},
    'tokyo-3n4d-itinerary-total-cost': {'type': 'itinerary_total_cost', 'unit': '2인 합계(성인 2명 기준·1인 환산 병기)', 'currency': 'KRW', 'checked_at': '2026-12-31T01:30:00+09:00', 'checked_at_kst': '2026-12-31 01:30 KST', 'basis_line': '조사 기준일 2026-12-31 · 숙박일 2027-01-16~19(3박)·성인 2명 · KRW(엔·달러 환산) · 항공권 제외 지상 경비 · 확인처 마이리얼트립·트립닷컴·Airalo·Yesim·Saily·공식 운임표(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'includes_tax_or_fee': '페이지에 표시된 가격 기준(세금·수수료 포함 여부는 플랫폼·수단별로 표기)', 'price_definition': '2인 기준 일정 총비용(숙소·이동·티켓 합계)'},
    "hanoi-tours-tickets": {
        "type": "displayed_lowest_per_adult",
        "unit": "성인 1인",
        "currency": "KRW",
        "checked_at": "2026-12-28T07:00:00+09:00",
        "includes_tax_or_fee": "플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)",
        "option_notes": "플랫폼별 표시 최저가의 기준 옵션이 다름. ① 하롱베이 크루즈: KKday 51,252원=교통편 불포함·11:00 뚜안쩌우 마리나 집결(교통편 포함 영어 60,900원~·한국어 126,624원~), 클룩 68,100원=하롱 출발·호텔 픽업·교통 불포함(하노이 출발 셔틀 106,500원·리무진 111,800원), 트립닷컴 59,200원=패키지 A 프리미엄 4성급 크루즈선[일반 버스]·픽업 포함(5성급 럭셔리 버스 79,600~157,600원), 마이리얼트립 65,160원~=왕복 차량 포함·한국어 가이드는 성인 4인 이상 시. ② 닌빈: 클룩 43,900원~=경로·차량·가이드·식사 옵션 선택형(옵션별 가격 미확인), 트립닷컴 44,460원=패키지 A 호아루-땀꼭-무아(B·C는 짱안 경관 단지 입장권 미포함), 마이리얼트립 51,750원~=리무진·영어 가이드·점심·입장료·배 탑승료 포함, KKday 51,252원~=바이딘-짱안 그룹 투어(무아 동굴 포함 코스는 60,297원). ③ 수상인형극: 트립닷컴 6,362원=일반 입장권(오디오 가이드 포함 10,694원), KKday 6,927원~=일반석·오디오 가이드 선택, 클룩 7,000원=스탠다드(디럭스 10,000원·VIP 13,800원·오디오 가이드 포함 10,800~17,600원), 마이리얼트립 8,671원~=좌석 등급 미확인·오디오 가이드 현장 50,000동. ④ 시티투어 버스: KKday 6,306원=1회 순환(홉온홉오프 불가·4시간 12,570원·1일 18,036원·2일 25,183원), 트립닷컴 7,392원=1회 승차권(주간 4시간·주간+야간 패키지 별도), 클룩 7,700원=1회권(4시간 11,600원~·1일 19,800원), 마이리얼트립 7,876원~=옵션 선택형. 비교표에는 같은 조건에 가까운 옵션 가격을 병기함.",
        "tier_notes": {
            "halong": "하롱베이 크루즈: KKday 51,252원=교통편 불포함·11:00 뚜안쩌우 마리나 집결(교통편 포함 영어 60,900원~·한국어 126,624원~), 클룩 68,100원=하롱 출발·호텔 픽업·교통 불포함(하노이 출발 셔틀 106,500원·리무진 111,800원), 트립닷컴 59,200원=패키지 A 프리미엄 4성급 크루즈선[일반 버스]·픽업 포함(5성급 럭셔리 버스 79,600~157,600원), 마이리얼트립 65,160원~=왕복 차량 포함·한국어 가이드는 성인 4인 이상 시.",
            "ninhbinh": "닌빈: 클룩 43,900원~=경로·차량·가이드·식사 옵션 선택형(옵션별 가격 미확인), 트립닷컴 44,460원=패키지 A 호아루-땀꼭-무아(B·C는 짱안 경관 단지 입장권 미포함), 마이리얼트립 51,750원~=리무진·영어 가이드·점심·입장료·배 탑승료 포함, KKday 51,252원~=바이딘-짱안 그룹 투어(무아 동굴 포함 코스는 60,297원).",
            "puppet": "수상인형극: 트립닷컴 6,362원=일반 입장권(오디오 가이드 포함 10,694원), KKday 6,927원~=일반석·오디오 가이드 선택, 클룩 7,000원=스탠다드(디럭스 10,000원·VIP 13,800원·오디오 가이드 포함 10,800~17,600원), 마이리얼트립 8,671원~=좌석 등급 미확인·오디오 가이드 현장 50,000동.",
            "citybus": "시티투어 버스: KKday 6,306원=1회 순환(홉온홉오프 불가·4시간 12,570원·1일 18,036원·2일 25,183원), 트립닷컴 7,392원=1회 승차권(주간 4시간·주간+야간 패키지 별도), 클룩 7,700원=1회권(4시간 11,600원~·1일 19,800원), 마이리얼트립 7,876원~=옵션 선택형. 비교표에는 같은 조건에 가까운 옵션 가격을 병기함."
        }
    },
    "kuala-lumpur-tours-tickets": {
        "type": "displayed_lowest_per_adult",
        "unit": "성인 1인",
        "currency": "KRW",
        "checked_at": "2026-12-28T07:30:00+09:00",
        "includes_tax_or_fee": "플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)",
        "option_notes": "플랫폼별 표시 최저가의 기준 등급·옵션이 다름. 페트로나스 트윈 타워: 클룩 15,000원=스카이 익스피리언스 MyKad 입장권(말레이시아 국민 전용), 외국인(MyKad 미소지자) 스탠다드 41,600원(일반가 45,200원); 트립닷컴 11,488원=성인(말레이시아 국적 관광객), 외국인 성인 40,808원→34,732원(14% 할인); KKday 13,471원~=Sky X (Non-Peak) 표시 최저가(피크 14,433원~, 성인·아동 구분 가격 미확인); 마이리얼트립 6,720원~(6248659 신규)·7,630원~(5808545)=옵션 미확인, 같은 구성 7230942 43,302원~. 클룩 우선 입장 외국인 60,200원·이브닝 55,900원. 반딧불이·블루티어스: 클룩 42,000원~=225651 신규·식사 미포함·최소 2인, 클룩 34282=해산물 저녁 식사·호텔 픽업 포함 74,100원; 트립닷컴 61,800원~=5인 이상 프라이빗 투어 1인당(2인 83,800원), 별도 84139210 24,992원~=교통·식사 미포함 조인 투어; KKday 81,150원=호텔 픽업 조인[최소 2인] 또는 미팅 장소 집합[1인 가능]·저녁 식사 포함; 마이리얼트립 87,500원~=한국어 한인가이드·저녁 식사·최소 4명 조인. 바투 동굴: 클룩 10,000원=조인 그룹·호텔 픽업 선택사항; KKday 12,509원~=호텔 픽업 조인[성인 최소 2인] 또는 미팅 장소 집합[성인 최소 1인], 프라이빗 28,867~32,716원; 트립닷컴 12,853원=오전/오후 4개 패키지 동일가(2인 이상 단체 호텔 픽업); 마이리얼트립 16,139원~=픽업 옵션별 상이, 재판매 5541493 6,877원~=최소 2인 예약. 말라카: 클룩 31,400원=점심 식사 옵션·조인 2인 이상 호텔 픽업; 트립닷컴 37,554원=점심 불포함·현장 집합(점심 포함 45,065원·호텔 픽업+점심 포함 45,065원·점심 불포함 호텔 픽업 37,555원·프라이빗 66,574~105,835원); 마이리얼트립 39,387원~=픽업·점심 옵션; KKday 42,660원~=영어 조인 호텔 픽업[최소 2인] 또는 미팅 장소 집합[1인 가능]·점심 옵션(중국어 65,754원·프라이빗 86,924~119,640원).",
        "tier_notes": {
            "petronas": "페트로나스 트윈 타워: 클룩 15,000원=스카이 익스피리언스 MyKad 입장권(말레이시아 국민 전용), 외국인(MyKad 미소지자) 스탠다드 41,600원(일반가 45,200원); 트립닷컴 11,488원=성인(말레이시아 국적 관광객), 외국인 성인 40,808원→34,732원(14% 할인); KKday 13,471원~=Sky X (Non-Peak) 표시 최저가(피크 14,433원~, 성인·아동 구분 가격 미확인); 마이리얼트립 6,720원~(6248659 신규)·7,630원~(5808545)=옵션 미확인, 같은 구성 7230942 43,302원~. 클룩 우선 입장 외국인 60,200원·이브닝 55,900원.",
            "firefly": "반딧불이·블루티어스: 클룩 42,000원~=225651 신규·식사 미포함·최소 2인, 클룩 34282=해산물 저녁 식사·호텔 픽업 포함 74,100원; 트립닷컴 61,800원~=5인 이상 프라이빗 투어 1인당(2인 83,800원), 별도 84139210 24,992원~=교통·식사 미포함 조인 투어; KKday 81,150원=호텔 픽업 조인[최소 2인] 또는 미팅 장소 집합[1인 가능]·저녁 식사 포함; 마이리얼트립 87,500원~=한국어 한인가이드·저녁 식사·최소 4명 조인.",
            "batucaves": "바투 동굴: 클룩 10,000원=조인 그룹·호텔 픽업 선택사항; KKday 12,509원~=호텔 픽업 조인[성인 최소 2인] 또는 미팅 장소 집합[성인 최소 1인], 프라이빗 28,867~32,716원; 트립닷컴 12,853원=오전/오후 4개 패키지 동일가(2인 이상 단체 호텔 픽업); 마이리얼트립 16,139원~=픽업 옵션별 상이, 재판매 5541493 6,877원~=최소 2인 예약.",
            "malacca": "말라카: 클룩 31,400원=점심 식사 옵션·조인 2인 이상 호텔 픽업; 트립닷컴 37,554원=점심 불포함·현장 집합(점심 포함 45,065원·호텔 픽업+점심 포함 45,065원·점심 불포함 호텔 픽업 37,555원·프라이빗 66,574~105,835원); 마이리얼트립 39,387원~=픽업·점심 옵션; KKday 42,660원~=영어 조인 호텔 픽업[최소 2인] 또는 미팅 장소 집합[1인 가능]·점심 옵션(중국어 65,754원·프라이빗 86,924~119,640원)."
        }
    },
    'hcmc-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-29T07:00:00+09:00', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'option_notes': '플랫폼별 표시 최저가의 기준 옵션이 다름. ① 꾸찌·메콩 델타: 트립닷컴 35,912원=15% 타임 특가(정가 42,250원)·조인 투어·한국어 표기·1군 지정 호텔 07:20~07:45 픽업, 클룩 38,500원=정가 57,400원에서 18,900원 할인·조인/프라이빗·호텔 픽업 선택·점심(비건/논비건) 포함, 마이리얼트립 40,873원~=1·3·4구 호텔 픽업·미니밴·영어 가이드·점심·보트·꿀차 포함(옵션별 가격 미확인), KKday 50,248원~=대형버스 22인 그룹·영어 가이드(밴/미니버스 15인 57,513원~·Dcar 리무진 9인 96,865원~·6인+ 프라이빗 75,675원~·4~5인 113,513원~·2~3인 147,568원~). ② 사이공 프린세스 디너 크루즈: 클룩 38,700원=호텔 픽업·교통편 옵션 포함·3코스 세트 메뉴·24시간 전 무료 취소, KKday 44,881원~=4군 사이공 항구 집결(픽업 없음)·3/4/5코스 선택·즉시 확정, 마이리얼트립 46,646원~=사이공 선착장 집결·성인 4코스 세트 메뉴(옵션별 가격 미확인), 트립닷컴 50,870원~=사이공 선착장 집결·1월 2일부터 사용·40여 가지 요리·언제든지 취소. ③ 랜드마크 81 사이공 스카이뷰: 마이리얼트립 11,488원~=공급 클룩트래블테크놀로지·스카이뷰+VR+테크놀로지 포토 콤보·후기 5건(옵션별 가격 미확인), KKday 21,553원~=VR·사진 포함·마지막 입장 21:00, 트립닷컴 22,000원~=명소 페이지 최저가(VR 포함 여부 미표시, VR 상품 23,294원)·입장 마감 20:30, 클룩 22,700원~=평일 스카이뷰 콤보+VR+디지털 사진·취소 불가(주말 25,800원·24시간 전 무료 취소 옵션 주중 24,300원~·주말 27,300원). ④ 호치민 시티투어 2층 버스: 마이리얼트립 4,825원~=공급 클룩트래블테크놀로지·경로/시간대/패스(4시간·1일·2일·1라운드)/추가 옵션 조합(옵션별 가격 미확인), 클룩 7,000원~=시내 야간 1회전(45분·중도 승하차 불가, 4시간 7,600원~·1일 19,500원~·2일 26,800원~), KKday 7,200원~=나이트 투어(45분, 노선 1 시티투어 패스 12,663원~·15% 할인), 트립닷컴 7,800원~=45분 주간 투어(중도 승하차 불가, 4시간 홉온홉오프 18,200원·야간 45분 7,800원·차이나타운 90분 야간 패스 10,400원). 비교표에는 같은 조건에 가까운 옵션 가격을 병기함.'},
    'bohol-tours-activities': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-29T07:40:00+09:00', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'option_notes': "플랫폼별 표시 최저가의 기준 옵션이 다름. ① 보홀 컨트리사이드 데이투어: 클룩 31,700원=올인·6~10인 그룹 1인(4~5인 37,500원·2~3인 52,000원·1인 옵션 미확인), 마이리얼트립 49,900원~=조인/단독 '부터'(매너팁 $2 별도), 트립닷컴 55,321원=패키지 A 6~10인 단체 1인(4~5인 57,261원·2~3인 74,578원·유류할증료 PHP1,000~1,800 별도), KKday 66,469원~=프라이빗 투어 '부터'(12/30 조회 세트 옵션 ₩152,986~, 12/25·1/1·성금요일 20% 할증). ② 발리카삭·버진아일랜드 호핑투어: 트립닷컴 41,334원=패키지 A 조인투어·점심 미포함(프라이빗 2~3인 점심 포함 96,889원·4~6인 70,000원·7인 이상 58,667원), KKday 45,152원~=조인투어·스노클링 포함 옵션(팡라오만 픽업·12/23~12/30 그룹당 PHP1,000 별도), 클룩 50,700원=소규모 1~20인·호텔 픽업·런치 포함(오리발 PHP200 별도), 마이리얼트립 70,000원~=한바다 호핑 조인(최소 6명·1인 시 600페소 추가). ③ 나팔링 정어리떼 스노클링: 마이리얼트립 14,400원~=실속 조인·오전/오후 픽드랍 포함(가이드팁 100페소 별도), KKday 37,929원=수영자(비수영자 46,360원·3시간·미팅형·편도 픽업 옵션 13,052원~ 별도, 목록의 13,052원~은 편도 픽업 추가 옵션 가격), 클룩 39,800원=프라이빗 그룹·지정장소 미팅·GoPro 무료(호텔 픽업 없음), 트립닷컴 44,445원=패키지 F 8인 이상 스노클링(5~7인 47,778원·2~4인 62,223원·알로나 3km 픽업). ④ 보홀 반딧불이 야간 투어: KKday 25,584원=로복강 선셋&반딧불이 SUP(2시간·미팅형·픽업 없음·취소 불가), 클룩 26,300원=선셋&반딧불이 SUP 2시간 옵션(클룩 표시 최저가 19,600원은 주간 SUP 1시간 옵션·미팅형·픽업 없음·취소 불가), 마이리얼트립 32,900원~=노스젠 밤부브릿지 선셋 반딧불(5시간 30분·픽드랍·개별 석식·최소 2명), 트립닷컴 53,334원=패키지 D 프라이빗 7인 이상(비팜 일몰 디너+Loay/Abatan 반딧불이·조인투어 68,223원). 비교표에는 같은 조건에 가까운 옵션 가격을 병기함."},
    'kyoto-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-30T19:10:00+09:00', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·단품 표준 등급 표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-30 · KRW · 성인 1인 표시 최저가 · 확인처 마이리얼트립·트립닷컴·KKday(클룩은 접속 제한으로 미확인) · 가격 변동 가능', 'representative_options': {'kyoto-tower': '성인 1인 전망대 입장권(마이리얼트립 7222289 성인 만18~99세·트립닷컴 전망대 입장권 Adult·KKday 21147)', 'kyoto-aquarium': '성인 1인 교토 수족관 입장권(마이리얼트립 6082940 만18세이상·트립닷컴 Adult 최저·KKday 149556 성인)', 'hozugawa-boat': '성인 1인 호즈가와 뱃놀이(가메오카→아라시야마) 조인 승선권(마이리얼트립 5869585 만13세이상·트립닷컴 Adult·KKday 39329 성인)', 'kyoto-day-bus-tour': '각 사 대표 교토 일일 버스투어 성인 1인(아라시야마·금각사·후시미이나리·기요미즈데라 — 마이리얼트립 3425896·트립닷컴 106818750 패키지 A·KKday 4073 입장료 포함 옵션) — 3사 포함 범위·출발지·언어가 다름'}, 'excluded_platforms': ['Klook (403 DataDome 차단으로 미확인·미공개)'], 'not_disclosed': ['클룩(Klook) 4종 가격·조건 — 조회 시점 접속 제한(403 차단)', '마이리얼트립 교토 타워 5869282의 성인 옵션 가격 — 옵션창 오류로 미확인(목록 4,935원~은 유소년 옵션)', '마이리얼트립 버스투어 3425896 무료 취소 마감 시각', '트립닷컴 교토 수족관 유효기간 옵션의 세부 조건', '호즈가와 뱃놀이 성수기(11월 등) 플랫폼별 요금', '교토 타워 운영시간 안내 차이(Tiqets 11:00~19:00 표기)의 적용 기간']},
    'prague-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-30T21:20:00+09:00', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-30 · KRW · 성인 1인 표시 최저가 · 확인처 KKday·트립닷컴(클룩은 접속 제한으로 미확인, Tiqets는 달러 표시로 제외) · 가격 변동 가능', 'representative_options': {'prague-castle': '성인 1인 프라하 성 4개 명소 입장권(회로 B) — 트립닷컴 81692 ‘프라하 성 4개 명소 콤보’ 성인(만17~64세) / KKday 267001 ‘프라하 성 입장권’(별도 635069 동일 가격·무료 취소)', 'vltava-cruise': '성인 1인 블타바강 1시간 유람선 크루즈 — KKday 582829(1시간·11:00~16:00·20:00) / 트립닷컴 105119220 ‘블타바 강 크루즈 + 오디오 가이드’(50분)', 'old-town-hall': '성인 1인 구시청사 탑 & 천문 시계 입장권 — KKday 634925 / 트립닷컴 81697 ‘구 시청 타워 방문 티켓’', 'cesky-krumlov': '성인 1인 체스키크룸로프 당일 투어(겨울) — KKday 30960 한국어 가이드·최소 3인 / 트립닷컴 107005320 영어 가이드·호텔 픽업 (상품·포함 범위·언어가 다름)'}, 'totals_krw': {'four_lowest': 152278, 'kkday_four': 169873, 'tripcom_four_headline': 182551, 'tripcom_four_with_ck_173011': 247426, 'note': '4종 최저 = 24,750 + 22,841 + 25,487 + 79,200 / KKday = 42,345 + 22,841 + 25,487 + 79,200 / 트립닷컴 = 24,750 + 24,123 + 25,542 + 108,136(표시 최저)'}, 'tier_notes': ['KKday 635069 목록 ‘28,324원~’은 청소년(6~16세) 옵션 — 성인 ‘입장권 + 소개’는 42,345원', '트립닷컴 프라하 성 24,750원은 정가 26,053원에서 5% 타임 특가', '트립닷컴 체스키크룸로프 108,136원은 표시 최저가 — 예약 가능 날짜(2027-01-03~16)는 173,011원', 'KKday 체스키크룸로프 79,200원은 정가 88,000원에서 10% 겨울 프로모션'], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)', 'Tiqets (한국어 페이지 원화(KRW) 표시 없음 — USD 전용, EN 페이지에서 비교)', 'Go City (프라하 패스 미판매 — 24개 도시 목록에 프라하·체코 없음)'], 'not_disclosed': ['클룩(Klook) 4종 가격·조건 — 조회 시점 접속 제한(403 차단)', 'KKday 크루즈(582829)·구시청사 탑(634925) 평점·후기', '트립닷컴 크루즈(105119220) 평점', '트립닷컴 프라하 성·구시청사 개별 리뷰 수(명소 리뷰만 표시)', '트립닷컴 체스키크룸로프 108,136원 적용 날짜(예약 가능 날짜는 173,011원)', '트립닷컴 크루즈 출발 부두', '공식 겨울 운영시간 표기 차이(홈페이지 9:00~17:00 vs 방문 규정 문서 11~3월 9:00~16:00)']},
    'amsterdam-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T07:00:00+09:00', 'checked_at_kst': '', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-31 · KRW · 성인 1인 표시 최저가 · 확인처 KKday·Tiqets(Tiqets USD 표시는 1 USD=1,331.34원 환산, 2026-12-31 06:25 KST 조회) · 클룩은 접속 제한으로 미확인 · Go City 암스테르담 판매 종료 · 가격 변동 가능', 'fx': {}, 'platforms': {'kkday': {'status': 'ok', 'currency': 'KRW'}, 'tiqets': {'status': 'ok', 'currency': 'USD', 'converted_to_krw': True}, 'klook': {'status': 'blocked_403', 'price': '미공개'}, 'go_city': {'status': 'discontinued', 'note': 'Amsterdam passes no longer sold; last use 2027-01-03'}}, 'representative_options': {'canal-cruise': {'card': '운하 1시간 크루즈 (Lovers Traditional)', 'measured': {}}, 'heineken': {'card': '하이네켄 익스피리언스 입장권', 'measured': {}}, 'rijksmuseum': {'card': '국립미술관(Rijksmuseum) 입장권', 'measured': {}}, 'van-gogh': {'card': '반 고흐 미술관 입장권', 'measured': {}}}, 'totals_krw': {'lowest_mix_krw': 130355, 'lowest_mix_usd': 97.91, 'tiqets_4_krw': 131750, 'tiqets_4_usd': 98.96, 'kkday_3_available_krw': 95467, 'kkday_3_available_usd': 71.71}, 'tier_notes': ['KKday 598875 21,230원~ 최저 옵션은 루프탑 전용(체험관 투어 아님)', 'Tiqets Heineken $26.51 루프탑 미포함(+루프탑 $31.83, 루프탑만 $15.94)', 'KKday 605922 중앙역 출발 24,769원 vs 안네 프랑크 하우스·국립미술관 21,938원', 'KKday 599482 38,215원 vs 27516 39,631원(오디오 가이드 포함 45,292원)', 'KKday 117111 국립미술관 29,740원 매진', 'Tiqets 국립미술관 $28.69에 €2 예약 수수료 포함, 환불·일정 변경 불가'], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)', 'Go City (암스테르담 패스 판매 종료 — 2027-01-03 자정까지 기존 패스만 사용)'], 'not_disclosed': ['클룩(Klook) 4종 가격·조건 — 조회 시점 접속 제한(403 차단)', 'KKday 117111 국립미술관 — 조회 시점 매진(구매 버튼 비활성) → 버튼·링크 없음', 'KKday 크루즈(605922) 출발지별 시간대별 가격 차이']},
    'dalat-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 6:50 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-31 · KRW · 성인 1인 표시 최저가 · 확인처 KKday(클룩은 접속 차단으로 미확인) · 가격 변동 가능', 'fx': {'USD_KRW': 1331.34, 'VND_KRW': 0.0513, 'USD_VND': 25954.16, 'source': 'exchangerate-api', 'as_of': '2026-12-30 09:02 KST'}, 'platforms': ['KKday'], 'representative_options': {'datanla-coaster': {'card': '다탄라 폭포 티켓 및 알파인 코스터 1', 'measured': {'price_krw': 4118, 'combo_krw': 10811, 'rating': 3.8, 'reviews': 4}}, 'cable-car': {'card': '달랏 로빈힐 케이블카 체험 티켓 (죽림선원)', 'measured': {'round_trip_krw': 7722, 'one_way_krw': 6178, 'rating': 4.4, 'reviews': 15}}, 'cloud-linh-phuoc': {'card': '달랏: 특별한 운해 감상 & 린프억 사원 투어', 'measured': {'price_krw': 31014, 'rating': None}}, 'day-tour': {'card': '달랏 일일 투어: 다딴라 알파인 코스터, 크레이지 하우스, 진흙 터널 & 랑비앙 곙 쇼', 'measured': {'price_krw': 36596, 'child_krw': 18298, 'rating': 4.3, 'reviews': 3}}, 'city-tour': {'card': '달랏 시티 투어 (케이블카, 알파인 코스터, 클레이 터널 포함)', 'measured': {'scooter_krw': 64142, 'car_krw': 72156, 'rating': None}}, 'deluxe-tour': {'card': '다랏 출발: 다탄라 폭포, 랑비앙 산 1일 투어', 'measured': {'price_krw': 83684, 'child_krw': 41848, 'rating': 4.0, 'reviews': 2}}}, 'totals_krw': {'tickets_5_sum_krw': 37513, 'day_tour_gap_krw': 917, 'day_tour_if_extra_krw': 53524, 'city_tour_total_krw': 92868, 'deluxe_plus_cable_krw': 91406}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)'], 'not_disclosed': ['클룩(Klook) 가격·조건 — 조회 시점 접속 제한(403 차단)', 'KKday 일부 상품 평점·후기 수(표시 없는 상품)']},
    'kota-kinabalu-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 6:50 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-31 · KRW · 성인 1인 표시 최저가 · 확인처 KKday(클룩은 접속 차단으로 미확인) · 가격 변동 가능', 'fx': {'USD_KRW': 1331.34, 'USD_MYR': 4.159127, 'MYR_KRW': 320.1, 'source': 'exchangerate-api', 'as_of': '2026-12-30 09:02 KST'}, 'platforms': ['KKday'], 'representative_options': {'firefly-tour': {'card': '봉가완 반딧불이 리버 크루즈 & 스카이 미러 & 저녁 식사', 'measured': {'kkday_id': '145457', 'kkday_jetty': 36500, 'kkday_hotel_pickup': 48347, 'kkday_sale_soldout': 46426, 'lowest': 36500}}, 'island-hopping': {'card': '툰쿠 압둘 라만 해양공원 섬 호핑 (마누칸·사피)', 'measured': {'kkday_id': '4227', 'kkday_jetty': 79405, 'kkday_hotel_shuttle': 82607, 'kkday_child': 73001, 'lowest': 79405}}, 'sunset-cruise': {'card': '코타키나발루 선셋 파티 크루즈 (툰쿠 압둘 라만 해양공원)', 'measured': {'kkday_id': '536052', 'kkday_dbkk_jetty': 89651, 'kkday_child': 73642, 'list_price': 89688, 'lowest': 89651}}, 'mantanani-island': {'card': '만따나니 섬 스노클링 + 소규모 그룹 개인 가이드', 'measured': {'kkday_id': '4239', 'kkday_per_person': 144402, 'lowest': 144402}}}, 'totals_krw': {'sum_lowest_krw': 349958, 'sum_lowest_with_hotel_krw': 361858}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)'], 'not_disclosed': ['클룩(Klook) 가격·조건 — 조회 시점 접속 제한(403 차단)', '현장 부대비용(사바 공원 입장료·락커·외곽 픽업·일본어 가이드)은 세부 금액을 조건부로 표기']},
    'sydney-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 6:50 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2026-12-31 · KRW · 성인 1인 표시 최저가 · 확인처 KKday·Tiqets·Go City(클룩은 접속 차단으로 미확인) · 가격 변동 가능', 'fx': {'USD_KRW': 1331.34, 'AUD_KRW': 865.8, 'source': 'exchangerate-api', 'as_of': '2026-12-30 09:02 KST'}, 'platforms': ['KKday', 'Tiqets', 'Go City'], 'representative_options': {'opera-house': {'card': '시드니 오페라하우스 공식 가이드 투어', 'measured': {'kkday': 31976, 'kkday_en_1h': 43211, 'tiqets': 'temporarily unavailable (from $32.46 / $24.02)', 'gocity': 'included (ref $36)', 'lowest': 31976}}, 'bridge-climb': {'card': '시드니 하버브리지 클라임 (BridgeClimb)', 'measured': {'kkday_night': 280875, 'kkday_day': 324087, 'kkday_twilight': 358656, 'tiqets': 'not sold', 'gocity': 'not included', 'lowest': 280875}}, 'blue-mountains': {'card': '블루마운틴 일일투어 (시닉월드)', 'measured': {'kkday_base': 77914, 'kkday_with_scenic_world': 125313, 'tiqets_usd': 135.69, 'tiqets_krw': 180650, 'gocity': 'explorer bus only', 'lowest': 77914}}, 'taronga-zoo': {'card': '타롱가 동물원 입장권', 'measured': {'kkday_same_day': 42600, 'kkday_advance': 49402, 'tiqets_usd': 37.01, 'tiqets_krw': 49273, 'gocity': 'included (ref $36)', 'lowest': 42600}}}, 'totals_krw': {'sum_lowest_krw': 433365, 'sum_lowest_scenic_world_krw': 480764, 'kkday_three_sights_krw': 95317, 'gocity_explorer_3choice_usd': 99, 'gocity_explorer_3choice_krw': 131803, 'gocity_3sights_self_reference_usd': 99}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)'], 'not_disclosed': ['클룩(Klook) 4종 가격·조건 — 조회 시점 접속 제한(403 차단)', 'Tiqets 오페라하우스 공식 가이드 투어 — 일시 판매 중지(표시가만 참고, 버튼 없음)']},
    'budapest-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2027-01-01T06:55:00+09:00', 'checked_at_kst': '2027-01-01 06:55 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2027-01-01 · 원(KRW) · 성인 1인 표시 최저가 · 확인처 Tiqets·KKday(클룩은 접속 차단으로 미확인) · 가격 변동 가능', 'fx': {'USD_KRW': 1333.88, 'HUF_KRW': 3.8886, 'EUR_KRW': 1414.35, 'source': 'exchangerate-api', 'as_of': '2026-12-31 09:02 KST'}, 'platforms': ['Tiqets', 'KKday', 'Official'], 'representative_options': {'danube-cruise': {'card': '다뉴브강 야간 유람선 크루즈', 'measured': {'tiqets_1_5h': 12712, 'tiqets_welcome_drink': 15540, 'tiqets_1h_audio_drink': 35335, 'kkday_50min_1700': 27164, 'kkday_50min_1920': 29107, 'kkday_day_hoho': 19498, 'lowest': 12712}}, 'szechenyi-bath': {'card': '세체니 온천 입장권', 'measured': {'official_weekend_locker': 58329, 'official_weekday_locker': 52885, 'official_weekend_cabin': 62217, 'tiqets_locker_usd': 53.99, 'tiqets_locker_krw': 72016, 'tiqets_cabin_usd': 62.29, 'tiqets_cabin_krw': 83088, 'kkday_locker': 71271, 'kkday_cabin': 82677, 'lowest': 58329}}, 'parliament-tour': {'card': '헝가리 국회의사당 투어 (45분)', 'measured': {'official_non_eea': 57551, 'official_eea': 28775, 'official_non_eea_huf': 14800, 'tiqets_combo_usd': 68.86, 'tiqets_combo_krw': 91851, 'kkday_169043': 'sold out (from 49524)', 'lowest': 57551}}, 'budapest-card': {'card': '부다페스트 카드 (24·48·72시간)', 'measured': {'official_24h_sale': 62956, 'official_48h_sale': 83954, 'official_72h_sale': 104953, 'official_24h_list': 69956, 'kkday_24h': 74383, 'kkday_48h': 96838, 'kkday_72h': 119294, 'tiqets_24h_usd': 56.15, 'tiqets_24h_krw': 74898, 'tiqets_48h_usd': 73.1, 'tiqets_48h_krw': 97507, 'tiqets_72h_usd': 90.05, 'tiqets_72h_krw': 120116, 'lowest': 62956}}}, 'totals_krw': {'sum_lowest_krw': 191548, 'sum_lowest_no_card_krw': 128592, 'tiqets_four_krw': 251477, 'kkday_three_krw': 172818, 'card_vs_cruise_plus_szechenyi_krw': 8085}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 접속 차단으로 미확인·미공개)', 'Go City (부다페스트 패스 미취급)'], 'not_disclosed': ['클룩(Klook) — HTTP 403 접속 차단으로 미확인·미공개', '다뉴브강 유람선 공식 현장 구매가(walk-up)', '부다페스트 메가패스(상세 조건 미확인)']},
    'florence-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2027-01-01T07:40:00+09:00', 'checked_at_kst': '2027-01-01 07:40 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2027-01-01 · 원(KRW) · 성인 1인 표시 최저가 · 확인처 Tiqets·KKday(클룩은 접속 차단으로 미확인) · 가격 변동 가능', 'fx': {'USD_KRW': 1333.88, 'EUR_KRW': 1414.35, 'source': 'exchangerate-api', 'as_of': '2026-12-31 09:02 KST'}, 'platforms': ['Tiqets', 'KKday', 'Official'], 'representative_options': {'uffizi': {'card': '우피치 미술관 입장권', 'measured': {'official_afternoon': 33944, 'official_booked': 42431, 'official_sameday': 36773, 'official_afternoon_sameday': 28287, 'tiqets_1600': 40697, 'tiqets_morning': 49460, 'tiqets_hosted': 55116, 'tiqets_hosted_audio': 53289, 'kkday_18527': 65962, 'lowest': 33944}}, 'accademia': {'card': '아카데미아 미술관 입장권 (다비드상)', 'measured': {'official_online': 38187, 'official_door': 32530, 'tiqets_entry_audio': 45219, 'tiqets_hosted_audio': 55116, 'tiqets_timed': 53702, 'tiqets_guided': 62172, 'kkday_591712': 35642, 'lowest': 35642}}, 'duomo-pass': {'card': '두오모 3종 패스 (브루넬레스키 · 조토 · 기베르티)', 'measured': {'official_brunelleschi': 42431, 'official_giotto': 28287, 'official_ghiberti': 21215, 'tiqets_brunelleschi': 42391, 'tiqets_giotto': 42257, 'kkday_591277_from': 51320, 'lowest': 21215}}, 'firenze-card': {'card': '피렌체 카드 72시간 (Firenze Card)', 'measured': {'official_72h': 120220, 'official_restart': 39602, 'tiqets': 'not sold', 'kkday': 'not sold', 'lowest': 120220}}, 'pisa-siena-tour': {'card': '피사·시에나·산지미냐노 당일 투어 (기차 비교)', 'measured': {'tiqets_daytrip_lunch': 148381, 'tiqets_chiantic': 111633, 'kkday_599359_from': 91224, 'kkday_english_lunch': 156485, 'kkday_semifree_lunch': 126311, 'train_pisa_return': 27721, 'train_siena_return': 30550, 'tower_official': 28287, 'diy_total': 86558}}}, 'totals_krw': {'sum_lowest_krw': 232197, 'sum_lowest_no_card_krw': 111977, 'tiqets_three_krw': 128307, 'kkday_three_krw': 152924, 'tour_vs_diy_diff_krw': 61823}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 접속 차단으로 미확인·미공개)', 'Go City (피렌체 패스 미취급)'], 'not_disclosed': ['클룩(Klook) — HTTP 403 접속 차단으로 미확인·미공개', 'KKday 591277 옵션별 가격', 'Tiqets 피렌체 패스 날짜별 가격', '두오모 공식 1/16~17 시간대']},
    'lisbon-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2027-01-01T07:00:00+09:00', 'checked_at_kst': '2027-01-01 07:00 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2027-01-01 · 원 · 성인 1명 표시 최저가 · 예약 기준일 2027-01-16(토)~17(일) · 확인처 KKday·Tiqets(Tiqets 달러 표시는 1달러=1,333.88원 환산, 2027-01-01 07:00 한국시간 조회) · 클룩은 접속 제한으로 미확인 · Go City 리스본 미판매 · 가격 변동 가능', 'fx': {}, 'platforms': ['KKday', 'Tiqets'], 'representative_options': {'lisboa-card': {'card': '리스보아 카드 24·48·72시간권', 'measured': {'best': {'platform': 'kkday', 'product': '117110', 'krw': 43507}, 'kkday': {'product': '117110', 'krw_24h': 43507, 'krw_48h': 71576, 'krw_72h': 87014, 'label_72h': '78시간권'}, 'tiqets': {'product': 'p974847', 'usd_24h': 32.84, 'krw_24h': 43805, 'usd_48h': 54.03, 'krw_48h': 72070, 'usd_72h': 65.68, 'krw_72h': 87610, 'rating': 4.2, 'reviews': 27780}, 'official_eur': {'24h': 31, '48h': 51, '72h': 62}}}, 'sintra-tour': {'card': '신트라 페나 궁전 일일투어(리스본 출발)', 'measured': {'best': {'platform': 'kkday', 'product': '6451', 'krw': 133328}, 'kkday': {'product': '6451', 'krw': 133328, 'child_krw': 66664, 'infant_krw': 66664, 'rating': 4.7, 'reviews': 114}, 'tiqets': {'product': 'p1025946', 'usd_2027_01_16': 105.94, 'krw': 141312, 'usd_from': 90.58, 'rating': 4.7, 'reviews': 226}}}, 'belem': {'card': '제로니무스 수도원·벨렘 탑 입장권', 'measured': {'best': {'platform': 'tiqets', 'product': 'p1013486', 'usd': 36.02, 'krw': 48047}, 'tiqets': {'bundle': 'p1013486', 'usd': 36.02, 'krw': 48047, 'rating': 3.9, 'reviews': 346, 'jeronimos': 'p1012358', 'jeronimos_usd': 20.66, 'belem': 'p1012361', 'belem_usd': 15.89}, 'kkday': {'jeronimos': '266964', 'jeronimos_krw': 27367, 'belem_host_tour': '888067', 'belem_krw': 42736, 'pair_krw': 70103}, 'official_eur': {'jeronimos': 18, 'belem': 15, 'pair': 33, 'pair_krw': 46670}}}, 'fado': {'card': '파두 인 시아두 라이브 쇼 입장권', 'measured': {'best': {'platform': 'kkday', 'product': '139260', 'krw': 28069}, 'kkday': {'product': '139260', 'krw': 28069, 'rating': 5.0, 'reviews': 1, 'alt_product': '607046', 'alt_krw': 34384}, 'tiqets': {'product': 'p974671', 'usd': 21.19, 'krw': 28265, 'rating': 4.5, 'reviews': 385, 'sunday': 'unavailable'}}}}, 'totals_krw': {'lowest_mix_krw': 252951, 'tiqets_4_krw': 261429, 'kkday_4_krw': 275007}, 'tier_notes': ['KKday 117110 세 번째 옵션 이름은 ‘78시간권’이지만 상품명·설명은 72시간(연속 사용), 가격은 공식 72시간 요금에 해당', 'KKday 117110은 634872와 같은 가격이나 634872는 취소 불가', 'KKday 117110 설명에 옛 벨렘 탑 휴관 안내 잔존(2026-05-27 재개장)', 'KKday 6451 유아(0~2세) 66,664원(어린이와 동일, 무료 아님)', 'KKday 6451은 호카곶·카스카이스·에스토릴 포함·레갈레이라 미포함 / Tiqets p1025946은 레갈레이라 포함·호카곶·카스카이스 미포함', 'KKday에는 벨렘 탑 단독 입장권 없음(888067 호스트 동행 상품만)', 'Tiqets 파두는 일요일 공연 없음, 1월 16일 18:30 시간대(공연 19:00)', '산타 주스타 리프트 휴관(2025-09-03 사고 이후, 재개장 예정 2027년) — 리스보아 카드·Tiqets 포함 목록에 남아 있음'], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)', 'Go City (리스본 미판매 — 공식 도시 목록 24곳에 없음, /en/lisbon 404)'], 'not_disclosed': ['클룩(Klook) 4종 가격·조건 — 조회 시점 접속 제한(403 차단)', '리스보아 카드 테주강 페리 포함 여부 — 안내 사이트·Tiqets 표기 불일치(미확정)', '산타 주스타 리프트 — 2025-09-03 사고 이후 휴관(재개장 예정 2027년)']},
    'venice-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2027-01-01T07:20:00+09:00', 'checked_at_kst': '2027-01-01 07:20 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2027-01-01 · KRW · 성인 1인 표시 최저가 · 확인처 KKday·Tiqets·공식 요금(클룩은 접속 차단으로 미확인, Go City는 베네치아 패스 없음) · 가격 변동 가능', 'fx': {'EUR': 1414.26, 'USD': 1333.88, 'as_of': '2026-12-31T09:02+09:00'}, 'platforms': ['KKday', 'Tiqets', 'Official'], 'representative_options': {'vaporetto': {'card': '수상버스(바포레토) 권종', 'measured': {}}, 'doge-palace': {'card': '두칼레 궁전과 산마르코 광장 박물관 통합권', 'measured': {}}, 'basilica': {'card': '산마르코 대성당 입장권', 'measured': {}}, 'gondola': {'card': '곤돌라(공식 정액과 공유 상품)', 'measured': {}}}, 'totals_krw': {}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 차단으로 미확인·미공개)', 'Go City (베네치아 패스 미판매·404)'], 'not_disclosed': ['클룩(Klook) 4종 가격 — HTTP 403 차단으로 미공개', 'Go City 베네치아 패스 — 판매하지 않음(404)', '2027년 접근료 등록·결제 방식 — 공식 미게시']},
    'vienna-tours-tickets': {'type': 'displayed_lowest_per_adult', 'unit': '성인 1인', 'currency': 'KRW', 'checked_at': '2027-01-01T07:00:00+09:00', 'checked_at_kst': '2027-01-01 07:00 KST', 'includes_tax_or_fee': '플랫폼 페이지 표시가 기준(세금·수수료 포함 여부는 플랫폼별로 확인하지 못함)', 'price_definition': '성인 1인·표시 최저가(쿠폰·회원가·앱 첫 구매·카드·간편결제 할인 적용 전)', 'basis_line': '조사 기준일 2027-01-01 · KRW · 성인 1인 표시 최저가 · 예약 기준일 2027-01-16~17 · 확인처 공식 홈페이지·티켓츠·KKday(공식 EUR는 1 EUR=1,414.35원, 티켓츠 USD는 1 USD=1,333.88원 환산, 2027-01-01 06:35 KST 조회) · 클룩은 접속 제한으로 미확인 · Go City 비엔나 판매 종료 · 가격 변동 가능', 'fx': {}, 'platforms': ['Official', 'KKday', 'Tiqets'], 'representative_options': {'vienna-pass': {'card': '빈 패스(Vienna PASS) 2일 · 빈 시티카드(Vienna City Card) 48시간', 'measured': {'vienna-pass': {'best': {'seller': 'official', 'eur': 134, 'krw_converted': 189520, 'note': 'Christmas Special, regular €149'}, 'tiqets': {'product': 'p974542', 'usd_2d': 157.85, 'krw_converted': 210550, 'rating': 4.4, 'reviews': 328, 'cancel': 'free 24h before'}, 'kkday': {'product': '6825', 'krw_2d': 209115, 'krw_1d': 152977, 'krw_3d': 245605, 'rating': 4.6, 'reviews': 108, 'krw_6d': '미확인'}, 'official_prices_eur': {'1d': 109, '2d': 149, '3d': 175, '6d': 199, 'sale_1d': 98, 'sale_2d': 134, 'sale_3d': 140, 'sale_6d': 179}}, 'vienna-city-card': {'best': {'seller': 'official', 'eur_48h': 31, 'krw_converted': 43840}, 'official_eur': {'24h': 19, '48h': 31, '72h': 37, '7d': 39, 'discounts_only': 9}, 'tiqets': {'product': 'p1098272', 'usd_24h': 21.08, 'usd_48h': 34.85, 'usd_72h': 45.45, 'usd_7d': 45.45, 'rating': 4.1, 'reviews': 498}, 'kkday': {'product': '182995', 'krw_24h': 27928, 'krw_48h': 46173, 'krw_72h': 57401, 'krw_7d': 60208, 'rating': 4.7, 'reviews': 22}}}}, 'schonbrunn': {'card': '쇤브룬 궁전 팰리스 티켓 · 스테이트 아파트먼츠 · 시시 패스', 'measured': {'best': {'seller': 'official', 'palace_ticket_eur': 42, 'krw_converted': 59400}, 'official_eur': {'palace_ticket': 42, 'state_apartments': 30, 'sisi_pass': 69, 'sisi_pass_city_card': 56.5, 'maria_theresia_tour': 44, 'winter_pass': 73, 'children_museum': 12}, 'tiqets': {'product': 'p1111464', 'usd': 58.27, 'krw_converted': 77730, 'rating': 4.6, 'reviews': 1017}, 'kkday': {'product': '602021', 'krw': 97638, 'rating': None}}}, 'upper-belvedere': {'card': '벨베데레 상궁 입장권(클림트 ‘키스’ 시간 지정권)', 'measured': {'best': {'seller': 'kkday', 'krw': 32279}, 'official_eur': {'upper': 23, 'upper_city_card': 21.5, 'lower': 20, 'two_in_one': 32, 'three_in_one': 34}, 'tiqets': {'product': 'p974613', 'usd': 24.37, 'krw_converted': 32510, 'base_eur': 23.0, 'rating': 4.6, 'reviews': 5767, 'cancel': 'free 24h before'}, 'kkday': {'product': '150764', 'krw_upper': 32279, 'krw_lower': 28069, 'rating': 4.8, 'reviews': 96}}}, 'khm': {'card': '빈 미술사 박물관(Kunsthistorisches Museum) 입장권', 'measured': {'best': {'seller': 'kkday', 'krw': 30876}, 'official_eur': {'online': 22, 'onsite': 24, 'city_card': 23}, 'tiqets': {'product': 'p974058', 'usd': 23.31, 'krw_converted': 31090, 'base_eur': 22.0, 'rating': 4.7, 'reviews': 2718}, 'kkday': {'product': '266383', 'krw': 30876, 'rating': 4.9, 'reviews': 66}}}}, 'totals_krw': {'lowest_mix_krw': 355915}, 'tier_notes': ['빈 패스: 세일 종료일 페이지 미표시, 공식 정가 €149 ≈ 플랫폼 가격', '빈 패스에는 쇤브룬 스테이트 아파트먼츠만 포함(팰리스 티켓 미포함), 시간대 예약 필수·변경 불가', '빈 시티카드: 공식 페이지 표 €19~€39와 2027년 1월 재판매처 표시가 차이(공식 결제 금액 미확인), 2027년부터 어린이·반려견 무료 동행 없음', '쇤브룬: 그랜드 투어→팰리스 티켓 €42, 임페리얼 투어→스테이트 아파트먼츠 €30, 오디오 가이드 포함, 늦으면 티켓 무효', '쇤브룬 플랫폼은 가이드 투어만(티켓츠 $58.27~, KKday 97,638원), 파노라마 열차 겨울 중단', '벨베데레 상궁·하궁 분리, 시간 지정 필수, 늦은 입장 허용 시간 규정 없음, KKday 환불 불가·티켓츠 24시간 전 무료 취소', 'KHM 2026-09-08부터 시간 지정 전용, KKday 635052 26,665원은 학생 전용(성인 매진), 시티카드 €23 > 온라인 €22', '오페라 입석 €13/€15/€18, 공연 당일 10시 판매, 옆자리 시야 제한, 복장 규정 위반 시 입장 거절 가능, 환불 불가'], 'excluded_platforms': ['Klook (DataDome 403 차단으로 미확인·미공개)', 'Go City (비엔나 운영 종료 — 판매 종료)'], 'not_disclosed': ['클룩(Klook) 가격·조건 — 조회 시점 403 차단으로 미공개', '빈 패스 세일 종료일 — 공식 페이지 미표시', '빈 시티카드 공식 쇼핑몰의 2027-01-16 결제 금액 — 공식 표와 재판매처 가격 차이(미확인)', 'KKday 6825 6일 옵션 가격 — 접힘 상태로 미확인']},
}

KO_TOUR_SOURCE_PROVIDERS = ("마이리얼트립", "클룩", "트립닷컴", "KKday")

# 한국어 eSIM 비교 가이드(Yesim·Saily·Airalo — Travelpayouts) — price_basis·sources 구조화
KO_ESIM_PRICE_BASIS = {
    'malaysia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T21:05:00+09:00', 'checked_at_kst': '2026-12-30 21:05 KST', 'checked_at_utc': '2026-12-30T12:05Z', 'destination': 'Malaysia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-30 · USD · 말레이시아 7일 eSIM 플랜 · 확인처 Yesim·Saily·Airalo · 가격 변동 가능', 'price_usd': {'Airalo': 21.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Maxis — 1 network (primary network listed)', 'Yesim': 'Maxis (4G), Celcom (5G), Digi (5G) — 3 operators', 'Saily': 'Maxis 5G, U Mobile 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Malaysia reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 74.94, 'average_three_usd': 24.98, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 5.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Holafly eSIM for Malaysia', 'Ubigi Malaysia eSIM', 'Nomad Malaysia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/malaysia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/malaysia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-malaysia/', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}]},
    'singapore-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T21:10:00+09:00', 'checked_at_kst': '2026-12-30 21:10 KST', 'checked_at_utc': '2026-12-30T12:10Z', 'destination': 'Singapore', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-30 · USD · 싱가포르 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 20.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Singtel (primary), M1 — 2 networks', 'Yesim': 'M1 (5G), StarHub (5G) — 2 operators', 'Saily': 'Singtel 5G, M1 4G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Singapore reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.94, 'average_three_usd': 24.65, 'gap_cheapest_to_most_expensive_usd': 6.99, 'gap_airalo_to_yesim_usd': 6.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Singapore Travel eSIM', 'Ubigi Singapore eSIM', 'Holafly Singapore eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/singapore-esim', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/singapore/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-singapore/', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}]},
    'philippines-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:20:00+09:00', 'checked_at_kst': '2026-12-30 22:20 KST', 'checked_at_utc': '2026-12-30T13:20Z', 'destination': 'Philippines', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-30 · USD · 필리핀 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 21.0, 'Yesim': 26.18, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Smart 5G — 1 network (Globe, DITO not listed)', 'Yesim': 'Globe (5G), Smart (5G) — 2 operators', 'Saily': 'Globe 5G, Smart 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Philippines reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 74.17, 'average_three_usd': 24.72, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 5.18, 'gap_yesim_to_saily_usd': 0.81}, 'excluded': ['Nomad Philippines Travel eSIM', 'Ubigi Philippines eSIM', 'Holafly Philippines eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/philippines-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/philippines/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-philippines/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}]},
    'hong-kong-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:21:00+09:00', 'checked_at_kst': '2026-12-30 22:21 KST', 'checked_at_utc': '2026-12-30T13:21Z', 'destination': 'Hong Kong', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재, Yesim About 탭은 숨은 요금·세금 없음 표기)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily; no provider supports KRW in its currency selector', 'basis_line': '조사 기준일 2026-12-30 · USD · 홍콩 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 26.5, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'HKT (Hong Kong Telecommunications) 5G — 1 network', 'Yesim': 'H3G/Hutchinson (LTE), SmarTone (5G) — 2 operators', 'Saily': 'HKT (Hong Kong Telecommunications) 5G — 1 carrier'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Hong Kong reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact Hong Kong speed 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 80.44, 'average_three_usd': 26.81, 'gap_cheapest_to_most_expensive_usd': 0.49, 'gap_airalo_to_yesim_usd': 0.45, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Hong Kong Travel eSIM', 'Ubigi Hong Kong SAR China eSIM', 'Holafly Hong Kong eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/hong-kong-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/hong-kong/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-hong-kong/', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}]},
    'indonesia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:20:00+09:00', 'checked_at_kst': '2026-12-30 22:20 KST', 'checked_at_utc': '2026-12-30T13:20Z', 'destination': 'Indonesia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-30 · USD · 인도네시아 7일 eSIM 플랜 · 확인처 Yesim·Saily·Airalo · 가격 변동 가능', 'price_usd': {'Airalo': 22.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'INDOSAT (primary), Telkomsel, H3G CP — 3 networks', 'Yesim': 'Telkomsel (5G) — 1 operator', 'Saily': 'Indosat (5G), XL Axiata (4G) — 2 carriers listed (Speed line and FAQ on the same page say Telkomsel 4G LTE/5G: inconsistent)'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Indonesia reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 75.94, 'average_three_usd': 25.31, 'gap_cheapest_to_most_expensive_usd': 4.99, 'gap_airalo_to_yesim_usd': 4.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Holafly eSIM for Indonesia', 'Ubigi Indonesia eSIM', 'Nomad Indonesia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/indonesia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/indonesia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-indonesia/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}]},
    'australia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:30:00+09:00', 'checked_at_kst': '2026-12-30 22:30 KST', 'checked_at_utc': '2026-12-30T13:30Z', 'destination': 'Australia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-30 · USD · 호주 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 20.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Optus 5G — 1 network (Telstra, Vodafone not listed)', 'Yesim': 'Vodafone (LTE), Optus (5G) — 2 operators (Telstra not listed)', 'Saily': 'Optus 5G, Telstra 5G on the header/Coverage line — but Key features/Network/Speed/FAQ name Optus only (Vodafone not listed)'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; Australia is a multi-time-zone destination per Saily Help Center — exact Australia reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.94, 'average_three_usd': 24.65, 'gap_cheapest_to_most_expensive_usd': 6.99, 'gap_airalo_to_yesim_usd': 6.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Australia Travel eSIM', 'Ubigi Australia eSIM', 'Holafly Australia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/australia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/australia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-australia/', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}]},
    'new-zealand-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:38:00+09:00', 'checked_at_kst': '2026-12-30 22:38 KST', 'checked_at_utc': '2026-12-30T13:38Z', 'destination': 'New Zealand', 'baseline_usage_days': 7, 'travelers': 1, 'tax': "미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재, Yesim 페이지는 'without hidden fees or taxes' 문구만)", 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties, five-cent spread); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-30 · USD · 뉴질랜드 7일 eSIM 플랜 · 확인처 Yesim·Saily·Airalo · 가격 변동 가능', 'price_usd': {'Yesim': 26.95, 'Saily': 26.99, 'Airalo': 27.0}, 'data_model': {'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Airalo': 'unlimited_throttled'}, 'network_carriers': {'Yesim': 'Vodafone (LTE) — 1 operator (old Vodafone = One NZ since April 2023; Spark, 2degrees not listed)', 'Saily': 'Spark — 1 network (One NZ, 2degrees not listed)', 'Airalo': 'Spark 5G — 1 network, operator Nzcom (One NZ, 2degrees not listed)'}, 'high_speed_data': {'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact New Zealand reset time 미공개 on the plan page)', 'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)', 'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset'}, 'totals': {'all_three_7day_plans_usd': 80.94, 'average_three_usd': 26.98, 'gap_cheapest_to_most_expensive_usd': 0.05, 'gap_yesim_to_saily_usd': 0.04, 'gap_saily_to_airalo_usd': 0.01}, 'excluded': ['Nomad New Zealand Travel eSIM', 'Ubigi New Zealand eSIM', 'Holafly New Zealand eSIM']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/country/new-zealand/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-new-zealand/', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/new-zealand-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}]},
    'turkey-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:40:00+09:00', 'checked_at_kst': '2026-12-30 22:40 KST', 'checked_at_utc': '2026-12-30T13:40Z', 'destination': 'Turkey', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST); no KRW option in any of the three currency selectors', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-30 · USD · 튀르키예 7일 eSIM 플랜 · 확인처 Yesim·Saily·Airalo · 가격 변동 가능', 'price_usd': {'Airalo': 21.0, 'Yesim': 25.41, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Türk Telekom (Avea) — 1 network listed as the primary network', 'Yesim': 'Vodafone (5G), AVEA (5G) — 2 operators, SwitchLess auto-switch', 'Saily': 'Türk Telekom (5G), Turkcell (4G) — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Turkey reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.4, 'average_three_usd': 24.47, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 4.41, 'gap_yesim_to_saily_usd': 1.58}, 'excluded': ['Holafly eSIM for Turkey', 'Ubigi Turkey eSIM', 'Nomad Turkey eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/turkey-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/turkey/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-turkey/', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}]},
    'europe-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T01:05:00+09:00', 'checked_at_kst': '2026-12-31 01:05 KST', 'checked_at_utc': '2026-12-30T16:05Z', 'destination': 'Europe', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'not confirmed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-31 · USD · 유럽 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 25.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {}, 'high_speed_data': {'Airalo': '5 GB/day (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day (daily reset; regional plan reset at a fixed time, may not be local midnight)'}, 'throttled_speed': {'Airalo': '1 Mbps after 5 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset'}, 'totals': {'all_three_7day_plans_usd': 78.94, 'average_three_usd': 26.31, 'gap_cheapest_to_most_expensive_usd': 1.99}, 'excluded': ['Nomad Europe Travel eSIM', 'Holafly Europe eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/europe-esim', 'type': 'official_store', 'checked_at': '2026-12-31T01:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/regions/europe-esim/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T01:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-europe/', 'type': 'official_store', 'checked_at': '2026-12-31T01:05:00+09:00', 'note': 'Official store page, USD'}]},
    'japan-esim-5-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '5-day trip (baseline 5 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T00:55:00+09:00', 'checked_at_kst': '2026-12-31 00:55 KST', 'checked_at_utc': '2026-12-30T15:55Z', 'destination': 'Japan', 'baseline_usage_days': 5, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 5-day trip; all three providers sell an exact 5-day Unlimited plan; rows ordered by 5-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Saily and Yesim', 'basis_line': '조사 기준일 2026-12-31 · USD · 일본 5일 eSIM 플랜 · 확인처 Airalo·Saily·Yesim · 가격 변동 가능', 'price_usd': {'Airalo': 15.0, 'Saily': 18.99, 'Yesim': 19.25}, 'data_model': {'Airalo': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Yesim': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Softbank (primary), KDDI, Rakuten — 3 networks', 'Saily': 'au (KDDI) 5G, Rakuten Mobile 5G, SoftBank 5G — 3 carriers', 'Yesim': 'SoftBank 5G — 1 operator'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation; 5 days ≈ 15 GB)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Japan reset time 미공개 on the plan page; 5 days ≈ 35 GB)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_5day_plans_usd': 53.24, 'average_three_usd': 17.75, 'gap_cheapest_to_most_expensive_usd': 4.25, 'gap_airalo_to_saily_usd': 3.99, 'gap_saily_to_yesim_usd': 0.26}, 'excluded': ['Nomad Japan Unlimited 5일', 'Holafly Japan eSIM', 'Ubigi Japan eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/japan-esim', 'type': 'official_store', 'checked_at': '2026-12-31T00:55:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-japan/', 'type': 'official_store', 'checked_at': '2026-12-31T00:55:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/japan/5days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T00:55:00+09:00', 'note': 'Official store page, USD'}]},
    'taiwan-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T01:10:00+09:00', 'checked_at_kst': '2026-12-31 01:10 KST', 'checked_at_utc': '2026-12-30T16:10Z', 'destination': 'Taiwan', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': '조사 기준일 2026-12-31 · USD · 대만 7일 eSIM 플랜 · 확인처 Yesim·Saily·Airalo · 가격 변동 가능', 'price_usd': {'Yesim': 20.9, 'Saily': 26.99, 'Airalo': 27.0}, 'data_model': {'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Airalo': 'unlimited_throttled'}, 'network_carriers': {'Yesim': 'Chunghwa Telecom (5G) — 1 operator', 'Saily': 'Chunghwa Telecom 5G, Far EasTone 5G, Taiwan Mobile 5G — 3 carriers', 'Airalo': 'Taiwan Mobile (5G) — 1 network'}, 'high_speed_data': {'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Taiwan reset time 미공개 on the plan page)', 'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)', 'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset'}, 'totals': {'all_three_7day_plans_usd': 74.89, 'average_three_usd': 24.96, 'gap_cheapest_to_most_expensive_usd': 6.1, 'gap_yesim_to_saily_usd': 6.09, 'gap_saily_to_airalo_usd': 0.01}, 'excluded': ['Nomad Taiwan Travel eSIM', 'Ubigi Taiwan eSIM', 'Holafly Taiwan eSIM']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/country/taiwan/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T01:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-taiwan/', 'type': 'official_store', 'checked_at': '2026-12-31T01:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/taiwan-esim', 'type': 'official_store', 'checked_at': '2026-12-31T01:10:00+09:00', 'note': 'Official store page, USD'}]},
    'thailand-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T00:52:00+09:00', 'checked_at_kst': '2026-12-31 00:52 KST', 'checked_at_utc': '2026-12-30T15:52Z', 'destination': 'Thailand', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-31 · USD · 태국 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 20.0, 'Yesim': 20.9, 'Saily': 20.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'dtac (primary), True Move H, AIS — 3 networks', 'Yesim': 'DTAC 5G, True 5G — 2 operators (Coverage dialog)', 'Saily': 'AIS 5G, TrueMove H 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '5 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset at local midnight — Thailand UTC+7)'}, 'throttled_speed': {'Airalo': '1 Mbps after 5 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact Thailand speed 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 61.89, 'average_three_usd': 20.63, 'gap_cheapest_to_most_expensive_usd': 0.99, 'gap_airalo_to_yesim_usd': 0.9, 'gap_yesim_to_saily_usd': 0.09}, 'excluded': ['Ubigi Thailand eSIM', 'Holafly Thailand eSIM', 'Nomad Thailand Travel eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/thailand-esim', 'type': 'official_store', 'checked_at': '2026-12-31T00:52:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/thailand/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T00:52:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-thailand/', 'type': 'official_store', 'checked_at': '2026-12-31T00:52:00+09:00', 'note': 'Official store page, USD'}]},
    'usa-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T01:07:00+09:00', 'checked_at_kst': '2026-12-31 01:07 KST', 'checked_at_utc': '2026-12-30T16:07Z', 'destination': 'United States', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Airalo and Saily', 'basis_line': '조사 기준일 2026-12-31 · USD · 미국 7일 eSIM 플랜 · 확인처 Yesim·Airalo·Saily · 가격 변동 가능', 'price_usd': {'Yesim': 22.33, 'Airalo': 24.0, 'Saily': 24.99}, 'data_model': {'Yesim': 'unlimited_throttled', 'Airalo': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Yesim': 'Verizon 5G, AT&T 5G — 2 network operators (Coverage dialog)', 'Airalo': 'T-Mobile (primary), Verizon — 2 networks in the store All networks dialog (API info text also names U.S. Cellular)', 'Saily': 'T-Mobile 5G, Verizon 5G — 2 carriers'}, 'high_speed_data': {'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Airalo': '5 GB/day at full speed (resets every 24 hours counted from activation)', 'Saily': '7 GB/day at full 4G/5G speed (US multi-time-zone destination: daily reset at a fixed time, not local midnight)'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact US speed 미공개)', 'Airalo': '1 Mbps after 5 GB/day until the 24-hour reset', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 71.32, 'average_three_usd': 23.77, 'gap_cheapest_to_most_expensive_usd': 2.66, 'gap_airalo_to_yesim_usd': 1.67, 'gap_saily_to_airalo_usd': 0.99, 'gap_saily_to_yesim_usd': 2.66}, 'excluded': ['Ubigi United States eSIM', 'Holafly eSIM USA', 'Nomad 미국 Travel eSIM']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/country/united-states/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T01:07:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/united-states-esim', 'type': 'official_store', 'checked_at': '2026-12-31T01:07:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-united-states/', 'type': 'official_store', 'checked_at': '2026-12-31T01:07:00+09:00', 'note': 'Official store page, USD'}]},
    'vietnam-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T00:54:00+09:00', 'checked_at_kst': '2026-12-31 00:54 KST', 'checked_at_utc': '2026-12-30T15:54Z', 'destination': 'Vietnam', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재); KRW 결제 금액 미공개', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-31 · USD · 베트남 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 22.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'VNPT — 1 network (Vinaphone, Viettel, MobiFone not listed)', 'Yesim': 'Vinaphone (5G), Viettel (5G) — 2 operators', 'Saily': 'Viettel 5G, Vinaphone 4G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Vietnam reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 75.94, 'average_three_usd': 25.31, 'gap_cheapest_to_most_expensive_usd': 4.99, 'gap_airalo_to_yesim_usd': 4.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Vietnam Travel eSIM', 'Ubigi Vietnam eSIM', 'Holafly Vietnam eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/vietnam-esim', 'type': 'official_store', 'checked_at': '2026-12-31T00:54:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/vietnam/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T00:54:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-vietnam/', 'type': 'official_store', 'checked_at': '2026-12-31T00:54:00+09:00', 'note': 'Official store page, USD'}]},
    'china-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T06:30:00+09:00', 'checked_at_kst': '2026-12-31 06:30 KST', 'checked_at_utc': '2026-12-30T21:30Z', 'destination': 'China (single-country plan)', 'baseline_usage_days': 7, 'travelers': 1, 'tax': '미공개 — 스토어 표시 USD 가격 그대로 기록 (Airalo 약관은 표시 가격에 부가세/GST 포함이라고 기재)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending; core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': '조사 기준일 2026-12-31 · USD · 중국 7일 eSIM 플랜 · 확인처 Airalo·Yesim·Saily · 가격 변동 가능', 'price_usd': {'Airalo': 22.0, 'Yesim': 27.72, 'Saily': 29.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'China Unicom 5G — 1 network', 'Yesim': 'China Mobile (CMCC) 5G — 1 operator (SwitchLess)', 'Saily': 'China Telecom 5G, China Unicom 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact China reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact China speed 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 79.71, 'average_three_usd': 26.57, 'gap_cheapest_to_most_expensive_usd': 7.99, 'gap_airalo_to_yesim_usd': 5.72, 'gap_yesim_to_saily_usd': 2.27}, 'excluded': ['Nomad China Travel eSIM', 'Ubigi China Unlimited 7 days', 'Holafly China eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/china-esim', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/china/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-china/', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}]},
}

# 한국어 가이드 중 가격을 USD 로 표기한 가이드 — ai-shorts-editors·ai-workflow-automation (2026-12-30 추가).
# 페이지의 대표 가격이 '$0'·'$12/월'·'$9.90/월' 처럼 달러 표기라 아이템·offer 의 currency 를 "USD" 로
# 기록합니다. CapCut 의 '₩25,000/월' 같은 원화 병기는 본문(price_detail·highlights)에 그대로 둡니다.
# 이 밖의 한국어 가이드는 모두 원화(KRW) 표기입니다.
KO_USD_GUIDES = {
    "acrobat-vs-foxit-pdf-editor-vs-smallpdf-pricing", "adobe-cc-vs-canva-pro-vs-capcut-pro", "agora-vs-daily-vs-livekit-cloud", "ai-avatar-video-pricing",
    "ai-calorie-tracking-apps-pricing", "ai-coding-tools-usage-limits", "ai-dictation-apps-free-limits", "ai-image-generators-free-commercial",
    "ai-language-learning-apps-pricing", "ai-meeting-notes-free-limits", "ai-presentation-makers-pricing-comparison", "ai-shorts-editors",
    "ai-voice-generators-free-plans", "ai-workflow-automation", "airpods-max-2-vs-wh-1000xm6-vs-quietcomfort-ultra", "airpods-pro-3-vs-galaxy-buds4-pro-vs-timekettle-w4-pro",
    "algolia-vs-meilisearch-vs-typesense", "amazon-prime-vs-apple-one-vs-youtube-premium", "ancestrydna-vs-23andme-vs-myheritage", "antivirus-renewal-pricing",
    "anydesk-vs-splashtop-vs-remotepc", "appcues-vs-userpilot-vs-pendo", "apple-tv-4k-vs-roku-ultra-vs-fire-tv-cube", "apple-watch-series-12-vs-galaxy-watch9-vs-garmin",
    "async-vs-alitu-vs-auphonic", "audible-vs-kindle-plus-vs-everand", "aura-vs-experian-identityworks-vs-identity-guard-pricing", "australia-esim-7-days",
    "auth0-vs-clerk-vs-workos", "axiom-vs-coralogix-vs-papertrail", "backblaze-vs-crashplan-vs-idrive", "beehiiv-vs-kit-vs-substack-pricing",
    "bitly-vs-dub-vs-shortio", "budgeting-apps-pricing-comparison", "buzzsprout-vs-transistor-vs-podbean", "calendly-vs-cal-com-vs-savvycal",
    "calm-vs-headspace-vs-balance-pricing", "cambly-vs-preply-vs-italki-pricing", "camscanner-vs-adobe-scan-vs-scanner-pro-pricing", "canny-vs-frill-vs-sleekplan",
    "chatbase-vs-botpress-vs-chatling", "checkly-vs-cronitor-vs-healthchecks", "china-esim-7-days", "circle-vs-mighty-networks-vs-skool",
    "cloud-storage-pricing-comparison", "cloudflare-registrar-vs-porkbun-vs-dynadot", "cloudinary-vs-imgix-vs-uploadcare", "cohere-vs-voyage-ai-vs-jina-ai",
    "confluence-vs-slite-vs-slab", "contentful-vs-sanity-vs-strapi-cloud", "copilot-money-vs-simplifi-vs-pocketsmith", "crisp-vs-livechat-vs-jivochat",
    "day-one-vs-journey-vs-apple-journal-pricing", "deep-research-pricing-comparison", "docker-hub-vs-github-packages-vs-quay", "docraptor-vs-pdfshift-vs-apitemplate",
    "doordash-dashpass-vs-uber-one-vs-instacart-plus", "doppler-vs-infisical-vs-hcp-vault", "e-signature-pricing-comparison", "eero-vs-nest-wifi-pro-vs-deco",
    "eight-sleep-pod-vs-hatch-restore-vs-loftie", "envato-elements-vs-shutterstock-vs-adobe-stock-pricing", "europe-esim-7-days", "expensify-vs-dext-vs-veryfi-pricing",
    "fastly-vs-bunny-net-vs-keycdn", "fitbod-vs-hevy-vs-strong-pricing", "fivetran-vs-airbyte-vs-stitch", "freshdesk-vs-helpscout-vs-gorgias",
    "geforce-now-vs-boosteroid-vs-shadow-pc-hours", "github-actions-vs-circleci-vs-gitlab-ci", "godaddy-vs-bluehost-vs-squarespace-hosting-pricing", "google-document-ai-vs-aws-textract-vs-mindee",
    "google-maps-platform-vs-mapbox-vs-radar", "gopro-hero13-black-vs-insta360-x6-vs-dji-osmo-pocket-3", "hcaptcha-vs-turnstile-vs-recaptcha", "hellofresh-vs-factor-vs-home-chef-pricing",
    "hong-kong-esim-7-days", "indonesia-esim-7-days", "inngest-vs-trigger-dev-vs-temporal-cloud", "insta360-link-2-vs-elgato-facecam-vs-logitech-mx-brio",
    "ipad-air-vs-galaxy-tab-s11-vs-remarkable-paper-pro", "iphone-18-pro-vs-galaxy-s26-ultra-vs-pixel-11-pro", "japan-esim-5-days", "kindle-paperwhite-vs-kobo-libra-colour-vs-boox-go-color-7",
    "kong-vs-zuplo-vs-tyk", "launchdarkly-vs-unleash-vs-flagsmith", "lg-oled-g6-vs-samsung-s95h-vs-sony-bravia-8-ii-pricing", "life360-vs-find-my-vs-family-link",
    "linear-vs-jira-vs-shortcut", "linkedin-premium-vs-coursera-plus-vs-masterclass", "logitech-mx-vs-keychron-vs-razer-pro-pricing", "lokalise-vs-crowdin-vs-phrase",
    "mac-mini-m6-vs-dgx-spark-vs-minisforum-ai-x1", "macbook-air-vs-surface-laptop-vs-zenbook-a14", "make-com-pricing", "malaysia-esim-7-days",
    "meta-ray-ban-vs-even-realities-g2-vs-solos-airgo", "metabase-vs-preset-vs-redash", "moises-vs-lalal-ai-vs-bandlab-pricing", "mongodb-atlas-vs-astra-db-vs-neo4j-auradb",
    "mux-vs-vimeo-vs-wistia", "nest-learning-thermostat-vs-ecobee-vs-honeywell-home", "netflix-vs-disney-plus-vs-hbo-max", "new-york-times-vs-wsj-vs-economist-subscription",
    "new-zealand-esim-7-days", "ngrok-vs-pinggy-vs-localcan", "nordvpn-vs-surfshark-vs-proton-vpn-pricing", "nuphy-vs-lofree-vs-wooting-keyboard-pricing",
    "object-storage-egress-pricing", "on1-photo-raw-vs-luminar-vs-dxo-photolab", "onesignal-vs-knock-vs-courier", "opusclip-pricing",
    "orb-vs-lago-vs-metronome", "oura-ring-5-vs-galaxy-ring-vs-whoop", "pagerduty-vs-incident-io-vs-rootly", "password-managers-pricing-comparison",
    "patreon-vs-buy-me-a-coffee-vs-ko-fi-pricing", "peloton-app-vs-apple-fitness-plus-vs-strava", "philippines-esim-7-days", "philips-hue-vs-govee-vs-nanoleaf-smart-lighting",
    "photomath-vs-symbolab-vs-mathway-pricing", "plaud-note-vs-pocket-vs-soundcore-work", "postman-vs-insomnia-vs-bruno", "railway-vs-render-vs-fly-io",
    "raycast-pro-vs-setapp-vs-alfred-powerpack", "remini-vs-faceapp-vs-meitu-pricing", "ring-vs-google-nest-cam-vs-arlo-subscription", "roborock-vs-roomba-vs-dreame-robot-vacuum",
    "schlage-encode-plus-vs-yale-assure-lock-2-vs-aqara-smart-lock", "scispace-vs-elicit-vs-consensus", "screenshotone-vs-urlbox-vs-apiflash", "sentry-vs-logrocket-vs-rollbar",
    "sider-vs-monica-vs-merlin-pricing", "simplisafe-vs-adt-vs-vivint-monitoring-contracts", "singapore-esim-7-days", "skillshare-vs-domestika-vs-brilliant-pricing",
    "snowflake-vs-bigquery-vs-clickhouse-cloud", "snyk-vs-aikido-vs-socket", "speechify-vs-naturalreader-vs-elevenreader-pricing", "speedcurve-vs-debugbear-vs-catchpoint",
    "spotify-vs-apple-music-vs-youtube-music", "statsig-vs-vwo-vs-growthbook", "steam-deck-oled-vs-rog-xbox-ally-x-vs-switch-2", "stripe-vs-paddle-vs-lemon-squeezy",
    "supabase-firebase-neon-pricing", "surveymonkey-vs-survicate-vs-questionpro", "svix-vs-hookdeck-vs-convoy", "synology-vs-ugreen-nasync-vs-ubiquiti-unas-pricing",
    "taiwan-esim-7-days", "teachable-vs-thinkific-vs-podia-pricing", "thailand-esim-7-days", "time-tracking-apps-pricing",
    "tinder-vs-bumble-vs-hinge-pricing", "todoist-vs-ticktick-vs-things-3-pricing", "transactional-email-api-pricing", "turboscribe-vs-notta-vs-sonix-pricing",
    "turbotax-vs-hr-block-vs-freetaxusa-pricing", "turkey-esim-7-days", "turso-vs-planetscale-vs-cockroachdb-cloud", "twilio-vs-vonage-vs-plivo-sms-pricing",
    "upstash-vs-redis-cloud-vs-momento", "uptime-monitoring-pricing-comparison", "usa-esim-7-days", "valimail-vs-easydmarc-vs-dmarcian",
    "vercel-vs-netlify-vs-cloudflare-pages", "vietnam-esim-7-days", "web-analytics-pricing-comparison", "withings-body-scan-vs-garmin-index-s2-vs-renpho-pricing",
    "workspace-suites-pricing-comparison", "xbox-game-pass-vs-ps-plus-vs-switch-online", "xero-vs-zoho-books-vs-wave", "xreal-vs-viture-vs-rokid-xr-glasses-price",
    "youtube-tv-vs-hulu-live-tv-vs-sling-tv-pricing", "zerobounce-vs-neverbounce-vs-millionverifier",
}

# ---------------------------------------------------------------------------
# 최저가 옵션 차이 메모(offer.option_note) + 비교 불가 오퍼 분리(compare_group) — 2026-12-30 추가
#   is_lowest=true 최저가가 다른 제휴처의 다음 최저가보다 크게 낮아(60% 미만) 마치 같은 조건의
#   '반값'처럼 읽히기 쉬운 한국어 투어·티켓 13개 상품의 is_lowest offer 에, 페이지 본문에 이미
#   적혀 있는 '최저가의 옵션·등급 기준'을 그대로 옮겨 option_note 필드로 붙입니다.
#   · 새 이유를 지어내지 않습니다 — note 는 페이지 카드 본문 문구를 근거로 쓰고, verify 에 적은
#     문구가 카드 본문에 없으면(페이지가 갱신돼 근거가 사라지면) 조용히 넘기지 않고 오류를 냅니다.
#   · 가격·href 는 그대로 두고 option_note·compare_group·is_lowest 만 정확히 합니다(가산·정정).
#   · compare_group 이 있는 항목(2026-12-30 P1): 실제 구성이 다른 오퍼(미끼 최저 옵션·다른 권종·
#     대체 상품·단독 입장권)를 메인 'single' 그룹에서 빼서 다른 구성의 오퍼와 같은 최저가로 묶이지
#     않게 합니다. 그 그룹(NON_LOWEST_COMPARE_GROUPS)의 오퍼는 is_lowest=null 로 두고, 메인 그룹의
#     같은 구성 오퍼 중에서만 is_lowest=true 를 다시 계산합니다.
#     대상: danang-ba-na-hills(ticket-basic·ticket-buffet·ticket-transfer),
#           usj-osaka-tickets(usj-snw-set·usj-express4·usj-express7),
#           sapporo-biei-furano-bus-tour(4개 투어 전부의 트립닷컴 대체 상품)
#   · 대상 밖 상품(fan-heater 한일 HEF-101MINI 1+1 번들처럼 compare_group 으로 이미 분리된 항목)은
#     넣지 않습니다.
# ---------------------------------------------------------------------------
OFFER_OPTION_NOTES = {
    ("bangkok-tours-tickets", "skywalk"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 표시 최저가는 [10:00-19:00] 올데이 패키지 스카이워크 + 스카이버스 미술 전시회(4층) "
            "성인 옵션의 ‘한국인만 가능한 가격’ 명시 상품 기준이며 날짜별 가격은 확인하지 못함. "
            "클룩·트립닷컴 표시 최저가도 시간대 옵션이 확인되지 않아 같은 옵션 기준 비교가 아님."
        ),
        "verify": ["한국인만 가능한 가격", "올데이 패키지", "스카이버스", "시간대 옵션"],
    },
    ("bohol-tours-activities", "napaling"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 최저가는 ‘실속 조인·오전/오후 픽드랍 포함’ 실속 옵션의 표시 최저가(가이드팁 1인 100페소 별도). "
            "KKday 표시 최저가는 수영자 요금(비수영자 46,360원), 클룩은 프라이빗 그룹·지정장소 미팅(호텔 픽업 없음), "
            "트립닷컴은 패키지 F 8인 이상 스노클링 기준이라 같은 옵션 비교가 아님."
        ),
        "verify": ["실속", "오전/오후 픽드랍", "수영자", "프라이빗 그룹", "패키지 F 8인 이상"],
    },
    ("cebu-tours", "moalboal"): {
        "provider": "트립닷컴",
        "note": (
            "트립닷컴 최저가는 프라이빗 7~12인 그룹 1인 기준(2~3인 108,823원·4~6인 68,304원). "
            "마이리얼트립은 단독(프라이빗)·최소 2명, 클룩은 조인(2~24인), KKday는 조인 최소 4인 상품으로 "
            "인원·구성이 달라 같은 조건 비교가 아님."
        ),
        "verify": ["프라이빗 7~12인 그룹 1인", "2~3인 108,823원", "단독(프라이빗)", "조인(2~24인)", "조인 최소 4인"],
    },
    ("cebu-tours", "hopping"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 최저가는 정가 34,900원에서 3% 할인된 프로모션가로 조인·최소 2명·4시간·"
            "힐루뚱안·울랑고 2포인트 스노클링 코스(3섬 코스가 아님). 클룩·KKday·트립닷컴 표시가는 "
            "3섬 코스 등 구성이 다른 상품이라 같은 조건 비교가 아님."
        ),
        "verify": ["3%↓", "3섬 코스가 아님", "힐루뚱안·울랑고 2포인트", "4시간"],
    },
    ("danang-ba-na-hills", "ticket-basic"): {
        "provider": "마이리얼트립",
        "compare_group": "lowest_option",
        "note": (
            "마이리얼트립 표시 최저가 27,816원~은 18~25세 프로모션(26,243원) 등 최저 옵션 기준이며 "
            "2026-12-20 성인은 51,927원(시니어·아동 41,877원). 성인 기본권 가격과 같은 조건의 비교가 아님."
        ),
        "verify": ["18~25세", "26,243원", "51,927원"],
    },
    ("danang-ba-na-hills", "ticket-buffet"): {
        "provider": "클룩",
        "compare_group": "lowest_option",
        "note": (
            "클룩 표시 최저가 52,800원~은 뷔페가 아니라 입장권 + VND300,000 식음료 바우처 옵션입니다. "
            "뷔페 포함 옵션은 12:30~15:00석 64,000원~(정가 66,700원, U25 특별 할인)·10:30~12:30석 65,000원~입니다. "
            "이 오퍼의 52,800원은 뷔페 포함 구성이 아니므로 같은 구성 최저가로 묶지 않습니다."
        ),
        "verify": ["VND300,000 식음료 바우처 옵션", "뷔페 아님", "64,000원~", "65,000원~"],
    },
    ("danang-ba-na-hills", "ticket-transfer"): {
        "provider": "마이리얼트립",
        "compare_group": "lowest_option",
        "note": (
            "마이리얼트립 목록 표시 최저가 15,978원~은 최저 옵션 기준이며 성인 차량+입장권 가격이 아님"
            "(2026-12-21 승용차 성인 1인 94,078원·성인 2인 150,368원). 클룩 35,100원~은 "
            "케이블카·입장권·호텔 왕복·가이드 포함(점심 불포함) 일일 투어."
        ),
        "verify": ["성인 차량+입장권 가격 아님", "94,078원", "케이블카·입장권·호텔 왕복·가이드 포함"],
    },
    ("hcmc-tours-tickets", "skyview"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 최저가는 공급 클룩트래블테크놀로지 상품의 ‘부터’ 가격으로 후기 5건·옵션별 가격 미확인이며, "
            "스카이뷰 + VR 탑 오브 베트남 + 테크놀로지 포토 콤보 옵션 기준. KKday 21,553원~은 VR·사진 포함·"
            "마지막 입장 21:00, 트립닷컴 22,000원~은 명소 페이지 최저가(VR 포함 여부 미표시), 클룩 22,700원~은 "
            "평일 스카이뷰 콤보+VR+디지털 사진·취소 불가 옵션."
        ),
        "verify": ["클룩트래블테크놀로지", "테크놀로지 포토 콤보", "후기 5건", "스카이뷰 + VR"],
    },
    ("kuala-lumpur-tours-tickets", "petronas"): {
        "provider": "트립닷컴",
        "compare_group": "other_grade",
        "note": (
            "트립닷컴 표시 최저가 11,488원은 ‘성인(말레이시아 국적 관광객)’ 가격(13,496원 14% 할인)으로 "
            "외국인 성인 스탠다드(스카이브리지+86층) 입장권 가격이 아님. 외국인 성인(비말레이시아 국적) "
            "스탠다드 입장권은 40,808원에서 14% 할인된 34,732원입니다. 클룩 15,000원도 MyKad 소지자 "
            "전용이라 같은 조건 비교가 아님."
        ),
        "verify": [
            "최저 11,488원(13,496원 14% 할인)은 성인(말레이시아 국적 관광객)",
            "성인(비말레이시아 국적) 40,808원→34,732원",
            "클룩 15,000원은 MyKad 소지자 전용",
        ],
    },
    ("nhatrang-tours-tickets", "iresort"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 최저가 5,071원~은 온수 수영장 등 최저 옵션 기준으로 옵션별 가격은 확인하지 못함. "
            "표시 최저가는 머드배쓰 포함 가격과 다를 수 있음(워터파크 2026-12-14~12-30 임시 휴장)."
        ),
        "verify": ["온수 수영장 등 최저 옵션 기준", "머드배쓰 포함 가격과 다릅니다", "2026-12-14~12-30 임시 휴장"],
    },
    ("nhatrang-tours-tickets", "phanrang"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 최저가는 정상 19,900원에서 17% 할인된 기간 한정 특가로 전지역 픽드랍 단독·"
            "최소 성인 2인·8시간·점심·매너팁 별도. KKday 39,886원~·클룩 40,500원은 한국어 가이드 "
            "단독·프라이빗 투어라 같은 조건 비교가 아님."
        ),
        "verify": ["기간 한정 특가", "최소 성인 2인", "17% 할인", "한국어 가이드", "프라이빗 투어"],
    },
    ("sapporo-biei-furano-bus-tour", "tour-endaytrip"): {
        "provider": "트립닷컴",
        "compare_group": "substitute_product",
        "note": (
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없어, 이 가격은 페이지가 "
            "‘대체 상품’으로 적은 삿포로 출발 홋카이도 비에이·후라노 겨울 일일투어(아사히야마 동물원 입장권 포함·"
            "크리스마스트리/청의 호수 코스 선택·조인 투어)의 53,600원~임 — 엔데이트립 상품 가격이 아님."
        ),
        "verify": [
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없습니다",
            "대체 상품",
            "53,600원~",
            "조인 투어",
        ],
    },
    ("sapporo-biei-furano-bus-tour", "tour-racu"): {
        "provider": "트립닷컴",
        "compare_group": "substitute_product",
        "note": (
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없어, 이 가격은 페이지가 "
            "‘대체 상품’으로 적은 삿포로 출발 홋카이도 비에이·후라노 겨울 일일투어(아사히야마 동물원 입장권 포함·"
            "크리스마스트리/청의 호수 코스 선택·조인 투어)의 53,600원~임 — 라쿠투어 상품 가격이 아님."
        ),
        "verify": [
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없습니다",
            "대체 상품",
            "53,600원~",
            "조인 투어",
        ],
    },
    ("sapporo-biei-furano-bus-tour", "tour-shirakage"): {
        "provider": "트립닷컴",
        "compare_group": "substitute_product",
        "note": (
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없어, 이 가격은 페이지가 "
            "‘대체 상품’으로 적은 삿포로 출발 홋카이도 비에이·후라노 겨울 일일투어(아사히야마 동물원 입장권 포함·"
            "크리스마스트리/청의 호수 코스 선택·조인 투어)의 53,600원~임 — 흰그림자투어 상품 가격이 아님."
        ),
        "verify": [
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없습니다",
            "대체 상품",
            "53,600원~",
            "조인 투어",
        ],
    },
    ("sapporo-biei-furano-bus-tour", "tour-indigo"): {
        "provider": "트립닷컴",
        "compare_group": "substitute_product",
        "note": (
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없어, 이 가격은 페이지가 "
            "‘대체 상품’으로 적은 삿포로 출발 홋카이도 비에이·후라노 겨울 일일투어(아사히야마 동물원 입장권 포함·"
            "크리스마스트리/청의 호수 코스 선택·조인 투어)의 53,600원~임 — 인디고트래블 상품 가격이 아님."
        ),
        "verify": [
            "트립닷컴에는 엔데이트립·라쿠투어·흰그림자투어·인디고트래블의 상품이 없습니다",
            "대체 상품",
            "53,600원~",
            "조인 투어",
        ],
    },
    ("tokyo-observatory-teamlab", "ticket-teamlab"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 12,686원~은 최저 옵션 기준 시작가이고 공식 성인 요금은 3,600~5,800엔(변동 가격제)이며, "
            "같은 사이트의 ‘팀랩 플래닛 도쿄 입장권 - 성인’은 25,029원. 클룩 29,900원~은 스페셜 특가·성인 시작가."
        ),
        "verify": ["최저 옵션 기준", "25,029원", "스페셜 특가", "3,600~5,800엔"],
    },
    ("tokyo-observatory-teamlab", "ticket-skytree"): {
        "provider": "마이리얼트립",
        "note": (
            "마이리얼트립 7,311원~은 350m 덴보 데크 단독·최저 옵션 기준(450m 덴보 회랑은 옵션·가격 별도, "
            "같은 사이트의 텐보 데크(350m)+갤러리아(450m) 입장권 8,181원~). 클룩 14,600원~도 최저 옵션 기준 표시가."
        ),
        "verify": ["최저 옵션 기준", "8,181원", "350m 덴보 데크"],
    },
    ("usj-osaka-tickets", "usj-snw-set"): {
        "provider": "클룩",
        "compare_group": "entry_only",
        "note": (
            "클룩에는 확약권+간사이 조이패스 단일 세트 상품이 없어 69,300원~은 스튜디오 패스(1일 입장권) 가격입니다. "
            "이 상품(슈퍼 닌텐도 월드 확약권+입장권+간사이 조이패스+요시 바우처)과 다른 구성이며, 확약권·익스프레스 패스는 "
            "클룩에서 따로 구매해야 합니다."
        ),
        "verify": [
            "클룩에는 확약권+간사이 조이패스 단일 세트 상품이 없습니다",
            "스튜디오 패스(69,300원~)",
            "익스프레스 패스(97,900원~",
        ],
    },
    ("usj-osaka-tickets", "usj-express4"): {
        "provider": "클룩",
        "compare_group": "other_pass_type",
        "note": (
            "클룩 최저 97,900원~은 익스프레스 패스 4·5·7·8 전 권종 중 최저 표시가로 "
            "익스프레스 패스 4만의 가격이 아님. 입장권 불포함."
        ),
        "verify": ["4·5·7·8 중 최저 표시가", "입장권 불포함"],
    },
    ("usj-osaka-tickets", "usj-express7"): {
        "provider": "클룩",
        "compare_group": "other_pass_type",
        "note": (
            "클룩 최저 97,900원~은 익스프레스 패스 4·5·7·8 전 권종 중 최저 표시가(전 권종 최저 표시가)로 "
            "익스프레스 7·8만의 가격이 아님. 입장권 불포함."
        ),
        "verify": ["전 권종 최저 표시가", "입장권 불포함"],
    },
}

# 상품별 최저가 객실 유형 — 카드 본문에 실제로 적힌 객실명만 옮겼습니다.
# 카드 안에서 이 문자열이 확인되지 않으면 "unknown"으로 남깁니다(추측 금지).
# 평일·주말 2날짜 가이드는 room_type(평일 최저가)과 room_type_weekend(주말 최저가)를 함께 둡니다.
HOTEL_ROOM_TYPES = {
    "gyeongju-hotels": {
        "hwangnamguan": "코리안 전통 온돌 객실 A 16㎡",
        "commodore": "수페리어 트윈룸 산 전망 26㎡",
        "lahan": "디럭스 트윈 산 전망 38㎡",
        "hilton": "프리미엄룸, 킹사이즈침대 1개, 호수 전망 38㎡",
    },
    "busan-oceanview-hotels": {
        "signiel": "Grand Deluxe Double Mipo Harbor View",
        "paradise": "디럭스 트윈룸·더블룸, 시내 전망(본관) 33㎡",
        "kent": "시네마 킹룸(시네마 익스피리언스 포함) 21㎡",
        "aqua": "패밀리 트윈(비전망, 리모델링 안 된 구객실) 33㎡",
    },
    "gangneung-sokcho-hotels": {
        "seamarq": "프리미엄 디럭스 킹(바다 전망) 46㎡",
        "skybay": "Deluxe Double Room With Lake View 24㎡",
        "lotte": "디럭스 더블룸 40㎡ 오션뷰",
        "ramada": "스탠다드 트윈룸·더블룸(발코니부분바다전망) 23㎡",
    },
    "incheon-yeongjongdo-hotels": {
        "grandhyatt": "룸, 싱글침대 2개 36㎡",
        "sheraton": "룸, 킹사이즈침대 1개, 시내 전망 37㎡",
        "inspire": "[포레스트타워] 디럭스킹 44~51㎡",
        "paradise": "디럭스 트윈룸 (씨메르＆원더박스 포함) 45㎡",
    },
    "jeju-oceanview-hotels": {
        "shilla": "산 전망 스탠다드 트윈·더블 룸 40㎡",
        "lotte": "샤롯데 패밀리 트윈 - 비전망",
        "hyatt": "룸, 킹사이즈침대 1개 65㎡",
        "dyne": "테라스 트윈(저층) 49㎡",
    },
    "jeonju-hanok-stays": {
        "bestwestern": "Standard Double Room 25㎡",
        "wangyijimil": "Superior Double Room 33㎡",
        "shillastay": "스탠다드 더블 25㎡",
        "lahan": "Handicap Twin City View 41.3㎡",
    },
    "seoul-5star-hotels": {
        "shilla": "Deluxe Room 36㎡",
        "signiel": "디럭스룸, 킹사이즈침대 1개 (Grand)",
        "fourseasons": "Premier King Room 45㎡",
        "josun": "룸, 킹사이즈침대 1개, 시내 전망 (State) 44㎡",
    },
    "yeosu-hotels": {
        "ramada": "슈페리어 더블 (마운틴뷰) 26㎡",
        "venezia": "슈페리어 더블(요트 1인 구매시 1인 무료쿠폰) 30㎡",
        "sono": "슈페리어 (스탠다드/트윈) 34㎡",
        "utop": "Deluxe Double Room, Ocean View",
    },
    "bangkok-hotels": {
        "jasmine": "슈페리어 스튜디오 34㎡",
        "terminal21": "디럭스 프리미엄 40㎡",
        "chatrium": "Grand Deluxe Twin City View 60㎡",
        "kempinski": "Deluxe King Room",
    },
    "danang-hotels": {
        "haian": "주니어 룸-no view",
        "tms": "프리미어 스위트, 킹사이즈침대 1개, 발코니, 시내 전망 45㎡",
        "novotel": "Superior Room, Balcony, Han River View/Bay View - 1 King Bed 28㎡",
        "melia": "디럭스룸 38㎡ 가든뷰",
    },
    "fukuoka-hakata-tenjin-hotels": {
        "president": "룸, 금연 Semi Double 12㎡",
        "comfort": "스탠다드룸, 더블침대 1개, 금연 16㎡",
        "apa": "스탠다드룸 2인 금연 10㎡",
        "daiwa": "스탠다드 더블룸 금연 For 2 guests 21㎡",
    },
    "nhatrang-hotels": {
        "regalia": "슈페리어 창문 있음 25㎡",
        "havana": "디럭스 시티 뷰룸 퀸 침대 1개 40㎡",
        "vinpearl": "디럭스 트윈 45㎡ 가든 뷰",
        "intercontinental": "1 King Classic Accessible City View 40㎡",
    },
    "osaka-namba-hotels": {
        "apa": "Standard Room 1bed for 2persons Non-smoking",
        "sotetsu": "STANDARD SEMI DOUBLE(2PAX) NON SMOKING",
        "candeo": "수페리어 소파 퀸 16㎡",
        "oriental": "오리엔탈 품질 층 트윈룸 23㎡ 금연 6~9층",
    },
    "phu-quoc-hotels": {
        "vinpearl": "디럭스 트윈 가든뷰 46㎡",
        "pullman": "Superior Room, 2 Zip-Beds, Balcony 45㎡",
        "salinda": "디럭스 힐뷰 43㎡",
        "ic": "Classic Twin Room with Garden View 46㎡",
    },
    "sapporo-odori-susukino-hotels": {
        "smile": "스탠다드 더블룸 금연 14.0㎡",
        "edelhof": "스탠다드 트윈룸 체크인 시 침대 임의배정",
        "forza": "더블룸 금연 (Forza) 17.5㎡",
        "grand": "트윈룸 금연 Run of House 21㎡",
    },
    "singapore-hotels": {
        "mbs": "Sands Premier King 45㎡",
        "swissotel": "Premier King 40㎡ 발코니·시티뷰",
        "voco": "1 King Bed Deluxe 32㎡",
        "boss": "슈페리어 더블룸 14㎡ 5-19층 열리지 않는 창문",
    },
    "taipei-main-ximending-hotels": {
        "caesarmetro": "슈페리어 더블/트윈룸 26.4㎡",
        "roaders": "스탠다드 더블룸 창문 없음 15㎡",
        "citizenm": "게스트룸 더블 침대 1개 15㎡ 3-9층",
        "solaria": "스탠다드룸 침대 2개 21㎡",
    },
    "tokyo-shinjuku-hotels": {
        "apa": "더블룸 금연 10㎡",
        "sotetsu": "Double Non Smoking 약 15㎡",
        "knot": "16Sqm Superior Double Room with Sofa",
        "washington": "스탠다드 더블룸 금연 15.5㎡",
    },
    "tongyeong-geoje-hotels": {
        "stanford": "슈페리어 더블룸 26㎡",
        "samsung": "스탠다드 26㎡",
        "kumho": "패밀리 디럭스 53㎡",
        "sonoclam": "오션뷰 패밀리룸(키친 없음) 80㎡",
    },
    "daegu-city-hotels": {
        "toyoko": "더블룸, 금연",
        "laonzena": "스탠다드 더블룸 26㎡",
        "interburgo": "파크스탠다드트윈 24.7㎡",
        "susung": "스파수성스테이 구관 스탠다드 트윈룸 20㎡",
    },
    "kyoto-hotels": {
        "cross": "스탠다드 트윈룸/더블룸 25㎡",
        "nono": "퀸룸 17㎡",
        "daiwa": "슈피리어 더블룸 18㎡",
        "forza": "Room Assigned on Arrival",
    },
    "hongkong-hotels": {
        "marco": "슈페리어룸 특가 상품 25㎡ 시티뷰",
        "motto": "스탠다드룸, 퀸사이즈침대 1개 20㎡",
        "langham": "Superior King/Superior Twin 32㎡",
        "murray": "디럭스객실 창문 있음 47㎡ 공원 전망 싱글 2/킹 1",
    },
    "pyeongchang-jeongseon-hotels": {
        "kensington": "디럭스 더블룸, 산 전망 33㎡",
        "holidayinn": "슈페리어룸 36㎡",
        "intercontinental": "스탠다드객실 37㎡",
        "phoenix": "슈페리어 트윈룸 30~33㎡",
    },
    "pohang-ulsan-hotels": {
        "mercure": "슈페리어 부분 오션뷰 룸(킹사이즈 베드 1개) 25㎡",
        "lahan": "디럭스 더블룸, 바다 전망 20㎡",
        "beach": "비치 오션뷰 슈페리어(저층) 30㎡",
        "tanibay": "디럭스 더블룸 36.4㎡",
    },
    "hakone-ryokan-hotels": {
        "tenyu": "슈페리어룸 노천탕 35㎡",
        "setsugetsuka": "양식 더블룸 19㎡",
        "mizunoto": "일본 서양식 룸 스이게츠노쇼 46㎡",
        "kajikaso": "스트리트 사이드 다다미 10장 37㎡",
    },
    "okinawa-hotels": {
        "hyatt": "Standard Twin Room 28㎡",
        "daiwa": "스탠다드 더블룸 2인 18.2㎡",
        "orion": "오션 디럭스룸 50㎡",
        "manza": "클래식룸 32㎡",
    },
    "chuncheon-gapyeong-hotels": {
        "nami": "Twin Room _ Jeonggwanjae(Main Building) 13㎡",
        "kensington": "Deluxe plus Room (25\") 82.2㎡",
        "midas": "디럭스 더블룸 29㎡",
        "legoland": "[조식패키지] 프리미엄 룸(킹덤/해적/LEGO NINJAGO 랜덤배정)",
    },
    "daejeon-yuseong-hotels": {
        "toyoko": "디럭스 싱글룸(금연) 15㎡",
        "interciti": "스탠다드 트윈룸 28㎡",
        "lotte": "스탠다드 더블룸 (HOLLYWOOD)",
        "onoma": "디럭스 더블룸 36㎡",
    },
    "namhae-sacheon-hotels": {
        "urbanisland": "Business Double Room 2nd Floor",
        "arte": "라비움 2층 트윈 비전망",
        "solbeach": "[호텔] 디럭스(오션/2더블)",
        "ananti": "테라스하우스 A 더블",
    },
    "cheonan-asan-dogo-hotels": {
        "thewitt": "패밀리룸",
        "oncity": "스탠다드 더블룸",
        "laglas": "스탠다드룸",
        "onyang": "슈페리어 더블",
    },
    "nagoya-hotels": {
        "dormy": "더블룸(금연) 15㎡",
        "croom": "레인 샤워 더블룸",
        "marriott": "스탠다드 더블룸(금연) 25㎡",
        "jrgate": "모더레이트 더블룸 20㎡",
    },
    "cebu-mactan-hotels": {
        "jpark": "디럭스 룸(시티뷰·34~38㎡",
        "crimson": "디럭스 룸(36㎡·가든뷰·킹 1 또는 싱글 2)",
        "plantation": "디럭스 풀사이드 룸(44㎡·퀸 2)",
        "shangrila": "메인 윙 디럭스",
    },
}

HOTEL_ROOM_TYPES_WEEKEND = {
    "bangkok-hotels": {
        "jasmine": "디럭스 스튜디오 40㎡",
        "terminal21": "슈페리어 룸 32㎡",
        "chatrium": "Grand Deluxe Twin City View 60㎡",
        "kempinski": "Deluxe Twin Room",
    },
    "danang-hotels": {
        "haian": "Standard Double Room No View 28㎡",
        "tms": "프리미어 스위트, 싱글 베드 2개, 발코니, 시내 전망 45㎡",
        "novotel": "TWIN Superior Room, City View - 2 Single Beds",
        "melia": "디럭스룸 38㎡ 가든뷰",
    },
    "fukuoka-hakata-tenjin-hotels": {
        "president": "룸, 금연 Semi Double 12㎡",
        "comfort": "스탠다드룸, 더블침대 1개, 금연 16㎡",
        "apa": "스탠다드룸 2인 금연 10㎡",
        "daiwa": "스탠다드 더블룸 금연 For 2 guests 21㎡",
    },
    "nhatrang-hotels": {
        "regalia": "슈퍼리어룸 with Window 25㎡",
        "havana": "디럭스 씨 뷰 퀸룸 40㎡",
        "vinpearl": "디럭스 더블룸 45㎡ 산 뷰·킹 / 디럭스 트윈 45㎡ 가든 뷰",
        "intercontinental": "[호텔] 클래식 오션뷰 40㎡",
    },
    "osaka-namba-hotels": {
        "apa": "Standard Room 1bed for 2persons Non-smoking",
        "sotetsu": "버짓 더블룸",
        "candeo": "슈페리어 더블룸 16㎡",
        "oriental": "오리엔탈 퀸룸 23㎡",
    },
    "phu-quoc-hotels": {
        "vinpearl": "디럭스 트윈 46㎡ 가든뷰",
        "pullman": "Superior Room, 2 Zip-Beds, Balcony 45㎡",
        "salinda": "디럭스룸 43㎡",
        "ic": "Classic King Room/Classic Twin Room with Garden View 46㎡",
    },
    "sapporo-odori-susukino-hotels": {
        "smile": "스탠다드 트윈룸 금연 18㎡",
        "edelhof": "세미 더블룸 19㎡",
        "forza": "슈페리어 더블룸 금연 18.0㎡",
        "grand": "트윈룸 금연 Run of House 21㎡",
    },
    "singapore-hotels": {
        "mbs": "Sands Premier King 45㎡ 1킹",
        "swissotel": "Premier 2 Doubles/King/King Plus 40㎡",
        "voco": "2 Twin Beds Deluxe 32㎡",
        "boss": "슈페리어 더블룸 14㎡",
    },
    "taipei-main-ximending-hotels": {
        "caesarmetro": "슈페리어 트윈룸 26.4㎡",
        "roaders": "스탠다드 더블룸 창문 없음",
        "citizenm": "게스트룸, 더블 침대 1개, 프리미엄 뷰 포함 15㎡ 16-26층",
        "solaria": "스탠다드룸 침대 2개 21㎡",
    },
    "tokyo-shinjuku-hotels": {
        "apa": "더블룸 금연 10㎡",
        "sotetsu": "Double Non Smoking 약 15㎡",
        "knot": "슈피리어 더블룸 소파 있음 금연 16㎡",
        "washington": "스탠다드 더블룸 금연 16㎡",
    },
    "kyoto-hotels": {
        "cross": "스탠다드 트윈룸/더블룸 25㎡",
        "nono": "전망 없는 트윈룸 22.3㎡",
        "daiwa": "슈피리어 더블룸 18㎡",
        "forza": "Room Assigned on Arrival",
    },
    "hongkong-hotels": {
        "marco": "슈페리어룸(보조침대) 25㎡ 시티뷰",
        "motto": "룸, 퀸사이즈침대 1개, 시내 전망 20㎡",
        "langham": "Superior King/Superior Twin 32㎡",
        "murray": "수페리어룸 38㎡ 공원 전망",
    },
    "hakone-ryokan-hotels": {
        "tenyu": "슈페리어룸 노천탕 35㎡",
        "setsugetsuka": "양식 더블룸 19㎡",
        "mizunoto": "일본 서양식 룸 스이게츠노쇼 46㎡",
        "kajikaso": "트래디셔널룸 10 tatami River 37㎡",
    },
    "okinawa-hotels": {
        "hyatt": "2 Twin Beds-(S)",
        "daiwa": "스탠다드 더블룸 2인 18.2㎡",
        "orion": "오션 디럭스룸 50㎡",
        "manza": "클래식룸 32㎡",
    },
}


# ---------------------------------------------------------------------------
# 영문(/en/) 가이드 — locale "en" · currency "USD" · price_basis·sources 영문 기준
#   값은 승~(@seunghui77) 측이 2026-12-26 13:10 KST에 실측하고 보내온
#   snippets.md 의 price_basis 초안(공식 스토어 USD 실측)을 그대로 옮겼습니다.
# ---------------------------------------------------------------------------
EN_DIR = ROOT / "en"
EN_INDEX_PATH = EN_DIR / "index.html"
EN_CATEGORY = "Travel & Tickets"
EN_AI_CATEGORY = "AI & SaaS Tools"
EN_CATEGORY_DESCRIPTION = (
    "English-language (USD) travel comparison guides: travel eSIMs and tours, tickets and cruises. "
    "Same standard as the Korean guides — checked date, USD prices, inclusions and exclusions on each page."
)
EN_AI_CATEGORY_DESCRIPTION = (
    "English-language (USD) AI software comparisons: AI video clipping and workflow automation tools, "
    "checked in USD on each tool's official pricing page — prices, billing units, free tiers and refunds."
)
EN_CATEGORY_DESCRIPTIONS = {
    EN_CATEGORY: EN_CATEGORY_DESCRIPTION,
    EN_AI_CATEGORY: EN_AI_CATEGORY_DESCRIPTION,
}
EN_CHECKED_AT = "2026-12-26T13:10:00+09:00"
# 2027-01-01 납품: 영문 페이지이지만 가격을 원(KRW)으로 표시한 가이드
EN_KRW_GUIDES = {'en-amsterdam-hotels', 'en-athens-hotels', 'en-barcelona-hotels', 'en-bohol-hotels', 'en-budapest-hotels', 'en-budapest-tours-tickets', 'en-chiangmai-hotels', 'en-dubai-hotels', 'en-florence-hotels', 'en-florence-tours-tickets', 'en-guam-hotels', 'en-hanoi-hotels', 'en-hcmc-hotels', 'en-istanbul-hotels', 'en-kaohsiung-hotels', 'en-kuala-lumpur-hotels', 'en-lisbon-hotels', 'en-london-hotels', 'en-macau-hotels', 'en-madrid-hotels', 'en-milan-hotels', 'en-munich-hotels', 'en-new-york-hotels', 'en-nice-hotels', 'en-okinawa-naha-hotels', 'en-paris-hotels', 'en-porto-hotels', 'en-prague-hotels', 'en-rome-hotels', 'en-sapporo-hotels', 'en-seville-hotels', 'en-venice-hotels', 'en-vienna-hotels', 'en-zurich-hotels'}

EN_PAGES = {
    'en-amsterdam-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-athens-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:15:00+09:00', 'checked_at_kst': '2027-01-01 03:15 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-bali-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16~17 (1 night) · USD · Lowest 2-adult, 1-night, taxes-included price · Sources: Trip.com (en-US ‘Total incl. taxes & fees’ in USD), KKday · MyRealTrip (KRW listings converted at ₩1,326 = US$1) · Klook blocked (403) — Not disclosed · Prices may change', 'checked_at': '2026-12-31T23:40:00+09:00', 'checked_at_kst': '2026-12-31 23:40 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Klook', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-barcelona-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-bohol-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 00:50 KST · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-budapest-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:55:00+09:00', 'checked_at_kst': '2027-01-01 00:55 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-chiangmai-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-dubai-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-florence-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T02:00:00+09:00', 'checked_at_kst': '2027-01-01 02:00 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-guam-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · Prices may change', 'checked_at': '2027-01-01T00:15:00+09:00', 'checked_at_kst': '2027-01-01 00:15 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-hanoi-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16~17 (1 night) · KRW · Lowest price for 2 adults, 1 night, taxes included · Sources: MyRealTrip, Trip.com, KKday · Prices can change', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-hcmc-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-istanbul-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:00:00+09:00', 'checked_at_kst': '2027-01-01 03:00 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-kaohsiung-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T02:45:00+09:00', 'checked_at_kst': '2027-01-01 02:45 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-kuala-lumpur-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:40:00+09:00', 'checked_at_kst': '2026-12-31 23:40 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-lisbon-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T01:15:00+09:00', 'checked_at_kst': '2027-01-01 01:15 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:15:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-london-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-macau-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-madrid-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T01:40:00+09:00', 'checked_at_kst': '2027-01-01 01:40 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-milan-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Research date 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · Two adults, one night, lowest price with taxes included · Checked on MyRealTrip, Trip.com and KKday · Prices may change', 'checked_at': '2026-12-31T23:50:00+09:00', 'checked_at_kst': '2026-12-31 23:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-munich-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T01:30:00+09:00', 'checked_at_kst': '2027-01-01 01:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-new-york-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:20:00+09:00', 'checked_at_kst': '2026-12-31 23:20 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:20:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:20:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:20:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-nice-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:50:00+09:00', 'checked_at_kst': '2027-01-01 03:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-okinawa-naha-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:40:00+09:00', 'checked_at_kst': '2027-01-01 03:40 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-paris-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2026-12-31 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2026-12-31T23:30:00+09:00', 'checked_at_kst': '2026-12-31 23:30 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:30:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-porto-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:45:00+09:00', 'checked_at_kst': '2027-01-01 03:45 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:45:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-prague-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:50:00+09:00', 'checked_at_kst': '2027-01-01 00:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-rome-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 31 December 2026 · Stay 16–17 Jan 2027 (1 night) · KRW · 2 adults · lowest tax-inclusive price · MyRealTrip, Trip.com and KKday · prices subject to change', 'checked_at': '2026-12-31T23:00:00+09:00', 'checked_at_kst': '2026-12-31 23:00 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2026-12-31T23:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-sapporo-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T02:50:00+09:00', 'checked_at_kst': '2027-01-01 02:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T02:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-seville-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:50:00+09:00', 'checked_at_kst': '2027-01-01 03:50 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:50:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-venice-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T01:40:00+09:00', 'checked_at_kst': '2027-01-01 01:40 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T01:40:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-vienna-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T00:55:00+09:00', 'checked_at_kst': '2027-01-01 00:55 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T00:55:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    'en-zurich-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': 'Checked 2027-01-01 · Stay 2027-01-16 to 17 (1 night) · KRW · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'checked_at': '2027-01-01T03:00:00+09:00', 'checked_at_kst': '2027-01-01 03:00 KST', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'tax': 'platform-displayed price; local tourist/city tax may be payable at the property', 'price_definition': 'lowest listed price for 2 adults, 1 night, per platform, before coupons/membership discounts'}, 'sources': [{'provider': 'MyRealTrip', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'Trip.com', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}, {'provider': 'KKday', 'type': 'ota_listing', 'checked_at': '2027-01-01T03:00:00+09:00', 'note': 'listed lowest price per platform (as displayed)'}]},
    "en-japan-esim-5-days": {
        "blurb": (
            "Airalo $15.00 · Saily $18.99 · Yesim $19.25 · Holafly $20.50 · Ubigi $25.00 (8-day Unlimited; no 5-day plan) — "
            "what “unlimited” means day by day, daily high-speed allowances, throttled speeds, Japanese networks, "
            "hotspot limits, activation and refunds."
        ),
        "price_basis": {
            "type": "listed_price",
            "currency": "USD",
            "conditions": (
                "5-day trip (baseline 5 days) · 1 eSIM · 1 traveler · official store USD list price "
                "before promo codes"
            ),
            "checked_at": EN_CHECKED_AT,
            "checked_at_kst": "2026-12-26 13:10 KST",
            "checked_at_utc": "2026-12-26T04:10Z",
            "destination": "Japan",
            "baseline_usage_days": 5,
            "travelers": 1,
            "tax": "not confirmed — USD store price recorded as listed; sales tax/VAT at checkout not verified",
            "price_definition": (
                "Official store USD list price for one eSIM, one traveler, before promo codes; "
                "5-day trip (Ubigi: 8-day Unlimited shown because Ubigi has no 5-day plan)"
            ),
            "basis_line": (
                "Checked 2026-12-26 · USD · 5-day Japan eSIM plans · "
                "Sources: Airalo, Saily, Yesim, Holafly, Ubigi · Prices may change"
            ),
            "ubigi_note": (
                "No 5-day plan. 25.00 = 8-day Unlimited. Cheapest Ubigi plans covering 5 days: "
                "10 GB / 7 days 14.00; 5 GB / 15 days 10.00."
            ),
            "totals": {
                "four_true_5day_plans_usd": 73.74,
                "average_four_usd": 18.44,
                "all_five_5day_capable_usd": 98.74,
                "gap_cheapest_to_most_expensive_usd": 5.50,
            },
            "excluded": ["Nomad", "Klook eSIM Japan (activity 109393)"],
        },
        "sources": [
            {
                "provider": "Airalo",
                "url": "https://www.airalo.com/japan-esim",
                "type": "official_store",
                "checked_at": EN_CHECKED_AT,
                "note": "USD list price · 5-day Unlimited (3 GB/day then 1 Mbps)",
            },
            {
                "provider": "Saily",
                "url": "https://saily.com/esim-japan/",
                "type": "official_store",
                "checked_at": EN_CHECKED_AT,
                "note": "USD list price · Unlimited duration set to 5 days (7 GB/day then up to 1 Mbps)",
            },
            {
                "provider": "Yesim",
                "url": "https://yesim.app/country/japan/5days-unlimited-esim-data-plan/",
                "type": "official_store",
                "checked_at": EN_CHECKED_AT,
                "note": "USD list price · 5-day Unlimited (5–10 Mbps for the whole plan)",
            },
            {
                "provider": "Holafly",
                "url": "https://esim.holafly.com/esim-japan/",
                "type": "official_store",
                "checked_at": EN_CHECKED_AT,
                "note": "USD list price · 5-day Unlimited (daily threshold not published)",
            },
            {
                "provider": "Ubigi",
                "url": "https://cellulardata.ubigi.com/esim-japan/",
                "type": "official_store",
                "checked_at": EN_CHECKED_AT,
                "note": "USD list price · 8-day Unlimited (no 5-day plan; 10 GB / 7 days $14.00)",
            },
        ],
    },
    "en-vietnam-esim-7-days": {
        "blurb": (
            "Ubigi $21.00 · Airalo $22.00 · Yesim $26.95 · Saily $26.99 · Holafly $27.50 — all five sell an exact "
            "7-day Unlimited plan; high-speed allowances, throttled speeds, Vietnamese networks, hotspot limits, "
            "activation and refunds."
        ),
        "price_basis": {
            "type": "listed_price",
            "currency": "USD",
            "conditions": (
                "7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price "
                "before promo codes"
            ),
            "checked_at": "2026-12-26T23:00:00+09:00",
            "checked_at_kst": "2026-12-26 23:00 KST",
            "checked_at_utc": "2026-12-26T14:00Z",
            "destination": "Vietnam",
            "baseline_usage_days": 7,
            "travelers": 1,
            "tax": (
                "not confirmed — listed USD store price recorded as shown "
                "(Airalo terms state displayed prices include applicable VAT/GST)"
            ),
            "price_definition": (
                "Official store USD list price for one eSIM, one traveler, before promo codes; "
                "7-day trip; all five providers sell an exact 7-day Unlimited plan"
            ),
            "basis_line": (
                "Checked 2026-12-26 · USD · 7-day Vietnam eSIM plans · "
                "Sources: Ubigi, Airalo, Yesim, Saily, Holafly · Prices may change"
            ),
            "itemlist_order": ["Ubigi", "Airalo", "Yesim", "Saily", "Holafly"],
            "price_7day_usd": {
                "Ubigi": 21.00,
                "Airalo": 22.00,
                "Yesim": 26.95,
                "Saily": 26.99,
                "Holafly": 27.50,
            },
            "data_model": {
                "Ubigi": "unlimited_throttled",
                "Airalo": "unlimited_throttled",
                "Yesim": "unlimited_throttled",
                "Saily": "unlimited_throttled",
                "Holafly": "unlimited_throttled",
            },
            "throttled_speed": {
                "Ubigi": "2 Mbps after 20 GB total (whole plan)",
                "Airalo": "1 Mbps after 3 GB/day",
                "Yesim": "5–10 Mbps for the whole plan (no daily cap)",
                "Saily": "up to 1 Mbps after 7 GB/day",
                "Holafly": None,
            },
            "totals": {
                "all_five_7day_plans_usd": 124.44,
                "average_five_usd": 24.89,
                "gap_cheapest_to_most_expensive_usd": 6.50,
            },
            "excluded": ["Nomad", "Klook eSIM Vietnam (activity 123902)"],
        },
        "sources": [
            {
                "provider": "Airalo",
                "url": "https://www.airalo.com/vietnam-esim",
                "type": "official_store",
                "checked_at": "2026-12-26T23:00:00+09:00",
                "note": "USD list price · 7-day Unlimited (3 GB/day then 1 Mbps)",
            },
            {
                "provider": "Saily",
                "url": "https://saily.com/esim-vietnam/",
                "type": "official_store",
                "checked_at": "2026-12-26T23:00:00+09:00",
                "note": "USD list price · Unlimited duration set to 7 days (7 GB/day then up to 1 Mbps)",
            },
            {
                "provider": "Yesim",
                "url": "https://yesim.app/country/vietnam/7days-unlimited-esim-data-plan/",
                "type": "official_store",
                "checked_at": "2026-12-26T23:00:00+09:00",
                "note": "USD list price · 7-day Unlimited (5–10 Mbps for the whole plan)",
            },
            {
                "provider": "Holafly",
                "url": "https://esim.holafly.com/esim-vietnam/",
                "type": "official_store",
                "checked_at": "2026-12-26T23:00:00+09:00",
                "note": "USD list price · 7-day Unlimited (daily threshold not published; 7 GB hotspot on 7-day plan)",
            },
            {
                "provider": "Ubigi",
                "url": "https://cellulardata.ubigi.com/esim-vietnam/",
                "type": "official_store",
                "checked_at": "2026-12-26T23:00:00+09:00",
                "note": "USD list price · 7-day Unlimited (20 GB total then 2 Mbps)",
            },
        ],
    },
    "en-thailand-esim-7-days": {
        "blurb": (
            "Ubigi $20.00 · Airalo $20.00 · Yesim $20.90 · Saily $20.99 · Holafly $27.50 — all five sell an exact "
            "7-day Unlimited plan; high-speed allowances, throttled speeds, Thai networks, hotspot limits, "
            "activation and refunds."
        ),
        "price_basis": {
            "type": "listed_price",
            "currency": "USD",
            "conditions": (
                "7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price "
                "before promo codes"
            ),
            "checked_at": "2026-12-27T12:20:00+09:00",
            "checked_at_kst": "2026-12-27 12:20 KST",
            "checked_at_utc": "2026-12-27T03:20Z",
            "destination": "Thailand",
            "baseline_usage_days": 7,
            "travelers": 1,
            "tax": (
                "not confirmed — listed USD store price recorded as shown "
                "(Airalo terms state displayed prices include applicable VAT/GST)"
            ),
            "price_definition": (
                "Official store USD list price for one eSIM, one traveler, before promo codes; "
                "7-day trip; all five providers sell an exact 7-day Unlimited plan; "
                "tied providers ordered by published throttled speed"
            ),
            "basis_line": (
                "Checked 2026-12-27 · USD · 7-day Thailand eSIM plans · "
                "Sources: Ubigi, Airalo, Yesim, Saily, Holafly · Prices may change"
            ),
            "itemlist_order": ["Ubigi", "Airalo", "Yesim", "Saily", "Holafly"],
            "price_7day_usd": {
                "Ubigi": 20.00,
                "Airalo": 20.00,
                "Yesim": 20.90,
                "Saily": 20.99,
                "Holafly": 27.50,
            },
            "data_model": {
                "Ubigi": "unlimited_throttled",
                "Airalo": "unlimited_throttled",
                "Yesim": "unlimited_throttled",
                "Saily": "unlimited_throttled",
                "Holafly": "unlimited_throttled",
            },
            "throttled_speed": {
                "Ubigi": "2 Mbps after 25 GB total (whole plan)",
                "Airalo": "1 Mbps after 5 GB/day",
                "Yesim": "5–10 Mbps for the whole plan (no daily cap)",
                "Saily": "up to 1 Mbps after 7 GB/day",
                "Holafly": None,
            },
            "totals": {
                "all_five_7day_plans_usd": 109.39,
                "average_five_usd": 21.88,
                "gap_cheapest_to_most_expensive_usd": 7.50,
            },
            "excluded": ["Nomad", "Klook eSIM Thailand (activity 110438)"],
        },
        "sources": [
            {
                "provider": "Airalo",
                "url": "https://www.airalo.com/thailand-esim",
                "type": "official_store",
                "checked_at": "2026-12-27T12:20:00+09:00",
                "note": "USD list price · 7-day Unlimited (5 GB/day then 1 Mbps)",
            },
            {
                "provider": "Saily",
                "url": "https://saily.com/esim-thailand/",
                "type": "official_store",
                "checked_at": "2026-12-27T12:20:00+09:00",
                "note": "USD list price · Unlimited duration set to 7 days (7 GB/day then up to 1 Mbps)",
            },
            {
                "provider": "Yesim",
                "url": "https://yesim.app/country/thailand/7days-unlimited-esim-data-plan/",
                "type": "official_store",
                "checked_at": "2026-12-27T12:20:00+09:00",
                "note": "USD list price · 7-day Unlimited (5–10 Mbps for the whole plan)",
            },
            {
                "provider": "Holafly",
                "url": "https://esim.holafly.com/esim-thailand/",
                "type": "official_store",
                "checked_at": "2026-12-27T12:20:00+09:00",
                "note": "USD list price · 7-day Unlimited (daily threshold not published; 7 GB hotspot on 7-day plan)",
            },
            {
                "provider": "Ubigi",
                "url": "https://cellulardata.ubigi.com/esim-thailand/",
                "type": "official_store",
                "checked_at": "2026-12-27T12:20:00+09:00",
                "note": "USD list price · 7-day Unlimited (25 GB total then 2 Mbps)",
            },
        ],
    },
    "en-bangkok-tours-tickets": {
        "blurb": (
            "Chao Phraya Princess Dinner Cruise · King Power Mahanakhon SkyWalk · Damnoen Saduak Floating Market & "
            "Maeklong Railway Market · Ayutthaya day tour — Klook · Trip.com · KKday · Tiqets lowest listed USD prices, "
            "inclusions and cancellation terms."
        ),
        "price_basis": {
            "type": "listed_lowest",
            "currency": "USD",
            "conditions": (
                "Adult 1 · lowest listed ('from') price on each platform's English product page · "
                "currency switched to USD · before coupons/app discounts"
            ),
            "checked_at": EN_CHECKED_AT,
            "checked_at_kst": "2026-12-26 13:10 KST",
            "checked_at_utc": "2026-12-26T04:10Z",
            "adults": 1,
            "tax": "platform-listed 'from' price as displayed; checkout totals not verified",
            "price_definition": (
                "lowest listed adult price (from price) on each platform's English product page, "
                "currency switched to USD, before coupons/app discounts"
            ),
            "basis_line": (
                "Checked 2026-12-26 · USD · Adult ticket lowest listed price · "
                "Sources: Klook · Trip.com · KKday · Tiqets · Prices may change"
            ),
            "excluded_platforms": ["Viator", "GetYourGuide", "Agoda", "Booking.com"],
            "page_url_ko": f"{SITE_URL}bangkok-tours-tickets.html",
            "hreflang": {
                "ko": f"{SITE_URL}bangkok-tours-tickets.html",
                "en": f"{SITE_URL}en/bangkok-tours-tickets.html",
                "x-default": f"{SITE_URL}bangkok-tours-tickets.html",
            },
        },
        "sources": [
            {
                "provider": "Klook",
                "url": "https://www.klook.com/en-US/",
                "type": "ota_listing",
                "checked_at": EN_CHECKED_AT,
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Trip.com",
                "url": "https://www.trip.com/",
                "type": "ota_listing",
                "checked_at": EN_CHECKED_AT,
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "KKday",
                "url": "https://www.kkday.com/en-us/",
                "type": "ota_listing",
                "checked_at": EN_CHECKED_AT,
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Tiqets",
                "url": "https://www.tiqets.com/en/",
                "type": "ota_listing",
                "checked_at": EN_CHECKED_AT,
                "note": "English product page, currency switched to USD",
            },
        ],
    },
    "en-paris-tours-tickets": {
        "blurb": (
            "Louvre Museum from $44.65 · Eiffel Tower 2nd floor from $23.42 · Palace of Versailles Passport from $14.48 · "
            "Seine River 1-hour cruise from $10.93 — Klook · Trip.com · KKday · Tiqets lowest listed USD prices, "
            "inclusions, hours and cancellation terms."
        ),
        "price_basis": {
            "type": "listed_lowest",
            "currency": "USD",
            "conditions": (
                "Adult 1 ticket/tour · lowest listed ('from') price on each platform's English product page · "
                "currency switched to USD · non-EU/EEA resident rate where a platform splits prices by residency · "
                "before coupons/app discounts"
            ),
            "checked_at": "2026-12-27T14:20:00+09:00",
            "checked_at_kst": "2026-12-27 14:20 KST",
            "checked_at_utc": "2026-12-27T05:20Z",
            "checked_window_kst": "2026-12-27 14:06~14:21 KST",
            "adults": 1,
            "residency_basis": (
                "non-EU/EEA resident adult rate where a platform splits prices by residency "
                "(EU headline noted in the same cell)"
            ),
            "tax": "platform-listed 'from' price as displayed; checkout totals not verified",
            "price_definition": (
                "lowest listed adult price (from price) for one adult on each platform's English product page, "
                "currency switched to USD; non-EU/EEA adult rate where the platform splits prices by residency; "
                "before coupons/app discounts"
            ),
            "basis_line": (
                "Checked 2026-12-27 · USD · Adult 1 ticket/tour · Lowest listed price (non-EU resident rate where split) · "
                "Sources: Klook · Trip.com · KKday · Tiqets · Prices may change"
            ),
            "excluded_platforms": ["Viator", "GetYourGuide", "Agoda", "Booking.com"],
            "hreflang": {
                "en": f"{SITE_URL}en/paris-tours-tickets.html",
                "x-default": f"{SITE_URL}en/paris-tours-tickets.html",
            },
            "lowest_listed_usd": {
                "louvre-museum": {
                    "lowest": 44.65, "platform": "Trip.com",
                    "prices": {"Klook": 57.79, "Trip.com": 44.65, "KKday": 46.37, "Tiqets": 80.42},
                    "note": "KKday EU citizens/residents headline $35.33 (non-EU adult $46.37 used); Trip.com $41.82 'from' is a Big Bus pass, not a Louvre ticket",
                },
                "eiffel-tower": {
                    "lowest": 23.42, "platform": "Trip.com",
                    "prices": {"Klook": 32.15, "Trip.com": 23.42, "KKday": 24.63, "Tiqets": 32.17},
                    "note": "Trip.com and KKday lowest = by stairs; Klook and Tiqets lowest = 2nd floor by lift",
                },
                "palace-of-versailles": {
                    "lowest": 14.48, "platform": "Trip.com",
                    "prices": {"Klook": 19.29, "Trip.com": 14.48, "KKday": 28.92, "Tiqets": 23.59},
                    "note": "Klook EU resident headline $16.09 (non-EU late entrance $19.29 used; standard non-EU $21.45); Trip.com = afternoon entry, non-EEA, low season",
                },
                "seine-river-cruise": {
                    "lowest": 10.93, "platform": "Trip.com",
                    "prices": {"Klook": 18.25, "Trip.com": 10.93, "KKday": 13.92, "Tiqets": 18.23},
                    "note": "KKday headline $10.71 is per person in a 2-adult couple deal (single adult $13.92 used)",
                },
            },
            "total_of_lowest_usd": 93.48,
        },
        "sources": [
            {
                "provider": "Klook",
                "url": "https://www.klook.com/en-US/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T14:20:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Trip.com",
                "url": "https://www.trip.com/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T14:20:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "KKday",
                "url": "https://www.kkday.com/en-us/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T14:20:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Tiqets",
                "url": "https://www.tiqets.com/en/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T14:20:00+09:00",
                "note": "English product page, currency switched to USD",
            },
        ],
    },
    "en-london-tours-tickets": {
        "blurb": (
            "London Eye standard entry from $34.79 · The View from The Shard from $33.20 · "
            "Westminster Abbey entry from $40.95 · St Paul's Cathedral entry from $34.56 — "
            "Klook · Trip.com · KKday · Tiqets lowest listed USD prices, ticket tiers, hours and cancellation terms."
        ),
        "price_basis": {
            "type": "listed_lowest",
            "currency": "USD",
            "conditions": (
                "Adult 1 ticket · lowest listed ('from') price for the standard single admission ticket tier on "
                "each platform's English product page · currency switched to USD · before coupons/app discounts"
            ),
            "checked_at": "2026-12-27T18:15:00+09:00",
            "checked_at_kst": "2026-12-27 18:15 KST",
            "checked_at_utc": "2026-12-27T09:15Z",
            "checked_window_kst": "2026-12-27 18:06~18:18 KST",
            "checked_window_utc": "2026-12-27 09:06~09:18 UTC",
            "adults": 1,
            "ticket_tier_basis": (
                "standard single admission ticket (lowest listed adult price); Fast Track, all-ages promotional "
                "tickets, senior fares, combos and passes excluded or noted separately"
            ),
            "tax": "platform-listed 'from' price as displayed; checkout totals not verified",
            "price_definition": (
                "lowest listed adult price (from price) for one adult, standard entry tier, on each platform's "
                "English product page with currency set to USD; before coupons/app discounts"
            ),
            "basis_line": (
                "Checked 2026-12-27 · USD · Adult 1 ticket · Lowest listed price (standard entry tier) · "
                "Sources: Klook · Trip.com · KKday · Tiqets · Prices may change"
            ),
            "excluded_platforms": ["Viator", "GetYourGuide", "Agoda", "Booking.com"],
            "hreflang": {
                "en": f"{SITE_URL}en/london-tours-tickets.html",
                "x-default": f"{SITE_URL}en/london-tours-tickets.html",
            },
            "lowest_listed_usd": {
                "london-eye": {
                    "lowest": 34.79, "platform": "Klook",
                    "prices": {"Klook": 34.79, "Trip.com": 34.91, "KKday": 37.13, "Tiqets": 42.24},
                },
                "the-view-from-the-shard": {
                    "lowest": 33.20, "platform": "KKday",
                    "prices": {"Klook": 34.15, "Trip.com": 34.24, "KKday": 33.20, "Tiqets": 40.96},
                },
                "westminster-abbey": {
                    "lowest": 40.95, "platform": "Klook",
                    "prices": {"Klook": 40.95, "Trip.com": 40.96, "KKday": 40.97, "Tiqets": 40.96},
                },
                "st-pauls-cathedral": {
                    "lowest": 34.56, "platform": "Tiqets",
                    "prices": {"Klook": 34.59, "Trip.com": 34.67, "KKday": 34.57, "Tiqets": 34.56},
                },
            },
            "tier_notes": {
                "london-eye": (
                    "all four = standard timed entry (not Fast Track); Fast Track: Klook 56.29, KKday 56.34, "
                    "Trip.com multi-option from 56.50, Tiqets only bundled (108.79 / 1223.86); Tiqets entry excludes "
                    "fast-track entrance"
                ),
                "the-view-from-the-shard": (
                    "all four = general admission; Trip.com low is 'Individual' (age 4+, same price for all, 11% off "
                    "from 38.52), its separate 'Adult' ticket is 47.62; KKday 33.20 listing shows no rating; KKday's "
                    "other listing 102756 (30.73) is sold out; champagne upgrade KKday 46.05 / Klook 47.45"
                ),
                "westminster-abbey": (
                    "all four = timed admission ticket; KKday 40.97 explicitly includes multimedia audio guide; "
                    "Trip.com Adult 40.96 requires ticket collection; Tiqets header lists an audio guide while its "
                    "included list shows admission only; closed Sunday"
                ),
                "st-pauls-cathedral": (
                    "all four = standard admission incl. cathedral floor, crypt and dome galleries; KKday 34.57 "
                    "requires printed e-voucher exchanged at the ticket counter; KKday's second listing 604626 shows "
                    "'from 29.45' (senior fare; adult 33.29) — excluded; closed Sunday"
                ),
            },
            "total_of_lowest_usd": 143.50,
            "permanent_closures": {"sunday": ["westminster-abbey", "st-pauls-cathedral"]},
        },
        "sources": [
            {
                "provider": "Klook",
                "url": "https://www.klook.com/en-US/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T18:15:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Trip.com",
                "url": "https://www.trip.com/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T18:15:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "KKday",
                "url": "https://www.kkday.com/en/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T18:15:00+09:00",
                "note": "English product page, currency switched to USD",
            },
            {
                "provider": "Tiqets",
                "url": "https://www.tiqets.com/en/",
                "type": "ota_listing",
                "checked_at": "2026-12-27T18:15:00+09:00",
                "note": "English product page, currency switched to USD",
            },
        ],
    },
    "en-ai-shorts-editors": {
        "blurb": (
            "OpusClip $15/mo · Submagic $19/mo ($12/mo billed annually) · Vizard $29/mo · Klap $29/mo — "
            "credits vs clips vs videos, free tiers and trials, watermarks, export resolution and refunds, "
            "checked in USD on each official pricing page."
        ),
        "price_basis": {
            "type": "listed_price",
            "currency": "USD",
            "conditions": (
                "1 creator · entry paid plan of each tool · monthly and annual billing · USD list price before taxes"
            ),
            "checked_at": "2026-12-28T07:00:00+09:00",
            "checked_at_kst": "2026-12-28 07:00 KST",
            "checked_at_utc": "2026-12-27T22:00Z",
            "tax": "USD list price before tax; whether tax is added at checkout is not confirmed for every market",
            "price_definition": (
                "Official pricing page USD list price of each tool's entry paid plan, monthly and annual billing, "
                "for one creator, before tax"
            ),
            "basis_line": (
                "Checked 2026-12-28 · USD · AI video clipping & shorts editors · "
                "Sources: OpusClip, Submagic, Vizard, Klap official pricing pages · Prices may change"
            ),
            "entry_plan_usd": {
                "OpusClip": {"plan": "Starter", "monthly": 15.00, "annual_per_month": None},
                "Submagic": {"plan": "Starter", "monthly": 19.00, "annual_per_month": 12.00},
                "Vizard": {"plan": "Creator", "monthly": 29.00, "annual_per_month": 14.50},
                "Klap": {"plan": "Basic", "monthly": 29.00, "annual_per_month": 14.50},
            },
            "excluded": ["Captions (Mirage)"],
        },
        "sources": [
            {
                "provider": "OpusClip",
                "url": "https://www.opus.pro/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
            {
                "provider": "Submagic",
                "url": "https://www.submagic.co/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
            {
                "provider": "Vizard",
                "url": "https://vizard.ai/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
            {
                "provider": "Klap",
                "url": "https://klap.app/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and terms, USD",
            },
        ],
    },
    "en-ai-workflow-automation": {
        "blurb": (
            "Make.com Core $10.59/mo ($9/mo annual) · Pabbly Connect Standard $19/mo (lifetime plans from $349) · "
            "n8n Cloud Starter $24/mo ($20/mo annual) · Zapier Professional $29.99/mo ($19.99/mo annual) — "
            "credits vs tasks vs executions, free tiers, overage rules, integrations and refunds."
        ),
        "price_basis": {
            "type": "listed_price",
            "currency": "USD",
            "conditions": (
                "1 workspace · entry paid plan of each tool · monthly and annual billing · USD list price before taxes"
            ),
            "checked_at": "2026-12-28T07:00:00+09:00",
            "checked_at_kst": "2026-12-28 07:00 KST",
            "checked_at_utc": "2026-12-27T22:00Z",
            "tax": "USD list price before tax; whether tax is added at checkout is not confirmed for every market",
            "price_definition": (
                "Official pricing page USD list price of each tool's entry paid plan, monthly and annual billing, "
                "for one workspace, before tax"
            ),
            "basis_line": (
                "Checked 2026-12-28 · USD · AI workflow automation tools · "
                "Sources: Make.com, Pabbly Connect, n8n, Zapier official pricing pages and help centers · "
                "Prices may change"
            ),
            "entry_plan_usd": {
                "Make.com": {"plan": "Core", "monthly": 10.59, "annual_per_month": 9.00},
                "Pabbly Connect": {
                    "plan": "Standard", "monthly": 19.00, "annual_per_month": None,
                    "annual_note": "as low as $14/mo on the 3-year plan; yearly plans save up to 25%",
                },
                "n8n": {"plan": "Cloud Starter", "monthly": 24.00, "annual_per_month": 20.00},
                "Zapier": {"plan": "Professional", "monthly": 29.99, "annual_per_month": 19.99},
            },
        },
        "sources": [
            {
                "provider": "Make.com",
                "url": "https://www.make.com/en/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
            {
                "provider": "Pabbly Connect",
                "url": "https://www.pabbly.com/connect/pricing/",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and lifetime plans, USD",
            },
            {
                "provider": "n8n",
                "url": "https://n8n.io/pricing/",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
            {
                "provider": "Zapier",
                "url": "https://zapier.com/pricing",
                "type": "official_pricing",
                "checked_at": "2026-12-28T07:00:00+09:00",
                "note": "Official pricing page and help center, USD",
            },
        ],
    },
    'en-south-korea-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-28T12:20+09:00', 'checked_at_kst': '2026-12-28 12:20 KST', 'checked_at_utc': '2026-12-28T03:20Z', 'destination': 'South Korea', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'not confirmed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all five providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties)', 'basis_line': 'Checked 2026-12-28 · USD · 7-day South Korea eSIM plans · Sources: Airalo, Ubigi, Yesim, Saily, Holafly · Prices may change', 'price_usd': {'Airalo': 22.0, 'Ubigi': 25.0, 'Yesim': 26.95, 'Saily': 26.99, 'Holafly': 27.5}, 'data_model': {'Airalo': 'unlimited_throttled', 'Ubigi': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Holafly': 'unlimited_throttled'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day', 'Ubigi': '2 Mbps after 25 GB total (whole plan)', 'Yesim': '5–10 Mbps for the whole plan (no daily cap)', 'Saily': 'up to 1 Mbps after 7 GB/day', 'Holafly': None}, 'totals': {'all_five_7day_plans_usd': 128.44, 'average_five_usd': 25.69, 'gap_cheapest_to_most_expensive_usd': 5.5}, 'excluded': ['Nomad', 'Klook eSIM South Korea (activity 74292)']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/', 'type': 'official_store', 'checked_at': '2026-12-28T12:20+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/', 'type': 'official_store', 'checked_at': '2026-12-28T12:20+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/', 'type': 'official_store', 'checked_at': '2026-12-28T12:20+09:00', 'note': 'Official store page, USD'}, {'provider': 'Holafly', 'url': 'https://esim.holafly.com/', 'type': 'official_store', 'checked_at': '2026-12-28T12:20+09:00', 'note': 'Official store page, USD'}, {'provider': 'Ubigi', 'url': 'https://cellulardata.ubigi.com/', 'type': 'official_store', 'checked_at': '2026-12-28T12:20+09:00', 'note': 'Official store page, USD'}]},
    'en-usa-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-29T06:25+09:00', 'checked_at_kst': '2026-12-29 06:25 KST', 'checked_at_utc': '2026-12-28T21:25Z', 'destination': 'United States', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'not confirmed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); providers limited to Yesim, Airalo and Saily', 'basis_line': 'Checked 2026-12-29 · USD · 7-day United States eSIM plans · Sources: Yesim, Airalo, Saily · Prices may change', 'price_usd': {'Yesim': 22.33, 'Airalo': 24.0, 'Saily': 24.99}, 'data_model': {'Yesim': 'unlimited_throttled', 'Airalo': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap)', 'Airalo': '1 Mbps after 5 GB/day', 'Saily': 'up to 1 Mbps after 7 GB/day'}, 'totals': {'all_three_7day_plans_usd': 71.32, 'average_three_usd': 23.77, 'gap_cheapest_to_most_expensive_usd': 2.66}, 'excluded': ['Non-core eSIM brands (Ubigi, Holafly, Nomad — out of scope)', 'Marketplace eSIM listings (e.g. Klook)']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/', 'type': 'official_store', 'checked_at': '2026-12-29T06:25+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/', 'type': 'official_store', 'checked_at': '2026-12-29T06:25+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/', 'type': 'official_store', 'checked_at': '2026-12-29T06:25+09:00', 'note': 'Official store page, USD'}]},
    'en-europe-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-29T06:30+09:00', 'checked_at_kst': '2026-12-29 06:30 KST', 'checked_at_utc': '2026-12-28T21:30Z', 'destination': 'Europe', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'not confirmed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-29 · USD · 7-day Europe eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 25.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'throttled_speed': {'Airalo': '1 Mbps after 5 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset'}, 'totals': {'all_three_7day_plans_usd': 78.94, 'average_three_usd': 26.31, 'gap_cheapest_to_most_expensive_usd': 1.99}, 'excluded': ['Nomad Europe Travel eSIM', 'Holafly Europe eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/', 'type': 'official_store', 'checked_at': '2026-12-29T06:30+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/', 'type': 'official_store', 'checked_at': '2026-12-29T06:30+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/', 'type': 'official_store', 'checked_at': '2026-12-29T06:30+09:00', 'note': 'Official store page, USD'}]},
    'en-new-york-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': "Adult 1 ticket · lowest listed (from) price for the standard single admission ticket tier on each platform's English product page · currency switched to USD · before coupons/app discounts", 'checked_at': '2026-12-28T14:20+09:00', 'checked_at_kst': '2026-12-28 14:20 KST', 'checked_at_utc': '2026-12-28T05:20Z', 'checked_window_kst': '2026-12-28 14:09~14:26 KST', 'checked_window_utc': '2026-12-28 05:09~05:26 UTC', 'adults': 1, 'ticket_tier_basis': 'standard single admission ticket (lowest listed adult price) on Klook, KKday and Tiqets; Go City is a pass and is recorded separately (pass inclusion + per-attraction reference rate), not as a single-ticket price', 'tax': "platform-listed 'from' price as displayed; checkout totals not verified; Go City states all taxes and fees included", 'price_definition': "lowest listed adult price (from price) for one adult, standard entry tier, on each platform's English product page with currency set to USD; before coupons/app discounts; includes displayed limited-time promotions (Tiqets -10% on Edge and One World Observatory, Klook One World Observatory $47.95 -> $44.00, KKday Edge 14% off $55.53)", 'basis_line': 'Checked 2026-12-28 · USD · Adult 1 ticket · Lowest listed single-ticket price (standard entry tier) · Go City = pass inclusion, not a single ticket · Sources: Klook · KKday · Tiqets · Go City · Prices may change', 'excluded_platforms': ['Trip.com', 'Viator', 'GetYourGuide', 'Agoda', 'Booking.com'], 'hreflang': {'en': 'https://a2alabs.dev/en/new-york-tours-tickets.html', 'x-default': 'https://a2alabs.dev/en/new-york-tours-tickets.html'}, 'lowest_listed_usd': {'empire-state-building': {'lowest': 45.09, 'platform': 'Klook', 'prices': {'klook': 45.09, 'kkday': 50.08, 'tiqets': 50.08}}, 'top-of-the-rock': {'lowest': 38.89, 'platform': 'Klook', 'prices': {'klook': 38.89, 'kkday': 45.73, 'tiqets': 45.73}}, 'edge': {'lowest': 43.12, 'platform': 'Tiqets', 'prices': {'klook': 47.95, 'kkday': 47.91, 'tiqets': 43.12}}, 'one-world-observatory': {'lowest': 43.11, 'platform': 'Tiqets', 'prices': {'klook': 44.0, 'kkday': 47.0, 'tiqets': 43.11}}}, 'total_of_lowest': 170.21}, 'sources': [{'provider': 'Klook', 'url': 'https://www.klook.com/en-US/', 'type': 'ota_listing', 'checked_at': '2026-12-28T14:20+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-28T14:20+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-28T14:20+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'Go City', 'url': 'https://gocity.com/en/', 'type': 'official_pass', 'checked_at': '2026-12-28T14:20+09:00', 'note': 'English product page, currency switched to USD'}]},
    'en-dubai-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': "Adult 1 ticket · lowest listed (from) price for the standard single admission ticket tier on each platform's English product page · currency switched to USD · before coupons/app discounts", 'checked_at': '2026-12-28T18:15+09:00', 'checked_at_kst': '2026-12-28 18:15 KST', 'checked_at_utc': '2026-12-28T09:15Z', 'checked_window_kst': '2026-12-28 18:08~18:23 KST', 'checked_window_utc': '2026-12-28 09:08~09:23 UTC', 'adults': 1, 'ticket_tier_basis': 'standard single admission ticket (lowest listed adult price) on Klook, KKday and Tiqets; Go City is a pass and is recorded separately (pass inclusion + per-attraction reference rate), not as a single-ticket price', 'tax': "platform-listed 'from' price as displayed; checkout totals not verified; Go City states all taxes and fees included", 'price_definition': "lowest listed adult price (from price) for one adult, standard entry tier, on each platform's English product page with currency set to USD; before coupons/app discounts; includes displayed limited-time discounts (Tiqets 5% off The View at The Palm $31.31 -> $29.75 and Dubai Aquarium $56.91 -> $54.19; Klook retail marks Burj Khalifa from $49.25, The View $31.35 -> $24.50, Dubai Frame $14.29 -> $12.79, Aquarium $56.90 -> $54.19)", 'basis_line': 'Checked 2026-12-28 · USD · Adult 1 ticket · Lowest listed single-ticket price (standard entry tier) · Go City = pass inclusion, not a single ticket · Sources: Klook · KKday · Tiqets · Go City · Prices may change', 'excluded_platforms': ['Trip.com', 'Viator', 'GetYourGuide', 'Agoda', 'Booking.com'], 'hreflang': {'en': 'https://a2alabs.dev/en/dubai-tours-tickets.html', 'x-default': 'https://a2alabs.dev/en/dubai-tours-tickets.html'}, 'lowest_listed_usd': {'burj-khalifa': {'lowest': 49.25, 'platform': 'Klook', 'prices': {'klook': 49.25, 'kkday': 51.41, 'tiqets': 51.48}}, 'dubai-frame': {'lowest': 12.79, 'platform': 'Klook', 'prices': {'klook': 12.79, 'kkday': 13.07, 'tiqets': 14.3}}, 'view-at-the-palm': {'lowest': 24.5, 'platform': 'Klook', 'prices': {'klook': 24.5, 'kkday': 31.31, 'tiqets': 29.75}}, 'dubai-aquarium': {'lowest': 54.19, 'platform': 'Klook, KKday and Tiqets (three-way tie)', 'prices': {'klook': 54.19, 'kkday': 54.19, 'tiqets': 54.19}}}, 'total_of_lowest': 140.73}, 'sources': [{'provider': 'Klook', 'url': 'https://www.klook.com/en-US/', 'type': 'ota_listing', 'checked_at': '2026-12-28T18:15+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-28T18:15+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-28T18:15+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'Go City', 'url': 'https://gocity.com/en/', 'type': 'official_pass', 'checked_at': '2026-12-28T18:15+09:00', 'note': 'English product page, currency switched to USD'}]},
    'en-bali-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': "Adult 1 ticket · lowest listed (from) price for the standard single admission ticket tier on each platform's English product page · currency switched to USD · before coupons/app discounts", 'checked_at': '2026-12-29T07:10+09:00', 'checked_at_kst': '2026-12-29 07:10 KST', 'checked_at_utc': '2026-12-28T22:10Z', 'checked_window_kst': '2026-12-29 06:25~07:15 KST', 'checked_window_utc': '2026-12-28 21:25~22:15 UTC', 'adults': 1, 'ticket_tier_basis': 'standard single admission ticket for a non-resident (tourist) adult (lowest listed price) on Klook, KKday and Tiqets; Indonesian-resident (KTP) rates, higher tiers, add-ons, passes and test/sold-out listings excluded', 'tax': "platform-listed 'from' price as displayed; checkout totals not verified", 'price_definition': "lowest listed adult price for one adult, standard entry tier, non-resident ticket, on each platform's English product page with currency set to USD; before coupons/app discounts; includes displayed seasonal prices (Klook Waterbom Low Season $33.95 / High and Peak from $34.15; Tiqets Waterbom High and Peak $33.87, $33.99 on 1 Jan 2027) and Klook's long-validity vouchers (GWK valid until 31 Aug 2027, Bali Zoo valid until 31 Mar 2027)", 'basis_line': 'Checked 2026-12-29 · USD · Adult 1 ticket · Lowest listed single-ticket price (standard entry tier, non-resident) · Klook · KKday · Tiqets only — Go City has no Bali pass · Sources: Klook · KKday · Tiqets · Prices may change', 'excluded_platforms': ['Trip.com', 'Viator', 'GetYourGuide', 'Agoda', 'Booking.com'], 'hreflang': {'en': 'https://a2alabs.dev/en/bali-tours-tickets.html', 'x-default': 'https://a2alabs.dev/en/bali-tours-tickets.html'}, 'lowest_listed_usd': {'waterbom-bali': {'lowest': 33.87, 'platform': 'Tiqets', 'prices': {'klook': 33.95, 'kkday': 34.13, 'tiqets': 33.87}}, 'gwk-cultural-park': {'lowest': 8.13, 'platform': 'KKday', 'prices': {'klook': 8.15, 'kkday': 8.13, 'tiqets': 8.98}}, 'uluwatu-kecak': {'lowest': 7.05, 'platform': 'Klook', 'prices': {'klook': 7.05, 'kkday': 7.31, 'tiqets': 8.74}}, 'bali-zoo': {'lowest': 19.12, 'platform': 'Tiqets', 'prices': {'klook': 19.15, 'kkday': None, 'tiqets': 19.12}}}, 'totals': {'four_lowest': 68.17, 'four_lowest_breakdown': 'Tiqets Waterbom 33.87 + KKday GWK 8.13 + Klook Kecak 7.05 + Tiqets Bali Zoo 19.12 = 68.17 (first two add up to 42.00)', 'klook_all_four': 68.3, 'klook_delta': 0.13, 'tiqets_all_four': 70.71, 'tiqets_delta': 2.54, 'kkday_three_live': 49.57, 'kkday_three_plus_tiqets_zoo': 68.69, 'kkday_plus_zoo_delta': 0.52, 'gocity_bali_pass': None}}, 'sources': [{'provider': 'Klook', 'url': 'https://www.klook.com/en-US/', 'type': 'ota_listing', 'checked_at': '2026-12-29T07:10+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-29T07:10+09:00', 'note': 'English product page, currency switched to USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-29T07:10+09:00', 'note': 'English product page, currency switched to USD'}]},
    'en-opusclip-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 creator · OpusClip plans (Free, Starter, Pro, Business) · USD list price before tax', 'checked_at': '2026-12-28T18:30:00+09:00', 'checked_at_kst': '2026-12-28 18:30 KST', 'checked_at_utc': '2026-12-28T09:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price of each OpusClip plan (Free credits, Starter, Pro monthly/annual per pack, Business custom), before tax', 'basis_line': 'Checked 2026-12-28 · USD · OpusClip pricing plans (Free · Starter · Pro · Business) · Source: opus.pro/pricing and help center · Prices may change'}, 'sources': [{'provider': 'OpusClip', 'url': 'https://www.opus.pro/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-28T18:30:00+09:00', 'note': 'Official pricing page and help center, USD'}]},
    'en-make-com-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 workspace · Make.com plans (Free, Core, Pro, Teams, Enterprise) · USD list price before tax', 'checked_at': '2026-12-28T18:30:00+09:00', 'checked_at_kst': '2026-12-28 18:30 KST', 'checked_at_utc': '2026-12-28T09:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price of each Make.com plan (Free, Core, Pro, Teams, Enterprise), monthly and annual billing, before tax', 'basis_line': 'Checked 2026-12-28 · USD · Make.com pricing plans (Free · Core · Pro · Teams · Enterprise) · Source: make.com/pricing and help center · Prices may change'}, 'sources': [{'provider': 'Make.com', 'url': 'https://www.make.com/en/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-28T18:30:00+09:00', 'note': 'Official pricing page and help center, USD'}]},
    'en-global-esim-30-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '30-day global eSIM plans · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-28T18:30:00+09:00', 'checked_at_kst': '2026-12-28 18:30 KST', 'checked_at_utc': '2026-12-28T09:30Z', 'destination': 'Global (multi-country)', 'baseline_usage_days': 30, 'travelers': 1, 'tax': 'not confirmed — USD store price recorded as listed; sales tax/VAT at checkout not verified', 'price_definition': 'Official store USD list price for one eSIM, one traveler, 30-day global plans, before promo codes', 'basis_line': 'Checked 2026-12-28 · USD · Global 30-day eSIM plans · Sources: Airalo, Yesim, Saily official stores · Prices may change'}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/global-esim', 'type': 'official_store', 'checked_at': '2026-12-28T18:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/global/global-package-esim/', 'type': 'official_store', 'checked_at': '2026-12-28T18:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-global/', 'type': 'official_store', 'checked_at': '2026-12-28T18:30:00+09:00', 'note': 'Official store page, USD'}]},
    "en-taiwan-esim-7-days": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T06:30:00+09:00', 'checked_at_kst': '2026-12-30 06:30 KST', 'checked_at_utc': '2026-12-29T21:30Z', 'destination': 'Taiwan', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Taiwan eSIM plans · Sources: Yesim, Saily, Airalo · Prices may change', 'price_usd': {'Yesim': 20.9, 'Saily': 26.99, 'Airalo': 27.0}, 'data_model': {'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Airalo': 'unlimited_throttled'}, 'high_speed_data': {'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Taiwan reset time Not disclosed on the plan page)', 'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)', 'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset'}, 'totals': {'all_three_7day_plans_usd': 74.89, 'average_three_usd': 24.96, 'gap_cheapest_to_most_expensive_usd': 6.1, 'gap_yesim_to_saily_usd': 6.09, 'gap_saily_to_airalo_usd': 0.01}, 'excluded': ['Nomad Taiwan Travel eSIM', 'Ubigi Taiwan eSIM', 'Holafly Taiwan eSIM']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/country/taiwan/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-taiwan/', 'type': 'official_store', 'checked_at': '2026-12-30T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/taiwan-esim', 'type': 'official_store', 'checked_at': '2026-12-30T06:30:00+09:00', 'note': 'Official store page, USD'}]},
    "en-rome-tours-tickets": {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': 'lowest listed adult single-ticket price for the standard entry tier on Klook, KKday and Tiqets; Go City is a pass (Rome Explorer Pass, 2-7 choices) and is recorded separately (inclusion + per-attraction rate on the 4-choice pass), not as a single-ticket price', 'checked_at': '2026-12-30T06:55:00+09:00', 'checked_at_kst': '2026-12-30 06:55 KST', 'checked_at_utc': '2026-12-29T21:55Z', 'checked_window_kst': '2026-12-30 06:20~06:55 KST', 'checked_window_utc': '2026-12-29 21:20~21:55 UTC', 'adults': 1, 'tax': "platform-listed 'from' price as displayed; checkout totals not verified; Go City states all taxes and fees included", 'price_definition': "lowest listed adult price for one adult, standard entry tier, on each platform's English page with currency USD; before coupons/app discounts (KKday APP5OFF not applied); KKday and Tiqets read on the live product pages (package options opened), Klook read on Klook's own English destination pages because its live product pages were blocked to our browser at check (package tiers Not disclosed)", 'basis_line': 'Checked 2026-12-30 · USD · Adult 1 ticket · Lowest listed single-ticket price (standard entry tier) on Klook · KKday · Tiqets — Go City compared as the Rome Explorer Pass ($157 for 4 choices), not a single ticket · Sources: Klook · KKday · Tiqets · Go City · Prices may change', 'excluded_platforms': ['Trip.com', 'Viator', 'GetYourGuide', 'Agoda', 'Booking.com'], 'hreflang': {'en': 'https://a2alabs.dev/en/rome-tours-tickets.html', 'x-default': 'https://a2alabs.dev/en/rome-tours-tickets.html'}, 'lowest_listed_usd': {'colosseum-roman-forum-palatine-hill': {'lowest': 27.31, 'platform': 'KKday', 'prices': {'klook': 39.29, 'kkday': 27.31, 'tiqets': 39.47}, 'gocity': {'included_in': 'Rome Explorer Pass (2-7 choices)', 'per_attraction_on_4choice_explorer': 39.25, 'without_a_pass_up_to': 48.02, 'booking': 'up to 3 days ahead on Touristation website; full names match passport; pass activated 72 hours before; no cancellation; tour times 12:00, 12:30, 13:00; closed 1 Jan; 3.7 stars, 78 reviews'}}, 'vatican-museums-sistine-chapel': {'lowest': 22.32, 'platform': 'KKday', 'prices': {'klook': 33.09, 'kkday': 22.32, 'tiqets': 46.93}, 'gocity': {'included_in': 'Rome Explorer Pass (2-7 choices)', 'per_attraction_on_4choice_explorer': 39.25, 'without_a_pass_up_to': 62.96, 'booking': 'up to 2 days ahead on Touristation website; full names match passport; pass activated 48 hours before; no cancellation; 09:00-17:00; closed 1 Jan, 6 Jan, 11 Feb, 1 May, 15 Aug, 1 Nov; 4.1 stars, 46 reviews'}}, 'castel-sant-angelo': {'lowest': 27.63, 'platform': 'KKday', 'prices': {'klook': 27.79, 'kkday': 27.63, 'tiqets': 30.93}, 'gocity': {'included_in': 'Rome Explorer Pass (2-7 choices)', 'per_attraction_on_4choice_explorer': 39.25, 'without_a_pass_up_to': 39.48, 'booking': "no need to pre-book: book on first day in Rome at Touristation Concierge desk, Piazza d'Aracoeli 16 (ticket pickup there); Go City lists 09:00-17:00 daily; 4.0 stars, 9 reviews"}}, 'pantheon': {'lowest': 11.69, 'platform': 'KKday', 'prices': {'klook': 12.09, 'kkday': 11.69, 'tiqets': 12.0}, 'gocity': {'included_in': 'Rome Explorer Pass (2-7 choices)', 'per_attraction_on_4choice_explorer': 39.25, 'without_a_pass_up_to': 19.21, 'booking': "book on first day in Rome at Touristation Concierge desk, Piazza d'Aracoeli 16; ticket pickup there; meeting point Piazza Navona 25 (Touristation Navona office); tour times Mon-Sat 09:00, 12:30, 14:30, 16:00; Sun 12:00-17:00 hourly; closed 1 Jan; 3.7 stars, 9 reviews"}}}, 'total_of_lowest': 88.95}, 'sources': [{'provider': 'Klook', 'url': 'https://www.klook.com/en-US/destination/c92-rome/', 'type': 'ota_listing', 'checked_at': '2026-12-30T06:55:00+09:00', 'note': 'English destination pages (web fetch; product pages blocked), currency USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T06:55:00+09:00', 'note': 'English product page, currency set to USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-30T06:55:00+09:00', 'note': 'English product page, currency set to USD'}, {'provider': 'Go City', 'url': 'https://gocity.com/en/rome/passes', 'type': 'official_pass', 'checked_at': '2026-12-30T06:55:00+09:00', 'note': 'Official pass page, currency set to USD'}]},
    "en-barcelona-tours-tickets": {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': 'standard adult single admission ticket (lowest listed price) on KKday and Tiqets; higher tiers (tower access, Casa Batlló Silver/Gold/Platinum, evening/early tickets, Sunset Entry, guided tours), youth/senior age-band rates, passes/bundles and other sights excluded; Go City shown separately as a pass, not a single ticket', 'checked_at': '2026-12-30T06:40:00+09:00', 'checked_at_kst': '2026-12-30 06:40 KST', 'checked_at_utc': '2026-12-29T21:40Z', 'checked_window_kst': '2026-12-30 06:15~06:40 KST', 'checked_window_utc': '2026-12-29 21:15~21:40 UTC', 'adults': 1, 'tax': "platform-listed 'from' price as displayed; checkout totals not verified; Go City pass prices are 'all taxes and fees included'", 'price_definition': "lowest listed adult price for one adult, standard entry tier, on each platform's English product page with currency set to USD (KKday header currency KRW -> USD; Tiqets EN/USD; Go City currency EUR -> USD); before coupons/app discounts (KKday APP5OFF 5% not applied)", 'basis_line': 'Checked 2026-12-30 · USD · Adult 1 ticket · Lowest listed adult single-ticket price (standard entry tier) on KKday and Tiqets · Go City Barcelona pass prices compared separately · Sources: KKday · Tiqets · Go City · Klook not included (HTTP 403 block at check) · Prices may change', 'excluded_platforms': ['Trip.com', 'Viator', 'GetYourGuide', 'Agoda', 'Booking.com'], 'hreflang': {'en': 'https://a2alabs.dev/en/barcelona-tours-tickets.html', 'x-default': 'https://a2alabs.dev/en/barcelona-tours-tickets.html'}, 'lowest_listed_usd': {'sagrada-familia': {'lowest': 35.92, 'platform': 'KKday', 'prices': {'kkday': 35.92, 'tiqets': 36.05, 'gocity_without_a_pass': 84}, 'gocity': None}, 'park-guell': {'lowest': 23.27, 'platform': 'KKday', 'prices': {'kkday': 23.27, 'tiqets': 23.36, 'gocity_without_a_pass': 38}, 'gocity': None}, 'casa-batllo': {'lowest': 26.57, 'platform': 'KKday', 'prices': {'kkday': 26.57, 'tiqets': 33.07, 'gocity_without_a_pass': 37}, 'gocity': None}, 'la-pedrera': {'lowest': 30.82, 'platform': 'KKday', 'prices': {'kkday': 30.82, 'tiqets': 30.93, 'gocity_without_a_pass': 36}, 'gocity': None}}, 'totals': {'four_lowest_kkday': 116.58, 'four_lowest_breakdown': 'KKday Sagrada Familia 35.92 + Park Guell 23.27 + Casa Batllo 26.57 + La Pedrera 30.82 = 116.58', 'tiqets_all_four': 123.41, 'tiqets_delta': 6.83, 'per_item_gaps': {'sagrada-familia': 0.13, 'park-guell': 0.09, 'casa-batllo': 6.5, 'la-pedrera': 0.11}, 'gocity': {'essentials_plus_la_pedrera_single': 127.82, 'essentials_plus_la_pedrera_delta': 11.24, 'essentials_vs_three_singles': {'three_singles_kkday': 85.76, 'delta': 11.24}, 'explorer_3_plus_la_pedrera': 155.82, 'explorer_4_plus_la_pedrera': 171.82, 'explorer_4_plus_la_pedrera_delta': 55.24, 'all_inclusive_2_days': 206, 'all_inclusive_delta': 89.42, 'without_a_pass_sum': 195}}, 'platform_blocked': {'klook': {'status': 'not verified', 'evidence': 'HTTP 403 automated-traffic block (DataDome) on klook.com/en-US product page, home page, alternate locale, fresh session and shell curl; no Klook price, column, button or placeholder on the page'}}, 'gocity': {'pass_prices_usd': {'essentials_from': 97, 'explorer': {'3': 125, '4': 141, '5': 174, '6': 195, '7': 217}, 'all_inclusive': {'2': 206, '3': 250, '4': 293, '5': 326}}, 'attraction_counts': {'essentials': 13, 'explorer': 49, 'all_inclusive': 56, 'attractions_page_results': 57}, 'without_a_pass_reference': {'casa-batllo': 37, 'sagrada-familia-guided-tour': 84, 'park-guell-hosted-entry': 38, 'la-pedrera': 36, 'sum': 195}, 'inclusion': {'casa-batllo': 'all passes (Blue Ticket, no rooftop, pass entry until 6PM)', 'sagrada-familia-guided-tour': 'all passes (guided tour, booking required)', 'park-guell-hosted-entry': 'all passes (hosted entry, booking required)', 'la-pedrera': "All-Inclusive only per pass comparison chart; La Pedrera attraction page says all three passes — conflict on Go City's own site"}, 'free_cancellation': 'within 90 days of purchase if unused', 'note': "Go City is a pass, not a single ticket: the Go City column shows pass inclusion and Go City's own 'without a pass' values, never a ticket price"}}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T06:40:00+09:00', 'note': 'English product page, currency set to USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-30T06:40:00+09:00', 'note': 'English product page, currency set to USD'}, {'provider': 'Go City', 'url': 'https://gocity.com/en/barcelona/passes', 'type': 'official_pass', 'checked_at': '2026-12-30T06:40:00+09:00', 'note': 'Official pass page, currency set to USD'}]},
    "en-ai-voice-generators-free-plans": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 creator · ElevenLabs, Murf, Cartesia free plans and entry paid plans · PlayHT shut down · USD list price before tax', 'checked_at': '2026-12-29T22:10:00+09:00', 'checked_at_kst': '2026-12-29 22:10 KST', 'checked_at_utc': '2026-12-29T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing and terms page USD list price for one creator: free plan allowance and the cheapest paid plan that grants a commercial licence, before tax', 'basis_line': 'Checked 2026-12-29 · USD · AI voice generators free plans & commercial use (ElevenLabs · Murf · Cartesia; PlayHT shut down) · Sources: official pricing pages and help centres · Prices may change'}, 'sources': [{'provider': 'ElevenLabs', 'url': 'https://elevenlabs.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, help centre and terms of use, USD'}, {'provider': 'Murf', 'url': 'https://murf.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and help centre, USD'}, {'provider': 'Cartesia', 'url': 'https://www.cartesia.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and terms, USD'}, {'provider': 'PlayHT', 'url': 'https://web.archive.org/web/20260310162301/https://play.ht/', 'type': 'official_archive', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Archived homepage (service shut down), archived'}]},
    "en-ai-avatar-video-pricing": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 creator · HeyGen, Synthesia, D-ID free plans and entry paid plans · USD list price before tax', 'checked_at': '2026-12-29T22:10:00+09:00', 'checked_at_kst': '2026-12-29 22:10 KST', 'checked_at_utc': '2026-12-29T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': "Official pricing page USD list price for one creator: free plan, entry paid plan and the per-minute cost derived from each plan's credit allowance, before tax", 'basis_line': 'Checked 2026-12-29 · USD · AI avatar video pricing (HeyGen · Synthesia · D-ID) · Sources: official pricing pages and help centres · Prices may change'}, 'sources': [{'provider': 'HeyGen', 'url': 'https://www.heygen.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, help centre and terms, USD'}, {'provider': 'Synthesia', 'url': 'https://www.synthesia.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and help centre, USD'}, {'provider': 'D-ID', 'url': 'https://www.d-id.com/pricing/studio/', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, USD'}]},
    "en-ai-meeting-notes-free-limits": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 user · Otter, Fireflies, Fathom free plans and entry paid plans · USD list price before tax', 'checked_at': '2026-12-29T22:10:00+09:00', 'checked_at_kst': '2026-12-29 22:10 KST', 'checked_at_utc': '2026-12-29T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for one user: free plan limits (transcription minutes, storage, AI notes) and the entry paid plan, before tax', 'basis_line': 'Checked 2026-12-29 · USD · AI meeting notes free limits (Otter · Fireflies · Fathom) · Sources: official pricing pages and help centres · Prices may change'}, 'sources': [{'provider': 'Otter', 'url': 'https://otter.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, USD'}, {'provider': 'Fireflies', 'url': 'https://fireflies.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and help centre, USD'}, {'provider': 'Fathom', 'url': 'https://www.fathom.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and help centre, USD'}]},
    "en-ai-coding-tools-usage-limits": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 developer · GitHub Copilot, Cursor (The X Subscription), Windsurf (Devin Desktop) · USD list price before tax', 'checked_at': '2026-12-29T22:10:00+09:00', 'checked_at_kst': '2026-12-29 22:10 KST', 'checked_at_utc': '2026-12-29T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for one developer: plan prices and included usage credits/limits, before tax', 'basis_line': 'Checked 2026-12-29 · USD · AI coding tool usage limits (GitHub Copilot · Cursor · Windsurf) · Sources: official pricing and docs pages · Prices may change'}, 'sources': [{'provider': 'GitHub Copilot', 'url': 'https://github.com/features/copilot/plans', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official plans page and docs, USD'}, {'provider': 'Cursor', 'url': 'https://cursor.com/help/account-and-billing/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official help pricing page, USD'}, {'provider': 'Windsurf (Devin Desktop)', 'url': 'https://devin.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and FAQ, USD'}]},
    "en-ai-image-generators-free-commercial": {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '1 creator · Ideogram, Leonardo, Adobe Firefly, Midjourney free plans/credits and entry paid plans · USD list price before tax', 'checked_at': '2026-12-29T22:10:00+09:00', 'checked_at_kst': '2026-12-29 22:10 KST', 'checked_at_utc': '2026-12-29T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for one creator: free plan/credit allowance, watermark and commercial-use terms, and the entry paid plan, before tax', 'basis_line': 'Checked 2026-12-29 · USD · AI image generators free plans, watermarks & commercial use (Ideogram · Leonardo · Adobe Firefly · Midjourney) · Sources: official pricing pages, FAQs and terms · Prices may change'}, 'sources': [{'provider': 'Ideogram', 'url': 'https://ideogram.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, FAQ and docs, USD'}, {'provider': 'Leonardo', 'url': 'https://leonardo.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page, help centre and terms, USD'}, {'provider': 'Adobe Firefly', 'url': 'https://www.adobe.com/products/firefly/plans.html', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official plans page and FAQ, USD'}, {'provider': 'Midjourney', 'url': 'https://www.midjourney.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-29T22:10:00+09:00', 'note': 'Official pricing page and docs, USD'}]},
    'en-ai-calorie-tracking-apps-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI calorie tracking · Cal AI · MacroFactor · Cronometer · USD list price before tax', 'checked_at': '2026-12-30T19:30:00+09:00', 'checked_at_kst': '2026-12-30 19:30 KST', 'checked_at_utc': '2026-12-30T10:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 19:30 KST · USD · AI calorie tracking apps · Sources: calai.app, macrofactor.com, cronometer.com, support.cronometer.com · official sites, FAQ, pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Cal AI', 'url': 'https://www.calai.app/', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'MacroFactor', 'url': 'https://macrofactor.com/macrofactor/price/', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cronometer', 'url': 'https://cronometer.com/gold/', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ai-dictation-apps-free-limits': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI dictation free limits · Wispr Flow · Superwhisper · Aqua Voice · USD list price before tax', 'checked_at': '2026-12-30T19:30:00+09:00', 'checked_at_kst': '2026-12-30 19:30 KST', 'checked_at_utc': '2026-12-30T10:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 19:30 KST · USD · AI dictation apps free limits · Sources: wisprflow.ai, docs.wisprflow.ai, superwhisper.com, aquavoice.com · official pricing, help and refund pages · Prices may change'}, 'sources': [{'provider': 'Wispr Flow', 'url': 'https://wisprflow.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Superwhisper', 'url': 'https://superwhisper.com/docs/billing/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aqua Voice', 'url': 'https://aquavoice.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ai-language-learning-apps-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI language learning · Duolingo · Speak · Babbel · USD list price before tax', 'checked_at': '2026-12-30T19:30:00+09:00', 'checked_at_kst': '2026-12-30 19:30 KST', 'checked_at_utc': '2026-12-30T10:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 19:30 KST · USD · AI language learning · Sources: duolingo.com, investors.duolingo.com, sec.gov, speak.com, help.speak.com, my.babbel.com, babbel.com · official pricing, help and terms pages · Prices may change'}, 'sources': [{'provider': 'Duolingo', 'url': 'https://www.duolingo.com/plus', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Speak', 'url': 'https://www.speak.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Babbel', 'url': 'https://my.babbel.com/en/prices', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-antivirus-renewal-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Antivirus · Norton 360 · McAfee Total Protection · Bitdefender Total Security · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · Antivirus · Sources: shop.norton.com, us.norton.com, mcafee.com, bitdefender.com · official product, pricing and renewal pages · Prices may change'}, 'sources': [{'provider': 'Norton', 'url': 'https://us.norton.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'McAfee', 'url': 'https://www.mcafee.com/en-us/antivirus.html', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bitdefender', 'url': 'https://www.bitdefender.com/en-us/consumer/total-security', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-budgeting-apps-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Budgeting apps · YNAB · Monarch Money · Rocket Money · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · Budgeting apps · Sources: ynab.com, monarchmoney.com, rocketmoney.com, help.rocketmoney.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'YNAB', 'url': 'https://www.ynab.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Monarch Money', 'url': 'https://www.monarchmoney.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Rocket Money', 'url': 'https://www.rocketmoney.com/learn/personal-finance/how-much-does-rocket-money-cost', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-buzzsprout-vs-transistor-vs-podbean': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Podcast hosting pricing · upload hours, downloads and storage · USD list price before tax', 'checked_at': '2026-12-30T20:35:00+09:00', 'checked_at_kst': '2026-12-30 20:35 KST', 'checked_at_utc': '2026-12-30T11:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:35 KST · USD · Podcast hosting plans and limits · Sources: buzzsprout.com, transistor.fm, podbean.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Buzzsprout', 'url': 'https://www.buzzsprout.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Transistor', 'url': 'https://transistor.fm/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Podbean', 'url': 'https://www.podbean.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-calendly-vs-cal-com-vs-savvycal': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Scheduling link pricing · free tiers and per-seat plans · USD list price before tax', 'checked_at': '2026-12-30T20:35:00+09:00', 'checked_at_kst': '2026-12-30 20:35 KST', 'checked_at_utc': '2026-12-30T11:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:35 KST · USD · Scheduling link free tiers and per-seat pricing · Sources: calendly.com, cal.com, savvycal.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Calendly', 'url': 'https://calendly.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cal.com', 'url': 'https://cal.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'SavvyCal', 'url': 'https://savvycal.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-cloud-storage-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Cloud storage · Google One · iCloud+ · Dropbox · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · Cloud storage · Sources: one.google.com, apple.com/icloud, dropbox.com · official plans pages · Prices may change'}, 'sources': [{'provider': 'Google One', 'url': 'https://one.google.com/about/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple iCloud+', 'url': 'https://www.apple.com/icloud/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dropbox', 'url': 'https://www.dropbox.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-e-signature-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'E-signature · DocuSign · Dropbox Sign · PandaDoc · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · E-signature · Sources: docusign.com, sign.dropbox.com, help.dropbox.com, pandadoc.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'DocuSign', 'url': 'https://www.docusign.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dropbox Sign', 'url': 'https://sign.dropbox.com/products/dropbox-sign/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PandaDoc', 'url': 'https://www.pandadoc.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-hcaptcha-vs-turnstile-vs-recaptcha': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Bot protection pricing · CAPTCHA free tiers and volume rates · USD list price before tax', 'checked_at': '2026-12-30T20:35:00+09:00', 'checked_at_kst': '2026-12-30 20:35 KST', 'checked_at_utc': '2026-12-30T11:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:35 KST · USD · CAPTCHA and bot-protection pricing · Sources: cloudflare.com, hcaptcha.com, cloud.google.com · official pricing and plans pages · Prices may change'}, 'sources': [{'provider': 'hCaptcha', 'url': 'https://www.hcaptcha.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cloudflare Turnstile', 'url': 'https://developers.cloudflare.com/turnstile/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google reCAPTCHA', 'url': 'https://cloud.google.com/security/products/recaptcha', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-object-storage-egress-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Object storage pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · object storage egress and minimum charges · Sources: backblaze.com, developers.cloudflare.com, wasabi.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Backblaze B2', 'url': 'https://www.backblaze.com/cloud-storage/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cloudflare R2', 'url': 'https://developers.cloudflare.com/r2/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wasabi', 'url': 'https://wasabi.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-password-managers-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Password managers · 1Password · Bitwarden · Dashlane · USD list price before tax', 'checked_at': '2026-12-30T19:30:00+09:00', 'checked_at_kst': '2026-12-30 19:30 KST', 'checked_at_utc': '2026-12-30T10:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 19:30 KST · USD · Password managers · Sources: 1password.com, bitwarden.com, dashlane.com, support.dashlane.com · official pricing, terms and help pages · Prices may change'}, 'sources': [{'provider': '1Password', 'url': 'https://1password.com/pricing/personal', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bitwarden', 'url': 'https://bitwarden.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dashlane', 'url': 'https://www.dashlane.com/pricing-personal', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-stripe-vs-paddle-vs-lemon-squeezy': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Payment processing fees · card rates and merchant-of-record pricing · USD list price before tax', 'checked_at': '2026-12-30T20:35:00+09:00', 'checked_at_kst': '2026-12-30 20:35 KST', 'checked_at_utc': '2026-12-30T11:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:35 KST · USD · Payment processing and merchant-of-record fees · Sources: stripe.com, paddle.com, lemonsqueezy.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Stripe', 'url': 'https://stripe.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Paddle', 'url': 'https://www.paddle.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lemon Squeezy', 'url': 'https://www.lemonsqueezy.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-supabase-firebase-neon-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Backend-as-a-service pricing · 3 free tiers and paid plans · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · BaaS free tiers and paid pricing · Sources: supabase.com, firebase.google.com, neon.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Supabase', 'url': 'https://supabase.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Firebase', 'url': 'https://firebase.google.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Neon', 'url': 'https://neon.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-time-tracking-apps-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Time tracking · Clockify · Toggl Track · Harvest · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · Time tracking · Sources: clockify.me, toggl.com, getharvest.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Clockify', 'url': 'https://clockify.me/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Toggl Track', 'url': 'https://toggl.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Harvest', 'url': 'https://www.getharvest.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-transactional-email-api-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Transactional email API pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · transactional email API free limits and pricing · Sources: postmarkapp.com, mailgun.com, resend.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Postmark', 'url': 'https://postmarkapp.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Mailgun', 'url': 'https://www.mailgun.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Resend', 'url': 'https://resend.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-uptime-monitoring-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Uptime monitoring pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · uptime monitoring free limits and pricing · Sources: uptimerobot.com, pingdom.com, betterstack.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'UptimeRobot', 'url': 'https://uptimerobot.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Pingdom', 'url': 'https://www.pingdom.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Better Stack', 'url': 'https://betterstack.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-web-analytics-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Privacy web analytics pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T20:00:00+09:00', 'checked_at_kst': '2026-12-30 20:00 KST', 'checked_at_utc': '2026-12-30T11:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:00 KST · USD · web analytics free plans, site counts and pageview tiers · Sources: plausible.io, usefathom.com, umami.is · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Plausible', 'url': 'https://plausible.io/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fathom', 'url': 'https://usefathom.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Umami Cloud', 'url': 'https://umami.is/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-workspace-suites-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Business email & AI suites · Google Workspace · Microsoft 365 · Zoho Workplace · USD list price before tax', 'checked_at': '2026-12-30T19:30:00+09:00', 'checked_at_kst': '2026-12-30 19:30 KST', 'checked_at_utc': '2026-12-30T10:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 19:30 KST · USD · Business email & AI suites · Sources: workspace.google.com, knowledge.workspace.google.com, microsoft.com, zoho.com/workplace/pricing.html · official pricing and billing-help pages · Prices may change'}, 'sources': [{'provider': 'Google Workspace', 'url': 'https://workspace.google.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Microsoft 365', 'url': 'https://www.microsoft.com/en-us/microsoft-365/business/plans-and-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Zoho Workplace', 'url': 'https://www.zoho.com/workplace/pricing.html', 'type': 'official_pricing', 'checked_at': '2026-12-30T19:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-xero-vs-zoho-books-vs-wave': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Accounting software pricing · 2 free plans and 4 paid tiers · USD list price before tax', 'checked_at': '2026-12-30T20:35:00+09:00', 'checked_at_kst': '2026-12-30 20:35 KST', 'checked_at_utc': '2026-12-30T11:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 20:35 KST · USD · Accounting software free plans and paid tiers · Sources: xero.com, zoho.com, waveapps.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Xero', 'url': 'https://www.xero.com/us/pricing-plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Zoho Books', 'url': 'https://www.zoho.com/books/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wave', 'url': 'https://www.waveapps.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T20:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-nagoya-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': 'Stay 2027-01-16 to 17 (1 night) · 2 adults · 1 room · tax-inclusive lowest · USD (Trip.com USD as displayed; MyRealTrip/KKday KRW converted at KRW 1,332 = US$1) · Klook not disclosed (DataDome 403)', 'checked_at': '2026-12-30T19:05:00+09:00', 'checked_at_kst': '2026-12-30 19:05 KST', 'checked_at_utc': '2026-12-30T10:05Z', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'fx_basis': 'Trip.com USD as displayed; MyRealTrip and KKday are KRW-only, converted at KRW 1,332 = US$1 (cross-rate implied by Trip.com KRW/USD prices for the same rooms on 2026-12-30)', 'tax': 'included (Trip.com and KKday tax-inclusive display; MyRealTrip shows tax-excluded price plus a tax-included 1-night total, used for comparison)', 'price_definition': 'lowest tax-inclusive 1-night price for 2 adults, before coupons / membership / app-only discounts; single-use rooms excluded', 'basis_line': 'Checked 2026-12-30 · Stay 2027-01-16 to 17 (1 night) · USD · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Prices may change', 'providers': ['MyRealTrip', 'Trip.com', 'KKday'], 'unconfirmed_providers': [{'provider': 'Klook', 'status': 'Not disclosed', 'reason': 'DataDome 403 block at check time'}], 'hotels': [{'slug': 'dormy-inn-premium-nagoya-sakae', 'name': 'Dormy Inn Premium Nagoya Sakae', 'best_usd': 177, 'best_krw': 235732, 'best_platform': 'KKday', 'free_cancel': True, 'breakfast_included': False, 'bath': 'natural hot-spring big bath and sauna (free)'}, {'slug': 'nishitetsu-hotel-croom-nagoya', 'name': 'Nishitetsu Hotel Croom Nagoya', 'best_usd': 180, 'best_krw': 239220, 'best_platform': 'Trip.com', 'free_cancel': True, 'breakfast_included': False, 'bath': 'big bath and open-air bath'}, {'slug': 'nagoya-marriott-associa-hotel', 'name': 'Nagoya Marriott Associa Hotel', 'best_usd': 317, 'best_krw': 422091, 'best_platform': 'MyRealTrip', 'free_cancel': True, 'breakfast_included': False, 'bath': 'in-room bathtub; indoor pool on site (fee Not disclosed); no big bath'}, {'slug': 'nagoya-jr-gate-tower-hotel', 'name': 'Nagoya JR Gate Tower Hotel', 'best_usd': 507, 'best_krw': 675394, 'best_platform': 'MyRealTrip', 'free_cancel': False, 'free_cancel_best_usd': 521, 'free_cancel_best_krw': 694444, 'free_cancel_best_platform': 'KKday', 'breakfast_included': False, 'bath': 'in-room bathtub only (no big bath)'}], 'best_sum_usd': 1181, 'best_sum_krw': 1572437, 'free_cancel_sum_usd': 1195, 'free_cancel_diff_usd': 14, 'free_cancel_sum_krw': 1591487, 'platform_sums_usd': {'MyRealTrip': 1196, 'Trip.com': 1214, 'KKday': 1245}, 'platform_sums_krw': {'MyRealTrip': 1592963, 'Trip.com': 1617688, 'KKday': 1658602}, 'usd_table': {'Dormy Inn Premium Nagoya Sakae': {'MyRealTrip': 183, 'Trip.com': 181, 'KKday': 177}, 'Nishitetsu Hotel Croom Nagoya': {'MyRealTrip': 189, 'Trip.com': 180, 'KKday': 224}, 'Nagoya Marriott Associa Hotel': {'MyRealTrip': 317, 'Trip.com': 323, 'KKday': 323}, 'Nagoya JR Gate Tower Hotel': {'MyRealTrip': 507, 'Trip.com': 530, 'KKday': 521}}}, 'sources': [{'provider': 'MyRealTrip', 'url': 'https://www.myrealtrip.com/', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:05:00+09:00', 'note': 'Korean product page; KRW converted at KRW 1,332 = US$1'}, {'provider': 'Trip.com', 'url': 'https://www.trip.com/', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:05:00+09:00', 'note': 'English (en-US) hotel detail page, USD totals incl. taxes & fees'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:05:00+09:00', 'note': 'English hotel product page; KRW'}]},
    'en-cebu-mactan-hotels': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': 'Stay 2027-01-16 to 17 (1 night) · 2 adults · 1 room · tax-inclusive lowest · USD (Trip.com en-US USD total; KKday and MyRealTrip listed in KRW converted at KRW 1,480 = US$1) · Klook not disclosed (DataDome 403)', 'checked_at': '2026-12-30T19:50:00+09:00', 'checked_at_kst': '2026-12-30 19:50 KST', 'checked_at_utc': '2026-12-30T10:50Z', 'stay_check_in': '2027-01-16', 'stay_check_out': '2027-01-17', 'nights': 1, 'adults': 2, 'rooms': 1, 'fx_basis': 'Trip.com en-US USD total (incl. taxes & fees); KKday and MyRealTrip listed only in KRW in our session, converted at KRW 1,480 = US$1 for reference (not checkout quotes)', 'tax': 'included (Trip.com and KKday tax-inclusive display; MyRealTrip shows tax-excluded price plus a tax-included 1-night total, used for comparison)', 'price_definition': 'lowest tax-inclusive 1-night price for 2 adults, before coupons / membership / app-only discounts; single-use rooms excluded', 'basis_line': 'Checked 2026-12-30 · Stay 2027-01-16 to 17 (1 night) · USD · 2 adults, 1 night, tax-inclusive lowest · Sources MyRealTrip · Trip.com · KKday · Klook not disclosed · Prices may change', 'providers': ['MyRealTrip', 'Trip.com', 'KKday'], 'unconfirmed_providers': [{'provider': 'Klook', 'status': 'Not disclosed', 'reason': 'DataDome 403 block at check time'}], 'hotels': [{'slug': 'jpark-island-resort-waterpark', 'name': 'Jpark Island Resort & Waterpark', 'best_platform': 'Trip.com', 'best_usd': 147, 'best_krw': 223760, 'note': 'Deluxe Room, breakfast for 2, 24-hour cancellation window'}, {'slug': 'crimson-resort-spa-mactan', 'name': 'Crimson Resort & Spa Mactan', 'best_platform': 'Trip.com', 'best_usd': 198, 'best_krw': 295577, 'note': 'Deluxe Room, room only, non-refundable'}, {'slug': 'plantation-bay-resort-spa', 'name': 'Plantation Bay', 'best_platform': 'Trip.com', 'best_usd': 203, 'best_krw': 291776, 'note': 'Deluxe Poolside Room, room only, free cancellation before 1 Jan 11:59 PM; MyRealTrip ≈$197 after conversion'}, {'slug': 'shangri-la-mactan-cebu', 'name': 'Shangri-La Mactan, Cebu', 'best_platform': 'MyRealTrip', 'best_usd': 229, 'best_krw': 339019, 'note': 'Ocean Wing Premier / Main Wing Deluxe, breakfast for 2, non-refundable; Trip.com $281'}], 'sum_of_tripcom_usd': 829, 'sum_of_lowest_usd': 771, 'not_disclosed': ['Klook: all four prices and terms — DataDome 403 block at check', 'checkout totals incl. taxes/fees on converted KRW rates']}, 'sources': [{'provider': 'MyRealTrip', 'url': 'https://accommodation.myrealtrip.com/', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:50:00+09:00', 'note': 'Korean product page; KRW converted at KRW 1,480 = US$1'}, {'provider': 'Trip.com', 'url': 'https://www.trip.com/hotels/detail/?hotelId=846307', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:50:00+09:00', 'note': 'English (en-US) hotel detail page, USD total incl. taxes & fees'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:50:00+09:00', 'note': 'English hotel product page; KRW'}]},
    'en-kyoto-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': "lowest listed adult single-ticket price for the standard tier on KKday, Tiqets and Trip.com; the one-day bus tour is each platform's flagship Kyoto one-day bus tour covering Arashiyama, Kinkaku-ji, Fushimi Inari and Kiyomizu-dera (inclusions, departure point and guide language differ)", 'checked_at': '2026-12-30T19:10:00+09:00', 'checked_at_kst': '2026-12-30 19:10 KST', 'checked_at_utc': '2026-12-30T10:10Z', 'adults': 1, 'tax': "platform-listed 'from' price as displayed; checkout totals/taxes/fees not verified", 'price_definition': "lowest listed adult price (1 adult, standard tier, single ticket) on each platform's English page in USD; before coupons/app discounts", 'basis_line': "Checked 2026-12-30 · USD · Adult 1 ticket · Lowest listed price (standard tier) on KKday · Tiqets · Trip.com — the bus tour is each platform's flagship Kyoto one-day bus tour (inclusions differ) · Prices may change", 'excluded_platforms': ['Klook (403 DataDome block at check — Not disclosed)', 'Go City (no Kyoto destination / no Kyoto pass)'], 'lowest_listed_usd': {'kyoto-tower': {'lowest': 5.23, 'platform': 'Trip.com', 'prices': {'kkday': 6.15, 'tiqets': 6.16, 'trip.com': 5.23}, 'tier_notes': 'Trip.com $5.23 (was $6.15) = Adult observation deck admission; Student (middle & primary) $4.31; Student (high school) $4.92; infant ≤2 free; official partner; immediate access; valid 90 days; non-refundable; no ticket collection; 3K+ booked; 4.5/5 793 reviews + TripAdvisor 1,265. KKday $6.15 = product 21147 Nidec Kyoto Tower Observation Deck Admission Ticket; instant confirmation; available tomorrow; valid any day within 3 months of issue date; no changes or refunds after confirmation; 4.6, 199 reviews, 3K+ sold. Tiqets $6.16 = p983252 Nidec Kyoto Tower: Entry Ticket; non-refundable, rescheduling not possible; excludes Sky Lounge KUU and Public Bathhouse YUU; listing hours 11:00-19:00; provider LINKTIVITY Inc; 4.3, 19 reviews. Official online ticket JPY 1,000; no general ticket on 1 Jan or 16 Aug; official hours 10:00-21:00 (last admission 20:30).'}, 'kyoto-aquarium': {'lowest': 12.79, 'platform': 'Trip.com', 'prices': {'kkday': 15.98, 'tiqets': 16.01, 'trip.com': 12.79}, 'tier_notes': 'Trip.com $12.79 (was $15.99) = Kyoto Aquarium Admission Ticket, multiple options, valid until 11 Jan 2027, non-refundable, 12K+ booked; designated-date option from $14.05. KKday $15.98 = product 149556 Kyoto Aquarium Admission Ticket; high school $12.29, primary $8.6, toddler $5.53; instant confirmation; today available; selected date; free cancellation within 30 days of purchase if unused; 4.7, 126 reviews, 3K+ sold. Tiqets $16.01 = p1120818 Kyoto Aquarium: Entry Ticket; non-refundable, rescheduling not possible; no re-entry; provider LINKTIVITY Inc; 5.0, 5 reviews. Official adult JPY 2,600, high school JPY 2,000, child JPY 1,400, toddler JPY 900; hours 10:00-18:00 (seasonal).'}, 'hozugawa-boat': {'lowest': 36.87, 'platform': 'KKday', 'prices': {'kkday': 36.87, 'tiqets': 36.96, 'trip.com': 36.89}, 'tier_notes': 'KKday $36.87 = product 39329 Hozugawa River Boat Ride, Adult (13+), child $27.65; joint or private (up to 17) options; free cancellation up to 1 day before; earliest departure 5 Jan 2027; winter season 14-28 Dec and 5 Jan-9 Mar; max 24 passengers; 4.9, 70 reviews, 10K+ sold. Trip.com $36.89 (was $36.90) = Hozugawa River Boat Ride (Hozugawa Kudari) Boat Ticket (designated timeslot), attraction 13493017, child $27.68, charter boat from $885, book now for 5 Jan 2027, conditional cancellation, no ticket collection, 4.7/5 436 reviews + TA 444, 5K+ booked. Tiqets $36.96 = p1007541 Hozugawa River Boat Ride; free cancellation until 24 hours before; rescheduling until 24 hours before; provider LINKTIVITY Inc; 4.7, 1,134 reviews. Official adult JPY 6,000, child JPY 4,500; closed 29 Dec-4 Jan; winter departures 10:00, 11:30, 13:00, 14:30; under 80 cm cannot board; suspended in storms/high water (KKday full refund).'}, 'kyoto-day-bus-tour': {'lowest': 61.45, 'platform': 'KKday', 'prices': {'kkday': 61.45, 'tiqets': 61.47, 'trip.com': 119.53}, 'tier_notes': 'KKday $61.45 = product 4073 Kyoto Day Tour: Arashiyama, Fushimi Inari, Kinkaku-ji & Kiyomizu; child 3-12 $49.16; 10 hours; English/Japanese; departs Umeda 08:00 or Kyoto Station Hachijo Exit 09:20; includes transport and Kiyomizu-dera + Kinkaku-ji admission; excludes meals; buffet/chicken lunch options extra; free cancellation up to 5 days before (50% 1-4 days); earliest departure 4 Jan 2027; fine print guide 0, tour leader 1 (no commentary); 4.6, 641 reviews, 4K+ sold. Tiqets $61.47 = p1140328 Fushimi Inari-Taisha, Arashiyama & Kiyomizu-Dera: Day Trip from Kyoto with Admission; New on Tiqets; start 09:20; 7 h 40 min; English/Japanese; includes Kiyomizudera admission, Kinkaku-ji admission, Sentio translation device, guide, roundtrip transfers; excludes food and drinks; free cancellation until 48 hours before; rescheduling until 48 hours before; meet at Kyoto Station Hachijo Exit bus stop; provider Klook Travel Technology Limited; no reviews yet; listing times inconsistent (11:20 AM meeting, 9:58 PM stops). Trip.com $119.53 = product 106818750 PERFECT KYOTO 1-Day Bus Tour; Package A from Kyoto no lunch 07:50; Package B buffet lunch $125.82; 31 Dec $132.11; 8 attractions (Kiyomizu-dera, Sanjusangendo, Arashiyama, Bamboo Grove, Tenryu-ji, Kinkaku-ji, Nijo Castle drive-by, Fushimi Inari); includes admission, professional English-speaking guide, Wi-Fi, multilingual audio guide, Kyoto Station return; excludes gratuities, food and drinks, hotel pickup; free cancellation until 00:00 1 day before (after 100%); 4.9/5, 4,787 reviews.'}}, 'total_of_lowest': 116.34, 'lowest_ticket_comparison': '5.23 + 12.79 + 36.87 + 61.45 = 116.34; KKday all four 6.15 + 15.98 + 36.87 + 61.45 = 120.45 (+4.11); Tiqets all four 6.16 + 16.01 + 36.96 + 61.47 = 120.60 (+4.26); Trip.com all four 5.23 + 12.79 + 36.89 + 119.53 = 174.44 (+58.10)', 'not_disclosed': ['Klook: all four prices and terms — DataDome 403 block at check', 'Go City: no Kyoto pass (24 destinations, none in Kyoto/Japan)', 'Tiqets Amigo tour p1135656 (Kyoto: Nijo, Kiyomizudera & Fushimi Inari Guided Tour) price — not read', 'checkout totals incl. taxes/fees on all three platforms', 'peak-period Hozugawa platform prices (November, Golden Week)', "reason for Tiqets' 11:00-19:00 Kyoto Tower hours vs official 10:00-21:00"]}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:10:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:10:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Trip.com', 'url': 'https://us.trip.com/', 'type': 'ota_listing', 'checked_at': '2026-12-30T19:10:00+09:00', 'note': 'English (us) product page, currency USD'}]},

    'en-algolia-vs-meilisearch-vs-typesense': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Search API pricing · 1 free tier and 4 pay-as-you-go options · USD list price before tax', 'checked_at': '2026-12-30T21:15:00+09:00', 'checked_at_kst': '2026-12-30 21:15 KST', 'checked_at_utc': '2026-12-30T12:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:15 KST · USD · Search API pricing · free tiers, request caps, instance and disk rates · Sources: algolia.com, meilisearch.com, cloud.typesense.org · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Algolia', 'url': 'https://www.algolia.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Meilisearch Cloud', 'url': 'https://www.meilisearch.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Typesense Cloud', 'url': 'https://cloud.typesense.org/pricing/calculator', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-chatbase-vs-botpress-vs-chatling': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI chatbot builder pricing · credits, conversations and free plans · USD list price before tax', 'checked_at': '2026-12-30T21:15:00+09:00', 'checked_at_kst': '2026-12-30 21:15 KST', 'checked_at_utc': '2026-12-30T12:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:15 KST · USD · AI chatbot builder pricing · message credits, conversations, free plans and add-ons · Sources: chatbase.co, botpress.com, chatling.ai · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Chatbase', 'url': 'https://www.chatbase.co/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Botpress', 'url': 'https://botpress.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Chatling', 'url': 'https://chatling.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-google-document-ai-vs-aws-textract-vs-mindee': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Document AI / OCR API pricing · free tiers and per-page rates · USD list price before tax', 'checked_at': '2026-12-30T21:15:00+09:00', 'checked_at_kst': '2026-12-30 21:15 KST', 'checked_at_utc': '2026-12-30T12:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:15 KST · USD · Document AI and OCR API pricing · free tiers, per-page rates, credits and surcharges · Sources: cloud.google.com, aws.amazon.com, mindee.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Google Document AI', 'url': 'https://cloud.google.com/document-ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Amazon Textract', 'url': 'https://aws.amazon.com/textract/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Mindee', 'url': 'https://www.mindee.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-launchdarkly-vs-unleash-vs-flagsmith': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Feature flag platform pricing · connections, MAU, seats and requests · USD list price before tax', 'checked_at': '2026-12-30T21:15:00+09:00', 'checked_at_kst': '2026-12-30 21:15 KST', 'checked_at_utc': '2026-12-30T12:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:15 KST · USD · Feature flag platform pricing · service connections, MAU, seats and API requests · Sources: launchdarkly.com, getunleash.io, flagsmith.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'LaunchDarkly', 'url': 'https://launchdarkly.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Unleash', 'url': 'https://www.getunleash.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Flagsmith', 'url': 'https://www.flagsmith.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-railway-vs-render-vs-fly-io': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Cloud app hosting pricing · usage rates, minimums and free plans · USD list price before tax', 'checked_at': '2026-12-30T21:15:00+09:00', 'checked_at_kst': '2026-12-30 21:15 KST', 'checked_at_utc': '2026-12-30T12:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:15 KST · USD · Cloud app hosting pricing · usage rates, minimums, free plans and databases · Sources: railway.com, render.com, fly.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Railway', 'url': 'https://railway.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Render', 'url': 'https://render.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fly.io', 'url': 'https://fly.io/docs/about/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},

    'en-malaysia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T21:05:00+09:00', 'checked_at_kst': '2026-12-30 21:05 KST', 'checked_at_utc': '2026-12-30T12:05Z', 'destination': 'Malaysia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Malaysia eSIM plans · Sources: Yesim, Saily, Airalo · Prices may change', 'price_usd': {'Airalo': 21.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Maxis — 1 network (primary network listed)', 'Yesim': 'Maxis (4G), Celcom (5G), Digi (5G) — 3 operators', 'Saily': 'Maxis 5G, U Mobile 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Malaysia reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 74.94, 'average_three_usd': 24.98, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 5.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Holafly eSIM for Malaysia', 'Ubigi Malaysia eSIM', 'Nomad Malaysia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/malaysia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/malaysia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-malaysia/', 'type': 'official_store', 'checked_at': '2026-12-30T21:05:00+09:00', 'note': 'Official store page, USD'}]},
    'en-singapore-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T21:10:00+09:00', 'checked_at_kst': '2026-12-30 21:10 KST', 'checked_at_utc': '2026-12-30T12:10Z', 'destination': 'Singapore', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Singapore eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 20.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Singtel (primary), M1 — 2 networks', 'Yesim': 'M1 (5G), StarHub (5G) — 2 operators', 'Saily': 'Singtel 5G, M1 4G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Singapore reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.94, 'average_three_usd': 24.65, 'gap_cheapest_to_most_expensive_usd': 6.99, 'gap_airalo_to_yesim_usd': 6.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Singapore Travel eSIM', 'Ubigi Singapore eSIM', 'Holafly Singapore eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/singapore-esim', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/singapore/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-singapore/', 'type': 'official_store', 'checked_at': '2026-12-30T21:10:00+09:00', 'note': 'Official store page, USD'}]},
    'en-prague-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · single ticket · lowest listed price (standard tier) on KKday, Tiqets and Trip.com · no date selected · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2026-12-30T21:20:00+09:00', 'checked_at_kst': '2026-12-30 21:20 KST', 'checked_at_utc': '2026-12-30T12:20Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': "Checked 2026-12-30 · USD · Adult 1 ticket · Lowest listed price (standard tier) on KKday · Tiqets · Trip.com — the Český Krumlov tour is each platform's flagship day trip (language and inclusions differ) · Prices may change", 'representative_options': {'prague-castle': 'Prague Castle four-attraction ticket (Circuit B) — Trip.com 81692 Four-attraction Combo adult 17–64 / KKday 267001 Prague Castle Entry Ticket / Tiqets p1114889 Prague Castle: Entry Ticket', 'vltava-cruise': 'Vltava River sightseeing cruise — KKday 582829 1-hour / Tiqets p1114959 River Cruise + Audio Guide (50 min) / Trip.com 105119220 Vltava River Cruise + Audio Guide (50 min)', 'old-town-hall': 'Old Town Hall Tower & Astronomical Clock entry — Trip.com 81697 Old Town Hall Tower Visiting Ticket / KKday 634925 / Tiqets p1118973', 'cesky-krumlov': 'Český Krumlov day trip (winter) — Trip.com 107005320 (English guide, hotel pickup) / Tiqets p1115300 (Premiant City Tour) / KKday 155238 (English guide, Na Příkopě 23) — different products'}, 'totals_usd': {'four_lowest': 136.03, 'kkday_four': 162.63, 'tiqets_four': 159.28, 'tripcom_four_headline': 137.01, 'tripcom_four_with_ck_129_90': 185.72, 'four_lowest_with_ck_129_90': 145.16, 'note': 'four lowest = 18.59 + 17.14 + 19.11 + 81.19 / KKday = 31.78 + 17.14 + 19.13 + 94.58 / Tiqets = 31.77 + 18.06 + 19.13 + 90.32 / Trip.com = 18.59 + 18.12 + 19.11 + 81.19 (headline)'}, 'tier_notes': ["KKday's Korean page lists Prague Castle 635069 'from KRW 28,324' — youth (6–16) option; adult 'Entry Ticket + Introduction' is KRW 42,345 (= $31.78)", 'Trip.com Prague Castle $18.59 is a 5% time sale from $19.57 (adult 17–64; seniors/teens $12.39; children free)', 'Trip.com Český Krumlov $81.19 is the headline price; bookable dates 3–16 January show $129.90', 'Trip.com Old Town Hall Adult $19.11 shows no free-cancellation line (Student/Senior show Conditional cancellation)'], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)', 'Go City (no Prague pass — 24-destination list has no Prague or Czech Republic)'], 'not_disclosed': ['Klook: all four prices and terms — DataDome 403 block at check', 'KKday cruise (582829) and Old Town Hall (634925) rating/review counts', 'Trip.com cruise (105119220) rating', 'Trip.com Prague Castle and Old Town Hall individual review counts (attraction reviews only)', 'Trip.com Český Krumlov $81.19 applicable dates (bookable dates show $129.90)', 'Trip.com cruise departure pier', 'Official winter-hours discrepancy (website 9:00–17:00 vs visitor regulations 9:00–16:00 Nov–Mar)']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-30T21:20:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-30T21:20:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Trip.com', 'url': 'https://us.trip.com/', 'type': 'ota_listing', 'checked_at': '2026-12-30T21:20:00+09:00', 'note': 'English (us) product page, currency USD'}]},

    'en-appcues-vs-userpilot-vs-pendo': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Product onboarding pricing · 3 platforms · MAU tiers, free plans, seats · USD list price before tax', 'checked_at': '2026-12-30T22:10:00+09:00', 'checked_at_kst': '2026-12-30 22:10 KST', 'checked_at_utc': '2026-12-30T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:10 KST · USD · Product onboarding pricing · MAU tiers, seats, published experiences · Sources: appcues.com, userpilot.com, pendo.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Appcues', 'url': 'https://www.appcues.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Userpilot', 'url': 'https://userpilot.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Pendo', 'url': 'https://www.pendo.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-auth0-vs-clerk-vs-workos': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Authentication pricing · MAU · MRU · per-connection SSO · USD list price before tax', 'checked_at': '2026-12-30T21:55:00+09:00', 'checked_at_kst': '2026-12-30 21:55 KST', 'checked_at_utc': '2026-12-30T12:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:55 KST · USD · Authentication pricing · MAU, MRU, SSO connections, add-ons · Sources: auth0.com, clerk.com, workos.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Auth0', 'url': 'https://auth0.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Clerk', 'url': 'https://clerk.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'WorkOS', 'url': 'https://workos.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-axiom-vs-coralogix-vs-papertrail': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Log analytics pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T22:35:00+09:00', 'checked_at_kst': '2026-12-30 22:35 KST', 'checked_at_utc': '2026-12-30T13:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:35 KST · USD · Log analytics pricing · Sources: axiom.co, coralogix.com, papertrail.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Axiom', 'url': 'https://axiom.co/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Coralogix', 'url': 'https://coralogix.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Papertrail', 'url': 'https://www.papertrail.com/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-bitly-vs-dub-vs-shortio': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Link shortener & QR pricing · 3 platforms · link quotas, tracked clicks and QR limits · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · link shortener and QR · link quotas, tracked events and QR limits · Sources: bitly.com, dub.co, short.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Bitly — Pricing', 'url': 'https://bitly.com/pages/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dub — Links Pricing and Pricing', 'url': 'https://dub.co/pricing/links', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Short.io — Pricing and public plans JSON', 'url': 'https://short.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-canny-vs-frill-vs-sleekplan': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Customer feedback board pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T22:35:00+09:00', 'checked_at_kst': '2026-12-30 22:35 KST', 'checked_at_utc': '2026-12-30T13:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:35 KST · USD · Customer feedback board pricing · Sources: canny.io, frill.co, sleekplan.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Canny', 'url': 'https://canny.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Frill', 'url': 'https://frill.co/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sleekplan', 'url': 'https://sleekplan.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-cloudflare-registrar-vs-porkbun-vs-dynadot': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Domain registrar pricing · 3 registrars · renewal and transfer prices for 8 TLDs · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · domain registrars · registration, renewal, transfer and restore prices · Sources: pricing.registrar.cloudflare.com, porkbun.com, dynadot.com · official price lists · Prices change (Cloudflare publishes changes in advance)'}, 'sources': [{'provider': 'Cloudflare Registrar — Domain Prices and Price Changes', 'url': 'https://pricing.registrar.cloudflare.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Porkbun — Domain Name Pricing', 'url': 'https://porkbun.com/products/domains', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dynadot — Domain Prices (public USD CSV)', 'url': 'https://www.dynadot.com/domain/prices', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-cloudinary-vs-imgix-vs-uploadcare': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Image CDN pricing · credits, bandwidth, storage, operations · USD list price before tax', 'checked_at': '2026-12-30T21:55:00+09:00', 'checked_at_kst': '2026-12-30 21:55 KST', 'checked_at_utc': '2026-12-30T12:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:55 KST · USD · Image CDN pricing · credits, bandwidth, storage, operations · Sources: cloudinary.com, imgix.com, uploadcare.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Cloudinary', 'url': 'https://cloudinary.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'imgix', 'url': 'https://imgix.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Uploadcare', 'url': 'https://uploadcare.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-contentful-vs-sanity-vs-strapi-cloud': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Headless CMS pricing · 3 platforms · API calls, records, seats and bandwidth · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · headless CMS · API calls, records, seats and bandwidth · Sources: contentful.com, sanity.io, strapi.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Contentful — Pricing', 'url': 'https://www.contentful.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sanity — Pricing', 'url': 'https://www.sanity.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strapi Cloud — Pricing', 'url': 'https://strapi.io/pricing-cloud', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-crisp-vs-livechat-vs-jivochat': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Live chat software pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T22:35:00+09:00', 'checked_at_kst': '2026-12-30 22:35 KST', 'checked_at_utc': '2026-12-30T13:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:35 KST · USD · Live chat software pricing · Sources: crisp.chat, livechat.com, jivochat.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Crisp', 'url': 'https://crisp.chat/en/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Text (LiveChat)', 'url': 'https://www.livechat.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'JivoChat', 'url': 'https://www.jivochat.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-doppler-vs-infisical-vs-hcp-vault': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Developer secrets management pricing · 3 platforms · users, identities, Vault clients · USD list price before tax', 'checked_at': '2026-12-30T22:38:00+09:00', 'checked_at_kst': '2026-12-30 22:38 KST', 'checked_at_utc': '2026-12-30T13:38Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:38 KST · USD · Developer secrets management pricing · users, identities, Vault clients · Sources: doppler.com, infisical.com, hashicorp.com, ibm.com/products/hashicorp/pricing · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Doppler', 'url': 'https://www.doppler.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Infisical', 'url': 'https://infisical.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'HashiCorp HCP Vault pricing', 'url': 'https://www.hashicorp.com/en/pricing?product=hcp-vault', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'IBM — HashiCorp PAYG pricing table', 'url': 'https://www.ibm.com/products/hashicorp/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-fivetran-vs-airbyte-vs-stitch': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Data pipeline & ETL pricing · 3 platforms · MAR, credits, rows · USD list price before tax', 'checked_at': '2026-12-30T22:28:00+09:00', 'checked_at_kst': '2026-12-30 22:28 KST', 'checked_at_utc': '2026-12-30T13:28Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:28 KST · USD · Data pipeline & ETL pricing · MAR, credits, row tiers · Sources: fivetran.com, airbyte.com, stitchdata.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Fivetran', 'url': 'https://www.fivetran.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:28:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Airbyte', 'url': 'https://airbyte.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:28:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Airbyte — billing and credits docs', 'url': 'https://docs.airbyte.com/platform/cloud/managing-airbyte-cloud/manage-credits', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:28:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Stitch', 'url': 'https://www.stitchdata.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:28:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-freshdesk-vs-helpscout-vs-gorgias': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Help desk pricing · per agent · per ticket · AI resolutions · USD list price before tax', 'checked_at': '2026-12-30T21:55:00+09:00', 'checked_at_kst': '2026-12-30 21:55 KST', 'checked_at_utc': '2026-12-30T12:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:55 KST · USD · Help desk pricing · per-agent, per-ticket and AI resolution costs · Sources: freshworks.com, helpscout.com, gorgias.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Freshdesk', 'url': 'https://www.freshworks.com/freshdesk/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Help Scout', 'url': 'https://www.helpscout.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Gorgias', 'url': 'https://www.gorgias.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-github-actions-vs-circleci-vs-gitlab-ci': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'CI/CD pricing · 3 platforms · included compute, credits and compute minutes · USD list price before tax', 'checked_at': '2026-12-30T21:55:00+09:00', 'checked_at_kst': '2026-12-30 21:55 KST', 'checked_at_utc': '2026-12-30T12:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:55 KST · USD · CI/CD pricing · included compute, credits and compute minutes · Sources: docs.github.com, circleci.com, about.gitlab.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'GitHub Actions', 'url': 'https://docs.github.com/en/billing/concepts/product-billing/github-actions', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'CircleCI', 'url': 'https://circleci.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GitLab CI', 'url': 'https://about.gitlab.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-inngest-vs-trigger-dev-vs-temporal-cloud': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Serverless workflow and background job pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T22:35:00+09:00', 'checked_at_kst': '2026-12-30 22:35 KST', 'checked_at_utc': '2026-12-30T13:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:35 KST · USD · Serverless workflow and background job pricing · Sources: inngest.com, trigger.dev, temporal.io · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Inngest', 'url': 'https://www.inngest.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Trigger.dev', 'url': 'https://trigger.dev/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Temporal Cloud', 'url': 'https://temporal.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-linear-vs-jira-vs-shortcut': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Issue tracking & dev project management pricing · 3 platforms · seats, tiers, usage meters · USD list price before tax', 'checked_at': '2026-12-30T22:32:00+09:00', 'checked_at_kst': '2026-12-30 22:32 KST', 'checked_at_utc': '2026-12-30T13:32Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:32 KST · USD · Issue tracking & dev project management pricing · seats, tiers, usage meters · Sources: linear.app, atlassian.com, shortcut.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Linear', 'url': 'https://linear.app/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:32:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Jira', 'url': 'https://www.atlassian.com/software/jira/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:32:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Atlassian usage-based pricing', 'url': 'https://www.atlassian.com/licensing/usage-based-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:32:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Shortcut', 'url': 'https://www.shortcut.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:32:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-mux-vs-vimeo-vs-wistia': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Video hosting pricing · 3 platforms · per-minute rates, storage, bandwidth caps · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · Video hosting pricing · per-minute delivery, storage, bandwidth, credits · Sources: mux.com, vimeo.com, wistia.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Mux', 'url': 'https://www.mux.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vimeo', 'url': 'https://vimeo.com/upgrade-plan', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wistia', 'url': 'https://wistia.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-onesignal-vs-knock-vs-courier': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Notification platform pricing · MAU · messages · sends · guides and AI agents · USD list price before tax', 'checked_at': '2026-12-30T21:55:00+09:00', 'checked_at_kst': '2026-12-30 21:55 KST', 'checked_at_utc': '2026-12-30T12:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 21:55 KST · USD · Notification platform pricing · MAU, messages, sends, guides and AI agents · Sources: onesignal.com, knock.app, courier.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'OneSignal', 'url': 'https://onesignal.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Knock', 'url': 'https://knock.app/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Courier', 'url': 'https://www.courier.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T21:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-pagerduty-vs-incident-io-vs-rootly': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'On-call & incident pricing · 3 platforms · platform fees, per-user seats, AI actions · USD list price before tax', 'checked_at': '2026-12-30T22:00:00+09:00', 'checked_at_kst': '2026-12-30 22:00 KST', 'checked_at_utc': '2026-12-30T13:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:00 KST · USD · On-call & incident management pricing · platform fees, seats, events, AI Actions · Sources: pagerduty.com, incident.io, rootly.com, atlassian.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'PagerDuty', 'url': 'https://www.pagerduty.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'incident.io', 'url': 'https://incident.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Rootly', 'url': 'https://rootly.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Atlassian Opsgenie', 'url': 'https://www.atlassian.com/licensing/opsgenie', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-postman-vs-insomnia-vs-bruno': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'API client & testing tools pricing · 3 platforms · seats, AI credits, billing term · USD list price before tax', 'checked_at': '2026-12-30T22:26:00+09:00', 'checked_at_kst': '2026-12-30 22:26 KST', 'checked_at_utc': '2026-12-30T13:26Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:26 KST · USD · API client & testing pricing · seats, AI credits, billing term · Sources: postman.com, insomnia.rest, usebruno.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Postman', 'url': 'https://www.postman.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:26:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Insomnia', 'url': 'https://insomnia.rest/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:26:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bruno', 'url': 'https://www.usebruno.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:26:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-sentry-vs-logrocket-vs-rollbar': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Error monitoring pricing · 3 platforms · error quotas, session replays and overage rates · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · error monitoring · error quotas, session replays and overage rates · Sources: sentry.io, logrocket.com, rollbar.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Sentry — Pricing', 'url': 'https://sentry.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LogRocket — Pricing', 'url': 'https://logrocket.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Rollbar — Pricing and machine-readable pricing', 'url': 'https://rollbar.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-snowflake-vs-bigquery-vs-clickhouse-cloud': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Cloud data warehouse pricing · 3 providers · USD list price before tax', 'checked_at': '2026-12-30T22:35:00+09:00', 'checked_at_kst': '2026-12-30 22:35 KST', 'checked_at_utc': '2026-12-30T13:35Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:35 KST · USD · Cloud data warehouse pricing · Sources: snowflake.com, cloud.google.com, clickhouse.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Snowflake', 'url': 'https://www.snowflake.com/en/pricing-options/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'BigQuery', 'url': 'https://cloud.google.com/bigquery/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ClickHouse Cloud', 'url': 'https://clickhouse.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:35:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-statsig-vs-vwo-vs-growthbook': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'A/B testing & experimentation pricing · 3 platforms · events, seats, quotes · USD list price before tax', 'checked_at': '2026-12-30T22:11:00+09:00', 'checked_at_kst': '2026-12-30 22:11 KST', 'checked_at_utc': '2026-12-30T13:11Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:11 KST · USD · Experimentation & A/B testing pricing · events, seats, managed warehouse · Sources: statsig.com, wingify.com, growthbook.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Statsig', 'url': 'https://www.statsig.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:11:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'VWO (Wingify)', 'url': 'https://wingify.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:11:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GrowthBook', 'url': 'https://www.growthbook.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:11:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-turso-vs-planetscale-vs-cockroachdb-cloud': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Serverless SQL pricing · 3 platforms · row reads, vCPU-hours, storage and idle billing · USD list price before tax', 'checked_at': '2026-12-30T22:05:00+09:00', 'checked_at_kst': '2026-12-30 22:05 KST', 'checked_at_utc': '2026-12-30T13:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:05 KST · USD · serverless/distributed SQL · row reads, vCPU-hours, storage and idle billing · Sources: turso.tech, planetscale.com, cockroachlabs.com · official pricing pages and price files · Prices may change'}, 'sources': [{'provider': 'Turso — Pricing', 'url': 'https://turso.tech/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PlanetScale — Pricing and pricing.md', 'url': 'https://planetscale.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'CockroachDB Cloud — Pricing and pricing.md', 'url': 'https://www.cockroachlabs.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-upstash-vs-redis-cloud-vs-momento': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Redis & cache pricing · 3 providers · per-command, per-GB, dedicated capacity · USD list price before tax', 'checked_at': '2026-12-30T22:10:00+09:00', 'checked_at_kst': '2026-12-30 22:10 KST', 'checked_at_utc': '2026-12-30T13:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:10 KST · USD · Managed Redis & cache pricing · per-command, per-GB, dedicated capacity · Sources: upstash.com, redis.io, gomomento.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Upstash', 'url': 'https://upstash.com/pricing/redis', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Redis Cloud', 'url': 'https://redis.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Momento', 'url': 'https://www.gomomento.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-vercel-vs-netlify-vs-cloudflare-pages': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Frontend & edge deployment pricing · 3 platforms · bandwidth, seats, execution · USD list price before tax', 'checked_at': '2026-12-30T22:24:00+09:00', 'checked_at_kst': '2026-12-30 22:24 KST', 'checked_at_utc': '2026-12-30T13:24Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:24 KST · USD · Frontend & edge deployment pricing · bandwidth, seats, serverless execution · Sources: vercel.com, netlify.com, developers.cloudflare.com, cloudflare.com/plans · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Vercel', 'url': 'https://vercel.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:24:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Netlify', 'url': 'https://www.netlify.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:24:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cloudflare Pages — functions pricing', 'url': 'https://developers.cloudflare.com/pages/functions/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:24:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cloudflare Pages — limits and Cloudflare plans', 'url': 'https://developers.cloudflare.com/pages/platform/limits/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:24:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-philippines-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:20:00+09:00', 'checked_at_kst': '2026-12-30 22:20 KST', 'checked_at_utc': '2026-12-30T13:20Z', 'destination': 'Philippines', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Philippines eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 21.0, 'Yesim': 26.18, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Smart 5G — 1 network (Globe, DITO not listed)', 'Yesim': 'Globe (5G), Smart (5G) — 2 operators', 'Saily': 'Globe 5G, Smart 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Philippines reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 74.17, 'average_three_usd': 24.72, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 5.18, 'gap_yesim_to_saily_usd': 0.81}, 'excluded': ['Nomad Philippines Travel eSIM', 'Ubigi Philippines eSIM', 'Holafly Philippines eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/philippines-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/philippines/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-philippines/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}]},
    'en-hong-kong-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:21:00+09:00', 'checked_at_kst': '2026-12-30 22:21 KST', 'checked_at_utc': '2026-12-30T13:21Z', 'destination': 'Hong Kong', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST; Yesim About tab says without hidden fees or taxes)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily; no provider supports KRW in its currency selector', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Hong Kong eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 26.5, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'HKT (Hong Kong Telecommunications) 5G — 1 network', 'Yesim': 'H3G/Hutchinson (LTE), SmarTone (5G) — 2 operators', 'Saily': 'HKT (Hong Kong Telecommunications) 5G — 1 carrier'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Hong Kong reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact Hong Kong speed Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 80.44, 'average_three_usd': 26.81, 'gap_cheapest_to_most_expensive_usd': 0.49, 'gap_airalo_to_yesim_usd': 0.45, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Hong Kong Travel eSIM', 'Ubigi Hong Kong SAR China eSIM', 'Holafly Hong Kong eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/hong-kong-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/hong-kong/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-hong-kong/', 'type': 'official_store', 'checked_at': '2026-12-30T22:21:00+09:00', 'note': 'Official store page, USD'}]},
    'en-indonesia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:20:00+09:00', 'checked_at_kst': '2026-12-30 22:20 KST', 'checked_at_utc': '2026-12-30T13:20Z', 'destination': 'Indonesia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Indonesia eSIM plans · Sources: Yesim, Saily, Airalo · Prices may change', 'price_usd': {'Airalo': 22.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Indosat (primary), Telkomsel, H3G CP — 3 networks', 'Yesim': 'Telkomsel (5G) — 1 operator', 'Saily': 'Indosat (5G), XL Axiata (4G) — 2 carriers listed (Speed line and FAQ on the same page say Telkomsel 4G LTE/5G: inconsistent)'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Indonesia reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 75.94, 'average_three_usd': 25.31, 'gap_cheapest_to_most_expensive_usd': 4.99, 'gap_airalo_to_yesim_usd': 4.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Holafly eSIM for Indonesia', 'Ubigi Indonesia eSIM', 'Nomad Indonesia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/indonesia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/indonesia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-indonesia/', 'type': 'official_store', 'checked_at': '2026-12-30T22:20:00+09:00', 'note': 'Official store page, USD'}]},
    'en-australia-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:30:00+09:00', 'checked_at_kst': '2026-12-30 22:30 KST', 'checked_at_utc': '2026-12-30T13:30Z', 'destination': 'Australia', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Australia eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 20.0, 'Yesim': 26.95, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Optus 5G — 1 network (Telstra, Vodafone not listed)', 'Yesim': 'Vodafone (LTE), Optus (5G) — 2 operators (Telstra not listed)', 'Saily': 'Optus 5G, Telstra 5G on the header/Coverage line — but Key features/Network/Speed/FAQ name Optus only (Vodafone not listed)'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; Australia is a multi-time-zone destination per Saily Help Center — exact Australia reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.94, 'average_three_usd': 24.65, 'gap_cheapest_to_most_expensive_usd': 6.99, 'gap_airalo_to_yesim_usd': 6.95, 'gap_yesim_to_saily_usd': 0.04}, 'excluded': ['Nomad Australia Travel eSIM', 'Ubigi Australia eSIM', 'Holafly Australia eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/australia-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/australia/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-australia/', 'type': 'official_store', 'checked_at': '2026-12-30T22:30:00+09:00', 'note': 'Official store page, USD'}]},
    'en-new-zealand-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:38:00+09:00', 'checked_at_kst': '2026-12-30 22:38 KST', 'checked_at_utc': '2026-12-30T13:38Z', 'destination': 'New Zealand', 'baseline_usage_days': 7, 'travelers': 1, 'tax': "Not disclosed — USD store prices recorded as displayed (Airalo terms say displayed prices include applicable VAT/GST; Yesim page only says 'without hidden fees or taxes')", 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties, five-cent spread); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-30 · USD · 7-day New Zealand eSIM plans · Sources: Yesim, Saily, Airalo · Prices may change', 'price_usd': {'Yesim': 26.95, 'Saily': 26.99, 'Airalo': 27.0}, 'data_model': {'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled', 'Airalo': 'unlimited_throttled'}, 'network_carriers': {'Yesim': 'Vodafone (LTE) — 1 operator (old Vodafone = One NZ since April 2023; Spark, 2degrees not listed)', 'Saily': 'Spark — 1 network (One NZ, 2degrees not listed)', 'Airalo': 'Spark 5G — 1 network, operator Nzcom (One NZ, 2degrees not listed)'}, 'high_speed_data': {'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact New Zealand reset time Not disclosed on the plan page)', 'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)'}, 'throttled_speed': {'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)', 'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset'}, 'totals': {'all_three_7day_plans_usd': 80.94, 'average_three_usd': 26.98, 'gap_cheapest_to_most_expensive_usd': 0.05, 'gap_yesim_to_saily_usd': 0.04, 'gap_saily_to_airalo_usd': 0.01}, 'excluded': ['Nomad New Zealand Travel eSIM', 'Ubigi New Zealand eSIM', 'Holafly New Zealand eSIM']}, 'sources': [{'provider': 'Yesim', 'url': 'https://yesim.app/country/new-zealand/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-new-zealand/', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Airalo', 'url': 'https://www.airalo.com/new-zealand-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:38:00+09:00', 'note': 'Official store page, USD'}]},
    'en-turkey-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-30T22:40:00+09:00', 'checked_at_kst': '2026-12-30 22:40 KST', 'checked_at_utc': '2026-12-30T13:40Z', 'destination': 'Turkey', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST); no KRW in any of the three currency selectors', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending (no ties); core comparison limited to the three Travelpayouts partners Yesim, Saily and Airalo', 'basis_line': 'Checked 2026-12-30 · USD · 7-day Turkey eSIM plans · Sources: Yesim, Saily, Airalo · Prices may change', 'price_usd': {'Airalo': 21.0, 'Yesim': 25.41, 'Saily': 26.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'Türk Telekom (Avea) — 1 network listed as the primary network', 'Yesim': 'Vodafone (5G), AVEA (5G) — 2 operators, SwitchLess auto-switch', 'Saily': 'Türk Telekom (5G), Turkcell (4G) — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact Turkey reset time Not disclosed on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact speed within range Not disclosed)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 73.4, 'average_three_usd': 24.47, 'gap_cheapest_to_most_expensive_usd': 5.99, 'gap_airalo_to_yesim_usd': 4.41, 'gap_yesim_to_saily_usd': 1.58}, 'excluded': ['Holafly eSIM for Turkey', 'Ubigi Turkey eSIM', 'Nomad Turkey eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/turkey-esim', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/turkey/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-turkey/', 'type': 'official_store', 'checked_at': '2026-12-30T22:40:00+09:00', 'note': 'Official store page, USD'}]},

    'en-checkly-vs-cronitor-vs-healthchecks': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Cron & uptime monitoring pricing · 3 services · monitors, browser & API runs, modular packages · USD list price before tax', 'checked_at': '2026-12-30T22:25:00+09:00', 'checked_at_kst': '2026-12-30 22:25 KST', 'checked_at_utc': '2026-12-30T13:25Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:25 KST · USD · Cron & uptime monitoring pricing · monitors, browser/API runs, modular packages · Sources: checklyhq.com, monitor.io, healthchecks.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Checkly — pricing', 'url': 'https://www.checklyhq.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cronitor — now Monitor.io — pricing', 'url': 'https://monitor.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Healthchecks.io — pricing', 'url': 'https://healthchecks.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-cohere-vs-voyage-ai-vs-jina-ai': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Embedding & rerank API pricing · 3 services · per 1M tokens, free tokens, packs · USD list price before tax', 'checked_at': '2026-12-30T22:25:00+09:00', 'checked_at_kst': '2026-12-30 22:25 KST', 'checked_at_utc': '2026-12-30T13:25Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:25 KST · USD · Embedding & rerank API pricing · per 1M tokens, free tokens, token packs · Sources: cohere.com, docs.voyageai.com, jina.ai · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Cohere — pricing', 'url': 'https://cohere.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Voyage AI — pricing', 'url': 'https://docs.voyageai.com/docs/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Jina AI — API pricing', 'url': 'https://jina.ai/api-dashboard/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Jina AI — embeddings page and billing FAQ', 'url': 'https://jina.ai/embeddings/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-confluence-vs-slite-vs-slab': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Team wiki pricing · 3 services · per user, annual tiers, guests, AI credits · USD list price before tax', 'checked_at': '2026-12-30T22:25:00+09:00', 'checked_at_kst': '2026-12-30 22:25 KST', 'checked_at_utc': '2026-12-30T13:25Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:25 KST · USD · Team wiki pricing · per user, annual tiers, guests, AI credits · Sources: atlassian.com, slite.com, slab.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Confluence — pricing', 'url': 'https://www.atlassian.com/software/confluence/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Atlassian — usage-based pricing and Rovo credits', 'url': 'https://support.atlassian.com/rovo/docs/rovo-usage-limits/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Slite — pricing', 'url': 'https://slite.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Slab — pricing', 'url': 'https://slab.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-docraptor-vs-pdfshift-vs-apitemplate': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'HTML-to-PDF API pricing · 3 services · per document, per 5 MB, monthly quota · USD list price before tax', 'checked_at': '2026-12-30T22:25:00+09:00', 'checked_at_kst': '2026-12-30 22:25 KST', 'checked_at_utc': '2026-12-30T13:25Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:25 KST · USD · HTML-to-PDF API pricing · per document, per 5 MB of output, quota · Sources: docraptor.com, pdfshift.io, apitemplate.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'DocRaptor', 'url': 'https://docraptor.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PDFShift', 'url': 'https://pdfshift.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'APITemplate.io', 'url': 'https://apitemplate.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-fastly-vs-bunny-net-vs-keycdn': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'CDN pricing · 3 vendors · egress per GB by region, requests, packages · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · CDN pricing · egress per GB by region, requests, packages · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Fastly pricing', 'url': 'https://www.fastly.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bunny.net pricing', 'url': 'https://bunny.net/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'KeyCDN pricing', 'url': 'https://www.keycdn.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-kong-vs-zuplo-vs-tyk': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'API gateway pricing · 3 platforms · requests, control planes, published APIs, seats · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · API gateway pricing · requests, control planes, published APIs, seats · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Kong pricing', 'url': 'https://konghq.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Zuplo pricing', 'url': 'https://zuplo.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Tyk pricing', 'url': 'https://tyk.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-mongodb-atlas-vs-astra-db-vs-neo4j-auradb': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Managed NoSQL database pricing · 3 platforms · hourly meter, storage, request or RU billing · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Managed NoSQL database pricing · hourly meter, storage, request or RU billing · official pricing pages · Prices may change'}, 'sources': [{'provider': 'MongoDB Atlas pricing', 'url': 'https://www.mongodb.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'IBM watsonx.data pricing (Astra DB redirect target)', 'url': 'https://www.ibm.com/products/watsonx-data/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'IBM docs: Astra DB pricing', 'url': 'https://www.ibm.com/docs/en/watsonxdata/saas?topic=services-astra-db-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Neo4j AuraDB pricing', 'url': 'https://neo4j.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-speedcurve-vs-debugbear-vs-catchpoint': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Web performance and Core Web Vitals monitoring pricing · 3 vendors · synthetic tests, RUM page views, users · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Web performance and Core Web Vitals monitoring pricing · synthetic tests, RUM page views, users · official pricing pages · Prices may change'}, 'sources': [{'provider': 'SpeedCurve pricing', 'url': 'https://www.speedcurve.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'SpeedCurve support docs (checks, sampling, billing)', 'url': 'https://support.speedcurve.com/docs/manage-checks', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DebugBear pricing', 'url': 'https://www.debugbear.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LogicMonitor pricing (Catchpoint redirect target)', 'url': 'https://www.logicmonitor.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-twilio-vs-vonage-vs-plivo-sms-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'US SMS API pricing · 3 services · base rate + carrier fee + 10DLC · USD list price before tax', 'checked_at': '2026-12-30T22:25:00+09:00', 'checked_at_kst': '2026-12-30 22:25 KST', 'checked_at_utc': '2026-12-30T13:25Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:25 KST · USD · US SMS API pricing · base segment + carrier fee + 10DLC · Sources: twilio.com, vonage.com, plivo.com, api.support.vonage.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Twilio — US SMS pricing', 'url': 'https://www.twilio.com/en-us/sms/pricing/us', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Twilio — A2P 10DLC registration', 'url': 'https://www.twilio.com/en-us/phone-numbers/a2p-10dlc', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vonage — US SMS pricing', 'url': 'https://www.vonage.com/communications-apis/sms/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vonage — 10DLC pricing and fees', 'url': 'https://api.support.vonage.com/hc/en-us/articles/360058158511-10-DLC-Pricing-and-Fees', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Plivo — US SMS pricing and main pricing page', 'url': 'https://www.plivo.com/sms/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Plivo — 10DLC pricing', 'url': 'https://www.plivo.com/docs/messaging/api/10dlc/overview', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:25:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-valimail-vs-easydmarc-vs-dmarcian': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'DMARC and email authentication pricing · 3 vendors · domains, message volume, data history · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · DMARC and email authentication pricing · domains, message volume, data history · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Valimail pricing', 'url': 'https://www.valimail.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'EasyDMARC pricing (businesses)', 'url': 'https://easydmarc.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'EasyDMARC MSP pricing', 'url': 'https://easydmarc.com/pricing/msp', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'dmarcian pricing', 'url': 'https://dmarcian.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-adobe-cc-vs-canva-pro-vs-capcut-pro': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Creative subscription pricing · 3 platforms · annual commitment fee, auto-renewal, free-to-paid limits · USD list price before tax', 'checked_at': '2026-12-30T23:40:00+09:00', 'checked_at_kst': '2026-12-30 23:40 KST', 'checked_at_utc': '2026-12-30T14:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:40 KST · USD · creative subscription pricing · annual commitment fee, auto-renewal, free-to-paid limits · Sources: adobe.com (US plan list), canva.com/pricing (US), capcut.com/pricing and CapCut help/terms · prices may change'}, 'sources': [{'provider': 'Adobe Creative Cloud Plans (adobe.com)', 'url': 'https://www.adobe.com/creativecloud/plans.html', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe — Cancel your Adobe trial or subscription (help page)', 'url': 'https://helpx.adobe.com/account/individual/subscriptions-and-plans/renewals-and-cancellations/cancel-adobe-subscription.html', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Canva — Pricing (US)', 'url': 'https://www.canva.com/en/pricing/?countryCode=us', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'CapCut — Pricing, help and terms', 'url': 'https://www.capcut.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-agora-vs-daily-vs-livekit-cloud': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Real-time video & voice call SDK · 3 services · per-minute, per-participant, package minutes · USD list price before tax', 'checked_at': '2026-12-30T23:10:00+09:00', 'checked_at_kst': '2026-12-30 23:10 KST', 'checked_at_utc': '2026-12-30T14:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:10 KST · USD · real-time video & voice call SDK · per-minute, per-participant, package minutes · Sources: agora.io, docs.agora.io, daily.co, livekit.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Agora — Pricing overview', 'url': 'https://www.agora.io/en/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Agora — RTC pricing documentation', 'url': 'https://docs.agora.io/en/realtime-media/rtc/reference/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Daily — Video SDK pricing', 'url': 'https://www.daily.co/pricing/video-sdk/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LiveKit Cloud — Pricing', 'url': 'https://livekit.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ai-presentation-makers-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI presentation makers · 3 services · price, AI credits, trial and refund terms · USD list price before tax', 'checked_at': '2026-12-30T23:45:00+09:00', 'checked_at_kst': '2026-12-30 23:45 KST', 'checked_at_utc': '2026-12-30T14:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:45 KST · USD · AI presentation tools · price, AI credits, trial and refund terms · Sources: plusdocs.com, beautiful.ai, slidesai.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Plus AI — pricing', 'url': 'https://plusdocs.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Beautiful.ai — pricing', 'url': 'https://www.beautiful.ai/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'SlidesAI — pricing', 'url': 'https://www.slidesai.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Gamma — pricing (excluded)', 'url': 'https://gamma.app/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-airpods-pro-3-vs-galaxy-buds4-pro-vs-timekettle-w4-pro': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI translation earbuds · 3 products · languages, phone OS lock-in, subscription and offline-pack costs · USD list price before tax', 'checked_at': '2026-12-30T23:40:00+09:00', 'checked_at_kst': '2026-12-30 23:40 KST', 'checked_at_utc': '2026-12-30T14:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:40 KST · USD · AI translation earbuds · languages, phone OS lock-in, subscription and offline-pack costs · Sources: apple.com/airpods-pro, samsung.com Galaxy Buds4 Pro, timekettle.co W4 Pro 2026 listing · prices may change'}, 'sources': [{'provider': 'Apple — AirPods Pro 3', 'url': 'https://www.apple.com/airpods-pro/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy Buds4 Pro', 'url': 'https://www.samsung.com/us/audio-sound/galaxy-buds4-pro/buy/galaxy-buds4-pro-white-sku-sm-r640nzwaxar/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Timekettle — W4 Pro AI Interpreter Earbuds (2026)', 'url': 'https://www.timekettle.co/products/w4-pro-ai-interpreter-earbuds-2026', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Timekettle — older W4 Pro, W4 Plus, LiveTalk', 'url': 'https://www.timekettle.co/products/timekettle-w4-pro-ai-interpreter-earbuds-new', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-amazon-prime-vs-apple-one-vs-youtube-premium': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Subscription memberships · 3 services · monthly price, annual option, free trial, cancellation · USD list price before tax', 'checked_at': '2026-12-30T23:30:00+09:00', 'checked_at_kst': '2026-12-30 23:30 KST', 'checked_at_utc': '2026-12-30T14:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:30 KST · USD · subscription memberships · monthly price, annual option, free trial, cancellation · Sources: amazon.com, apple.com, one.google.com/about/google-ai-plans, support.google.com/youtube · official pages · Prices may change'}, 'sources': [{'provider': 'Amazon — Prime', 'url': 'https://www.amazon.com/prime', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple One', 'url': 'https://www.apple.com/apple-one/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google One — Google AI plans (US)', 'url': 'https://one.google.com/about/google-ai-plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube Help — Cancel YouTube Premium or YouTube Music Premium', 'url': 'https://support.google.com/youtube/answer/6308278', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube Help — Sign up for a YouTube Premium annual plan', 'url': 'https://support.google.com/youtube/answer/11417260', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube Help — Join YouTube Premium', 'url': 'https://support.google.com/youtube/answer/16475192', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-anydesk-vs-splashtop-vs-remotepc': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Remote desktop & remote support SaaS · 3 services · per connection, per user, per computer · USD list price before tax', 'checked_at': '2026-12-30T23:10:00+09:00', 'checked_at_kst': '2026-12-30 23:10 KST', 'checked_at_utc': '2026-12-30T14:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:10 KST · USD · remote desktop & remote support SaaS · per connection, per user, per computer · Sources: anydesk.com, splashtop.com, remotepc.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'AnyDesk — Pricing', 'url': 'https://anydesk.com/en/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Splashtop — Pricing', 'url': 'https://www.splashtop.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'RemotePC — Plans and Pricing', 'url': 'https://www.remotepc.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TeamViewer — Pricing overview (not used)', 'url': 'https://www.teamviewer.com/en-us/pricing/overview/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-backblaze-vs-crashplan-vs-idrive': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'PC & team cloud backup · 3 services · per computer, per user, per TB · USD list price before tax', 'checked_at': '2026-12-30T23:00:00+09:00', 'checked_at_kst': '2026-12-30 23:00 KST', 'checked_at_utc': '2026-12-30T14:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:00 KST · USD · PC & team cloud backup · per computer, per user, per TB · Sources: backblaze.com, crashplan.com, idrive.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Backblaze — Computer Backup Pricing', 'url': 'https://www.backblaze.com/cloud-backup/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Backblaze — Personal and Business pages', 'url': 'https://www.backblaze.com/cloud-backup/personal', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'CrashPlan — Backup Pricing', 'url': 'https://www.crashplan.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'IDrive — Pricing', 'url': 'https://www.idrive.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-circle-vs-mighty-networks-vs-skool': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Creator communities & memberships · 3 platforms · monthly fee + take rate · USD list price before tax', 'checked_at': '2026-12-30T23:00:00+09:00', 'checked_at_kst': '2026-12-30 23:00 KST', 'checked_at_utc': '2026-12-30T14:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:00 KST · USD · Creator community platforms · monthly fee + transaction cut · Sources: circle.so, onmighty.com, skool.com, help.skool.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Circle — Pricing', 'url': 'https://circle.so/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Mighty Networks — Pricing', 'url': 'https://www.onmighty.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Skool — Pricing', 'url': 'https://www.skool.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Skool — Payments FAQs', 'url': 'https://help.skool.com/article/86-subscriptions-faq', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-deep-research-pricing-comparison': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI deep research plans · 3 services · plan price, allowance model, what counts · USD list price before tax', 'checked_at': '2026-12-30T23:30:00+09:00', 'checked_at_kst': '2026-12-30 23:30 KST', 'checked_at_utc': '2026-12-30T14:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:30 KST · USD · AI deep research plans · plan price, allowance model, what counts · Sources: perplexity.ai, chatgpt.com, one.google.com, support.google.com · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Perplexity — Pro pricing', 'url': 'https://www.perplexity.ai/pro', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ChatGPT — Pricing', 'url': 'https://chatgpt.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'OpenAI Help — Deep research in ChatGPT', 'url': 'https://help.openai.com/en/articles/10500283-deep-research', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'OpenAI Help — About ChatGPT Pro tiers', 'url': 'https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google One — Plans (US)', 'url': 'https://one.google.com/about/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google One — Google AI plans (US)', 'url': 'https://one.google.com/about/google-ai-plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Gemini Apps limits & feature availability', 'url': 'https://support.google.com/gemini/answer/16275805?hl=en', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-docker-hub-vs-github-packages-vs-quay': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Container registries · 3 services · per pull, per GB, per private repo · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Container registries · per pull, per GB, per private repo · Sources: docker.com, docs.github.com, quay.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Docker Hub — Pricing', 'url': 'https://www.docker.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GitHub Packages — Billing docs', 'url': 'https://github.com/pricing/calculator', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Quay.io — Plans', 'url': 'https://quay.io/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-google-maps-platform-vs-mapbox-vs-radar': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Maps · geocoding · routing API · 3 services · per 1,000 calls, free caps, annual contracts · USD list price before tax', 'checked_at': '2026-12-30T23:10:00+09:00', 'checked_at_kst': '2026-12-30 23:10 KST', 'checked_at_utc': '2026-12-30T14:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:10 KST · USD · maps, geocoding & routing API · per 1,000 calls, free caps, annual contracts · Sources: mapsplatform.google.com, developers.google.com, mapbox.com, radar.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Google Maps Platform — Pricing overview', 'url': 'https://mapsplatform.google.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google Maps Platform — Core services pricing list', 'url': 'https://developers.google.com/maps/billing-and-pricing/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Mapbox — Pricing', 'url': 'https://www.mapbox.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Radar — Pricing', 'url': 'https://radar.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ipad-air-vs-galaxy-tab-s11-vs-remarkable-paper-pro': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Note-taking tablets · 3 devices · device price, pen, keyboard, subscription · USD list price before tax', 'checked_at': '2026-12-30T23:45:00+09:00', 'checked_at_kst': '2026-12-30 23:45 KST', 'checked_at_utc': '2026-12-30T14:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:45 KST · USD · note-taking tablets · device, pen, keyboard, subscription · Sources: apple.com, samsung.com/us, remarkable.com · official product and pricing pages · Prices may change'}, 'sources': [{'provider': 'Apple — Shop iPad Air', 'url': 'https://www.apple.com/shop/buy-ipad/ipad-air', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — 13-inch iPad Air', 'url': 'https://www.apple.com/shop/buy-ipad/ipad-air/13-inch-display-128gb-space-gray-wifi', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple Pencil Pro / Apple Pencil (USB-C)', 'url': 'https://www.apple.com/shop/product/MX2D3AM/A/apple-pencil-pro', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy Tab S11 buy page', 'url': 'https://www.samsung.com/us/tablets/galaxy-tab-s11/buy/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — tablets lineup, Tab S10+ and Tab S12+', 'url': 'https://www.samsung.com/us/tablets/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'reMarkable — Paper Pro', 'url': 'https://remarkable.com/products/remarkable-paper/pro', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'reMarkable — Connect', 'url': 'https://remarkable.com/connect', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-kindle-paperwhite-vs-kobo-libra-colour-vs-boox-go-color-7': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'E-readers · 3 devices · device price, ad removal, book subscriptions, store lock-in · USD list price before tax', 'checked_at': '2026-12-30T23:40:00+09:00', 'checked_at_kst': '2026-12-30 23:40 KST', 'checked_at_utc': '2026-12-30T14:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:40 KST · USD · e-readers · device price, ad removal, book subscriptions, store lock-in · Sources: amazon.com Kindle Paperwhite, ereader.kobo.com Kobo Libra Colour, shop.boox.com BOOX Go Color 7 (Gen II) · prices may change'}, 'sources': [{'provider': 'Amazon — Kindle Paperwhite 16GB (2026 model)', 'url': 'https://www.amazon.com/dp/B0CTMS2G6S', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Kobo — Kobo Libra Colour', 'url': 'https://ereader.kobo.com/en-us/products/kobo-libra-colour', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'BOOX — Go Color 7 (Gen II)', 'url': 'https://shop.boox.com/products/gocolor7-gen2', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-lokalise-vs-crowdin-vs-phrase': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Translation management (TMS) · 3 platforms · per word + per seat · USD list price before tax', 'checked_at': '2026-12-30T23:00:00+09:00', 'checked_at_kst': '2026-12-30 23:00 KST', 'checked_at_utc': '2026-12-30T14:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:00 KST · USD · Translation management (TMS) · per word + per seat · Sources: lokalise.com, crowdin.com, phrase.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Lokalise — Pricing', 'url': 'https://lokalise.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Crowdin — Pricing', 'url': 'https://crowdin.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Phrase — Pricing', 'url': 'https://phrase.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-mac-mini-m6-vs-dgx-spark-vs-minisforum-ai-x1': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Local AI mini PCs · 3 machines · base price, RAM/SSD upgrades, cloud subscription break-even · USD list price before tax', 'checked_at': '2026-12-30T23:40:00+09:00', 'checked_at_kst': '2026-12-30 23:40 KST', 'checked_at_utc': '2026-12-30T14:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:40 KST · USD · local AI mini PCs · base price, RAM/SSD upgrades, cloud subscription break-even · Sources: apple.com/shop/buy-mac/mac-mini, nvidia.com DGX Spark, marketplace.nvidia.com, store.minisforum.com · prices may change'}, 'sources': [{'provider': 'Apple — Buy Mac mini', 'url': 'https://www.apple.com/shop/buy-mac/mac-mini', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NVIDIA — DGX Spark', 'url': 'https://www.nvidia.com/en-us/products/workstations/dgx-spark/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Minisforum — AI X1', 'url': 'https://store.minisforum.com/products/minisforum-ai-x1-mini-pc', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'OpenAI — ChatGPT pricing (break-even baseline)', 'url': 'https://chatgpt.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-meta-ray-ban-vs-even-realities-g2-vs-solos-airgo': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI smart glasses · 3 brands · frame price, prescription lens cost, AI features and subscriptions · USD list price before tax', 'checked_at': '2026-12-30T23:30:00+09:00', 'checked_at_kst': '2026-12-30 23:30 KST', 'checked_at_utc': '2026-12-30T14:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:30 KST · USD · AI smart glasses · frame price, prescription lens cost, AI features and subscriptions · Sources: meta.com, evenrealities.com, solosglasses.com · official store pages · Prices may change'}, 'sources': [{'provider': 'Ray-Ban Meta — Wayfarer (Gen 2)', 'url': 'https://www.meta.com/ai-glasses/ray-ban-meta-wayfarer-gen-2/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Meta — Prescription AI glasses', 'url': 'https://www.meta.com/ai-glasses/prescription/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Even Realities — Even G2 A', 'url': 'https://www.evenrealities.com/products/g2-a', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Solos — AirGo V2 smartglasses', 'url': 'https://www.solosglasses.com/collections/airgo-v2-smartglasses', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Solos — AirGo A5 smartglasses', 'url': 'https://www.solosglasses.com/collections/airgo%E2%84%A2-a5-smartglasses', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Solos — home', 'url': 'https://www.solosglasses.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-metabase-vs-preset-vs-redash': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'BI & dashboards (self-hosted / cloud) · 3 tools · per user + metered add-ons · USD list price before tax', 'checked_at': '2026-12-30T23:00:00+09:00', 'checked_at_kst': '2026-12-30 23:00 KST', 'checked_at_utc': '2026-12-30T14:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:00 KST · USD · BI & dashboards · per user + metered add-ons · Sources: metabase.com, preset.io, redash.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Metabase — Pricing', 'url': 'https://www.metabase.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Preset — Pricing', 'url': 'https://preset.io/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Redash — Home and Hosted End of Life', 'url': 'https://redash.io/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Redash — Setup documentation and GitHub', 'url': 'https://redash.io/help/open-source/setup/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-netflix-vs-disney-plus-vs-hbo-max': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Video streaming · 3 services · ad tiers, extra members, annual plans, bundle math · USD list price before tax', 'checked_at': '2026-12-30T23:45:00+09:00', 'checked_at_kst': '2026-12-30 23:45 KST', 'checked_at_utc': '2026-12-30T14:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:45 KST · USD · video streaming · ad tiers, extra members, annual plans, bundle math · Sources: help.netflix.com, disneyplus.com, hbomax.com · official plan and terms pages · Prices may change'}, 'sources': [{'provider': 'Netflix — Plans and Pricing (Help Center)', 'url': 'https://help.netflix.com/en/node/24926', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Netflix — How to cancel Netflix', 'url': 'https://help.netflix.com/en/node/407', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Disney+ — Plans', 'url': 'https://www.disneyplus.com/welcome/plans', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'HBO Max — plans', 'url': 'https://www.hbomax.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'HBO Max — US Terms of Use (cancellation and no-refund clauses)', 'url': 'https://www.hbomax.com/terms-of-use', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ngrok-vs-pinggy-vs-localcan': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Localhost tunnels & preview URLs · 3 services · per endpoint, per seat, per active hour · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Localhost tunnels & preview URLs · per endpoint, per seat, per active hour · Sources: ngrok.com, pinggy.io, localcan.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'ngrok', 'url': 'https://ngrok.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Pinggy', 'url': 'https://pinggy.io/#pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LocalCan', 'url': 'https://www.localcan.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-orb-vs-lago-vs-metronome': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Usage-based billing & metering · 3 services · per credit, % of billings, per million events · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Usage-based billing & metering · per credit, % of billings, per million events · Sources: withorb.com, getlago.com, metronome.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Orb — Pricing', 'url': 'https://www.withorb.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Orb — Credit consumption table', 'url': 'https://www.withorb.com/pricing/consumption-table', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lago', 'url': 'https://getlago.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Metronome', 'url': 'https://metronome.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-oura-ring-5-vs-galaxy-ring-vs-whoop': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart rings · 3 devices · device price, required subscription, 2-year total · USD list price before tax', 'checked_at': '2026-12-30T23:45:00+09:00', 'checked_at_kst': '2026-12-30 23:45 KST', 'checked_at_utc': '2026-12-30T14:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:45 KST · USD · smart rings · device price, required subscription, 2-year total · Sources: ouraring.com, samsung.com/us/rings, support.whoop.com · official product and membership pages · Prices may change'}, 'sources': [{'provider': 'Oura — Ring 5 product page', 'url': 'https://ouraring.com/store/rings/oura-ring-5/silver', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Oura — Store (Ring 4 and accessories)', 'url': 'https://ouraring.com/store', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Oura — Membership', 'url': 'https://ouraring.com/membership', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy Ring', 'url': 'https://www.samsung.com/us/rings/galaxy-ring/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'WHOOP — Membership Pricing (official support)', 'url': 'https://support.whoop.com/s/article/Membership-Pricing?language=en_US', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-plaud-note-vs-pocket-vs-soundcore-work': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI voice recorder hardware · 3 devices · device price, free minutes, subscription · USD list price before tax', 'checked_at': '2026-12-30T23:30:00+09:00', 'checked_at_kst': '2026-12-30 23:30 KST', 'checked_at_utc': '2026-12-30T14:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:30 KST · USD · AI voice recorder hardware · device price, free minutes, subscription · Sources: plaud.ai, heypocket.com, us.soundcore.com, soundcore.com · official store and plan pages · Prices may change'}, 'sources': [{'provider': 'Plaud — AI plan pricing', 'url': 'https://www.plaud.ai/pages/plaud-ai-plan-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Plaud — Plaud Note product page', 'url': 'https://www.plaud.ai/products/plaud-note', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Pocket — heypocket.com', 'url': 'https://heypocket.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'soundcore Work — product page (US)', 'url': 'https://us.soundcore.com/products/d3200-soundcore-work-ai-voice-recorder', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'soundcore Work — Pro Plan (1 year)', 'url': 'https://www.soundcore.com/products/soundcore-work-pro-plan', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'soundcore Work — Unlimited Plan (1 year)', 'url': 'https://www.soundcore.com/products/soundcore-work-unlimited-plan', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-scispace-vs-elicit-vs-consensus': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI research and paper tools · 3 services · monthly price, annual discount, usage limits · USD list price before tax', 'checked_at': '2026-12-30T23:30:00+09:00', 'checked_at_kst': '2026-12-30 23:30 KST', 'checked_at_utc': '2026-12-30T14:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:30 KST · USD · AI research and paper tools · monthly price, annual discount, usage limits · Sources: scispace.com, elicit.com, consensus.app · official pricing pages · Prices may change'}, 'sources': [{'provider': 'SciSpace — Pricing', 'url': 'https://scispace.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Elicit — Pricing', 'url': 'https://elicit.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Consensus — Pricing', 'url': 'https://consensus.app/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-screenshotone-vs-urlbox-vs-apiflash': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Website screenshot & PDF APIs · 3 services · per screenshot / per render · USD list price before tax', 'checked_at': '2026-12-30T23:00:00+09:00', 'checked_at_kst': '2026-12-30 23:00 KST', 'checked_at_utc': '2026-12-30T14:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:00 KST · USD · Screenshot & PDF APIs · per screenshot / per render · Sources: screenshotone.com, urlbox.com, apiflash.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'ScreenshotOne — Pricing', 'url': 'https://screenshotone.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Urlbox — Pricing', 'url': 'https://urlbox.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ApiFlash — Pricing and FAQ', 'url': 'https://apiflash.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-snyk-vs-aikido-vs-socket': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Code & container security scanning · 3 services · per test, per dev seat, per credit · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Code & container security scanning · per test, per dev seat, per credit · Sources: snyk.io, aikido.dev, socket.dev · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Snyk — Plans', 'url': 'https://snyk.io/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Snyk — Credit-based billing policy', 'url': 'https://snyk.io/policies/credit-based-billing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aikido Security', 'url': 'https://www.aikido.dev/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Socket', 'url': 'https://socket.dev/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-spotify-vs-apple-music-vs-youtube-music': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Music streaming subscriptions · 3 services · student, family, annual and cancellation rules · USD list price before tax', 'checked_at': '2026-12-30T23:40:00+09:00', 'checked_at_kst': '2026-12-30 23:40 KST', 'checked_at_utc': '2026-12-30T14:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:40 KST · USD · music streaming subscriptions · student, family, annual and cancellation rules · Sources: spotify.com/us/premium, apple.com/apple-music, youtube.com/musicpremium · prices may change'}, 'sources': [{'provider': 'Spotify — Premium (US)', 'url': 'https://www.spotify.com/us/premium/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple Music', 'url': 'https://www.apple.com/apple-music/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube Music Premium', 'url': 'https://www.youtube.com/musicpremium', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube Premium (reference, not in tables)', 'url': 'https://www.youtube.com/premium', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-surveymonkey-vs-survicate-vs-questionpro': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Survey · NPS · CX platform · 3 services · per user, per response, annual caps · USD list price before tax', 'checked_at': '2026-12-30T23:10:00+09:00', 'checked_at_kst': '2026-12-30 23:10 KST', 'checked_at_utc': '2026-12-30T14:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:10 KST · USD · survey, NPS & CX platform · per user, per response, annual caps · Sources: surveymonkey.com, survicate.com, questionpro.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'SurveyMonkey — Plans and Pricing', 'url': 'https://www.surveymonkey.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Survicate — Pricing', 'url': 'https://survicate.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'QuestionPro — Plans and Pricing', 'url': 'https://www.questionpro.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Delighted / Qualtrics — Not used', 'url': 'https://delighted.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-svix-vs-hookdeck-vs-convoy': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Webhook delivery & queue APIs · 3 services · per message, per event, flat monthly · USD list price before tax', 'checked_at': '2026-12-30T22:50:00+09:00', 'checked_at_kst': '2026-12-30 22:50 KST', 'checked_at_utc': '2026-12-30T13:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 22:50 KST · USD · Webhook delivery & queue APIs · per message, per event, flat monthly · Sources: svix.com, hookdeck.com, getconvoy.io · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Svix', 'url': 'https://www.svix.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hookdeck — Event Gateway', 'url': 'https://hookdeck.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Convoy', 'url': 'https://www.getconvoy.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T22:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-xbox-game-pass-vs-ps-plus-vs-switch-online': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Game subscriptions · 3 services · price, cloud-hour caps, auto-renewal, save retention · USD list price before tax', 'checked_at': '2026-12-30T23:45:00+09:00', 'checked_at_kst': '2026-12-30 23:45 KST', 'checked_at_utc': '2026-12-30T14:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:45 KST · USD · game subscriptions · price, cloud-hour caps, auto-renewal, save retention · Sources: xbox.com, microsoft.com, playstation.com, nintendo.com, Nintendo Support · official pricing and support pages · Prices may change'}, 'sources': [{'provider': 'Xbox Game Pass — plans and features', 'url': 'https://www.xbox.com/en-US/xbox-game-pass', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Microsoft Store — Xbox Game Pass Ultimate', 'url': 'https://www.microsoft.com/en-us/p/xbox-game-pass-ultimate/cfq7ttc0khs0', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Microsoft Store — Xbox Game Pass Essential / PC Game Pass', 'url': 'https://www.microsoft.com/en-us/p/xbox-game-pass-essential/cfq7ttc0k5dj', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PlayStation Plus', 'url': 'https://www.playstation.com/en-us/ps-plus/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nintendo Switch Online', 'url': 'https://www.nintendo.com/us/switch-online/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nintendo Support — membership pricing and save data cloud', 'url': 'https://en-americas-support.nintendo.com/app/answers/detail/a_id/41194', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-zerobounce-vs-neverbounce-vs-millionverifier': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Email verification & bounce-check API · 3 services · per credit, minimum purchase, credit expiry · USD list price before tax', 'checked_at': '2026-12-30T23:10:00+09:00', 'checked_at_kst': '2026-12-30 23:10 KST', 'checked_at_utc': '2026-12-30T14:10Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:10 KST · USD · email verification & bounce-check API · per credit, minimum purchase, credit expiry · Sources: zerobounce.net, neverbounce.com, millionverifier.com · official pricing pages · Prices may change'}, 'sources': [{'provider': 'ZeroBounce — Pricing', 'url': 'https://www.zerobounce.net/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NeverBounce — Pricing', 'url': 'https://www.neverbounce.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'MillionVerifier — Pricing', 'url': 'https://www.millionverifier.com/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hunter — Pricing (alternative, not in tables)', 'url': 'https://hunter.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:10:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-apple-watch-series-12-vs-galaxy-watch9-vs-garmin': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI smartwatches · 3 brands · device price, LTE line, optional subscriptions, 3-year total · USD list price before tax', 'checked_at': '2026-12-31T00:05:00+09:00', 'checked_at_kst': '2026-12-31 00:05 KST', 'checked_at_utc': '2026-12-30T15:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:05 KST · USD · AI smartwatches · device price, LTE line, subscriptions, 3-year total · Sources: apple.com, samsung.com, garmin.com, t-mobile.com, verizon.com, att.com · official pages · Prices may change'}, 'sources': [{'provider': 'Apple — Compare Apple Watch models', 'url': 'https://www.apple.com/watch/compare/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple Fitness+', 'url': 'https://www.apple.com/apple-fitness-plus/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy Watch9 and Galaxy Watch Ultra2 buy pages', 'url': 'https://www.samsung.com/us/watches/galaxy-watch9/buy/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Garmin — Venu 4, Forerunner 970, fēnix 9 and Garmin Connect+', 'url': 'https://www.garmin.com/en-US/p/1614061/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'U.S. carriers — watch plans', 'url': 'https://www.t-mobile.com/cell-phone-plans/affordable-data-plans/smartwatches', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-calm-vs-headspace-vs-balance-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Meditation apps · 3 apps · monthly vs yearly price, trial, cancellation and refund · USD list price before tax', 'checked_at': '2026-12-30T23:55:00+09:00', 'checked_at_kst': '2026-12-30 23:55 KST', 'checked_at_utc': '2026-12-30T14:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:55 KST · USD · meditation apps · monthly vs yearly, trial auto-renew, refund · Sources: support.calm.com, headspace.com, help.headspace.com, themindcompany.com, US App Store · official pages · Prices may change'}, 'sources': [{'provider': 'Calm — web free trial and cancellation steps', 'url': 'https://support.calm.com/hc/en-us/articles/360003084493-Calm-Web-Free-Trial-Sign-Up-Cancellation-Steps', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Calm — refund policy', 'url': 'https://support.calm.com/hc/en-us/articles/360008240974-Calm-App-Refund-Policy-How-to-Get-Your-Money-Back', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Calm — pricing help and pricing update', 'url': 'https://support.calm.com/hc/en-us/articles/360008240934-How-to-Check-Calm-Premium-Subscription-Pricing', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Calm — US App Store listing', 'url': 'https://apps.apple.com/us/app/calm/id571800810', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Headspace — subscriptions', 'url': 'https://www.headspace.com/subscriptions', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Headspace — student plan and family plan', 'url': 'https://www.headspace.com/studentplan', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Headspace — help centre (cancellation, renewal cost)', 'url': 'https://help.headspace.com/hc/en-us/articles/115008364988-How-do-I-cancel-my-subscription', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Balance — official page and terms', 'url': 'https://themindcompany.com/apps/balance', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Balance — US App Store listing', 'url': 'https://apps.apple.com/us/app/balance-meditation-sleep/id1361356590', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-cambly-vs-preply-vs-italki-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Online tutoring · 3 services · lesson prices, expiring minutes and auto-renewal · USD list price before tax', 'checked_at': '2026-12-31T00:05:00+09:00', 'checked_at_kst': '2026-12-31 00:05 KST', 'checked_at_utc': '2026-12-30T15:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:05 KST · USD · Online tutoring · lesson prices, expiring minutes, auto-renewal · Sources: cambly.com, studentsupport.cambly.com, help.preply.com, termsofuse.preply.com, italki.com · official pricing and terms pages · Prices may change'}, 'sources': [{'provider': 'Cambly — Pricing (US view)', 'url': 'https://www.cambly.com/en/subscribe', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cambly — English landing page (US)', 'url': 'https://www.cambly.com/english', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cambly — Help Centre', 'url': 'https://studentsupport.cambly.com/hc/en-us/articles/4403890454797-Refund-policy', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Preply — Subscription and terms', 'url': 'https://preply.com/en/subscription', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Preply — Help Centre', 'url': 'https://help.preply.com/en/articles/4966680-how-does-my-preply-subscription-work', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'italki — Plus, price guide and Payment Policy', 'url': 'https://www.italki.com/en/plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-doordash-dashpass-vs-uber-one-vs-instacart-plus': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Delivery memberships · 3 services · what the membership waives, fees that stay, trial and refund rules · USD list price before tax', 'checked_at': '2026-12-31T00:05:00+09:00', 'checked_at_kst': '2026-12-31 00:05 KST', 'checked_at_utc': '2026-12-30T15:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:05 KST · USD · Delivery memberships · prices, service fees, trials, refunds · Sources: doordash.com, help.doordash.com, uber.com, ubereats.com, help.uber.com, instacart.com · official pages and terms · Prices may change'}, 'sources': [{'provider': 'DoorDash — DashPass', 'url': 'https://www.doordash.com/dashpass/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DoorDash Help Center — What is DashPass, DashPass for Students, fees', 'url': 'https://help.doordash.com/en-us/consumers/article/what-is-dashpass', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DoorDash — Consumer Terms (DashPass subscription)', 'url': 'https://help.doordash.com/en-us/consumers/article/consumer-terms-and-conditions-us-english-section-12-14', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Uber One — official pages', 'url': 'https://www.uber.com/us/en/uber-one/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Instacart — Instacart+ pricing, Terms and Help Center', 'url': 'https://www.instacart.com/instacart-plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-iphone-18-pro-vs-galaxy-s26-ultra-vs-pixel-11-pro': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI flagship phones · 3 models · storage upgrade prices, AI subscription, 2-year cost · USD list price before tax', 'checked_at': '2026-12-30T23:55:00+09:00', 'checked_at_kst': '2026-12-30 23:55 KST', 'checked_at_utc': '2026-12-30T14:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:55 KST · USD · AI flagship phones · storage upgrades, AI subscription, 2-year cost · Sources: apple.com, samsung.com/us, store.google.com, one.google.com · official US store pages · Prices may change'}, 'sources': [{'provider': 'Apple — iPhone 18 Pro buy page', 'url': 'https://www.apple.com/shop/buy-iphone/iphone-18-pro', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Shop iPhone line-up and compare', 'url': 'https://www.apple.com/shop/buy-iphone', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple Intelligence, iCloud+, Apple One', 'url': 'https://www.apple.com/apple-intelligence/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy S26 Ultra buy page', 'url': 'https://www.samsung.com/us/smartphones/galaxy-s26-ultra/buy/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Galaxy S26 Ultra page and footnotes', 'url': 'https://www.samsung.com/us/smartphones/galaxy-s26-ultra/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Pixel 11 Pro configurator and page', 'url': 'https://store.google.com/us/config/pixel_11_pro?hl=en-US', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Google AI plans', 'url': 'https://one.google.com/about/google-ai-plans/?hl=en-US', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-linkedin-premium-vs-coursera-plus-vs-masterclass': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Career memberships · 3 services · free trial, monthly vs yearly price, cancellation and refund · USD list price before tax', 'checked_at': '2026-12-30T23:55:00+09:00', 'checked_at_kst': '2026-12-30 23:55 KST', 'checked_at_utc': '2026-12-30T14:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:55 KST · USD · career memberships · free trial, monthly vs yearly, cancellation, refund · Sources: premium.linkedin.com, linkedin.com/help, coursera.org/courseraplus, coursera.support, masterclass.com/checkout · official pages · Prices may change'}, 'sources': [{'provider': 'LinkedIn Premium — Career plan page', 'url': 'https://premium.linkedin.com/careers/career', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LinkedIn Premium — Business and All-in-One plan pages', 'url': 'https://premium.linkedin.com/small-business/business', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LinkedIn Help — subscription FAQ, trial, auto-renewal, cancellation', 'url': 'https://www.linkedin.com/help/linkedin/answer/a570070?lang=en', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Coursera Plus — official page and offer terms', 'url': 'https://www.coursera.org/courseraplus', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Coursera — refund and cancellation help', 'url': 'https://www.coursera.support/s/article/learner-000001562?language=en_US', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'MasterClass — checkout page (live browser)', 'url': 'https://www.masterclass.com/checkout', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-macbook-air-vs-surface-laptop-vs-zenbook-a14': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI laptops · 3 models · RAM and storage upgrade prices, on-device AI, subscriptions · USD list price before tax', 'checked_at': '2026-12-30T23:55:00+09:00', 'checked_at_kst': '2026-12-30 23:55 KST', 'checked_at_utc': '2026-12-30T14:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:55 KST · USD · AI laptops · RAM·storage upgrades, on-device AI, subscriptions · Sources: apple.com, microsoft.com, eshop.asus.com, microsoft.com/copilot · official US store pages · Prices may change'}, 'sources': [{'provider': 'Apple — MacBook Air configurator and buy page', 'url': 'https://www.apple.com/shop/buy-mac/macbook-air', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple Intelligence, iCloud+, Apple One', 'url': 'https://www.apple.com/apple-intelligence/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Microsoft — Surface Laptop pages and configure pages', 'url': 'https://www.microsoft.com/en-us/surface/devices/surface-laptop', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Microsoft — Copilot pricing for individuals', 'url': 'https://www.microsoft.com/en-us/copilot/pricing/individuals', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ASUS — Zenbook A14 product and store pages', 'url': 'https://eshop.asus.com/us/90nb1711-m008x0-asus-zenbook-a14-ux3407-copilot-pc.html', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Google AI plans', 'url': 'https://one.google.com/about/google-ai-plans/?hl=en-US', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-peloton-app-vs-apple-fitness-plus-vs-strava': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': "Home fitness subscriptions · 3 paid services + Nike's free apps · prices, trials, renewals, refunds · USD list price before tax", 'checked_at': '2026-12-31T00:05:00+09:00', 'checked_at_kst': '2026-12-31 00:05 KST', 'checked_at_utc': '2026-12-30T15:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:05 KST · USD · Fitness subscriptions · new-year offers, trials, renewals, refunds · Sources: onepeloton.com, apple.com, strava.com, nike.com · official pricing, help and terms pages · Prices may change'}, 'sources': [{'provider': 'Peloton — App and membership', 'url': 'https://www.onepeloton.com/app', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Apple Fitness+', 'url': 'https://www.apple.com/apple-fitness-plus/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strava — Pricing and subscribe', 'url': 'https://www.strava.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strava — Help Center and Terms', 'url': 'https://support.strava.com/en-us/articles/15401936-how-do-i-cancel-my-subscription', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nike — Training Club and Run Club', 'url': 'https://www.nike.com/ntc-app', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-remini-vs-faceapp-vs-meitu-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI photo apps · 3 apps · weekly vs yearly billing, trial, watermark and commercial use · USD list price before tax', 'checked_at': '2026-12-30T23:55:00+09:00', 'checked_at_kst': '2026-12-30 23:55 KST', 'checked_at_utc': '2026-12-30T14:55Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-30 23:55 KST · USD · AI photo apps · weekly vs yearly billing, trial, watermark, commercial use · Sources: US App Store and Google Play listings, support.bendingspoons.com, faceapp.com, pro.meitu.com · official pages · Prices may change'}, 'sources': [{'provider': 'Remini — US App Store listing', 'url': 'https://apps.apple.com/us/app/remini-ai-photo-enhancer/id1470373330', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Remini — Google Play listing', 'url': 'https://play.google.com/store/apps/details?id=com.bigwinepot.nwdn.international&gt;', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Remini — Terms of Service', 'url': 'https://support.bendingspoons.com/tos?app=1470373330', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'FaceApp — US App Store listing', 'url': 'https://apps.apple.com/us/app/faceapp-perfect-face-editor/id1180884341', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'FaceApp — Terms of Use and FAQ', 'url': 'https://www.faceapp.com/en/terms/', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'FaceApp — Google Play listing', 'url': 'https://play.google.com/store/apps/details?id=io.faceapp', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Meitu — US App Store listing', 'url': 'https://apps.apple.com/us/app/meitu-photo-video-editor/id416048305', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Meitu — terms page', 'url': 'https://pro.meitu.com/xiuxiu/agreements/gdpr.html?lang=en', 'type': 'official_pricing', 'checked_at': '2026-12-30T23:55:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ring-vs-google-nest-cam-vs-arlo-subscription': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Home security cameras · 3 brands · camera price, subscription lock, 3-year total · USD list price before tax', 'checked_at': '2026-12-31T00:05:00+09:00', 'checked_at_kst': '2026-12-31 00:05 KST', 'checked_at_utc': '2026-12-30T15:05Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:05 KST · USD · Security cameras · camera price, subscription lock, 3-year cost · Sources: ring.com, store.google.com, us.arlo.com, kb.arlo.com · official pages and support articles · Prices may change'}, 'sources': [{'provider': 'Ring — plans and cameras', 'url': 'https://ring.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ring — support articles', 'url': 'https://ring.com/support/articles/lw54x/Understanding-Ring-Protect-subscriptions', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Google Home Premium and Nest cameras', 'url': 'https://store.google.com/us/product/google_home_premium?hl=en-US', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Arlo — Arlo Secure plans', 'url': 'https://us.arlo.com/pages/arlo-secure', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Arlo — cameras and support', 'url': 'https://us.arlo.com/products/arlo-essential-battery-3rd-gen', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:05:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-async-vs-alitu-vs-auphonic': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Podcast and creator AI editors · 3 services · watermarks, credit resets and per-hour billing · USD list price before tax', 'checked_at': '2026-12-31T00:20:00+09:00', 'checked_at_kst': '2026-12-31 00:20 KST', 'checked_at_utc': '2026-12-30T15:20Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:20 KST · USD · Creator AI editors · watermarks, credit resets, per-hour billing · Sources: async.com/pricing, async.com announcements, alitu.com/pricing, auphonic.com/pricing · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Async (formerly Podcastle) — Pricing', 'url': 'https://async.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "Async — 'Podcastle is now Async'", 'url': 'https://async.com/blog/podcastle-is-now-async/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Alitu — Pricing', 'url': 'https://alitu.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Auphonic — Pricing', 'url': 'https://auphonic.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Auphonic — Loyalty Rewards and Pricing FAQ', 'url': 'https://us.auphonic.com/help/web/pricing_faq.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-audible-vs-kindle-plus-vs-everand': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Audiobook and ebook subscriptions · 3 services · credit expiry, borrow caps and auto-renew · USD list price before tax', 'checked_at': '2026-12-31T00:20:00+09:00', 'checked_at_kst': '2026-12-31 00:20 KST', 'checked_at_utc': '2026-12-30T15:20Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:20 KST · USD · Audiobook and ebook subscriptions · credit expiry, borrow caps, auto-renew · Sources: audible.com/ep/memberbenefits, audible.com legal Conditions of Use, amazon.com Kindle+ help and terms, everand.com · official pricing and terms pages · Prices may change'}, 'sources': [{'provider': 'Audible — Membership plans and pricing', 'url': 'https://www.audible.com/ep/memberbenefits', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Audible — Conditions of Use (updated 2026-11-02)', 'url': 'https://www.audible.com/legal/conditions-of-use', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Amazon — Learn About Kindle+ and Kindle+ Terms of Use', 'url': 'https://www.amazon.com/gp/help/customer/display.html?nodeId=GTQEND3RFAFNLKU5', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'About Amazon — What is Kindle+ (updated 2026-10-22)', 'url': 'https://www.aboutamazon.com/news/devices/what-is-kindle-plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Everand — Plans and trial', 'url': 'https://www.everand.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Everand — App Store listing', 'url': 'https://apps.apple.com/us/app/everand-audiobooks-ebooks/id542557212', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-copilot-money-vs-simplifi-vs-pocketsmith': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Budgeting and net-worth apps · 3 services · intro pricing, auto-renewal and refund windows · USD list price before tax', 'checked_at': '2026-12-31T00:20:00+09:00', 'checked_at_kst': '2026-12-31 00:20 KST', 'checked_at_utc': '2026-12-30T15:20Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:20 KST · USD · Budgeting apps · intro pricing, auto-renewal, refund windows · Sources: copilot.money, apps.apple.com Copilot listing, quicken.com/products/simplifi1, support.simplifi.quicken.com, my.pocketsmith.com/plans · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Copilot Money — Pricing', 'url': 'https://www.copilot.money/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Copilot Money — App Store listing', 'url': 'https://apps.apple.com/us/app/copilot-track-budget-money/id1447330651', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Quicken Simplifi — Product and pricing page', 'url': 'https://www.quicken.com/products/simplifi1/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Quicken Simplifi — Subscription questions (help centre)', 'url': 'https://support.simplifi.quicken.com/en/articles/3363727-quicken-simplifi-subscription-questions', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PocketSmith — Plans and pricing', 'url': 'https://my.pocketsmith.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'PocketSmith — Learn Centre: Billing and plans', 'url': 'https://learn.pocketsmith.com/billing--plans/6a6X8SseDCPiP5Hj7PkZEi', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-gopro-hero13-black-vs-insta360-x6-vs-dji-osmo-pocket-3': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Action, 360 and vlog cameras · 3 cameras · cloud subscriptions, care plans and hidden extras · USD list price before tax', 'checked_at': '2026-12-31T00:20:00+09:00', 'checked_at_kst': '2026-12-31 00:20 KST', 'checked_at_utc': '2026-12-30T15:20Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:20 KST · USD · Action/360/vlog cameras · cloud subscriptions, care plans, missing extras · Sources: gopro.com/en/us, gopro.com subscription terms, store.insta360.com, us.store.dji.com · official store and service pages · Prices may change'}, 'sources': [{'provider': 'GoPro — HERO13 Black buy page (US)', 'url': 'https://gopro.com/en/us/shop/cameras/buy/hero13black/CHDHX-131-master.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GoPro — Cameras and MISSION 1', 'url': 'https://gopro.com/en/us/shop/cameras', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GoPro — Subscription', 'url': 'https://gopro.com/en/us/shop/subscriptions', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Insta360 — X6 and US store', 'url': 'https://store.insta360.com/product/x6', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Insta360 — Insta360+ and FlexiCare X6', 'url': 'https://store.insta360.com/product/insta360plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DJI — Osmo Pocket 3 (US store)', 'url': 'https://us.store.dji.com/products/osmo-pocket-3', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-steam-deck-oled-vs-rog-xbox-ally-x-vs-switch-2': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Handheld gaming devices · 3 devices · storage cards, subscriptions and 2-year totals · USD list price before tax', 'checked_at': '2026-12-31T00:20:00+09:00', 'checked_at_kst': '2026-12-31 00:20 KST', 'checked_at_utc': '2026-12-30T15:20Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:20 KST · USD · Handheld gaming devices · storage cards, subscription locks, 2-year totals · Sources: store.steampowered.com, steamdeck.com news, rog.asus.com, eshop.asus.com, nintendo.com store and price-revision notice · official store and news pages · Prices may change'}, 'sources': [{'provider': 'Valve — Steam Deck store and May 27, 2026 news', 'url': 'https://store.steampowered.com/hardware/steamdeck', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ASUS — ROG Xbox Ally X (2025)', 'url': 'https://rog.asus.com/us/gaming-handhelds/rog-ally/rog-xbox-ally-x-2025/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nintendo — Switch 2 system', 'url': 'https://www.nintendo.com/us/store/products/nintendo-switch-2-system-123669/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nintendo — Price revision notice (May 7, 2026)', 'url': 'https://www.nintendo.com/us/whatsnew/price-revision-for-nintendo-switch-2-system/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — P9 256 GB microSD Express card', 'url': 'https://www.samsung.com/us/memory-storage/memory-card/p9-256gb-microsd-express-card-sku-mb-mk256t-am/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:20:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-apple-tv-4k-vs-roku-ultra-vs-fire-tv-cube': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '4K streaming boxes · 2026-12-31 US prices · 3 devices · home-screen ads, remote buttons, smart-home hub, storage · USD list price before tax', 'checked_at': '2026-12-31T00:50:00+09:00', 'checked_at_kst': '2026-12-31 00:50 KST', 'checked_at_utc': '2026-12-30T15:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:50 KST · USD · 4K streaming boxes · home-screen ads, remote buttons, smart-home hub, storage · Sources: apple.com, roku.com, amazon.com, developer.amazon.com, amazon.com/AlexaPlus'}, 'sources': [{'provider': 'Apple — Buy Apple TV 4K', 'url': 'https://www.apple.com/shop/buy-tv/apple-tv-4k', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "Apple — Newsroom, 'Apple unveils the new Apple TV 4K' (October 13, 2026) and Apple TV pricing page", 'url': 'https://www.apple.com/newsroom/2026/10/apple-unveils-the-new-apple-tv-4k/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Roku — Roku Ultra product page', 'url': 'https://www.roku.com/products/players/roku-ultra', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Amazon — Fire TV Cube (3rd generation) product listing and Fire TV device specifications help', 'url': 'https://www.amazon.com/dp/B09BZZ3MM7', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Amazon — Alexa+ plans', 'url': 'https://www.amazon.com/AlexaPlus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-hellofresh-vs-factor-vs-home-chef-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Meal kit and prepared-meal subscriptions · 3 services · first-box discount, regular price, shipping, skip cut-off · USD list price before tax', 'checked_at': '2026-12-31T00:50:00+09:00', 'checked_at_kst': '2026-12-31 00:50 KST', 'checked_at_utc': '2026-12-30T15:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:50 KST · USD · meal kits and prepared meals · regular prices, shipping, skip and cancel cut-offs · Sources: hellofresh.com, factor75.com, homechef.com, provider help pages'}, 'sources': [{'provider': 'Home Chef — Home page, FAQ and discount fine print', 'url': 'https://www.homechef.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'HelloFresh — Plan pages and comparison articles', 'url': 'https://www.hellofresh.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Factor — Offer terms on factor75.com and FAQ prices as cited by December 2026 listings', 'url': 'https://www.factor75.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-moises-vs-lalal-ai-vs-bandlab-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI audio stem separation · 3 services · free caps, expiring credits and paywalls · USD list price before tax', 'checked_at': '2026-12-31T00:50:00+09:00', 'checked_at_kst': '2026-12-31 00:50 KST', 'checked_at_utc': '2026-12-30T15:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:50 KST · USD · AI stem separation · free caps, credit resets, paywalls · Sources: lalal.ai/pricing, bandlab.com/membership-pricing, help.bandlab.com, help.moises.ai, Moises US App Store listing'}, 'sources': [{'provider': 'LALAL.AI — Pricing', 'url': 'https://www.lalal.ai/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'BandLab — Membership Pricing', 'url': 'https://www.bandlab.com/membership-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "BandLab Help Centre — 'BandLab Membership FAQ' (December 20, 2026) and 'An update to BandLab's Free Plan' (December 22, 2026)", 'url': 'https://help.bandlab.com/hc/en-us/articles/20758981227033-BandLab-Membership-FAQ', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Moises Help Centre — file length, free-plan instruments, cancellation, refunds, free file deletion', 'url': 'https://help.moises.ai/hc/en-us/articles/360010855680-What-is-the-maximum-file-length', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Moises — US App Store listing and Terms of Service (updated October 7, 2026)', 'url': 'https://apps.apple.com/us/app/moises-the-musicians-app/id1515796612', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-roborock-vs-roomba-vs-dreame-robot-vacuum': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI robot vacuum and mop · flagship all-in-one stations · 3 brands · purchase price, annual consumables, warranty, cloud · USD list price before tax', 'checked_at': '2026-12-31T00:50:00+09:00', 'checked_at_kst': '2026-12-31 00:50 KST', 'checked_at_utc': '2026-12-30T15:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:50 KST · USD · flagship robot vacuums with all-in-one stations · device price, annual consumables, warranty, cloud · Sources: us.roborock.com, irobot.com, amazon.com, dreametech.com'}, 'sources': [{'provider': 'Roborock — Saros 20 Sonic product page and accessories', 'url': 'https://us.roborock.com/products/roborock-saros-20-sonic', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'iRobot — Roomba Max 705 Combo + AutoWash dock product page and accessories', 'url': 'https://www.irobot.com/en_US/roomba-max-705-combo-robot-plus-autowash-dock/X185220.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'iRobot — limited warranty and Roomba Max 705 series page', 'url': 'https://answers.irobot.com/ko/knowledge/3096', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dreame — X60 Max Ultra Complete product page and X60 accessories', 'url': 'https://www.dreametech.com/products/x60-max-ultra-complete-robot-vacuum', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Roborock, iRobot and Dreame — US store collections and accessory listings', 'url': 'https://us.roborock.com/collections/robot-vacuums', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-turbotax-vs-hr-block-vs-freetaxusa-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'US tax software · tax year 2026 returns filed in 2027 · 3 services · free-federal limits, state fees, upgrade triggers · USD list price before tax', 'checked_at': '2026-12-31T00:50:00+09:00', 'checked_at_kst': '2026-12-31 00:50 KST', 'checked_at_utc': '2026-12-30T15:50Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:50 KST · USD · US tax software for tax year 2026 · free limits, state fees, upgrade triggers · Sources: turbotax.intuit.com, hrblock.com/online-tax-filing, freetaxusa.com/pricing'}, 'sources': [{'provider': 'TurboTax — Online tax filing overview and compare products', 'url': 'https://turbotax.intuit.com/personal-taxes/online/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TurboTax — Do It Yourself Deluxe and Premium product pages and Free Edition page', 'url': 'https://turbotax.intuit.com/personal-taxes/online/deluxe.jsp', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TurboTax — Desktop pricing', 'url': 'https://turbotax.intuit.com/desktop-pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'H&R Block — Online tax filing', 'url': 'https://www.hrblock.com/online-tax-filing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'FreeTaxUSA — Pricing', 'url': 'https://www.freetaxusa.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:50:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-acrobat-vs-foxit-pdf-editor-vs-smallpdf-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'PDF editors · 3 apps · early-termination fees, AI credit caps, free daily limits · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · PDF editors · early-termination fee, AI credits, free daily limit · Sources: adobe.com/acrobat/pricing.html, adobe.com/legal/subscription-terms.html (effective 2026-08-01), helpx.adobe.com (updated 2026-12-14), foxit.com/pdf-editor/pricing/, foxit.com/ai/pricing/, foxit.com/support/refund-policy/, smallpdf.com/pricing, smallpdf.com/support, smallpdf.com/blog/how-to-cancel-a-smallpdf-subscription, apps.apple.com/us Smallpdf listing · official pages · Prices may change'}, 'sources': [{'provider': 'Adobe — Acrobat plans and pricing', 'url': 'https://adobe.com/acrobat/pricing.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe — Subscription and Cancellation Terms (US)', 'url': 'https://adobe.com/legal/subscription-terms.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe — Cancellation details for common Adobe plans', 'url': 'https://helpx.adobe.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Foxit — PDF Editor pricing', 'url': 'https://foxit.com/pdf-editor/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Foxit — AI Assistant pricing and refund policy', 'url': 'https://foxit.com/ai/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Smallpdf — Pricing, support and cancellation', 'url': 'https://smallpdf.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-airpods-max-2-vs-wh-1000xm6-vs-quietcomfort-ultra': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Flagship noise-cancelling headphones · 3 models · OS lock, lossless, upkeep · USD list price before tax', 'checked_at': '2026-12-31T00:30:00+09:00', 'checked_at_kst': '2026-12-31 00:30 KST', 'checked_at_utc': '2026-12-30T15:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:30 KST · USD · flagship noise-cancelling headphones · OS lock, lossless, upkeep · Sources: apple.com/airpods-max, apple.com/shop/buy-airpods/airpods-max, apple.com/applecare, apple.com/shop AirPods Max ear cushions, electronics.sony.com WH-1000XM6 and headphone accessories, bose.com QuietComfort Ultra Headphones (2nd Gen) · official pages · Prices and sales change'}, 'sources': [{'provider': 'Apple — AirPods Max 2', 'url': 'https://www.apple.com/airpods-max/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Buy AirPods Max 2', 'url': 'https://www.apple.com/shop/buy-airpods/airpods-max', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — AppleCare', 'url': 'https://www.apple.com/applecare/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — AirPods Max Ear Cushions', 'url': 'https://www.apple.com/shop/product/ma6c4zm/a/airpods-max-ear-cushions-midnight', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sony — WH-1000XM6', 'url': 'https://electronics.sony.com/audio/headphones/headband/p/wh1000xm6-b', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sony — Headphone Accessories', 'url': 'https://electronics.sony.com/audio/headphones/c/headphone-accessories', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bose — QuietComfort Ultra Headphones (2nd Gen)', 'url': 'https://www.bose.com/p/headphones/bose-quietcomfort-ultra-headphones-2nd-gen/QCUH2-HEADPHONEARN.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sony — Protection Plans', 'url': 'https://protect.electronics.sony.com/protect', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-ancestrydna-vs-23andme-vs-myheritage': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Home DNA tests · 3 companies · kit price vs membership renewal, free-trial auto-charge, data deletion rules · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · home DNA tests · kit price vs membership renewal, free-trial auto-charge, data deletion rules · Sources: ancestry.com/dna, ancestry.com/c/dna/compare-ancestry-dna-test-kits, 23andme.com, 23andme.org/shop/premium-ancestry-health, myheritage.com/dna, help.ancestry.com, 23andMe Support, MyHeritage Help · official pages · Prices may change'}, 'sources': [{'provider': 'Ancestry — DNA (holiday sale page and offer terms)', 'url': 'https://www.ancestry.com/dna/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ancestry — Compare AncestryDNA products', 'url': 'https://www.ancestry.com/c/dna/compare-ancestry-dna-test-kits', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': '23andMe — home page (plans and FAQ)', 'url': 'https://www.23andme.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': '23andMe — Premium Ancestry + Health product page', 'url': 'https://www.23andme.org/shop/premium-ancestry-health/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'MyHeritage — DNA test page', 'url': 'https://www.myheritage.com/dna', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "23andMe Support — Requesting 23andMe Account Closure; What's In Your Account Settings?", 'url': 'https://support.23andme.org/hc/en-us/articles/42964416955543', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ancestry Help — Deleting Your AncestryDNA Results; Deleting Your Ancestry Account', 'url': 'https://help.ancestry.com/hc/en-us/articles/53933269411475', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'MyHeritage Help — How do I delete my account on MyHeritage?; How can I cancel the automatic renewal of a subscription?', 'url': 'https://www.myheritage.com/help/en/articles/12851856', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-aura-vs-experian-identityworks-vs-identity-guard-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Identity theft protection · credit monitoring · 3 services · trial, first-year price, renewal, coverage tiers · USD list price before tax', 'checked_at': '2026-12-31T01:00:00+09:00', 'checked_at_kst': '2026-12-31 01:00 KST', 'checked_at_utc': '2026-12-30T16:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:00 KST · USD · identity theft protection and credit monitoring · trial, first-year price, renewal, coverage · Sources: aura.com/pricing and refund policy, experian.com/plans, identityguard.com/plans'}, 'sources': [{'provider': 'Aura — Plans and pricing', 'url': 'https://www.aura.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aura — 60-day money-back guarantee', 'url': 'https://www.aura.com/legal/refund-policy', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aura — License and terms of service (effective 2026-10-01)', 'url': 'https://www.aura.com/legal/service-terms', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aura — FAQ (Aura and Identity Guard)', 'url': 'https://www.aura.com/faq', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Experian — Membership plans and pricing', 'url': 'https://www.experian.com/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Identity Guard — Plans and pricing', 'url': 'https://www.identityguard.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-camscanner-vs-adobe-scan-vs-scanner-pro-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Mobile document scanners · 3 apps · weekly plans, watermarks, OCR caps and auto-renewal · USD list price before tax', 'checked_at': '2026-12-31T01:00:00+09:00', 'checked_at_kst': '2026-12-31 01:00 KST', 'checked_at_utc': '2026-12-30T16:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:00 KST · USD · mobile document scanners · weekly plans, watermarks, OCR limits · Sources: US App Store listings, camscanner.com FAQ, adobe.com Scan help and Acrobat plans, readdle.com Scanner Pro help'}, 'sources': [{'provider': 'CamScanner — FAQ (Editing & OCR, watermark, purchase)', 'url': 'https://www.camscanner.com/faq', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'CamScanner — US App Store listing', 'url': 'https://apps.apple.com/us/app/camscanner-pdf-scanner-app/id388627783', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe Scan — Manage subscriptions (Android, updated 2026-05-25)', 'url': 'https://www.adobe.com/devnet-docs/adobescan/android/en/managingsubscriptions.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe Scan — US App Store listing', 'url': 'https://apps.apple.com/us/app/adobe-scan-pdf-doc-scanner/id1199564834', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe — Acrobat plans and pricing', 'url': 'https://www.adobe.com/acrobat/plans.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Scanner Pro — Readdle help: use Scanner Pro for free or subscribe', 'url': 'https://support.readdle.com/scannerpro/billing-subscription/use-scanner-pro-for-free-or-subscribe', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Scanner Pro — US App Store listing and December 2026 price readings', 'url': 'https://apps.apple.com/us/app/scanner-pro-scan-documents/id333710667', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-day-one-vs-journey-vs-apple-journal-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Journal and diary apps · 3 apps · annual-only billing, cancellation rules, data export, cloud limits · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · journal and diary apps · annual-only billing, cancellation rules, data export, cloud limits · Sources: dayoneapp.com/plans, dayoneapp.com/guides/premium-subscription, journey.cloud/membership, support.journey.cloud, US App Store listings for Journal and Journey, support.apple.com/121822, support.apple.com/108047 · official pages · Prices may change'}, 'sources': [{'provider': 'Day One — Plans and full feature comparison', 'url': 'https://dayoneapp.com/plans/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Day One — Pricing and features guide; Subscribing; Subscription FAQ', 'url': 'https://dayoneapp.com/guides/premium-subscription/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Journey — Membership', 'url': 'https://journey.cloud/membership', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Journey — Support: Membership license, Premium license, Comparison of Free and Paid Plans, Refund and Cancellation Policy', 'url': 'https://support.journey.cloud/en/categories/purchase-payment', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Journey — US App Store listing', 'url': 'https://apps.apple.com/us/app/journey-diary-journal/id1300202543', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Journal App Store listing', 'url': 'https://apps.apple.com/us/app/journal/id6447391597', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple Support — Back up, export, and print Journal entries; iCloud+ plans and pricing', 'url': 'https://support.apple.com/en-us/121822', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-eero-vs-nest-wifi-pro-vs-deco': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Mesh Wi-Fi routers · 3 brands · hardware price + paid security subscriptions · USD list price before tax', 'checked_at': '2026-12-31T00:30:00+09:00', 'checked_at_kst': '2026-12-31 00:30 KST', 'checked_at_utc': '2026-12-30T15:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:30 KST · USD · mesh Wi-Fi · hardware price + paid subscriptions · Sources: eero.com/shop, eero.com/plus, eero 7 and eero Pro 7 pages, store.google.com/product/nest_wifi_pro, us.store.tapo.com (TP-Link Tapo Store), tp-link.com/us/support/faq/3007 (HomeShield) · official pages · Prices and sales change'}, 'sources': [{'provider': 'eero — Shop', 'url': 'https://eero.com/shop', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'eero — eero 7 and eero Pro 7 product pages', 'url': 'https://eero.com/shop/eero-7', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'eero — eero Plus', 'url': 'https://eero.com/plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Nest Wifi Pro', 'url': 'https://store.google.com/product/nest_wifi_pro', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TP-Link — Tapo Store mesh Wi-Fi', 'url': 'https://us.store.tapo.com/collections/mesh-wifi', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TP-Link — HomeShield plans and pricing FAQ', 'url': 'https://www.tp-link.com/us/support/faq/3007/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-eight-sleep-pod-vs-hatch-restore-vs-loftie': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart sleep devices · 3 brands · body price · required subscription · three-year total cost · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · smart sleep devices · body price, required subscription, three-year total cost · Sources: eightsleep.com/product/pod, eightsleep.com/autopilot, help.eightsleep.com (2026-09-13), hatch.co/restore, hatch.co/membership, help.hatch.co, loftie.com/products/loftie, loftie.com/pages/loftie-plus-support, US App Store · official pages · Prices may change'}, 'sources': [{'provider': 'Eight Sleep — Pod 6 product page', 'url': 'https://www.eightsleep.com/product/pod/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Eight Sleep — Autopilot', 'url': 'https://www.eightsleep.com/autopilot/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Eight Sleep Help — Can I buy the Pod without Autopilot? (2026-09-13)', 'url': 'https://help.eightsleep.com/en_us/can-i-buy-the-pod-without-autopilot-S1BzQo5rn', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hatch — Restore 3 product page', 'url': 'https://www.hatch.co/restore', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hatch — Hatch+ membership and support articles', 'url': 'https://www.hatch.co/membership', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Loftie — Loftie Clock product page', 'url': 'https://loftie.com/products/loftie', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Loftie — Loftie Membership support', 'url': 'https://loftie.com/pages/loftie-plus-support', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Loftie — US App Store listing (in-app purchases)', 'url': 'https://apps.apple.com/us/app/loftie/id1486881703', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-envato-elements-vs-shutterstock-vs-adobe-stock-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Stock photos, video & templates · 3 subscriptions · credit expiry, per-project licences, early-cancellation fees · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · stock photo, video & template subscriptions · credit expiry, per-project licences, early-cancellation fees · Sources: elements.envato.com/pricing, help.elements.envato.com (User Terms revised 2026-11-10; cancellation 2026-12-22), shutterstock.com/pricing (KR page), stock.adobe.com/pricing, stock.adobe.com/license-terms · official pages · Prices may change'}, 'sources': [{'provider': 'Envato Elements — Plans & pricing', 'url': 'https://elements.envato.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Envato — Cancellation and refund help', 'url': 'https://help.elements.envato.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Shutterstock — Pricing page (KR) and US reads', 'url': 'https://shutterstock.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe Stock — Plans and pricing', 'url': 'https://stock.adobe.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Adobe Stock — Credit packs and licence terms', 'url': 'https://stock.adobe.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-geforce-now-vs-boosteroid-vs-shadow-pc-hours': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Cloud gaming subscriptions · 3 services · monthly playtime caps, queues, extra-hour packs, games bought separately, refund rules · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD (Boosteroid: EUR) · cloud gaming subscriptions · 100-hour caps, queues, extra-hour packs, refunds · Sources: nvidia.com/en-us/geforce-now/faq, nvidia.com/en-us/geforce-now/membership-terms, nvidia.com/en-us/geforce-now/premium-memberships, boosteroid.com/terms, boosteroid.com/festive-frenzy-deal, help.boosteroid.com, shadow.tech/us/shadowpc/offers, support.shadow.tech · official pages · Prices may change'}, 'sources': [{'provider': 'NVIDIA — GeForce NOW FAQ', 'url': 'https://www.nvidia.com/en-us/geforce-now/faq/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NVIDIA — GeForce NOW membership terms', 'url': 'https://www.nvidia.com/en-us/geforce-now/membership-terms/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NVIDIA — GeForce NOW premium memberships', 'url': 'https://www.nvidia.com/en-us/geforce-now/premium-memberships/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Boosteroid — Terms of use', 'url': 'https://boosteroid.com/terms/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Boosteroid — Festive Frenzy Deal', 'url': 'https://boosteroid.com/festive-frenzy-deal/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Boosteroid Help Center — refunds and cancellation', 'url': 'https://help.boosteroid.com/en/content/i-want-a-refund-Hmg7I', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Shadow — US offers', 'url': 'https://shadow.tech/us/shadowpc/offers/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Shadow Support — pricing and plan limits', 'url': 'https://support.shadow.tech/hc/en-us/articles/53929148367761', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-godaddy-vs-bluehost-vs-squarespace-hosting-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Web hosting & domains · 3 providers · first-term bait, renewal jumps, privacy and SSL add-ons · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · web hosting & domains · first-term price, renewal price, privacy/SSL/backup add-ons · Sources: godaddy.com/hosting/web-hosting, godaddy.com/hosting/cheap-web-hosting, godaddy.com/pricing, godaddy.com/resources/skills/how-much-domain-name-cost (2026-11-16), bluehost.com/hosting/shared, bluehost.com/help/article/shared-hosting-prices (updated 2026-06-27), bluehost.com/help/article/addons-renewal-pricing (2026-12-04), squarespace.com/pricing, support.squarespace.com (2026-10-30, 2026-12-16) · official pages · Prices may change'}, 'sources': [{'provider': 'GoDaddy — Web Hosting plans', 'url': 'https://godaddy.com/hosting/web-hosting', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GoDaddy — Cheap Web Hosting', 'url': 'https://godaddy.com/hosting/cheap-web-hosting', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'GoDaddy — Plans and pricing / domain costs', 'url': 'https://godaddy.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bluehost — Shared hosting plans', 'url': 'https://bluehost.com/hosting/shared', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bluehost — Renewal and add-on price help articles', 'url': 'https://bluehost.com/help/article/addons-renewal-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Squarespace — Pricing and domain help', 'url': 'https://squarespace.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-insta360-link-2-vs-elgato-facecam-vs-logitech-mx-brio': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '4K AI webcams · 3 webcams · auto-framing, gimbal, GPU requirements, accessories and software costs · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · 4K AI webcams · auto-framing, gimbal, GPU requirements, accessories, software costs · Sources: store.insta360.com/product/link-2, insta360.com/product/insta360-link2, store.insta360.com accessory pages, elgato.com/us/en/p/facecam-4k, elgato.com/us/en/p/facecam-mk2, elgato.com/us/en/p/facecam-neo, logitech.com/en-us/shop/p/mx-brio-4k-webcam · official pages · Prices may change'}, 'sources': [{'provider': 'Insta360 Store — Link 2 and Link 2C', 'url': 'https://store.insta360.com/product/link-2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Insta360 — Link 2 and Link 2C product page (features and specs)', 'url': 'https://www.insta360.com/product/insta360-link2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Insta360 Store — Mini 2-in-1 Tripod', 'url': 'https://store.insta360.com/product/mini_2-in-1_tripod', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Elgato — Facecam 4K', 'url': 'https://www.elgato.com/us/en/p/facecam-4k', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Elgato — Facecam (MK.2) and Facecam Neo', 'url': 'https://www.elgato.com/us/en/p/facecam-mk2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Elgato — Elgato Studio 2.0 release notes and software overview', 'url': 'https://help.elgato.com/hc/en-us/articles/52643329182225', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Logitech — MX Brio UHD 4K Webcam', 'url': 'https://www.logitech.com/en-us/shop/p/mx-brio-4k-webcam', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-lg-oled-g6-vs-samsung-s95h-vs-sony-bravia-8-ii-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '65-inch OLED TVs · 3 brands · body price, stand and mount, extended warranty, home-screen ads, HDMI 2.1 ports · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · 65-inch OLED TVs · body price, stand/mount, extended warranty, home-screen ads, HDMI 2.1 · Sources: lg.com/us/tvs/lg-oled65g6wua-oled-4k-tv, lg.com/us/newsroom (2026-03-05), lg.com/us/support/warranty-information, lg.com/us/newsroom (2026-09-12), samsung.com/us/tvs/oled-tv 65 S95H & S90H spec sheets, samsung.com/us/support (Samsung Care+ TV FAQ), electronics.sony.com/tv-video/televisions (BRAVIA 8 II K65XR80M2, BRAVIA 6), Sony K65XR80M2 spec sheet, support.google.com/googletv (ad settings, apps only mode) · official pages · Prices may change'}, 'sources': [{'provider': 'LG — OLED evo G6 65-inch product page', 'url': 'https://lg.com/us/tvs/lg-oled65g6wua-oled-4k-tv', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LG — 2026 flagship TV pricing newsroom', 'url': 'https://lg.com/us/newsroom/media-entertainment/lg-announces-pricing-and-availability-for-2026-flagship-tv-models', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'LG — warranty, privacy statement and Premium Care', 'url': 'https://lg.com/us/support/warranty-information', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — OLED S95H and S90H 65-inch pages and spec sheets', 'url': 'https://samsung.com/us/tvs/oled-tv/65-inch-oled-4k-tv-s95h-sku-qn65s95hafxza/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Samsung — Samsung Care+ for TVs', 'url': 'https://samsung.com/us/support/samsung-care-plus/home-appliances-and-electronics/faqs/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sony — BRAVIA 8 II K65XR80M2 page, spec sheet and Google TV ad settings', 'url': 'https://electronics.sony.com/tv-video/televisions/all-tvs/p/k65xr80m2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-life360-vs-find-my-vs-family-link': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Family location and safety apps · 3 options · free vs paid, auto-renew, device limits · USD list price before tax', 'checked_at': '2026-12-31T00:30:00+09:00', 'checked_at_kst': '2026-12-31 00:30 KST', 'checked_at_utc': '2026-12-30T15:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:30 KST · USD · family location and safety · free vs paid, auto-renew, device limits · Sources: life360.com/plans (US), apple.com/icloud/find-my, apple.com/family-sharing, families.google/familylink, support.google.com/families · official pages · Prices and features may change'}, 'sources': [{'provider': 'Life360 — Membership plans (US)', 'url': 'https://www.life360.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — iCloud Find My', 'url': 'https://www.apple.com/icloud/find-my/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Apple — Family Sharing', 'url': 'https://www.apple.com/family-sharing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Family Link', 'url': 'https://families.google/familylink/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google — Get started with Family Link', 'url': 'https://support.google.com/families/answer/7101025', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-logitech-mx-vs-keychron-vs-razer-pro-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Premium wireless keyboard & mouse · 3 ecosystems · bundle extras, app requirements, discontinued features · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · premium wireless keyboard & mouse · bundle extras, app requirements, discontinued features · Sources: logitech.com/en-us/shop/p/mx-master-4, logitech.com/en-us/shop/g/mx-master-series, logitech.com/en-us/shop/deals, support.logi.com (Logi AI Prompt Builder discontinued), hub.sync.logitech.com (Logi Bolt receiver list), keychron.com (Q6 Max, Q1 Max, K Max series, Max & Kx deals), razer.com/productivity/razer-pro-click-v2, razer.com/productivity/razer-pro-type-ergo · official pages · Prices may change'}, 'sources': [{'provider': 'Logitech — MX Master 4 product page', 'url': 'https://logitech.com/en-us/shop/p/mx-master-4', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Logitech — MX Master series, deals and ecosystem pages', 'url': 'https://logitech.com/en-us/shop/g/mx-master-series', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Logitech — Logi AI Prompt Builder discontinued', 'url': 'https://support.logi.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Keychron — Q6 Max and Max series prices', 'url': 'https://keychron.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Razer — Pro Click V2', 'url': 'https://razer.com/productivity/razer-pro-click-v2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Razer — Pro Type Ergo and reviews', 'url': 'https://razer.com/productivity/razer-pro-type-ergo', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-nest-learning-thermostat-vs-ecobee-vs-honeywell-home': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart thermostats · 3 brands · body price, extra sensors, subscription locks, wiring compatibility · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · smart thermostats · body price, extra sensors, subscription locks, wiring compatibility · Sources: store.google.com/us/product/nest_learning_thermostat_4th_gen, store.google.com/us/product/nest_temperature_sensor_2nd_gen, ecobee.com/en-us/smart-thermostats, ecobee.com/en-us/smart-security/security-plans, ecobee.com/en-us/sensors/smart-temperature-occupancy-sensor, honeywellhome.com/products/x8s-smart-thermostat, honeywellhome.com/products/x2s-smart-thermostat, resideo.com/us/en/thermostats · official pages · Prices may change'}, 'sources': [{'provider': 'Google Store — Nest Learning Thermostat (4th gen)', 'url': 'https://store.google.com/us/product/nest_learning_thermostat_4th_gen', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Google Store — Nest Temperature Sensor (2nd gen) and Nest Thermostat', 'url': 'https://store.google.com/us/product/nest_temperature_sensor_2nd_gen', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ecobee — Smart Thermostats', 'url': 'https://www.ecobee.com/en-us/smart-thermostats/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ecobee — Smart Security plans and SmartSensor', 'url': 'https://www.ecobee.com/en-us/smart-security/security-plans/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Honeywell Home — X8S Smart Thermostat', 'url': 'https://www.honeywellhome.com/products/x8s-smart-thermostat', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Honeywell Home — X2S Smart Thermostat; T9 and T10+ pages', 'url': 'https://www.honeywellhome.com/products/x2s-smart-thermostat', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Resideo — Featured Thermostats', 'url': 'https://www.resideo.com/us/en/thermostats/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-new-york-times-vs-wsj-vs-economist-subscription': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'News and business subscriptions · 3 outlets · intro prices, renewal jumps, cancellation · USD list price before tax', 'checked_at': '2026-12-31T00:30:00+09:00', 'checked_at_kst': '2026-12-31 00:30 KST', 'checked_at_utc': '2026-12-30T15:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:30 KST · USD · news and business subscriptions · intro prices, renewal jumps, cancellation · Sources: nytimes.com/subscription (US), help.nytimes.com Terms of Sale, wsj.com/subscribe (US), economist.com/subscribe (US), economistgroup.com/terms-of-use · official pages · Prices and sales end dates change'}, 'sources': [{'provider': 'The New York Times — Subscription (US)', 'url': 'https://www.nytimes.com/subscription', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The New York Times — Games and Cooking', 'url': 'https://www.nytimes.com/subscription/games', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The New York Times — Terms of Sale', 'url': 'https://help.nytimes.com/hc/en-us/articles/115014893968-Terms-of-Sale', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The New York Times — Cancel Your Subscription', 'url': 'https://help.nytimes.com/hc/en-us/articles/360003499613-Cancel-Your-Subscription', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The Wall Street Journal — Subscribe (US)', 'url': 'https://www.wsj.com/subscribe', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The Economist — Subscribe (US)', 'url': 'https://www.economist.com/subscribe', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'The Economist Group — Terms of use', 'url': 'https://www.economistgroup.com/terms-of-use', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-on1-photo-raw-vs-luminar-vs-dxo-photolab': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'RAW photo editors · 3 apps · perpetual licence vs. AI subscription, upgrade pricing, refund windows · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · RAW photo editors · perpetual licence vs AI subscription, upgrade pricing, refund windows · Sources: on1.com/products/photo-raw/buy, skylum.com/luminar/pricing, skylum.com/luminar-prime, dxo.com/en/shop, support.dxo.com refund article · official pages · Prices may change'}, 'sources': [{'provider': 'ON1 — Buy ON1 Photo RAW 2027 (buy page and page HTML)', 'url': 'https://www.on1.com/products/photo-raw/buy/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ON1 — ON1 Photo RAW product page (feature comparison)', 'url': 'https://www.on1.com/products/photo-raw/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Skylum — Luminar pricing', 'url': 'https://skylum.com/luminar/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Skylum — Luminar Prime', 'url': 'https://skylum.com/luminar-prime', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DxO — Shop (Holiday Season)', 'url': 'https://www.dxo.com/en/shop', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DxO — Support: What is your refund policy for DxO software?', 'url': 'https://support.dxo.com/hc/en-us/articles/4496750607633', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'DxO — PhotoLab 10 product page', 'url': 'https://www.dxo.com/dxo-photolab/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-philips-hue-vs-govee-vs-nanoleaf-smart-lighting': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart lighting · 3 ecosystems · Bridge and hub cost, subscriptions, Matter support, 3-year expansion totals · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · smart lighting · Bridge and hub cost, subscriptions, Matter, 3-year expansion · Sources: philips-hue.com/en-us (starter kits, Bridge Pro, Hue Secure plans), philips-hue.com Sync TV pricing, us.govee.com, nanoleaf.me (product data), nanoleaf.me Premium, signify.com press releases · official pages · Prices may change'}, 'sources': [{'provider': 'Philips Hue — Smart lighting starter kits (US)', 'url': 'https://www.philips-hue.com/en-us/products/smart-light-starter-kits', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Philips Hue — Bridge Pro', 'url': 'https://www.philips-hue.com/en-us/p/hue-bridge-pro/046677582111', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Philips Hue — Hue Secure plans', 'url': 'https://www.philips-hue.com/en-us/explore-hue/propositions/smart-home-security/subscription-plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Philips Hue — Bridge FAQ and limits', 'url': 'https://www.philips-hue.com/en-us/explore-hue/faq/controls/how-many-hue-bridges-do-i-need', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Signify — Philips Hue Sync TV app on LG TVs', 'url': 'https://www.signify.com/global/our-company/news/press-releases/2025/20250225-signify-releases-philips-hue-tv-app-for-lg-tvs', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Govee — US store and product pages', 'url': 'https://us.govee.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nanoleaf — US store product data', 'url': 'https://nanoleaf.me/products.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Nanoleaf — Desktop App and Premium', 'url': 'https://nanoleaf.me/en-us/pages/nanoleaf-desktop-app', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-raycast-pro-vs-setapp-vs-alfred-powerpack': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Mac launchers and app bundles · 3 options · AI credits, yearly billing, one-time licenses · USD list price before tax', 'checked_at': '2026-12-31T00:30:00+09:00', 'checked_at_kst': '2026-12-31 00:30 KST', 'checked_at_utc': '2026-12-30T15:30Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 00:30 KST · USD (Alfred: GBP) · Mac launchers and app bundles · AI credits, yearly billing, one-time licenses · Sources: raycast.com/pricing, setapp.com/pricing, alfredapp.com/shop, alfredapp.com/help/powerpack/license-types, alfredapp.com/changelog · official pricing and help pages · Prices may change'}, 'sources': [{'provider': 'Raycast — Pricing', 'url': 'https://www.raycast.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Setapp — Pricing', 'url': 'https://setapp.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Alfred — Shop', 'url': 'https://www.alfredapp.com/shop/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Alfred — License Types', 'url': 'https://www.alfredapp.com/help/powerpack/license-types/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Alfred — Change Log', 'url': 'https://www.alfredapp.com/changelog/', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Exchange rate — exchangerate-api', 'url': 'https://open.er-api.com/v6/latest/GBP', 'type': 'official_pricing', 'checked_at': '2026-12-31T00:30:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-schlage-encode-plus-vs-yale-assure-lock-2-vs-aqara-smart-lock': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart door locks · 3 lock families · Apple Home Key, Matter over Thread, hub requirements, 3-year cost without subscriptions · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · smart door locks · Apple Home Key, Matter over Thread, hub and module requirements, 3-year cost without subscriptions · Sources: schlage.com/en/home/smart-locks/encode-plus.html, schlage.com/en/home/smart-locks/sense-pro.html, schlage.com/en/home/smart-locks/works-with.html, shopyalehome.com/pages/yale-assure-lock-2, shopyalehome.com/pages/yale-assure-lock-2-plus, shopyalehome.com products, us.aqara.com products for U400, U200 and Hub M3 · official pages · Prices may change'}, 'sources': [{'provider': 'Schlage — Encode Plus Smart WiFi Deadbolt', 'url': 'https://www.schlage.com/en/home/smart-locks/encode-plus.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Schlage — Encode Plus product page (features and specs)', 'url': 'https://www.schlage.com/en/home/products/BE499WBCENFFF.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Schlage — Sense Pro Smart Deadbolt', 'url': 'https://www.schlage.com/en/home/smart-locks/sense-pro.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Schlage — Works With (Apple Home and home keys)', 'url': 'https://www.schlage.com/en/home/smart-locks/works-with.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Yale — Assure Lock 2 and Assure Lock 2 Plus pages', 'url': 'https://shopyalehome.com/pages/yale-assure-lock-2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Yale — US store product data (prices and stock)', 'url': 'https://shopyalehome.com/products.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Aqara — US store product data (U400, U200, Hub M3)', 'url': 'https://us.aqara.com/products/smart-lock-u400', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-simplisafe-vs-adt-vs-vivint-monitoring-contracts': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Home security alarm monitoring · 3 providers · 36-month contracts, early-termination penalties, DIY vs pro install, 3-year totals · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · home alarm monitoring · 36-month contracts, early-termination penalties, DIY vs pro install · Sources: simplisafe.com/features-alarm-monitoring, simplisafe.com (plan data: Core $30, Pro $50, Pro Plus $80), home-protection.adt.com, adt.com/about-adt/legal/residential-terms-and-conditions, adt.com/blu/monitoring, vivint.com/resources/article/vivint-monthly-pricing, vivint.com/packages/home-security-homeprotect, support.vivint.com/article/Policy-Cancellation · official pages · Prices may change'}, 'sources': [{'provider': 'SimpliSafe — Alarm monitoring plans', 'url': 'https://simplisafe.com/features-alarm-monitoring', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'SimpliSafe — plan data on the monitoring page', 'url': 'https://simplisafe.com/assets/planData-Q8PPG-4l.js', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'SimpliSafe Support — Packages offered', 'url': 'https://support.simplisafe.com/articles/orders-warranty/what-are-the-packages-offered-for-simplisafe-security-systems', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ADT — Home security (home-protection.adt.com)', 'url': 'https://home-protection.adt.com/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ADT — Residential security terms and conditions', 'url': 'https://www.adt.com/about-adt/legal/residential-terms-and-conditions', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ADT Blu — Monitoring plans', 'url': 'https://www.adt.com/blu/monitoring', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vivint — Vivint monthly pricing', 'url': 'https://www.vivint.com/resources/article/vivint-monthly-pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vivint — HomeProtect page', 'url': 'https://www.vivint.com/packages/home-security-homeprotect', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Vivint Support — Policy: Cancellation', 'url': 'https://support.vivint.com/article/Policy-Cancellation', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-skillshare-vs-domestika-vs-brilliant-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Online learning subscriptions · 3 platforms · trial conversion, promo first year, renewal, refunds · USD list price before tax', 'checked_at': '2026-12-31T01:00:00+09:00', 'checked_at_kst': '2026-12-31 01:00 KST', 'checked_at_utc': '2026-12-30T16:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:00 KST · USD · online learning subscriptions · trial, promo first year, renewal, refunds · Sources: skillshare.com pricing and help, domestika.org/plus and support articles, brilliant.org/subscribe and help'}, 'sources': [{'provider': 'Skillshare — Pricing', 'url': 'https://www.skillshare.com/en/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Skillshare — Help Center: refunds, subscriptions, charges', 'url': 'https://help.skillshare.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Domestika — Domestika Plus', 'url': 'https://www.domestika.org/en/plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Domestika — Support: Refunds and Exchanges Policy; Can I get a refund for Domestika Plus?; All about Plus credits; cancelling Plus', 'url': 'https://support.domestika.org', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Brilliant — Premium subscription page', 'url': 'https://brilliant.org/subscribe/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Brilliant — Help: free trials, what is Premium, refunds; Terms of Use', 'url': 'https://brilliant.org/help/pricing-and-plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-speechify-vs-naturalreader-vs-elevenreader-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Text-to-speech reading apps · 3 apps · yearly prepay, trial auto-charge, character caps, personal-use licences · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · text-to-speech reading apps · trial auto-charge, yearly prepay, character caps · Sources: speechify.com/pricing, speechify.com/refund-policy, naturalreaders.com/webapp.html, help.naturalreaders.com (2026-11-12), naturalreaders.com/comm.html, elevenreader.io/pricing, elevenreader.io · official pages · Prices may change'}, 'sources': [{'provider': 'Speechify — Pricing (plan cards and FAQ)', 'url': 'https://speechify.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Speechify — Refund Policy', 'url': 'https://speechify.com/refund-policy/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NaturalReader — Personal web app and pricing FAQ', 'url': 'https://www.naturalreaders.com/webapp.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NaturalReader Help Center — Plans & Pricing (Personal Version)', 'url': 'https://help.naturalreaders.com/en/articles/8854700-plans-pricing-personal-version', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NaturalReader — Commercial AI voice generator', 'url': 'https://www.naturalreaders.com/comm.html', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ElevenReader — Pricing and FAQ', 'url': 'https://elevenreader.io/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'ElevenReader — Homepage FAQ', 'url': 'https://elevenreader.io/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-synology-vs-ugreen-nasync-vs-ubiquiti-unas-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Home NAS · 3 makers · chassis + drives, drive policy, break-even vs cloud · USD list price before tax', 'checked_at': '2026-12-31T01:00:00+09:00', 'checked_at_kst': '2026-12-31 01:00 KST', 'checked_at_utc': '2026-12-30T16:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:00 KST · USD · home NAS · chassis + drives, drive policy, break-even vs cloud · Sources: synology.com, ai.ugreen.com, store.ui.com, B&H/Newegg/Adorama/Micro Center/Amazon listings, Newegg drive listings'}, 'sources': [{'provider': 'Synology — DS225+, DS425+ and DS925+ product pages', 'url': 'https://www.synology.com/en-us/products/DS225+', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Synology — DSM 7.3 drive policy', 'url': 'https://synologylab.com', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'UGREEN — NASync DXP series and DXP4800 Pro', 'url': 'https://ai.ugreen.com/collections/dxp-series', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ubiquiti — UniFi Network Storage (UNAS) category', 'url': 'https://store.ui.com/us/en/category/network-storage', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-tinder-vs-bumble-vs-hinge-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Dating app subscriptions · 3 apps · weekly auto-billing, personalised pricing, app-only price lists, refund rules · USD list price before tax', 'checked_at': '2026-12-31T01:45:00+09:00', 'checked_at_kst': '2026-12-31 01:45 KST', 'checked_at_utc': '2026-12-30T16:45Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:45 KST · USD · dating app subscriptions · weekly auto-billing, personalised pricing, app-only price lists, refund rules · Sources: help.tinder.com, tinder.com/terms/intl/en, support.bumble.com, bumble.com/terms, help.hinge.co, hinge.co/terms, US App Store listings, TechCrunch (2026-12-28) · official pages + dated news · Prices may change'}, 'sources': [{'provider': 'Tinder — Terms of Use (effective 2026-03-05)', 'url': 'https://tinder.com/terms/intl/en/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Tinder — Help: Tinder subscriptions (updated 2026-12-08)', 'url': 'https://www.help.tinder.com/hc/en-us/articles/115004487406', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Tinder — Help: Cancel your subscription; Refund Requests (updated 2026-09-09)', 'url': 'https://www.help.tinder.com/hc/en-us/articles/115003554466', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Tinder — US App Store listing (in-app purchases)', 'url': 'https://apps.apple.com/us/app/tinder-dating-app/id547702041', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "Bumble — Support: Understanding Bumble's paid features; Pricing information for paid features; Managing and Canceling subscriptions (2026-08/09)", 'url': 'https://support.bumble.com/hc/en-us/articles/32668790872733', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bumble — Terms (updated 2026-12-21)', 'url': 'https://bumble.com/terms', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Bumble — US App Store listing (in-app purchases)', 'url': 'https://apps.apple.com/us/app/bumble-dating-app/id930441707', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hinge — Help: Subscription and Purchase Benefits; Subscribing; Adjusting or Canceling; How can I request a refund? (updated 2026-12-10 to 12-15)', 'url': 'https://help.hinge.co/hc/en-us/articles/38014282744595', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TechCrunch — How Hinge is courting an AI-wary Gen Z (2026-12-28)', 'url': 'https://techcrunch.com/2026/12/28/how-hinge-is-courting-an-ai-wary-gen-z/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hinge — US App Store listing (in-app purchases)', 'url': 'https://apps.apple.com/us/app/hinge-dating-app/id595287172', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:45:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-todoist-vs-ticktick-vs-things-3-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': "To-do and habit apps · 3 apps · subscription vs one-time purchase, TickTick's 2026 price rise, per-platform pricing · USD list price before tax", 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': "Checked 2026-12-31 01:15 KST · USD · to-do and habit apps · subscription vs one-time purchase, TickTick's 2026 price rise, per-platform pricing · Sources: todoist.com/pricing, ticktick.com/about/upgrade, ticktick.com/education, TickTick US App Store listing, culturedcode.com/things/lookup.json, culturedcode.com/things/support · official pages · Prices may change"}, 'sources': [{'provider': 'Todoist — Pricing (plans, comparison table and FAQ)', 'url': 'https://www.todoist.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TickTick — Upgrade (plans, comparison and FAQ)', 'url': 'https://ticktick.com/about/upgrade', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TickTick — Education discount', 'url': 'https://ticktick.com/education', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TickTick — US App Store listing (in-app purchases)', 'url': 'https://apps.apple.com/us/app/ticktick-to-do-list-calendar/id626144601', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cultured Code — Things pricing lookup (US)', 'url': 'https://culturedcode.com/things/lookup.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cultured Code — Getting Things, Trying the App and Syncing with Things Cloud', 'url': 'https://culturedcode.com/things/support/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Cultured Code — Things blog: Things 3.26 adds MCP support (22 December 2026)', 'url': 'https://culturedcode.com/things/blog/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-withings-body-scan-vs-garmin-index-s2-vs-renpho-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Smart scales · 3 makers · device price, subscription lock, 2-year total · USD list price before tax', 'checked_at': '2026-12-31T01:00:00+09:00', 'checked_at_kst': '2026-12-31 01:00 KST', 'checked_at_utc': '2026-12-30T16:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:00 KST · USD · smart scales and body monitors · device price, subscription lock, 2-year total · Sources: withings.com, garmin.com, renpho.com'}, 'sources': [{'provider': 'Withings — Body Scan Black', 'url': 'https://www.withings.com/en-us/products/body-scan-black', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Withings — BodyScan 2 Onyx Black', 'url': 'https://www.withings.com/en-us/products/bodyscan-2-black', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Withings — Withings+ and support article', 'url': 'https://www.withings.com/en-us/pages/withings-plus', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Garmin — Index S2 Smart Scale', 'url': 'https://www.garmin.com/en-US/p/679362', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Garmin — Garmin Connect+ and March 27, 2025 release', 'url': 'https://www.garmin.com/en-US/p/1565777/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Renpho — Elis 1 Smart Body Scale', 'url': 'https://renpho.com/products/elis-1-smart-body-scale', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Renpho — MorphoScan Nova Body Composition Scale', 'url': 'https://renpho.com/products/morphoscan-nova-body-composition-analyzer', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-xreal-vs-viture-vs-rokid-xr-glasses-price': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'XR display glasses (USB-C virtual monitors) · 3 brands · extra cost for adapters, prescription inserts, extended warranty and returns · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · XR display glasses · body price, adapters, prescription inserts, accessories · Sources: us.shop.xreal.com (product data), www.xreal.com/us, shop.viture.com (product data), www.viture.com, global.rokid.com (product data and product pages), help pages · official stores · Prices may change'}, 'sources': [{'provider': 'XREAL US store — product data', 'url': 'https://us.shop.xreal.com/products.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'XREAL — 1 Pro+ specifications', 'url': 'https://tutorials.xreal.com/docs/glasses/pro-plus/specifications/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'VITURE US store — product data', 'url': 'https://shop.viture.com/products.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'VITURE — Pro 2 product page', 'url': 'https://www.viture.com/pro2', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Rokid — AR Spatial product page', 'url': 'https://global.rokid.com/products/rokid-ar-spatial', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Rokid — global store product data', 'url': 'https://global.rokid.com/products.json', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-youtube-tv-vs-hulu-live-tv-vs-sling-tv-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Live TV streaming (vMVPD) · 3 services · base price rises, add-ons, concurrent streams, cancel rules · USD list price before tax', 'checked_at': '2026-12-31T01:15:00+09:00', 'checked_at_kst': '2026-12-31 01:15 KST', 'checked_at_utc': '2026-12-30T16:15Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 01:15 KST · USD · live TV streaming services · base price rises, add-ons, concurrent streams, cancel rules · Sources: tv.youtube.com/welcome, support.google.com/youtubetv, tv.youtube.com/learn/offer-terms, hulu.com/live-tv, sling.com/plans, Sling plan pages for Essentials, Select, Essentials & Select, Orange, Blue and Orange & Blue · official pages · Prices may change'}, 'sources': [{'provider': 'YouTube TV — Welcome page (plans, add-ons, FAQ and offer footnotes)', 'url': 'https://tv.youtube.com/welcome/', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'YouTube TV Help — Start a YouTube TV free trial', 'url': 'https://support.google.com/youtubetv/answer/11020997', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hulu — Hulu + Live TV', 'url': 'https://www.hulu.com/live-tv', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sling TV — Plans comparison', 'url': 'https://www.sling.com/plans', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sling TV — Sling Select, Sling Essentials, Sling Essentials & Select plan pages', 'url': 'https://www.sling.com/plans/sling-select', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sling TV — Sling Orange, Blue and Orange & Blue plan pages', 'url': 'https://www.sling.com/plans/sling-orange', 'type': 'official_pricing', 'checked_at': '2026-12-31T01:15:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-beehiiv-vs-kit-vs-substack-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Newsletter pricing · 3 platforms · subscriber counting, free-tier limits, take rate · USD list price before tax', 'checked_at': '2026-12-31T05:40:00+09:00', 'checked_at_kst': '2026-12-31 05:40 KST', 'checked_at_utc': '2026-12-30T20:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 05:40 KST · USD · newsletter platform pricing · subscriber counting, free limits, take rate · official pricing pages · Prices may change'}, 'sources': [{'provider': 'beehiiv pricing', 'url': 'https://www.beehiiv.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Kit pricing', 'url': 'https://kit.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Substack pricing', 'url': 'https://substack.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-expensify-vs-dext-vs-veryfi-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Expense & receipt pricing · 3 tools · per user vs per document, free limits, overage rates · USD list price before tax', 'checked_at': '2026-12-31T05:40:00+09:00', 'checked_at_kst': '2026-12-31 05:40 KST', 'checked_at_utc': '2026-12-30T20:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 05:40 KST · USD · expense & receipt pricing · per user vs per document, free limits, overage rates · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Expensify pricing', 'url': 'https://www.expensify.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Dext business pricing', 'url': 'https://dext.com/en/business/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Veryfi pricing', 'url': 'https://www.veryfi.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-nordvpn-vs-surfshark-vs-proton-vpn-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'VPN pricing · 3 providers · intro discount, renewal price, simultaneous devices · USD list price before tax', 'checked_at': '2026-12-31T05:40:00+09:00', 'checked_at_kst': '2026-12-31 05:40 KST', 'checked_at_utc': '2026-12-30T20:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 05:40 KST · USD · VPN pricing · intro discount, renewal price, simultaneous devices · official pricing pages · Prices may change'}, 'sources': [{'provider': 'NordVPN pricing', 'url': 'https://nordvpn.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Surfshark pricing', 'url': 'https://surfshark.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Proton VPN pricing', 'url': 'https://protonvpn.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-photomath-vs-symbolab-vs-mathway-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Math solver pricing · 3 apps · free steps, photo scan, pricing, Korean support · USD list price before tax', 'checked_at': '2026-12-31T05:40:00+09:00', 'checked_at_kst': '2026-12-31 05:40 KST', 'checked_at_utc': '2026-12-30T20:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 05:40 KST · USD · math solver pricing · free steps, photo scan, Plus prices, Korean support · official pages and App Store listings · Prices may change'}, 'sources': [{'provider': 'Photomath terms and App Store listing', 'url': 'https://photomath.com/terms/', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Symbolab registration / pricing', 'url': 'https://www.symbolab.com/registration', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Mathway premium terms', 'url': 'https://www.mathway.com/premium-terms', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-teachable-vs-thinkific-vs-podia-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Online course platform pricing · 3 platforms · monthly fee vs transaction fee, break-even point · USD list price before tax', 'checked_at': '2026-12-31T05:40:00+09:00', 'checked_at_kst': '2026-12-31 05:40 KST', 'checked_at_utc': '2026-12-30T20:40Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': 'Checked 2026-12-31 05:40 KST · USD · online course platform pricing · monthly fee vs transaction fee, break-even · official pricing pages · Prices may change'}, 'sources': [{'provider': 'Teachable pricing', 'url': 'https://teachable.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Thinkific pricing', 'url': 'https://www.thinkific.com/pricing/', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Podia pricing', 'url': 'https://www.podia.com/pricing', 'type': 'official_pricing', 'checked_at': '2026-12-31T05:40:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-amsterdam-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · no date selected · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2026-12-31T07:00:00+09:00', 'checked_at_kst': '2026-12-31 07:00 KST', 'checked_at_utc': '2026-12-30T22:00Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2026-12-31 · USD · Adult 1 ticket · Lowest listed price (KKday KRW converted at 1 USD=1,331.34 KRW, checked 2026-12-31 06:25 KST) · KKday & Tiqets · Klook blocked (403) — Not disclosed · Go City Amsterdam passes discontinued · Prices may change', 'fx': {}, 'platforms': ['KKday', 'Tiqets'], 'representative_options': {'canal-cruise': {'card': '1-Hour Canal Cruise (Lovers Traditional)', 'measured': {}}, 'heineken': {'card': 'Heineken Experience Entry Ticket', 'measured': {}}, 'rijksmuseum': {'card': 'Rijksmuseum Entry Ticket', 'measured': {}}, 'van-gogh': {'card': 'Van Gogh Museum Entry Ticket', 'measured': {}}}, 'totals_usd': {'lowest_mix_usd': 97.91, 'lowest_mix_krw': 130355, 'tiqets_4_usd': 98.96, 'tiqets_4_krw': 131750, 'kkday_3_available_usd': 71.71, 'kkday_3_available_krw': 95467}, 'tier_notes': ['KKday 598875 from KRW 21,230: cheapest option is rooftop only, not the Experience tour', 'Tiqets Heineken $26.51 excludes the rooftop (+rooftop $31.83, rooftop only $15.94)', 'KKday 605922 Central Station KRW 24,769 vs Anne Frank House / Rijksmuseum KRW 21,938', 'KKday 599482 KRW 38,215 vs 27516 KRW 39,631 (with audio guide KRW 45,292)', 'KKday 117111 Rijksmuseum KRW 29,740 sold out', 'Tiqets Rijksmuseum $28.69 includes a €2 booking fee, non-refundable, no rescheduling'], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)', 'Go City (Amsterdam passes discontinued — existing passes usable until midnight 2027-01-03)'], 'not_disclosed': ['Klook: all prices and terms — DataDome 403 block at check', 'KKday rijksmuseum (117111) — shown sold out at check (no button)']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-31T07:00:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-31T07:00:00+09:00', 'note': 'English product page, currency USD'}]},
    'en-dalat-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · no date selected · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 06:50 KST', 'checked_at_utc': '2026-12-30T21:50Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2026-12-31 · USD · lowest listed adult price · Source: KKday (Klook blocked — not disclosed) · Prices may change', 'fx': {'USD_KRW': 1331.34, 'USD_VND': 25954.16, 'source': 'exchangerate-api', 'as_of': '2026-12-30 00:02 UTC'}, 'platforms': ['KKday'], 'representative_options': {'datanla-coaster': {'card': 'Datanla Falls Ticket & Alpine Coaster 1', 'measured': {'price_usd': 3.09, 'combo_usd': 8.12, 'rating': 3.8, 'reviews': 4}}, 'cable-car': {'card': 'Da Lat Robin Hill Cable Car Ticket (Truc Lam Zen Monastery)', 'measured': {'round_trip_usd': 5.8, 'one_way_usd': 4.64, 'rating': 4.4, 'reviews': 15}}, 'cloud-linh-phuoc': {'card': 'Da Lat: Special Cloud Hunting & Linh Phuoc Pagoda Tour', 'measured': {'price_usd': 23.3, 'rating': None}}, 'day-tour': {'card': 'Da Lat Full-Day Tour: Datanla Alpine Coaster, Crazy House, Clay Tunnel & Langbiang Gong Show', 'measured': {'price_usd': 27.49, 'child_usd': 13.74, 'rating': 4.3, 'reviews': 3}}, 'city-tour': {'card': 'Da Lat City Tour (Cable Car, Alpine Coaster, Clay Tunnel Included)', 'measured': {'scooter_usd': 48.18, 'car_usd': 54.2, 'rating': None}}, 'deluxe-tour': {'card': 'Da Lat Departure: Datanla Waterfall & Langbiang Mountain Day Tour', 'measured': {'price_usd': 62.86, 'child_usd': 31.43, 'rating': 4.0, 'reviews': 2}}}, 'totals_usd': {'tickets_5_sum_usd': 28.17, 'day_tour_gap_usd': 0.68, 'day_tour_if_extra_usd': 40.2, 'city_tour_total_usd': 69.76, 'deluxe_plus_cable_usd': 68.66}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)'], 'not_disclosed': ['Klook: all prices and terms — DataDome 403 block at check']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-31T06:50:00+09:00', 'note': 'English product page, currency USD'}]},
    'en-kota-kinabalu-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · no date selected · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 06:50 KST', 'checked_at_utc': '2026-12-30T21:50Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2026-12-31 · USD · lowest listed adult price · Sources: KKday (Klook blocked — not disclosed) · Prices may change', 'fx': {'KRW_USD': 1331.34, 'MYR_USD': 4.159127, 'source': 'exchangerate-api', 'as_of': '2026-12-30 09:02 KST'}, 'platforms': ['KKday'], 'representative_options': {'firefly-tour': {'card': 'Bongawan Firefly River Cruise & Sky Mirror & Dinner', 'measured': {'kkday_id': '145457', 'kkday_jetty': 27.42, 'kkday_hotel_pickup': 36.31, 'kkday_sale_soldout': 34.87, 'lowest': 27.42}}, 'island-hopping': {'card': 'Tunku Abdul Rahman Marine Park island hopping (Manukan & Sapi)', 'measured': {'kkday_id': '4227', 'kkday_jetty': 59.64, 'kkday_hotel_shuttle': 62.05, 'kkday_child': 54.83, 'lowest': 59.64}}, 'sunset-cruise': {'card': 'Kota Kinabalu Sunset Party Cruise (Tunku Abdul Rahman Marine Park)', 'measured': {'kkday_id': '536052', 'kkday_dbkk_jetty': 67.34, 'kkday_child': 55.31, 'list_price': 67.37, 'lowest': 67.34}}, 'mantanani-island': {'card': 'Mantanani Island snorkelling + small-group private guide', 'measured': {'kkday_id': '4239', 'kkday_per_person': 108.46, 'lowest': 108.46}}}, 'totals_usd': {'sum_lowest_usd': 262.86, 'sum_lowest_with_hotel_usd': 271.8}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)'], 'not_disclosed': ['Klook: all prices and terms — DataDome 403 block at check']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-31T06:50:00+09:00', 'note': 'English product page, currency USD'}]},
    'en-sydney-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · no date selected · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2026-12-31T06:50:00+09:00', 'checked_at_kst': '2026-12-31 06:50 KST', 'checked_at_utc': '2026-12-30T21:50Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2026-12-31 · USD · lowest listed adult price · Sources: KKday, Tiqets, Go City (Klook blocked — not disclosed) · Prices may change', 'fx': {'USD_KRW': 1331.34, 'AUD_USD': 0.6503, 'source': 'exchangerate-api', 'as_of': '2026-12-30 09:02 KST'}, 'platforms': ['KKday', 'Tiqets', 'Go City'], 'representative_options': {'opera-house': {'card': 'Sydney Opera House official guided tour', 'measured': {'kkday_korean_30m': 24.02, 'kkday_english_1h': 32.46, 'tiqets': 'temporarily unavailable (listed $32.46 / $24.02)', 'gocity': 'included (value $36)', 'lowest': 24.02}}, 'bridge-climb': {'card': 'Sydney Harbour Bridge Climb (BridgeClimb)', 'measured': {'kkday_night': 210.98, 'kkday_day': 243.44, 'kkday_twilight': 269.39, 'tiqets': 'not sold', 'gocity': 'not included', 'lowest': 210.98}}, 'blue-mountains': {'card': 'Blue Mountains day tour (Scenic World)', 'measured': {'kkday_without_scenic_world': 58.52, 'kkday_with_scenic_world': 94.13, 'tiqets': 135.69, 'gocity': 'explorer bus only', 'lowest': 58.52}}, 'taronga-zoo': {'card': 'Taronga Zoo Sydney entry ticket', 'measured': {'kkday_same_day': 32.0, 'kkday_advance': 37.11, 'tiqets': 37.01, 'gocity': 'included (value $36)', 'lowest': 32.0}}}, 'totals_usd': {'sum_lowest_usd': 325.52, 'sum_lowest_scenic_world_usd': 361.13, 'kkday_three_sights_usd': 71.6, 'gocity_explorer_3choice_usd': 99, 'gocity_3sights_self_reference_usd': 99}, 'tier_notes': [], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)'], 'not_disclosed': ['Klook: all prices and terms — DataDome 403 block at check']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2026-12-31T06:50:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2026-12-31T06:50:00+09:00', 'note': 'English product page, currency USD'}, {'provider': 'Go City', 'url': 'https://gocity.com/en/sydney/passes', 'type': 'official_pass_page', 'checked_at': '2026-12-31T06:50:00+09:00', 'note': 'Official pass page, currency USD'}]},
    'en-china-esim-7-days': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': '7-day trip (baseline 7 days) · 1 eSIM · 1 traveler · official store USD list price before promo codes', 'checked_at': '2026-12-31T06:30:00+09:00', 'checked_at_kst': '2026-12-31 06:30 KST', 'checked_at_utc': '2026-12-30T21:30Z', 'destination': 'China (single-country plan)', 'baseline_usage_days': 7, 'travelers': 1, 'tax': 'Not disclosed — listed USD store price recorded as shown (Airalo terms state displayed prices include applicable VAT/GST)', 'price_definition': 'Official store USD list price for one eSIM, one traveler, before promo codes; 7-day trip; all three providers sell an exact 7-day Unlimited plan; rows ordered by 7-day price ascending; core comparison limited to the three Travelpayouts partners Airalo, Yesim and Saily', 'basis_line': 'Checked 2026-12-31 · USD · 7-day China eSIM plans · Sources: Airalo, Yesim, Saily · Prices may change', 'price_usd': {'Airalo': 22.0, 'Yesim': 27.72, 'Saily': 29.99}, 'data_model': {'Airalo': 'unlimited_throttled', 'Yesim': 'unlimited_throttled', 'Saily': 'unlimited_throttled'}, 'network_carriers': {'Airalo': 'China Unicom 5G — 1 network', 'Yesim': 'China Mobile (CMCC) 5G — 1 operator (SwitchLess)', 'Saily': 'China Telecom 5G, China Unicom 5G — 2 carriers'}, 'high_speed_data': {'Airalo': '3 GB/day at full speed (resets every 24 hours counted from activation)', 'Yesim': 'no daily cap — 5–10 Mbps for the whole plan', 'Saily': '7 GB/day at full 4G/5G speed (daily reset; exact China reset time 미공개 on the plan page)'}, 'throttled_speed': {'Airalo': '1 Mbps after 3 GB/day until the 24-hour reset', 'Yesim': '5–10 Mbps for the whole plan (no daily cap; exact China speed 미공개)', 'Saily': 'up to 1 Mbps after 7 GB/day until the daily reset (Help Center: about 1 Mbps)'}, 'totals': {'all_three_7day_plans_usd': 79.71, 'average_three_usd': 26.57, 'gap_cheapest_to_most_expensive_usd': 7.99, 'gap_airalo_to_yesim_usd': 5.72, 'gap_yesim_to_saily_usd': 2.27}, 'excluded': ['Nomad China Travel eSIM', 'Ubigi China Unlimited 7 days', 'Holafly China eSIM']}, 'sources': [{'provider': 'Airalo', 'url': 'https://www.airalo.com/china-esim', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Yesim', 'url': 'https://yesim.app/country/china/7days-unlimited-esim-data-plan/', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}, {'provider': 'Saily', 'url': 'https://saily.com/esim-china/', 'type': 'official_store', 'checked_at': '2026-12-31T06:30:00+09:00', 'note': 'Official store page, USD'}]},
    'en-fitbod-vs-hevy-vs-strong-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Strength-training apps · 3 services · free routine limits, trial auto-renewal, lifetime pricing, web vs app store billing · USD list price before tax', 'checked_at': '2027-01-01T06:00:00+09:00', 'checked_at_kst': '2027-01-01 06:00 KST', 'checked_at_utc': '2026-12-31T21:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': '2027-01-01 06:00 KST · USD · Fitbod vs Hevy vs Strong · trial auto-renewal, free routine caps, lifetime pricing, web vs app store billing · sources: fitbod.me/faqs, fitbod.me/terms-conditions, help.fitbod.me, hevy.com/pricing, help.hevyapp.com, hevyapp.com/legal/terms-and-conditions, strong.app, apps.apple.com Strong listing, help.strongapp.io · official pages · prices may change'}, 'sources': [{'provider': 'Fitbod — FAQs', 'url': 'https://fitbod.me/faqs/', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fitbod — Terms & Conditions', 'url': 'https://fitbod.me/terms-conditions/', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fitbod Help Center — How to Subscribe to Fitbod', 'url': 'https://help.fitbod.me/hc/en-us/articles/360004904714-How-to-Subscribe-to-Fitbod', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fitbod Help Center — How to Cancel or Request a Refund', 'url': 'https://help.fitbod.me/hc/en-us/articles/360006368934-How-to-Cancel-or-Request-a-Refund-for-Your-Fitbod-Subscription', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Fitbod Help Center — Lifetime Membership', 'url': 'https://help.fitbod.me/hc/en-us/articles/27915497464855-Fitbod-Lifetime-Membership-Price-Availability-and-FAQ', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hevy — Pricing', 'url': 'https://hevy.com/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hevy Help Centre — Hevy Pro Subscription', 'url': 'https://help.hevyapp.com/hc/en-us/articles/35119778922263-Hevy-Pro-Subscription-How-to-get-Pro-and-What-Does-It-Include', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hevy Help Centre — Refunds', 'url': 'https://help.hevyapp.com/hc/en-us/articles/34135372939031-How-to-get-a-Refund-for-a-pro-subscription-App-store-Google-Play-Website', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Hevy — Terms and Conditions', 'url': 'https://www.hevyapp.com/legal/terms-and-conditions/', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strong — home page', 'url': 'https://www.strong.app/', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strong — App Store listing', 'url': 'https://apps.apple.com/app/strong-workout-tracker-gym-log/id464254577', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strong Help Center — What is Strong PRO?', 'url': 'https://help.strongapp.io/article/132-strong-pro', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Strong Help Center — How do I get a refund?', 'url': 'https://help.strongapp.io/article/116-refund', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-nuphy-vs-lofree-vs-wooting-keyboard-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Mechanical keyboards · 3 brands · low-profile wireless, rapid trigger, extras, warranty and return fees · USD list price before tax', 'checked_at': '2027-01-01T06:00:00+09:00', 'checked_at_kst': '2027-01-01 06:00 KST', 'checked_at_utc': '2026-12-31T21:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': '2027-01-01 06:00 KST · USD · NuPhy vs Lofree vs Wooting · low-profile wireless, rapid trigger, extras, warranty, return fees, web configurators · sources: nuphy.com product pages and support pages, lofree.co product and policy pages, wooting.io product and policy pages · official pages · prices may change'}, 'sources': [{'provider': 'NuPhy — Air75 V3 product page', 'url': 'https://nuphy.com/products/nuphy-air75-v3', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NuPhy — home page and gaming keyboards', 'url': 'https://nuphy.com/collections/gaming-keyboards', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NuPhy — Return Policy', 'url': 'https://nuphy.com/pages/return-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'NuPhy — 1-year warranty', 'url': 'https://nuphy.com/pages/1-year-warranty', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lofree — Flow Lite 2 84 product page', 'url': 'https://www.lofree.co/products/flow-lite-2-84-low-profile-mechanical-keyboard', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lofree — home and keyboard collection', 'url': 'https://www.lofree.co/collections/keyboards', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lofree — Refund Policy', 'url': 'https://www.lofree.co/pages/refund-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Lofree — Warranty Policy', 'url': 'https://www.lofree.co/pages/warranty', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wooting — home page', 'url': 'https://wooting.io/', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wooting — 60HE v2 product page', 'url': 'https://wooting.io/wooting-60he-v2', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wooting — 60HE+ product page', 'url': 'https://wooting.io/wooting-60he', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wooting — Warranty Policy', 'url': 'https://wooting.io/policies/warranty-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Wooting — Return and Cancellation Policy', 'url': 'https://wooting.io/policies/return-and-cancellation-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-patreon-vs-buy-me-a-coffee-vs-ko-fi-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Creator membership platforms · 3 services · platform fees, payment processing, iOS 30%, payout and currency fees · USD list price before tax', 'checked_at': '2027-01-01T06:00:00+09:00', 'checked_at_kst': '2027-01-01 06:00 KST', 'checked_at_utc': '2026-12-31T21:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': '2027-01-01 06:00 KST · USD · Patreon vs Buy Me a Coffee vs Ko-fi · platform fee, processing, iOS 30%, payout, currency conversion · sources: patreon.com/pricing, support.patreon.com creator fees and iOS in-app articles, help.buymeacoffee.com, buymeacoffee.com/terms, ko-fi.com/pricing, help.ko-fi.com · official pages · rates may change'}, 'sources': [{'provider': 'Patreon — Pricing', 'url': 'https://www.patreon.com/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Patreon Help Center — Creator fees overview', 'url': 'https://support.patreon.com/hc/en-us/articles/11111747095181-Creator-fees-overview', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Patreon Help Center — How iOS in-app purchases work on Patreon', 'url': 'https://support.patreon.com/hc/en-us/articles/27991664769677-How-iOs-in-app-purchases-work-on-Patreon', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Buy Me a Coffee Help Center — How to calculate charges on your payment?', 'url': 'https://help.buymeacoffee.com/en/articles/8105744-how-to-calculate-charges-on-your-payment', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Buy Me a Coffee Help Center — Frequently Asked Questions', 'url': 'https://help.buymeacoffee.com/en/articles/4539170-frequently-asked-questions', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Buy Me a Coffee — Terms of Use', 'url': 'https://buymeacoffee.com/terms', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ko-fi — Pricing', 'url': 'https://ko-fi.com/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ko-fi Help — Does Ko-fi take a fee?', 'url': 'https://help.ko-fi.com/hc/en-us/articles/360002506494-Does-Ko-fi-take-a-fee', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Ko-fi Help — Supporter payments FAQ', 'url': 'https://help.ko-fi.com/hc/en-us/articles/360013140633-Supporter-payments-FAQ', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-sider-vs-monica-vs-merlin-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'AI browser assistants · 3 services · free credits, credit deductions, annual auto-renewal · USD list price before tax', 'checked_at': '2027-01-01T06:00:00+09:00', 'checked_at_kst': '2027-01-01 06:00 KST', 'checked_at_utc': '2026-12-31T21:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': '2027-01-01 06:00 KST · USD · Sider vs Monica vs Merlin · free credits, credit deductions, yearly billing, refunds · sources: sider.ai/pricing, sider.ai help center, monica.im/pricing, monica.im/terms, getmerlin.in/pricing, getmerlin.in/refund-policy, getmerlin.in/terms-and-conditions · official pages · prices may change'}, 'sources': [{'provider': 'Sider — Pricing & Plans', 'url': 'https://sider.ai/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sider Help Center — Credit Issue', 'url': 'https://sider.ai/help-center/faqs/sider-credit-issue', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sider Help Center — Credits Calculation Rules', 'url': 'https://sider.ai/help-center/credits/New-Credits-Calculation-Rules', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Monica — Plans & Pricing', 'url': 'https://monica.im/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Monica — Terms of Use', 'url': 'https://monica.im/terms', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Monica — Help Center: Common Questions', 'url': 'https://monica.im/help/FAQs/common_question', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Merlin — Pricing', 'url': 'https://www.getmerlin.in/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Merlin — Refund Policy', 'url': 'https://www.getmerlin.in/refund-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Merlin — Terms and Conditions', 'url': 'https://www.getmerlin.in/terms-and-conditions', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-turboscribe-vs-notta-vs-sonix-pricing': {'price_basis': {'type': 'listed_price', 'currency': 'USD', 'conditions': 'Transcription services · 3 services · free minutes, per-hour and monthly billing, export and speaker-label locks · USD list price before tax', 'checked_at': '2027-01-01T06:00:00+09:00', 'checked_at_kst': '2027-01-01 06:00 KST', 'checked_at_utc': '2026-12-31T21:00Z', 'tax': 'USD list price before tax; whether tax is added at checkout is not confirmed for every market', 'price_definition': 'Official pricing page USD list price for the plans compared on this page (free plan/allowance and paid tiers), before tax', 'basis_line': '2027-01-01 06:00 KST · USD · TurboScribe vs Notta vs Sonix · free minutes, per-hour billing, export locks, rollover, refunds · sources: turboscribe.ai/pricing, turboscribe.com/terms, turboscribe.com/support, notta.ai/en/pricing, support.notta.ai, sonix.ai/pricing, help.sonix.ai, sonix.ai/terms · official pages · prices may change'}, 'sources': [{'provider': 'TurboScribe — Pricing', 'url': 'https://turboscribe.ai/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TurboScribe — Terms of Service', 'url': 'https://turboscribe.com/terms', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'TurboScribe — Help and Support', 'url': 'https://turboscribe.com/support', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Notta — Pricing', 'url': 'https://www.notta.ai/en/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "Notta Help Center — Understand Notta's Plans & Pricing", 'url': 'https://support.notta.ai/hc/en-us/articles/55339089140123-Understand-Notta-s-Plans-Pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Notta Help Center — Do you offer refunds?', 'url': 'https://support.notta.ai/hc/en-us/articles/4403163691547-Do-you-offer-refunds', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Notta Help Center — Cancel your Notta subscription', 'url': 'https://support.notta.ai/hc/en-us/articles/4403163644187-Cancel-your-Notta-subscription', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sonix — Pricing', 'url': 'https://sonix.ai/pricing', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': "Sonix Help — What is Sonix's refund policy?", 'url': 'https://help.sonix.ai/en/articles/2134432-what-is-sonix-s-refund-policy', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sonix Help — How Do Included Hours Work on Sonix Plans?', 'url': 'https://help.sonix.ai/en/articles/18559439-how-do-included-hours-work-on-sonix-plans', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}, {'provider': 'Sonix — Terms of Service', 'url': 'https://sonix.ai/terms', 'type': 'official_pricing', 'checked_at': '2027-01-01T06:00:00+09:00', 'note': 'Official pricing, FAQ and help pages, USD'}]},
    'en-budapest-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '1 adult · lowest listed adult price · booking date basis Saturday 16 January 2027 · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2027-01-01T06:55:00+09:00', 'checked_at_kst': '2027-01-01 06:55 KST', 'checked_at_utc': '2026-12-31T21:55Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2027-01-01 · KRW · lowest listed adult price · Sources: Tiqets, KKday (Klook blocked at check) · Prices may change', 'fx': {'USD_KRW': 1333.88, 'HUF_KRW': 3.8886, 'EUR_KRW': 1414.35, 'source': 'exchangerate-api', 'as_of': '2026-12-31 09:02 KST'}, 'platforms': ['Tiqets', 'KKday', 'Official'], 'representative_options': {'danube-cruise': {'card': 'Danube River evening sightseeing cruise', 'measured': {'tiqets_1_5h': 12712, 'tiqets_welcome_drink': 15540, 'tiqets_1h_audio_drink': 35335, 'kkday_50min_1700': 27164, 'kkday_50min_1920': 29107, 'kkday_day_hoho': 19498, 'lowest': 12712}}, 'szechenyi-bath': {'card': 'Széchenyi Thermal Bath entry ticket', 'measured': {'official_weekend_locker': 58329, 'official_weekday_locker': 52885, 'official_weekend_cabin': 62217, 'tiqets_locker_usd': 53.99, 'tiqets_locker_krw': 72016, 'tiqets_cabin_usd': 62.29, 'tiqets_cabin_krw': 83088, 'kkday_locker': 71271, 'kkday_cabin': 82677, 'lowest': 58329}}, 'parliament-tour': {'card': 'Hungarian Parliament tour (45 minutes)', 'measured': {'official_non_eea': 57551, 'official_eea': 28775, 'official_non_eea_huf': 14800, 'tiqets_combo_usd': 68.86, 'tiqets_combo_krw': 91851, 'kkday_169043': 'sold out (from 49524)', 'lowest': 57551}}, 'budapest-card': {'card': 'Budapest Card (24 · 48 · 72 hours)', 'measured': {'official_24h_sale': 62956, 'official_48h_sale': 83954, 'official_72h_sale': 104953, 'official_24h_list': 69956, 'kkday_24h': 74383, 'kkday_48h': 96838, 'kkday_72h': 119294, 'tiqets_24h_usd': 56.15, 'tiqets_24h_krw': 74898, 'tiqets_48h_usd': 73.1, 'tiqets_48h_krw': 97507, 'tiqets_72h_usd': 90.05, 'tiqets_72h_krw': 120116, 'lowest': 62956}}}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 block at check — Not disclosed, no button or placeholder)', 'Go City (Budapest pass not offered)'], 'not_disclosed': ['Klook — HTTP 403 block at check (not disclosed)', 'Danube official walk-up price', 'Budapest MegaPass', "St. Stephen's Basilica card discount amount"], 'totals_krw': {'sum_lowest_krw': 191548, 'sum_lowest_no_card_krw': 128592, 'tiqets_four_krw': 251477, 'kkday_three_krw': 172818, 'card_vs_cruise_plus_szechenyi_krw': 8085}}, 'sources': [{'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2027-01-01T06:55:00+09:00', 'note': 'English product page, USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2027-01-01T06:55:00+09:00', 'note': 'English product page, KRW display (converted where the page shows USD)'}, {'provider': 'Official ticket offices', 'url': 'https://a2alabs.dev/budapest-tours-tickets.html', 'type': 'official_fare_table', 'checked_at': '2027-01-01T06:55:00+09:00', 'note': 'Official fare tables cross-checked on the guide page'}]},
    'en-florence-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'KRW', 'conditions': '1 adult · lowest listed adult price · booking date basis 16–17 January 2027 · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2027-01-01T07:40:00+09:00', 'checked_at_kst': '2027-01-01 07:40 KST', 'checked_at_utc': '2026-12-31T22:40Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2027-01-01 · KRW · lowest listed adult price · Sources: Tiqets, KKday (Klook blocked at check) · Prices may change', 'fx': {'USD_KRW': 1333.88, 'EUR_KRW': 1414.35, 'source': 'exchangerate-api', 'as_of': '2026-12-31 09:02 KST'}, 'platforms': ['Tiqets', 'KKday', 'Official'], 'representative_options': {'uffizi': {'card': 'Uffizi Gallery ticket', 'measured': {'official_afternoon': 33944, 'official_booked': 42431, 'official_sameday': 36773, 'official_afternoon_sameday': 28287, 'tiqets_1600': 40697, 'tiqets_morning': 49460, 'tiqets_hosted': 55116, 'tiqets_hosted_audio': 53289, 'kkday_18527': 65962, 'lowest': 33944}}, 'accademia': {'card': 'Accademia Gallery ticket (Michelangelo’s David)', 'measured': {'official_online': 38187, 'official_door': 32530, 'tiqets_entry_audio': 45219, 'tiqets_hosted_audio': 55116, 'tiqets_timed': 53702, 'tiqets_guided': 62172, 'kkday_591712': 35642, 'lowest': 35642}}, 'duomo-pass': {'card': 'Duomo passes (Brunelleschi · Giotto · Ghiberti)', 'measured': {'official_brunelleschi': 42431, 'official_giotto': 28287, 'official_ghiberti': 21215, 'tiqets_brunelleschi': 42391, 'tiqets_giotto': 42257, 'kkday_591277_from': 51320, 'lowest': 21215}}, 'firenze-card': {'card': 'Firenze Card 72 hours', 'measured': {'official_72h': 120220, 'official_restart': 39602, 'tiqets': 'not sold', 'kkday': 'not sold', 'lowest': 120220}}, 'pisa-siena-tour': {'card': 'Pisa, Siena & San Gimignano day trip (and the train comparison)', 'measured': {'tiqets_daytrip_lunch': 148381, 'tiqets_chiantic': 111633, 'kkday_599359_from': 91224, 'kkday_english_lunch': 156485, 'kkday_semifree_lunch': 126311, 'train_pisa_return': 27721, 'train_siena_return': 30550, 'tower_official': 28287, 'diy_total': 86558}}}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 block at check — Not disclosed, no button or placeholder)', 'Go City (Florence pass not offered)'], 'not_disclosed': ['Klook — HTTP 403 block at check (not disclosed)', 'KKday 591277 option prices', 'Tiqets The Florence Pass date price', 'Duomo official 16–17 Jan time slots'], 'totals_krw': {'sum_lowest_krw': 232197, 'sum_lowest_no_card_krw': 111977, 'tiqets_three_krw': 128307, 'kkday_three_krw': 152924, 'tour_vs_diy_diff_krw': 61823}}, 'sources': [{'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:40:00+09:00', 'note': 'English product page, USD'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:40:00+09:00', 'note': 'English product page, KRW display (converted where the page shows USD)'}, {'provider': 'Official ticket offices', 'url': 'https://a2alabs.dev/florence-tours-tickets.html', 'type': 'official_fare_table', 'checked_at': '2027-01-01T07:40:00+09:00', 'note': 'Official fare tables cross-checked on the guide page'}]},
    'en-lisbon-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · booking date basis 2027-01-16 (Sat) to 2027-01-17 (Sun) · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2027-01-01T07:00:00+09:00', 'checked_at_kst': '2027-01-01 07:00 KST', 'checked_at_utc': '2026-12-31T22:00Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2027-01-01 · USD · Adult 1 ticket · Lowest listed price · Booking date basis 2027-01-16 (Sat) to 17 (Sun) · KKday & Tiqets (Tiqets USD native; KKday KRW converted at 1 USD=1,333.88 KRW, checked 2027-01-01 07:00 KST) · Klook blocked (403) — Not disclosed · Go City does not sell Lisbon passes · Prices may change', 'fx': {}, 'platforms': ['KKday', 'Tiqets'], 'representative_options': {'lisboa-card': {'card': 'Lisboa Card 24 / 48 / 72 hours', 'measured': {'best': {'platform': 'kkday', 'product': '117110', 'usd': 32.62}, 'kkday': {'product': '117110', 'krw_24h': 43507, 'krw_48h': 71576, 'krw_72h': 87014, 'usd_24h': 32.62, 'usd_48h': 53.66, 'usd_72h': 65.23}, 'tiqets': {'product': 'p974847', 'usd_24h': 32.84, 'usd_48h': 54.03, 'usd_72h': 65.68, 'rating': 4.2, 'reviews': 27780}, 'official_eur': {'24h': 31, '48h': 51, '72h': 62}}}, 'sintra-tour': {'card': 'Sintra day trip with Pena Palace (from Lisbon)', 'measured': {'best': {'platform': 'kkday', 'product': '6451', 'usd': 99.95}, 'kkday': {'product': '6451', 'krw': 133328, 'usd': 99.95, 'child_usd': 49.98, 'infant_usd': 49.98, 'rating': 4.7, 'reviews': 114}, 'tiqets': {'product': 'p1025946', 'usd_2027_01_16': 105.94, 'usd_from': 90.58, 'rating': 4.7, 'reviews': 226}}}, 'belem': {'card': 'Jerónimos Monastery & Belém Tower tickets', 'measured': {'best': {'platform': 'tiqets', 'product': 'p1013486', 'usd': 36.02}, 'tiqets': {'bundle': 'p1013486', 'usd': 36.02, 'rating': 3.9, 'reviews': 346, 'jeronimos': 'p1012358', 'jeronimos_usd': 20.66, 'belem': 'p1012361', 'belem_usd': 15.89}, 'kkday': {'jeronimos': '266964', 'jeronimos_krw': 27367, 'jeronimos_usd': 20.52, 'belem_host_tour': '888067', 'belem_krw': 42736, 'belem_usd': 32.04, 'pair_usd': 52.56}, 'official_eur': {'jeronimos': 18, 'belem': 15, 'pair': 33, 'pair_usd': 34.99}}}, 'fado': {'card': 'Fado in Chiado live show ticket', 'measured': {'best': {'platform': 'kkday', 'product': '139260', 'usd': 21.04}, 'kkday': {'product': '139260', 'krw': 28069, 'usd': 21.04, 'rating': 5.0, 'reviews': 1, 'alt_product': '607046', 'alt_usd': 25.78}, 'tiqets': {'product': 'p974671', 'usd': 21.19, 'rating': 4.5, 'reviews': 385, 'sunday': 'unavailable'}}}}, 'tier_notes': ['KKday 117110 third option is labelled ‘78 hours’ but title and description say 72 hours', 'KKday 117110 and 634872 cost the same but 634872 is non-refundable', 'KKday 117110 description still carries the old Belém Tower closure notice (reopened 2026-05-27)', 'KKday 6451 infants (0–2) pay $49.98, the same as children', 'KKday 6451 includes Cabo da Roca, Cascais, Estoril (no Regaleira); Tiqets p1025946 includes Quinta da Regaleira (no Cabo da Roca or Cascais)', 'KKday has no standalone Belém Tower ticket (only host-led 888067)', 'Tiqets Fado has no Sunday shows; 16 January slot 18:30 for the 19:00 show', 'Santa Justa Lift closed since 2025-09-03, reopening expected 2027 — still listed in the Lisboa Card and Tiqets inclusions'], 'excluded_platforms': ['Klook (DataDome 403 block at check — Not disclosed, no button or placeholder)', 'Go City (not sold in Lisbon — not in the official 24-city list; /en/lisbon 404)'], 'not_disclosed': ['Klook — all four prices and terms, DataDome 403 block at check (not disclosed)', 'Lisboa Card ferry inclusion — sources disagree (unconfirmed)', 'Santa Justa Lift closed since the 3 Sep 2025 accident (reopening expected 2027)'], 'totals_usd': {'lowest_mix_usd': 189.63, 'lowest_mix_krw': 252951, 'tiqets_4_usd': 195.99, 'tiqets_4_krw': 261429, 'kkday_4_usd': 206.17, 'kkday_4_krw': 275007}}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:00:00+09:00', 'note': 'English product page, KRW display (converted where the page shows USD)'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:00:00+09:00', 'note': 'English product page, USD'}]},
    'en-venice-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · 16 January 2027 where a date is required · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2027-01-01T07:20:00+09:00', 'checked_at_kst': '2027-01-01 07:20 KST', 'checked_at_utc': '2026-12-31T22:20Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2027-01-01 · USD · lowest listed adult price · Sources: official fare tables (Venice City, AVM, MUVE, St Mark’s, Alilaguna), KKday, Tiqets (Klook blocked — not disclosed; Go City sells no Venice pass) · Prices may change', 'fx': {'EUR_USD': 1.0603, 'KRW_per_EUR': 1414.26, 'KRW_per_USD': 1333.88, 'as_of': '2026-12-31T09:02+09:00'}, 'platforms': ['KKday', 'Tiqets', 'Official'], 'representative_options': {'vaporetto': {'card': 'Water bus (vaporetto) passes', 'measured': {}}, 'doge-palace': {'card': 'Doge’s Palace and St Mark’s Square museums ticket', 'measured': {}}, 'basilica': {'card': 'St Mark’s Basilica entry', 'measured': {}}, 'gondola': {'card': 'Gondola ride (official per-boat fare and shared tours)', 'measured': {}}}, 'tier_notes': [], 'excluded_platforms': ['Klook (HTTP 403 block — Not disclosed, no button or placeholder)', 'Go City (Venice pass not sold — 404)'], 'not_disclosed': ['Klook prices for all four (HTTP 403, not disclosed)', 'Go City Venice pass (not sold, 404)', '2027 access-fee registration route (not published)']}, 'sources': [{'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:20:00+09:00', 'note': 'English product page, KRW display (converted where the page shows USD)'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:20:00+09:00', 'note': 'English product page, USD'}, {'provider': 'Official fare tables', 'url': 'https://a2alabs.dev/en/venice-tours-tickets.html', 'type': 'official_fare_table', 'checked_at': '2027-01-01T07:20:00+09:00', 'note': 'Official fare tables cross-checked on the guide page'}]},
    'en-vienna-tours-tickets': {'price_basis': {'type': 'listed_lowest', 'currency': 'USD', 'conditions': '1 adult · lowest listed price · booking dates 2027-01-16 to 2027-01-17 · before coupons/membership/app-first-purchase/card discounts', 'checked_at': '2027-01-01T07:00:00+09:00', 'checked_at_kst': '2027-01-01 07:00 KST', 'checked_at_utc': '2026-12-31T22:00Z', 'adults': 1, 'tax': 'displayed price on each platform (final checkout amount and fees not checked)', 'price_definition': 'Lowest listed adult price for 1 adult, standard tier (before coupons, membership, app-first-purchase and card discounts)', 'basis_line': 'Checked 2027-01-01 · USD · Adult 1 ticket · Lowest listed price · Booking dates 2027-01-16~17 · Sources: official sites·Tiqets·KKday (EUR converted at 1 EUR=1.0603 USD, KKday KRW at 1 USD=1,333.88 KRW, checked 2027-01-01 06:35 KST) · Klook blocked (403) — Not disclosed · Go City Vienna discontinued · Prices may change', 'fx': {}, 'platforms': ['Official', 'KKday', 'Tiqets'], 'representative_options': {'vienna-pass': {'card': 'Vienna PASS, 2 days · Vienna City Card, 48 hours', 'measured': {'vienna-pass': {'best': {'seller': 'official', 'eur': 134, 'usd_converted': 142.08, 'note': 'Christmas Special, regular EUR 149'}, 'tiqets': {'product': 'p974542', 'usd_2d': 157.85, 'rating': 4.4, 'reviews': 328, 'cancel': 'free 24h before'}, 'kkday': {'product': '6825', 'krw_2d': 209115, 'usd_converted_2d': 156.77, 'usd_converted_1d': 114.69, 'usd_converted_3d': 184.13, 'rating': 4.6, 'reviews': 108, 'usd_6d': 'not verified'}}, 'vienna-city-card': {'best': {'seller': 'official', 'eur_48h': 31, 'usd_converted': 32.87}, 'official_eur': {'24h': 19, '48h': 31, '72h': 37, '7d': 39, 'discounts_only': 9}, 'tiqets': {'product': 'p1098272', 'usd_24h': 21.08, 'usd_48h': 34.85, 'usd_72h': 45.45, 'usd_7d': 45.45, 'rating': 4.1, 'reviews': 498}, 'kkday': {'product': '182995', 'krw_24h': 27928, 'krw_48h': 46173, 'krw_72h': 57401, 'krw_7d': 60208, 'usd_converted_48h': 34.62, 'rating': 4.7, 'reviews': 22}}}}, 'schonbrunn': {'card': 'Schönbrunn Palace Ticket · State Apartments · Sisi Pass', 'measured': {'best': {'seller': 'official', 'palace_ticket_eur': 42, 'usd_converted': 44.53}, 'official_eur': {'palace_ticket': 42, 'state_apartments': 30, 'sisi_pass': 69, 'sisi_pass_city_card': 56.5, 'maria_theresia_tour': 44, 'winter_pass': 73, 'children_museum': 12}, 'tiqets': {'product': 'p1111464', 'usd': 58.27, 'rating': 4.6, 'reviews': 1017}, 'kkday': {'product': '602021', 'krw': 97638, 'usd_converted': 73.2, 'rating': None}}}, 'upper-belvedere': {'card': "Upper Belvedere ticket (Klimt's The Kiss, timed entry)", 'measured': {'best': {'seller': 'kkday', 'krw': 32279, 'usd_converted': 24.2}, 'official_eur': {'upper': 23, 'upper_city_card': 21.5, 'lower': 20, 'two_in_one': 32, 'three_in_one': 34}, 'tiqets': {'product': 'p974613', 'usd': 24.37, 'base_eur': 23.0, 'rating': 4.6, 'reviews': 5767, 'cancel': 'free 24h before'}, 'kkday': {'product': '150764', 'krw_upper': 32279, 'krw_lower': 28069, 'rating': 4.8, 'reviews': 96}}}, 'khm': {'card': 'Kunsthistorisches Museum (KHM) ticket', 'measured': {'best': {'seller': 'kkday', 'krw': 30876, 'usd_converted': 23.15}, 'official_eur': {'online': 22, 'onsite': 24, 'city_card': 23}, 'tiqets': {'product': 'p974058', 'usd': 23.31, 'base_eur': 22.0, 'rating': 4.7, 'reviews': 2718}, 'kkday': {'product': '266383', 'krw': 30876, 'rating': 4.9, 'reviews': 66}}}}, 'tier_notes': ['Vienna PASS: sale end date not shown; regular EUR 149 ≈ platform prices', 'Vienna PASS includes Schönbrunn State Apartments only (not the Palace Ticket); time slot mandatory and cannot be changed', 'Vienna City Card: official table EUR 19-39 differs from January 2027 reseller prices (official checkout not verified); no free child or dog travel from 2027', 'Schönbrunn: Grand Tour → Palace Ticket EUR 42, Imperial Tour → State Apartments EUR 30, audio guide included, late arrival voids the ticket', 'Schönbrunn platforms sell guided tours only (Tiqets $58.27~, KKday KRW 97,638); Panorama Train stops in winter', 'Belvedere: Upper and Lower sold separately, timed entry mandatory, no late-arrival grace period published; KKday non-refundable, Tiqets free cancellation 24 h before', 'KHM: timed entry only since 2026-09-08; KKday 635052 KRW 26,665 student only (adult sold out); City Card EUR 23 > online EUR 22', 'Opera standing EUR 13/15/18, sold on the performance day from 10:00, restricted side views, dress rule can bar entry, non-refundable'], 'excluded_platforms': ['Klook (403 block at check — Not disclosed, no button or placeholder)', 'Go City (Vienna operations discontinued — passes no longer sold)'], 'not_disclosed': ['Klook prices and terms — 403 block at check (not disclosed)', 'Vienna PASS sale end date — not shown on the official page', 'Vienna City Card official checkout amount for 2027-01-16 — official table vs reseller prices differ (unconfirmed)', 'KKday 6825 6-day option price — collapsed, not confirmed'], 'totals_usd': {'lowest_mix_usd': 266.83, 'lowest_mix_krw': 355915}}, 'sources': [{'provider': 'Official ticket offices', 'url': 'https://a2alabs.dev/vienna-tours-tickets.html', 'type': 'official_fare_table', 'checked_at': '2027-01-01T07:00:00+09:00', 'note': 'Official fare tables cross-checked on the guide page'}, {'provider': 'KKday', 'url': 'https://www.kkday.com/en', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:00:00+09:00', 'note': 'English product page, KRW display (converted where the page shows USD)'}, {'provider': 'Tiqets', 'url': 'https://www.tiqets.com/en/', 'type': 'ota_listing', 'checked_at': '2027-01-01T07:00:00+09:00', 'note': 'English product page, USD'}]},
}

# 가격·제휴처별 요금 행은 products[].price / offers 로 따로 담기므로
# highlights(핵심 특징)에서는 건너뜁니다.
PRICE_LABELS = {
    "실구매가", "조건부 가격", "표시 최저가", "날짜별 옵션가", "날짜별 확인가",
    "날짜별 옵션 예", "공식 요금", "현장 추가 요금", "클룩 가격", "클룩 패키지",
    "마이리얼트립", "마이리얼트립(중복)", "마이리얼트립(별도)", "마이리얼트립 다른 상품",
    "클룩", "트립닷컴",
}
MAX_HIGHLIGHTS = 6
MAX_HIGHLIGHT_LEN = 300

PROVIDER_BY_HOST = {
    "link.coupang.com": "쿠팡",
    "naver.me": "네이버 쇼핑커넥트",
    "myrealt.rip": "마이리얼트립",
    "www.klook.com": "클룩",
    "klook.com": "클룩",
    "kr.trip.com": "트립닷컴",
    "trip.com": "트립닷컴",
    "opus.pro": "OpusClip",
    "vizard.ai": "Vizard",
    "capcut.com": "CapCut",
    "2short.ai": "2short.ai",
    "www.make.com": "Make.com",
    "make.com": "Make.com",
    "zapier.com": "Zapier",
    "n8n.io": "n8n",
    "ifttt.com": "IFTTT",
}

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


# --------------------------------------------------------------------------
# 아주 작은 DOM (html.parser 표준 라이브러리)
# --------------------------------------------------------------------------

class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag
        self.attrs = dict(attrs or {})
        self.children = []
        self.parent = parent

    @property
    def classes(self):
        return self.attrs.get("class", "").split()

    def has_class(self, name):
        return name in self.classes


class DomBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse_html(text):
    parser = DomBuilder()
    parser.feed(text)
    parser.close()
    return parser.root


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def node_text(node, skip_classes=frozenset(), skip_tags=frozenset(("script", "style"))):
    """노드 아래 텍스트를 모읍니다. (skip_classes/skip_tags 하위는 제외)"""
    if isinstance(node, str):
        return node
    if node.tag in skip_tags:
        return ""
    if skip_classes and any(c in skip_classes for c in node.classes):
        return ""
    return " ".join(
        t for t in (node_text(c, skip_classes, skip_tags) for c in node.children) if t
    )


def iter_nodes(node):
    for child in node.children:
        if isinstance(child, Node):
            yield child
            yield from iter_nodes(child)


def find_all(node, tag=None, cls=None):
    out = []
    for n in iter_nodes(node):
        if tag and n.tag != tag:
            continue
        if cls and not n.has_class(cls):
            continue
        out.append(n)
    return out


def find(node, tag=None, cls=None):
    for n in iter_nodes(node):
        if tag and n.tag != tag:
            continue
        if cls and not n.has_class(cls):
            continue
        return n
    return None


def text_of(node, cls=None, tag=None):
    n = find(node, tag=tag, cls=cls) if (cls or tag) else node
    return clean(node_text(n)) if n is not None else ""


# --------------------------------------------------------------------------
# 값 정리
# --------------------------------------------------------------------------

def normalize_iso(value):
    """'2026-12-23T06:30+09:00' / '2026-12-20' → ISO 8601 (+09:00)."""
    value = (value or "").strip()
    m = re.match(
        r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?"
        r"(Z|[+-]\d{2}:?\d{2})?$",
        value,
    )
    if not m:
        return None
    date, hh, mm, ss, tz = m.groups()
    tz_part = "+09:00"
    if tz:
        if tz == "Z":
            tz_part = "+00:00"
        elif ":" not in tz:
            tz_part = tz[:3] + ":" + tz[3:]
        else:
            tz_part = tz
    return f"{date}T{hh or '00'}:{mm or '00'}:{ss or '00'}{tz_part}"


def trim_text(text, limit):
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def provider_from_url(url):
    host = urlparse(url).netloc.lower()
    bare = host.removeprefix("www.")
    if host in PROVIDER_BY_HOST:
        return PROVIDER_BY_HOST[host]
    if bare in PROVIDER_BY_HOST:
        return PROVIDER_BY_HOST[bare]
    if bare.endswith("coupang.com"):
        return "쿠팡"
    if bare.endswith("klook.com"):
        return "클룩"
    if bare.endswith("trip.com"):
        return "트립닷컴"
    if bare.endswith("myrealt.rip"):
        return "마이리얼트립"
    return bare or "공식"


# 비제휴 여행 정보 가이드(제휴 링크 없이 공식 규정·약관만 비교) — 여행·티켓·투어로 분류 (2026-12-31)
KO_TRAVEL_INFO_GUIDES = {
    "korean-lcc-baggage-fee-traps", "overseas-card-atm-fee-comparison",
    "korean-airline-change-cancel-fee-traps", "ota-hotel-booking-fee-cancel-traps",
}


def classify_category(disclosure, title, chips_text, page_id):
    if "쿠팡 파트너스" in disclosure:
        return "생활·가전"
    # 2026-12-30: 쿠팡 비제휴(제휴 링크 없는 일반 상품 안내) 쇼핑 가이드도 생활·가전으로 분류
    if "제휴 링크가 포함되지 않은" in disclosure:
        return "생활·가전"
    # 2026-12-31: 비제휴 여행 정보 가이드(항공 수하물 규정·해외 카드/ATM 수수료)도 여행·티켓·투어로 분류
    if page_id in KO_TRAVEL_INFO_GUIDES:
        return "여행·티켓·투어"
    # 2026-12-31: KKday·Tiqets·Go City 중심 투어·티켓 가이드(마이리얼트립·클룩·트립닷컴 표기가 없는 경우)도 여행·티켓·투어
    if page_id in KO_TOUR_PRICE_BASIS:
        return "여행·티켓·투어"
    # eSIM 비교 가이드(Yesim·Saily·Airalo — Travelpayouts)도 여행·티켓·투어로 분류
    if page_id.endswith("-esim-7-days") or page_id.endswith("-esim-5-days") or page_id.endswith("-esim-30-days"):
        return "여행·티켓·투어"
    if any(name in disclosure for name in ("마이리얼트립", "클룩", "트립닷컴")):
        if "호텔" in title or page_id.endswith("hotels"):
            return "여행·호텔·숙소"
        return "여행·티켓·투어"
    if page_id in KO_USD_GUIDES or "AI" in title or "툴" in chips_text or "SaaS" in title:
        return "AI·SaaS 툴"
    return "기타"


# --------------------------------------------------------------------------
# 페이지 추출
# --------------------------------------------------------------------------

# 제휴처(offer)별 가격 구조화 — offers[] 에 price(숫자)·currency·is_lowest 를 추가합니다.
# is_lowest 를 계산하지 않는 '비교 불가' compare_group (2026-12-30 P1):
#   실제 구성이 달라 같은 조건의 '최저가'로 묶으면 안 되는 오퍼에 씁니다. 이 그룹의 오퍼는 is_lowest=null.
#   · lowest_option     = 표시 최저가(최저 옵션·프로모션) 기준이라 성인·대표 구성 가격이 아님
#   · other_pass_type   = 다른 권종(익스프레스 패스 4·5·7·8 전 권종 최저 표시가 등)
#   · entry_only        = 입장권 단독(세트 상품 아님)
#   · substitute_product = 판매처에 해당 상품이 없어 안내한 대체 상품
#   · other_grade       = 내국인(MyKad·말레이시아 국적)·다른 대상 등 등급이 달라 외국인 성인 스탠다드 최저가가 아님
NON_LOWEST_COMPARE_GROUPS = {"unknown", "lowest_option", "other_pass_type", "entry_only", "substitute_product", "other_grade"}

# 페이지 카드의 <dt>제휴처</dt><dd>가격 문장</dd> 행에서 첫 금액을 읽습니다(추측 금지: 금액이 없으면 null).
AMOUNT_RE = re.compile(
    r"(?:US\$|\$|₩)\s*([0-9][0-9,]*(?:\.[0-9]+)?)|([0-9][0-9,]*(?:\.[0-9]+)?)\s*(?:원|won\b)"
)
# 가림 문자(X/x/*/＊)와 '끝자리 가림' 문구. 통화 기호(₩·$·원)·쉼표 유무와 관계없이 감지합니다.
# (곱셈·치수 표기 기호 '×'와 '1.25x'·'3x' 같은 소문자 배수 표기는 마스킹이 아니므로 제외)
MASK_CHARS = "Xx*＊"
MASKED_PRICE_RE = re.compile(r"\d[\d,]*\s*(?:[Xx*＊]{2,}|[X＊])|끝자리\s*가림|끝자리가\s*가려")


def _mask_run_right(text, i):
    j = i
    while j < len(text) and text[j] in MASK_CHARS:
        j += 1
    return j - i


def _mask_run_left(text, i):
    j = i
    while j >= 0 and text[j] in MASK_CHARS:
        j -= 1
    return i - j


def _masked_amount_match(text, m):
    """AMOUNT_RE 첫 매치가 끝자리 가림 금액인지 판별합니다(예: ₩11XXXX·₩11,XXX·70,XXX원·11**원)."""
    num_start = m.start(1) if m.group(1) is not None else m.start(2)
    # 금액 숫자 바로 뒤(공백 허용)에 가림 문자가 이어지면 금액 자체가 가려진 것
    # (예: ₩11XXXX 는 AMOUNT_RE 가 '₩11' 까지만 읽으므로 매치 끝의 다음 문자를 본다).
    # 공백 뒤 한 글자짜리 x/* 는 '1,000원 x 2박' 같은 배수 표기일 수 있어 두 글자 이상(
    # 대문자 X·＊ 는 한 글자도 허용)일 때만 가림으로 본다.
    i = m.end()
    gap = False
    while i < len(text) and text[i].isspace():
        gap = True
        i += 1
    if i < len(text) and text[i] in MASK_CHARS:
        run = _mask_run_right(text, i)
        if not gap or run >= 2 or text[i] in "X＊":
            return True
    # 금액 숫자 바로 앞에 가림 문자가 있으면 앞자리가 가려진 것(예: ₩X11,000원).
    j = num_start - 1
    gap = False
    while j >= 0 and text[j].isspace():
        gap = True
        j -= 1
    if j >= 0 and text[j] in MASK_CHARS:
        run = _mask_run_left(text, j)
        if not gap or run >= 2 or text[j] in "X＊":
            return True
    return False


def parse_first_amount(text):
    """문자열에서 첫 번째 통화 금액을 숫자로 반환합니다.

    금액 자체가 끝자리 가림(예: 70,XXX원·₩11XXXX·₩11,XXX·₩21X·11**원)이거나,
    첫 금액보다 앞에 가림 표기가 있으면 None(추측 금지).
    문장 뒤쪽의 회원가 가림(20XXXX원 등)은 첫 표시가(비회원 공개가)를 막지 않습니다.
    """
    if not text:
        return None
    m = AMOUNT_RE.search(text)
    if not m:
        return None
    num_start = m.start(1) if m.group(1) is not None else m.start(2)
    mk = MASKED_PRICE_RE.search(text)
    if mk and mk.start() < num_start:
        return None
    if _masked_amount_match(text, m):
        return None
    raw = (m.group(1) or m.group(2) or "").replace(",", "")
    try:
        return float(raw)
    except ValueError:
        return None


def normalize_price_value(value, currency):
    if value is None:
        return None
    if currency == "USD":
        return round(value, 2)
    return int(round(value))


DISCOUNT_NOISE_RE = re.compile(
    r"(?:즉시\s*)?할인\s*(?:최대\s*)?[0-9][0-9,]*\s*원\s*(?:코드|쿠폰)?"
)


def clean_price_noise(text):
    """금액 파싱 전에 할인코드·쿠폰 문구(예: '즉시할인 최대 4,000원 코드')의 금액을 걷어냅니다."""
    if not text:
        return text
    return DISCOUNT_NOISE_RE.sub(" ", text)


def _krw_amount_after_usd(text, end):
    """`$14.01(≈ 18,650원)`·`$135.69(180,650원)`처럼 달러 금액 **바로 뒤 괄호**에 적힌 원화 환산만 읽습니다."""
    m = re.match(r"\s*\(\s*[^()]{0,40}?(?:≈\s*|약\s*)?([0-9][0-9,]*)\s*원", text[end:])
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def offer_price_from_provider_specs(provider, specs, currency=None):
    if not provider or not specs:
        return None
    p = provider.strip().lower()
    for dt, dd in specs.items():
        d = dt.strip().lower()
        if not d:
            continue
        if p == d or p in d or d in p:
            text = clean_price_noise(dd)
            value = parse_first_amount(text)
            if value is None:
                return None
            if currency == "KRW":
                # 원화 가이드인데 스펙 행이 달러 표시가로 시작하면, 같은 행에 바로 적힌 원화 환산만 씁니다.
                # 바로 뒤에 환산이 없으면(예: Go City 패스의 '패스 없이 기준가 up to $36(A$55)') 가격 없음(None).
                m = AMOUNT_RE.search(text)
                if m is not None and "$" in m.group(0):
                    return _krw_amount_after_usd(text, m.end())
            return value
    return None


def offer_price_from_note(provider, note, headline=None):
    """카드 스펙 행이 없는 제휴처는 price_note 를 ' · ' 조각으로 나눠 찾습니다.

    - 조각 안에 제공처 별칭과 금액이 함께 있으면 그 금액(예: '마이리얼트립·트립닷컴 66,800원',
      'B기간은 클룩 3시간 43,900원').
    - 첫 조각(헤드라인 바로 뒤)에 제공처만 있고 금액이 없으면 헤드라인 가격이 그 제공처의
      가격이다(예: '42,900원  A기간 3시간 마이리얼트립 · 4시간 47,400원 …').
    """
    if not provider or not note:
        return None
    aliases = {provider}
    if provider == "트립닷컴":
        aliases.add("트립")
    if provider == "마이리얼트립":
        aliases.add("MRT")
    clauses = re.split(r"\s+·\s+|\s+\|\s+", note)
    for i, clause in enumerate(clauses):
        if not any(alias in clause for alias in aliases):
            continue
        val = parse_first_amount(clause)
        if val is not None:
            return val
        if i == 0 and headline is not None:
            return headline
    return None


def offer_price_from_headline_provider(provider, provider_specs, headline):
    """'표시 최저가' 스펙 행 본문에 제공처 이름이 적혀 있으면 그 제공처 가격 = 헤드라인."""
    if not provider or not provider_specs or headline is None:
        return None
    for dt, dd in provider_specs.items():
        if dt.strip() == "표시 최저가" and provider in dd:
            return headline
    return None


NAVER_SHOPPING_CONNECT = "네이버 쇼핑커넥트"


def is_naver_offer(offer):
    """네이버 쇼핑커넥트(별도 블록) offer 인지 판별합니다."""
    if offer.get("seller") == NAVER_SHOPPING_CONNECT:
        return True
    if offer.get("provider") == NAVER_SHOPPING_CONNECT:
        return True
    host = urlparse(offer.get("url") or "").netloc.lower()
    return host == "naver.me" or host.endswith(".naver.me")


def recompute_group_lowest(offers):
    """compare_group 별로 가격이 확인된 offers 중 최저가 1곳만 is_lowest=true 로 계산합니다.

    - compare_group 이 없는 offer 는 기본 "single" 그룹으로 봅니다(기존 가이드와 동일 동작).
    - 동일 가격 tie 는 offers 배열 순서를 우선합니다.
    - 가격이 null 인 offer, 구성 미상("unknown")·비교 불가 그룹(NON_LOWEST_COMPARE_GROUPS)의 offer 는 is_lowest 를 null 로 둡니다.
    """
    groups = {}
    for i, o in enumerate(offers):
        groups.setdefault(o.get("compare_group") or "single", []).append((i, o))
    for group, entries in groups.items():
        if group in NON_LOWEST_COMPARE_GROUPS:
            for _, o in entries:
                o["is_lowest"] = None
            continue
        priced = [(i, o["price"]) for i, o in entries if o.get("price") is not None]
        if priced:
            lowest = min(p for _, p in priced)
            winner = next(i for i, p in priced if p == lowest)
            for i, o in entries:
                o["is_lowest"] = None if o.get("price") is None else (i == winner)
        else:
            for _, o in entries:
                o["is_lowest"] = None


def enrich_offer_prices(product, provider_specs, currency):
    offers = product.get("offers") or []
    if not offers:
        return
    headline_text = product.get("price", "") or ""
    headline = parse_first_amount(headline_text)
    # 헤드라인이 금액이 아니라 요율(예: '0.7%')이면 그 요율은 가격이 아닙니다 —
    # 아래 스펙 행의 무료 한도 달러 금액($100,000 등)을 가격으로 끌어오지 않습니다.
    headline_is_rate = headline is None and bool(re.match(r"^\s*\d+(?:[.,]\d+)?\s*%", headline_text))
    # 카드에 네이버 쇼핑커넥트 링크가 함께 붙은 경우에도, 기존(쿠팡 등) offer 하나만 남았을 때처럼
    # 헤드라인 가격을 그 offer 의 가격으로 사용하도록 방어합니다.
    non_naver_offers = [o for o in offers if not is_naver_offer(o)]
    for offer in offers:
        # 이미 가격이 구조화된 offer(예: #naver-best 파서가 채운 네이버 offer)는 덮어쓰지 않습니다.
        if offer.get("price") is not None:
            offer.setdefault("currency", currency)
            offer["price"] = normalize_price_value(offer.get("price"), offer.get("currency"))
            continue
        provider = offer.get("provider", "")
        if is_naver_offer(offer) and "price" not in offer:
            # 카드 스펙 행에 없는 별도 판매처: 카드 문구에서 가격을 추측하지 않습니다.
            offer["price"] = None
            offer.setdefault("currency", currency)
            continue
        if len(offers) == 1 or (not is_naver_offer(offer) and len(non_naver_offers) == 1):
            # 단일 제휴처 상품(또는 네이버 링크만 곁들인 기존 단일 제휴처)은
            # 카드 대표 표시가(헤드라인)가 곧 그 상품의 표시 최저가입니다.
            # (스펙 행이 '정가 → 할인가' 서술형인 페이지에서 정가를 집지 않도록 헤드라인을 우선)
            price = headline
            if price is None and not headline_is_rate:
                price = offer_price_from_provider_specs(provider, provider_specs, currency)
        else:
            price = offer_price_from_provider_specs(provider, provider_specs, currency)
            if price is None:
                price = offer_price_from_note(provider, product.get("price_note", ""), headline)
            if price is None:
                price = offer_price_from_headline_provider(provider, provider_specs, headline)
        offer["price"] = normalize_price_value(price, currency)
        offer["currency"] = currency
    recompute_group_lowest(offers)


# 한 카드에 서로 다른 상품의 오퍼가 섞인 카드(일정·총액 코스형) — 최저가 비교 대상에서 제외 (2026-12-31)
MIXED_OFFER_CARDS = {
    ("osaka-3n4d-itinerary-total-cost", "pass"),
    ("jeju-2n3d-itinerary-total-cost", "tickets"),
}


def extract_offers(card):
    offers = []
    for a in find_all(card, tag="a", cls="cta"):
        href = (a.attrs.get("href") or "").strip()
        if not href or href.startswith("#"):
            continue
        provider = ""
        # 가까운 조상 중 cta-box 안의 span.cta-src 를 먼저 찾습니다.
        cur = a.parent
        while cur is not None and cur is not card:
            src = find(cur, tag="span", cls="cta-src")
            if src is not None:
                provider = clean(node_text(src))
                break
            cur = cur.parent
        if not provider:
            provider = provider_from_url(href)
        # cta-src 에 가격이 함께 적힌 템플릿(예: '마이리얼트립 252,500원')은 제공처 이름만 남기고
        # 그 금액을 offer.price 로 옮깁니다 (2026-12-31, 일정·총액 코스형 템플릿).
        offer_price = None
        offer_currency = None
        for canon in ("마이리얼트립", "트립닷컴", "KKday", "클룩", "Airalo", "Saily", "Yesim"):
            if provider.startswith(canon) and provider != canon:
                rest = provider[len(canon):]
                offer_price = parse_first_amount(rest)
                if "$" in rest:
                    offer_currency = "USD"
                provider = canon
                break
        offer = {"provider": provider, "url": href}
        if offer_price is not None:
            offer["price"] = offer_price
            if offer_currency:
                offer["currency"] = offer_currency
        offers.append(offer)
    # 같은 URL 중복 제거(순서 유지)
    seen = set()
    unique = []
    for o in offers:
        if o["url"] in seen:
            continue
        seen.add(o["url"])
        unique.append(o)
    return unique


# --------------------------------------------------------------------------
# #naver-best 별도 블록 전용 파서 — 네이버 쇼핑커넥트 offer
#   article.card 파싱·enrich_offer_prices 와 분리해, 일치하는 제품의 offers 끝에
#   네이버 offer 를 덧붙입니다(기존 카드 offer·다른 가이드 데이터는 건드리지 않음).
#   - 제품 매칭: CTA data-product(_naver 제거) 일치 → 없으면 브랜드+모델 토큰 유일 일치만 채택.
#   - is_lowest: compare_group(single / bundle_1plus1 / gift_set …)이 같은 offer 끼리만 계산합니다.
#     예: 1+1 구성(109,800원)은 단품(54,900원)과 다른 그룹, 단품 79,000원은
#     쿠팡 단품 68,990원과 같은 그룹에서 is_lowest=false.
#   - 표에 없는 제외 모델(예: 홈플래닛·한경희)은 행이 없거나 매칭 실패 시 그냥 건너뜁니다.
# --------------------------------------------------------------------------
NAVER_BEST_SECTION_ID = "naver-best"
NAVER_DATE_ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
NAVER_KOR_DATE_RE = re.compile(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일\s*기준")
NAVER_BUNDLE_PLUS_RE = re.compile(r"(?<!\d)(\d+)\s*\+\s*(\d+)(?!\d)")
NAVER_PACK_RE = re.compile(r"(?<!\d)(\d+)\s*개\s*(?:묶음|세트|팩|입)")
NAVER_UNIT_PRICE_RE = re.compile(r"단품\s*환산(?:가)?\s*[:：]?\s*([0-9][0-9,]*)\s*원")
NAVER_GIFT_SET_RE = re.compile(r"선물\s*세트")


def _naver_section(dom):
    for sec in find_all(dom, tag="section"):
        if (sec.attrs.get("id") or "").strip() == NAVER_BEST_SECTION_ID:
            return sec
    return None


def _naver_cell(cells, idx):
    if idx is None or idx < 0 or idx >= len(cells):
        return None
    return cells[idx]


def _naver_col_map(table):
    """thead 헤더 글자로 열 위치를 찾습니다(없으면 기본 제품 0·판매처 1·구성 2·가격 3)."""
    col = {"product": 0, "seller": 1, "config": 2, "price": 3}
    thead = find(table, tag="thead")
    head_row = find(thead, tag="tr") if thead is not None else None
    if head_row is None:
        return col
    headers = [clean(node_text(th)) for th in find_all(head_row, tag="th")]
    if not headers:
        return col
    found = {}
    for i, h in enumerate(headers):
        hl = h.lower()
        if "제품" in h and "product" not in found:
            found["product"] = i
        if ("판매처" in h or "seller" in hl) and "seller" not in found:
            found["seller"] = i
        if ("구성" in h or "옵션" in h) and "가격" not in h and "config" not in found:
            found["config"] = i
        if (
            ("표시가" in h or ("네이버" in h and "가격" in h) or "price" in hl)
            and "쿠팡" not in h
            and "비교" not in h
            and "price" not in found
        ):
            found["price"] = i
    col.update(found)
    return col


def _naver_date_from_text(text):
    m = re.search(r"기준일\s*" + NAVER_DATE_ISO_RE.pattern, clean(text))
    return m.group(1) if m else None


def _naver_checked_at(row_text, seller_cell, price_cell, headers_text, caption, section):
    """기준일(YYYY-MM-DD)을 행 → 열 헤더 → 표 캡션 → 섹션 순으로 찾습니다(추측 금지)."""
    seller_text = clean(node_text(seller_cell)) if seller_cell is not None else ""
    for text in (seller_text, row_text, headers_text, caption):
        d = _naver_date_from_text(text)
        if d:
            return d
    # '네이버 표시가 2026-12-29' 처럼 기준일 표기 없이 날짜만 있는 열 헤더·셀
    for text in (
        seller_text,
        clean(node_text(price_cell)) if price_cell is not None else "",
        headers_text,
    ):
        m = NAVER_DATE_ISO_RE.search(text)
        if m:
            return m.group(1)
    for text in (caption, headers_text):
        m = NAVER_KOR_DATE_RE.search(text)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    # 섹션 안 <time datetime> 중 가장 늦은 날짜(쿠팡 비교 기준일과 네이버 기준일이 함께 있을 수 있음)
    dates = []
    for t in find_all(section, tag="time"):
        m = NAVER_DATE_ISO_RE.search((t.attrs.get("datetime") or "").strip())
        if m:
            dates.append(m.group(1))
    if dates:
        return max(dates)
    return None


def _naver_compare_group(text):
    """구성·옵션 문구에서 동일 구성 비교 그룹과 짧은 구성 라벨을 판별합니다."""
    t = clean(text)
    m = NAVER_BUNDLE_PLUS_RE.search(t)
    if m:
        a, b = m.group(1), m.group(2)
        return f"bundle_{a}plus{b}", f"{a}+{b} 구성"
    m = NAVER_PACK_RE.search(t)
    if m:
        n = m.group(1)
        return f"bundle_{n}pack", f"{n}개 묶음"
    # 선물세트 구성은 단품("single")과 섞지 않습니다.
    # 문구에 '가이드 단품과 구성 다름'처럼 '단품'이 함께 들어가도 선물세트를 먼저 잡습니다.
    if NAVER_GIFT_SET_RE.search(t):
        return "gift_set", "선물세트 구성"
    if "단품" in t:
        return "single", "단품"
    return "unknown", None


def parse_naver_best_rows(dom, currency):
    """#naver-best 섹션 표의 행에서 네이버 쇼핑커넥트 offer 후보를 읽습니다."""
    section = _naver_section(dom)
    if section is None:
        return []
    table = find(section, tag="table")
    if table is None:
        return []
    col = _naver_col_map(table)
    thead = find(table, tag="thead")
    headers_text = clean(node_text(thead)) if thead is not None else ""
    caption_el = find(table, tag="caption")
    caption = clean(node_text(caption_el)) if caption_el is not None else ""
    tbody = find(table, tag="tbody") or table
    rows = []
    for tr in find_all(tbody, tag="tr"):
        cells = [c for c in tr.children if isinstance(c, Node) and c.tag in ("th", "td")]
        if not cells:
            continue
        link = None
        for a in find_all(tr, tag="a"):
            href = (a.attrs.get("href") or "").strip()
            if not href or href.startswith("#"):
                continue
            host = urlparse(href).netloc.lower()
            if (
                host == "naver.me"
                or host.endswith(".naver.me")
                or host == "naver.com"
                or host.endswith(".naver.com")
            ):
                link = a
                break
        if link is None:
            continue
        url = (link.attrs.get("href") or "").strip()
        prod_cell = _naver_cell(cells, col["product"])
        seller_cell = _naver_cell(cells, col["seller"])
        config_cell = _naver_cell(cells, col["config"])
        price_cell = _naver_cell(cells, col["price"])

        brand = pname = ""
        if prod_cell is not None:
            b_el = find(prod_cell, tag="span", cls="prod-brand")
            n_el = find(prod_cell, tag="span", cls="prod-name")
            brand = clean(node_text(b_el)) if b_el is not None else ""
            pname = clean(node_text(n_el)) if n_el is not None else clean(node_text(prod_cell))

        # 판매처(seller): 셀의 <strong> 우선, 없으면 '판매처:'·'기준일'을 걷어 낸 텍스트
        seller = ""
        if seller_cell is not None:
            strong = find(seller_cell, tag="strong")
            if strong is not None:
                seller = clean(node_text(strong))
            if not seller:
                seller = clean(node_text(seller_cell))
            seller = re.sub(r"^(?:판매처|seller)\s*[:：]\s*", "", seller, flags=re.I)
            seller = re.split(r"\s*기준일", seller)[0].strip()
        if not seller:
            seller = NAVER_SHOPPING_CONNECT
            # seller 셀에 다른 표기가 없으면 #naver-best 블록의 기본 판매처를 씁니다.

        # 네이버 표시가: span.price-main 우선, 없으면 가격 셀의 첫 금액
        price = None
        if price_cell is not None:
            pm = find(price_cell, cls="price-main")
            if pm is not None:
                price = parse_first_amount(clean(node_text(pm)))
            if price is None:
                price = parse_first_amount(clean(node_text(price_cell)))
        price = normalize_price_value(price, currency)

        # 구성·옵션: ul.plain 목록을 순서대로 모읍니다.
        config_items = []
        if config_cell is not None:
            ul = find(config_cell, tag="ul")
            if ul is not None:
                config_items = [clean(node_text(li)) for li in find_all(ul, tag="li")]
                config_items = [c for c in config_items if c]
            if not config_items:
                t = clean(node_text(config_cell))
                if t:
                    config_items = [t]
        config_text = " · ".join(config_items)
        deal_text = ""
        if price_cell is not None:
            deal = find(price_cell, cls="deal")
            if deal is not None:
                deal_text = clean(node_text(deal))
        condition_text = config_text or deal_text
        group_text = " ".join(x for x in (config_text, deal_text) if x)
        compare_group, config_label = _naver_compare_group(group_text)

        unit_price = None
        m = NAVER_UNIT_PRICE_RE.search(group_text)
        if m:
            unit_price = int(m.group(1).replace(",", ""))
        elif compare_group == "single" and price is not None:
            unit_price = price

        bundle_label = None
        if compare_group == "single":
            opt = ""
            if config_items:
                first = config_items[0]
                if "단품" not in first and "구성" not in first:
                    opt = re.sub(r"\s*/\s*", "/", first)
            bundle_label = f"단품 ({opt})" if opt else "단품"
        elif compare_group != "unknown" and config_label:
            if unit_price is not None and price is not None and unit_price != price:
                bundle_label = f"{config_label} (단품 환산 {unit_price:,}원)"
            else:
                bundle_label = config_label

        row_text = clean(node_text(tr))
        checked_at = _naver_checked_at(
            row_text, seller_cell, price_cell, headers_text, caption, section
        )
        rows.append(
            {
                "brand": brand,
                "name": pname,
                "data_product": (link.attrs.get("data-product") or "").strip(),
                "provider": seller,
                "seller": seller,
                "url": url,
                "price": price,
                "currency": currency,
                "compare_group": compare_group,
                "unit_price": unit_price,
                "bundle_label": bundle_label,
                "condition": condition_text or None,
                "checked_at": checked_at,
            }
        )
    return rows


def _match_tokens(text):
    return re.findall(r"[0-9a-z가-힣]+", (text or "").lower())


def _match_norm(text):
    return re.sub(r"[^0-9a-z가-힣]+", "", (text or "").lower())


def match_naver_product(row, products, card_data_products):
    """#naver-best 행을 같은 제품 카드와 연결해 products 인덱스를 반환합니다.

    1) CTA data-product 일치('_naver' 제거 포함) → 가장 정확
    2) 브랜드 + 모델 토큰 일치 점수 → 유일한 최고점만 채택(동점·0점은 건너뜀)
    """
    raw_dp = row.get("data_product") or ""
    candidates = set()
    if raw_dp:
        candidates.add(_match_norm(raw_dp))
        if raw_dp.lower().endswith("_naver"):
            candidates.add(_match_norm(raw_dp[: -len("_naver")]))
    if candidates:
        hits = sorted({idx for dp, idx in card_data_products if dp in candidates})
        if len(hits) == 1:
            return hits[0]

    brand_toks = _match_tokens(row.get("brand", ""))
    name_toks = _match_tokens(row.get("name", ""))
    name_norm = _match_norm(row.get("name", ""))
    if not brand_toks and not name_toks:
        return None
    scored = []
    for idx, product in enumerate(products):
        p_name = product.get("name", "")
        p_toks = set(_match_tokens(p_name))
        p_norm = _match_norm(p_name)
        if brand_toks and not (
            all(t in p_toks or t in p_norm for t in brand_toks)
            or _match_norm(row.get("brand", "")) in p_norm
        ):
            continue
        overlap = [t for t in name_toks if len(t) >= 2 and t in p_toks]
        code_overlap = [t for t in overlap if any(ch.isdigit() for ch in t)]
        name_substr = len(name_norm) >= 2 and name_norm in p_norm
        if not (
            (brand_toks and (code_overlap or len(overlap) >= 2 or name_substr))
            or (not brand_toks and code_overlap and len(overlap) >= 2)
        ):
            continue
        score = len(code_overlap) * 10 + len(overlap) + (5 if name_substr else 0)
        scored.append((score, idx))
    if not scored:
        return None
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None  # 동점 → 어느 제품인지 확정하지 않음
    return scored[0][1]


def apply_naver_best_offers(page, dom, cards):
    """#naver-best 별도 블록의 네이버 쇼핑커넥트 offer 를 매칭 제품 offers 에 추가합니다."""
    section = _naver_section(dom)
    if section is None:
        return
    rows = parse_naver_best_rows(dom, page.get("currency") or "KRW")
    if not rows:
        return
    products = page.get("products") or []
    card_data_products = []
    for idx, card in enumerate(cards):
        for a in find_all(card, tag="a"):
            dp = _match_norm(a.attrs.get("data-product"))
            if dp:
                card_data_products.append((dp, idx))
    touched = set()
    for row in rows:
        idx = match_naver_product(row, products, card_data_products)
        if idx is None:
            label = " ".join(x for x in (row.get("brand"), row.get("name")) if x)
            print(
                f"note: {page.get('id')}: #naver-best 행 '{label or row['url']}'과 "
                "일치하는 제품 카드를 찾지 못해 건너뜀",
                file=sys.stderr,
            )
            continue
        product = products[idx]
        offers = product.setdefault("offers", [])
        # 기존 카드 offer(예: 쿠팡)는 단품 기준 그룹으로 명시합니다.
        for o in offers:
            if not o.get("compare_group"):
                o["compare_group"] = "single"
            if o.get("unit_price") is None and o.get("price") is not None:
                o["unit_price"] = o["price"]
        new_offer = {
            "provider": row["provider"],
            "seller": row["seller"],
            "url": row["url"],
            "price": row["price"],
            "currency": row["currency"],
            "is_lowest": None,
            "compare_group": row["compare_group"],
            "unit_price": row["unit_price"],
            "bundle_label": row["bundle_label"],
            "condition": row["condition"],
            "checked_at": row["checked_at"],
        }
        existing = next((o for o in offers if o.get("url") == row["url"]), None)
        if existing is not None:
            existing.update(new_offer)
        else:
            offers.append(new_offer)
        touched.add(idx)
    for idx in touched:
        recompute_group_lowest(products[idx].get("offers") or [])


def extract_product(card, currency="KRW"):
    h3 = find(card, tag="h3")
    name = clean(node_text(h3)) if h3 is not None else ""
    if not name:
        return None

    product = {"name": name}
    anchor = (card.attrs.get("id") or "").strip()
    if anchor:
        product["anchor"] = anchor

    badge = text_of(card, cls="card-badge")
    if badge:
        product["badge"] = badge

    # 신규 템플릿 일부는 div.card-summary 를 씁니다(12/26 phu-quoc-hotels).
    price_box = find(card, cls="card-price") or find(card, cls="card-summary")
    if price_box is not None:
        # p.card-price 의 직접 텍스트만 가격(작은 글씨·조건 span 제외)
        price = clean("".join(c for c in price_box.children if isinstance(c, str)))
        if price:
            product["price"] = price
        small = find(price_box, tag="small")
        if small is not None:
            note = clean(node_text(small))
            if note:
                product["price_note"] = note
        detail_node = None
        for span in find_all(price_box, tag="span"):
            if span.has_class("coupon") or span.has_class("breakdown"):
                detail_node = span
                break
        if detail_node is not None:
            detail = clean(node_text(detail_node))
            if detail:
                product["price_detail"] = detail

    specs = []
    provider_specs = {}
    dl = find(card, tag="dl", cls="specs") or find(card, tag="dl", cls="spec")
    if dl is not None:
        current_dt = None
        for child in dl.children:
            if not isinstance(child, Node):
                continue
            if child.tag == "dt":
                current_dt = clean(node_text(child))
            elif child.tag == "dd" and current_dt:
                dd_text = clean(node_text(child))
                specs.append((current_dt, dd_text))
                provider_specs.setdefault(current_dt, dd_text)
                current_dt = None

    highlights = []
    for dt, dd in specs:
        if dt in PRICE_LABELS or not dd:
            continue
        highlights.append(trim_text(f"{dt}: {dd}", MAX_HIGHLIGHT_LEN))
        if len(highlights) >= MAX_HIGHLIGHTS:
            break
    if highlights:
        product["highlights"] = highlights

    verdict_box = find(card, tag="p", cls="verdict")
    if verdict_box is not None:
        verdict = clean(node_text(verdict_box))
        verdict = re.sub(r"^한\s*줄\s*결론\s*[:：]\s*", "", verdict)
        verdict = re.sub(r"^Verdict\s*[:：]\s*", "", verdict)
        if verdict:
            product["verdict"] = verdict

    offers = extract_offers(card)
    if offers:
        product["url"] = offers[0]["url"]
        product["offers"] = offers
        enrich_offer_prices(product, provider_specs, currency)
    return product


def extract_page(path, locale="ko"):
    html = path.read_text(encoding="utf-8")
    dom = parse_html(html)

    # 시즌 종료 안내 배너(`data-season-status="expired"`) — HTML 파일은 유지하되 활성 피드에서는 제외합니다.
    season_banner_status = None
    season_banner_text = ""
    for n in iter_nodes(dom):
        status = (n.attrs.get("data-season-status") or "").strip().lower()
        if status:
            season_banner_status = status
            season_banner_text = clean(node_text(n))
            break

    # JSON-LD ItemList 가 있는 HTML만 비교 페이지로 봅니다.
    ld_blocks = []
    for script in find_all(dom, tag="script"):
        if (script.attrs.get("type") or "").strip().lower() == "application/ld+json":
            raw = "".join(c for c in script.children if isinstance(c, str))
            try:
                ld_blocks.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    item_list = next((b for b in ld_blocks if b.get("@type") == "ItemList"), None)
    if item_list is None:
        return None

    # JSON-LD dateModified 중 가장 최근 값(없으면 None) — freshness 의 last_checked_at 최후 폴백
    date_modified = None
    for block in ld_blocks:
        if not isinstance(block, dict):
            continue
        dm = block.get("dateModified")
        if isinstance(dm, str):
            norm = normalize_iso(dm)
            if norm and (date_modified is None or norm > date_modified):
                date_modified = norm

    page_id = f"en-{path.stem}" if locale == "en" else path.stem
    canonical = None
    for link in find_all(dom, tag="link"):
        if (link.attrs.get("rel") or "").lower() == "canonical":
            canonical = (link.attrs.get("href") or "").strip()
            break
    url = canonical or (item_list.get("url") or f"{SITE_URL}{path.name}")

    h1 = find(dom, tag="h1")
    title = ""
    if h1 is not None:
        parts = []
        for c in h1.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag not in ("script", "style") and not c.has_class("h1-sub"):
                parts.append(node_text(c))
        title = clean(" ".join(parts))
    if not title:
        title = clean(item_list.get("name") or page_id)

    summary = text_of(dom, tag="p", cls="lede")
    if not summary:
        # 2027-01-01 납품(야 AI·SaaS): <div class="lede"><p>…</p><p>…</p></div> 템플릿
        lede_box = find(dom, cls="lede")
        if lede_box is not None:
            summary = clean(node_text(lede_box))

    header = find(dom, tag="header", cls="hero") or find(dom, tag="header")
    updated_raw = None
    header_time_raw = None  # 본문 <time datetime> 에 명시된 값(가격 확인일 근거)
    search_root = header if header is not None else dom
    for t in find_all(search_root, tag="time"):
        dt = (t.attrs.get("datetime") or "").strip()
        if dt:
            updated_raw = dt
            header_time_raw = dt
            break
    if not updated_raw:
        m = re.search(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", html)
        if m:
            updated_raw = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    updated_at = normalize_iso(updated_raw) if updated_raw else None
    if not updated_at:
        raise ValueError(f"{path.name}: 조사 기준일을 찾지 못했습니다")

    disclosure_box = find(dom, cls="disclosure")
    disclosure = text_of(disclosure_box, tag="p") if disclosure_box is not None else ""
    chips_text = text_of(dom, cls="chips")
    if locale == "en":
        # 영문 가이드는 별도 영문 카테고리로 묶습니다(한국어 카테고리 허브 목록에는 넣지 않음).
        # AI 툴 가이드(data-tool CTA)는 "AI & SaaS Tools", 여행 가이드는 "Travel & Tickets".
        # 여행 가이드 CTA는 관례상 data-product 를 붙이므로, data-product 가 있으면 여행으로 봅니다.
        # (en-global-esim-30-days 가 CTA의 data-tool 때문에 AI로 잘못 분류됐던 건 12/29 CTA를 data-product 로 정규화해 해결)
        is_ai_tool = 'data-tool=' in html and 'data-product=' not in html
        category = EN_AI_CATEGORY if is_ai_tool else EN_CATEGORY
    else:
        category = classify_category(disclosure, title, chips_text, page_id)

    cards_root = None
    details_section = None
    for sec in find_all(dom, tag="section"):
        if sec.attrs.get("id") == "details":
            details_section = sec
            break
    if details_section is not None:
        cards_root = find(details_section, cls="cards") or details_section
    else:
        cards_root = dom

    # 가격 통화: 영문 가이드와 이 두 한국어 AI·SaaS 가이드(KO_USD_GUIDES)는 USD,
    # 그 밖의 한국어 가이드는 KRW.
    currency = "USD" if ((locale == "en" and page_id not in EN_KRW_GUIDES) or page_id in KO_USD_GUIDES) else "KRW"

    products = []
    cards = []
    for card in find_all(cards_root, tag="article", cls="card"):
        if (find(card, tag="dl", cls="specs") or find(card, tag="dl", cls="spec")) is None:
            continue
        product = extract_product(card, currency=currency)
        if product:
            products.append(product)
            cards.append(card)
    if not products:
        raise ValueError(f"{path.name}: 제품 카드를 찾지 못했습니다")

    page = {
        "id": page_id,
        "locale": locale,
        "currency": currency,
        "category": category,
        "title": title,
        "url": url,
        "summary": summary,
        "updated_at": updated_at,
        "disclosure": disclosure,
        "product_count": len(products),
        "products": products,
        # 신선도 계산용 원문 근거(apply_freshness 에서 6개 필드로 바꾸고 삭제)
        "_header_time": normalize_iso(header_time_raw) if header_time_raw else None,
        "_date_modified": date_modified,
        # 시즌 종료 배너(빌드 시 활성 피드 제외 판단에 쓰고 카탈로그 item 에서는 지움)
        "_season_banner_status": season_banner_status,
        "_season_banner_text": season_banner_text,
    }
    apply_naver_best_offers(page, dom, cards)
    if locale == "en":
        apply_en_structure(page, html, cards)
    elif category == "여행·호텔·숙소":
        apply_hotel_structure(page, html, cards)
    elif page_id in KO_TOUR_PRICE_BASIS:
        apply_tour_structure(page)
    elif page_id in KO_ESIM_PRICE_BASIS:
        apply_ko_esim_structure(page)
    apply_offer_option_notes(page, cards)
    return page


def apply_hotel_structure(page, html, cards):
    """호텔 가이드 구조화(가이드 단위 price_basis·sources, 상품 단위 room_type).

    경주 호텔 시범(e430dc4)과 같은 형식입니다. 확인되지 않은 값은 추측하지 않으며,
    페이지에 실제로 적힌 기준 시각·숙박일이 상수와 다르면 값을 채우지 않고 오류를 내
    다시 확인하게 합니다.
    """
    guide_id = page["id"]
    spec = HOTEL_PRICE_BASIS.get(guide_id)
    if spec is None:
        raise ValueError(f"{guide_id}: 호텔 가이드 price_basis 상수가 없습니다")
    updated_at = page["updated_at"]
    if updated_at != spec["checked_at"]:
        raise ValueError(
            f"{guide_id}: 페이지 기준 시각({updated_at})이 상수"
            f"({spec['checked_at']})와 다릅니다. 확인 후 갱신하세요."
        )
    if spec.get("stay_date"):
        if spec["stay_date"] not in html or spec["check_out"] not in html:
            raise ValueError(
                f"{guide_id}: 페이지에서 숙박일({spec['stay_date']}~{spec['check_out']})을 확인하지 못했습니다"
            )
    else:
        for label, value in spec.get("stay_dates", {}).items():
            if value not in html:
                raise ValueError(f"{guide_id}: 페이지에서 숙박일({label} {value})을 확인하지 못했습니다")
        for label, value in spec.get("check_out_dates", {}).items():
            if value not in html and value[5:] not in html:
                raise ValueError(f"{guide_id}: 페이지에서 체크아웃일({label} {value})을 확인하지 못했습니다")

    page["price_basis"] = {
        key: (dict(value) if isinstance(value, dict) else value)
        for key, value in spec.items()
    }
    disclosure = page.get("disclosure") or ""
    page["sources"] = [
        {
            "provider": provider,
            "type": "ota_listing",
            "checked_at": updated_at,
            "note": HOTEL_SOURCE_NOTE,
        }
        for provider in HOTEL_SOURCE_PROVIDERS
        if provider in disclosure
    ]

    room_types = HOTEL_ROOM_TYPES.get(guide_id, {})
    weekend_room_types = HOTEL_ROOM_TYPES_WEEKEND.get(guide_id)
    for card, product in zip(cards, page["products"]):
        anchor = product.get("anchor", "")
        card_text = clean(node_text(card))
        room_type = room_types.get(anchor)
        product["room_type"] = room_type if room_type and room_type in card_text else "unknown"
        if weekend_room_types is not None:
            weekend_type = weekend_room_types.get(anchor)
            product["room_type_weekend"] = (
                weekend_type if weekend_type and weekend_type in card_text else "unknown"
            )


def apply_tour_structure(page):
    """한국어 투어·티켓 가이드 구조화(가이드 단위 price_basis·tier_notes·sources)."""
    guide_id = page["id"]
    spec = KO_TOUR_PRICE_BASIS[guide_id]
    if page["updated_at"] != spec["checked_at"]:
        raise ValueError(
            f"{guide_id}: 페이지 기준 시각({page['updated_at']})이 상수"
            f"({spec['checked_at']})와 다릅니다. 확인 후 갱신하세요."
        )
    page["price_basis"] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in spec.items()}
    disclosure = page.get("disclosure") or ""
    page["sources"] = [
        {
            "provider": provider,
            "type": "ota_listing",
            "checked_at": page["updated_at"],
            "note": "플랫폼 상품 페이지 표시 최저가 기준",
        }
        for provider in KO_TOUR_SOURCE_PROVIDERS
        if provider in disclosure
    ]


def apply_ko_esim_structure(page):
    """한국어 eSIM 비교 가이드 구조화(가이드 단위 price_basis·sources)."""
    guide_id = page["id"]
    spec = KO_ESIM_PRICE_BASIS[guide_id]
    spec_checked_at = normalize_iso(spec["price_basis"]["checked_at"])
    if page["updated_at"] != spec_checked_at:
        raise ValueError(
            f"{guide_id}: 페이지 기준 시각({page['updated_at']})이 eSIM 상수"
            f"({spec_checked_at})와 다릅니다. 확인 후 갱신하세요."
        )
    page["price_basis"] = dict(spec["price_basis"])
    page["sources"] = [dict(s) for s in spec["sources"]]


def apply_offer_option_notes(page, cards):
    """OFFER_OPTION_NOTES 대상 offer 에 option_note 를 붙이고, compare_group 이 있으면 비교 불가 그룹으로 분리합니다.

    페이지 카드 본문에 verify 문구가 모두 있어야만 적용합니다 — 페이지가 갱신돼 근거 문구가
    사라졌는데 옛 메모가 남는 일을 막기 위해, 없으면 조용히 건너뛰지 않고 오류를 냅니다.
    · compare_group 이 있는 항목(2026-12-30 P1): 구성이 다른 오퍼를 해당 그룹으로 옮겨 is_lowest=null 로 두고,
      같은 상품의 나머지 오퍼(메인 'single' 그룹) 중에서만 is_lowest=true 를 다시 계산합니다.
      가격·href 는 건드리지 않습니다.
    · compare_group 이 없는 항목: 기존처럼 is_lowest=true 인 offer 에 option_note 만 더합니다.
    """
    guide_id = page.get("id")
    for card, product in zip(cards, page.get("products") or []):
        key = (guide_id, product.get("anchor") or "")
        spec = OFFER_OPTION_NOTES.get(key)
        if not spec:
            continue
        card_text = clean(node_text(card))
        missing = [phrase for phrase in spec.get("verify", []) if phrase not in card_text]
        if missing:
            raise ValueError(
                f"{guide_id}/{key[1]}: option_note 근거 문구가 카드 본문에 없습니다 {missing} — "
                "페이지 확인 후 OFFER_OPTION_NOTES 를 갱신하세요."
            )
        offers = product.get("offers") or []
        target = next((o for o in offers if o.get("provider") == spec["provider"]), None)
        group = spec.get("compare_group")
        if group:
            if group not in NON_LOWEST_COMPARE_GROUPS:
                raise ValueError(
                    f"{guide_id}/{key[1]}: compare_group '{group}' 이 NON_LOWEST_COMPARE_GROUPS 에 없습니다."
                )
            if target is None:
                raise ValueError(
                    f"{guide_id}/{key[1]}: 비교 불가 그룹으로 분리할 offer({spec['provider']})를 찾지 못했습니다 — "
                    "페이지·가격 확인 후 갱신하세요."
                )
            target["compare_group"] = group
            target["option_note"] = spec["note"]
            recompute_group_lowest(offers)
            continue
        target = next(
            (
                o
                for o in offers
                if o.get("is_lowest") is True and o.get("provider") == spec["provider"]
            ),
            None,
        )
        if target is None:
            raise ValueError(
                f"{guide_id}/{key[1]}: option_note 대상 최저가 offer({spec['provider']})를 찾지 못했습니다 — "
                "페이지·가격 확인 후 갱신하세요."
            )
        target["option_note"] = spec["note"]

    # 2026-12-31: 한 카드 안에 서로 다른 상품(여러 패스·입장권)의 오퍼가 섞인 카드 — 같은 조건 비교가 아니므로 is_lowest=null
    for card, product in zip(cards, page.get("products") or []):
        key = (guide_id, product.get("anchor") or "")
        if key in MIXED_OFFER_CARDS:
            offers = product.get("offers") or []
            for o in offers:
                o["compare_group"] = "unknown"
            recompute_group_lowest(offers)


def apply_en_structure(page, html, cards):
    """영문(/en/) 가이드 구조화 — locale "en" · currency "USD" · 영문 기준 price_basis·sources.

    스니펫 초안의 기준 시각(2026-12-26 13:10 KST)과 페이지의 조사 기준일이 다르면
    추측해서 채우지 않고 오류로 알립니다.
    """
    spec = EN_PAGES.get(page["id"])
    if spec is None:
        raise ValueError(f"{page['id']}: 영문 가이드 price_basis 상수가 없습니다")
    spec_checked_at = normalize_iso(spec["price_basis"]["checked_at"])
    if page["updated_at"] != spec_checked_at:
        raise ValueError(
            f"{page['id']}: 페이지 기준 시각({page['updated_at']})이 영문 상수"
            f"({spec_checked_at})와 다릅니다. 확인 후 갱신하세요."
        )
    page["price_basis"] = dict(spec["price_basis"])
    page["sources"] = [dict(s) for s in spec["sources"]]


# --------------------------------------------------------------------------
# 신선도(freshness) 필드 6종 + 점검 큐
# --------------------------------------------------------------------------

def _parse_iso_dt(value):
    """ISO 8601 날짜·일시 문자열 → KST aware datetime (파싱 실패 시 None)."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def _load_optional_json(path: Path, label: str):
    """선택 입력 JSON — 파일이 없으면 None, 깨져 있으면 오류로 알립니다."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}({path.name}) JSON 파싱 실패: {exc}") from exc


def load_link_status(path: Path = LINK_STATUS_PATH) -> dict:
    """자동 링크 체크 캐시(선택) → {guide_id 또는 url: status}. 파일이 없으면 빈 dict."""
    data = _load_optional_json(path, "링크 상태 캐시")
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("links"), dict):
        mapping = data["links"]
    elif isinstance(data.get("items"), dict):
        mapping = data["items"]
    else:
        mapping = {k: v for k, v in data.items() if k not in ("generated_at", "schema_version", "note")}
    out = {}
    for key, val in mapping.items():
        if isinstance(val, str):
            status = val.strip().lower()
        elif isinstance(val, dict):
            status = str(val.get("status") or "").strip().lower()
        else:
            continue
        if status:
            out[str(key)] = status
    return out


def _normalize_url_key(url):
    """auto_check.py normalize_url 과 같은 규칙 — 스킴·호스트 소문자, 조각(#) 제거."""
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text.startswith(("http://", "https://")):
        return None
    parts = urlparse(text)
    if not parts.netloc:
        return None
    base = f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path or '/'}"
    return base + (f"?{parts.query}" if parts.query else "")


def _canonical_url_key(url):
    """auto_check.py canonical_for_redirect 와 같은 규칙 — www.·끝 슬래시·조각 차이는 무시."""
    parts = urlparse(url)
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/") or "/"
    return f"{parts.scheme.lower()}://{host}{path}" + (f"?{parts.query}" if parts.query else "")


def _guide_check_urls(page):
    """가이드 카탈로그 항목에서 외부 점검 대상 URL 을 모음(auto_check.py 의 카탈로그 URL 수집과 동일 범위)."""
    urls = []
    for src in page.get("sources") or []:
        if isinstance(src, dict) and src.get("url"):
            urls.append(src["url"])
    for prod in page.get("products") or []:
        if isinstance(prod, dict):
            if prod.get("url"):
                urls.append(prod["url"])
            for offer in prod.get("offers") or []:
                if isinstance(offer, dict) and offer.get("url"):
                    urls.append(offer["url"])
    return urls


def build_link_status_details(pages):
    """07:00 KST 자동 점검(feeds/auto_check_state.json + auto_check_report.json)의 URL별 HTTP 결과를
    가이드별 link_status 로 요약합니다(가이드 id → {status, checked_at, counts}).

    - ok        : 실제 HTTP 점검한 외부 링크가 모두 2xx 정상(리다이렉트 없음)
    - redirect  : 점검한 링크 중 다른 주소로 리다이렉트된 2xx 링크가 있음
    - blocked   : 점검한 링크 중 401/403/429/451 차단 응답이 있음(실제로 요청해 차단된 링크)
    - broken    : 점검한 링크 중 404/410/5xx/연결 오류가 있음
    - unchecked : 실제 HTTP 점검한 링크가 없음(전부 스킵 호스트·자체 링크 또는 점검 기록 없음)
    우선순위: broken > blocked > redirect > ok. 차단 몰(tp.media·클룩·트립닷컴·마이리얼트립·
    쿠팡·네이버·KKday 등)은 auto_check 가 요청하지 않고 건너뛰므로 blocked 가 아니라 unchecked 로 남깁니다.
    가격·링크는 건드리지 않고 상태 필드만 채웁니다.
    """
    state = _load_optional_json(AUTO_CHECK_STATE_PATH, "자동 링크 체크 상태")
    report = _load_optional_json(AUTO_CHECK_REPORT_PATH, "자동 링크 체크 리포트")
    if not isinstance(state, dict) or not isinstance(report, dict):
        return {}
    links = state.get("links")
    if not isinstance(links, dict) or not links:
        return {}
    checked_at = state.get("last_run_at_kst") or report.get("checked_at_kst")
    details = {}
    for page in pages:
        counts = {"ok": 0, "redirect": 0, "blocked": 0, "broken": 0, "unchecked": 0}
        seen = set()
        for url in _guide_check_urls(page):
            key = _normalize_url_key(url)
            if not key or key in seen:
                continue
            seen.add(key)
            host = urlparse(key).netloc.lower()
            if host == "a2alabs.dev" or host.endswith(".a2alabs.dev"):
                continue  # 자체 사이트 링크 — 점검 범위 외
            entry = links.get(key)
            if not isinstance(entry, dict):
                counts["unchecked"] += 1  # 스킵 호스트(차단 몰·제휴 리다이렉트) 또는 점검 기록 없음
                continue
            bucket = str(entry.get("bucket") or "").lower()
            if bucket == "ok":
                final_url = entry.get("final_url") or key
                if _canonical_url_key(final_url) != _canonical_url_key(key):
                    counts["redirect"] += 1
                else:
                    counts["ok"] += 1
            elif bucket == "broken":
                counts["broken"] += 1
            elif bucket == "blocked":
                counts["blocked"] += 1
            else:
                counts["unchecked"] += 1
        if counts["broken"]:
            status = "broken"
        elif counts["blocked"]:
            status = "blocked"
        elif counts["redirect"]:
            status = "redirect"
        elif counts["ok"]:
            status = "ok"
        else:
            status = "unchecked"
        details[page.get("id")] = {"status": status, "checked_at": checked_at, "counts": counts}
    return details


def load_freshness_overrides(path: Path = FRESHNESS_OVERRIDES_PATH) -> dict:
    """수동 오버라이드 JSON(선택) → {guide_id 또는 url: {"tier", "reason"}}."""
    data = _load_optional_json(path, "신선도 오버라이드")
    if not isinstance(data, dict):
        return {}
    mapping = data.get("overrides") if isinstance(data.get("overrides"), dict) else data
    out = {}
    for key, val in mapping.items():
        if isinstance(val, str):
            val = {"tier": val}
        if not isinstance(val, dict):
            continue
        tier = str(val.get("tier") or "").strip().upper()
        if tier not in FRESHNESS_TIER_INTERVALS_DAYS:
            raise ValueError(
                f"신선도 오버라이드 {key}: 알 수 없는 등급 {tier!r} (S/A/B/C 중 하나여야 함)"
            )
        out[str(key)] = {"tier": tier, "reason": val.get("reason")}
    return out


def load_gsc_signals(path: Path = GSC_SIGNALS_PATH) -> dict:
    """GSC 노출/클릭 신호 JSON(선택) → {guide_id 또는 url: {"impressions", "clicks"}}."""
    data = _load_optional_json(path, "GSC 신호")
    if not isinstance(data, dict):
        return {}
    mapping = data.get("signals")
    if not isinstance(mapping, dict):
        mapping = data.get("pages")
    if not isinstance(mapping, dict):
        mapping = data
    out = {}
    for key, val in mapping.items():
        if not isinstance(val, dict):
            continue
        try:
            impressions = int(val.get("impressions") or 0)
            clicks = int(val.get("clicks") or 0)
        except (TypeError, ValueError):
            continue
        out[str(key)] = {"impressions": impressions, "clicks": clicks}
    return out


def base_freshness_tier(page: dict) -> str:
    """자동 등급 분류(S 제외) — 코드 상단 주석의 규칙 그대로."""
    if page.get("locale") == "en":
        return "A"
    category = page.get("category")
    if category in FRESHNESS_TIER_A_CATEGORIES:
        return "A"
    if category in FRESHNESS_TIER_B_CATEGORIES:
        return "B"
    return "C"


def promoted_freshness_tier(page: dict, base_tier: str, overrides: dict, gsc_signals: dict) -> str:
    """확장 포인트: 수동 오버라이드(우선) 또는 GSC 노출/클릭 신호가 있으면 S 로 승격."""
    keys = [k for k in (page.get("id"), page.get("url")) if k]
    for key in keys:
        if key in overrides:
            return overrides[key]["tier"]
    for key in keys:
        signal = gsc_signals.get(key)
        if not signal:
            continue
        if (
            signal["clicks"] >= FRESHNESS_GSC_MIN_CLICKS
            or signal["impressions"] >= FRESHNESS_GSC_MIN_IMPRESSIONS
        ):
            return "S"
    return base_tier


def _promo_meta(guide_id):
    """PROMO_SCHEDULE[guide_id] → (promo_expires_at, promo_note). 미등록이면 (None, None)."""
    entry = PROMO_SCHEDULE.get(guide_id) if guide_id else None
    if not isinstance(entry, dict) or not entry.get("promo_expires_at"):
        return None, None
    raw = str(entry["promo_expires_at"]).strip()
    try:
        expires = date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise ValueError(
            f"프로모션 만료일({guide_id}): YYYY-MM-DD 형식이 아닙니다: {raw!r}"
        ) from exc
    note = entry.get("promo_note")
    return expires, (str(note).strip() if note else None)


def _season_meta(guide_id, as_of_date):
    """SEASON_SCHEDULE[guide_id] → (season_ends_at, season_status, season_note). 미등록이면 (None, None, None)."""
    entry = SEASON_SCHEDULE.get(guide_id) if guide_id else None
    if not isinstance(entry, dict) or not entry.get("season_ends_at"):
        return None, None, None
    raw = str(entry["season_ends_at"]).strip()
    try:
        ends = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(
            f"시즌 종료일({guide_id}): YYYY-MM-DD 형식이 아닙니다: {raw!r}"
        ) from exc
    status = "expired" if as_of_date > ends else "active"
    note = entry.get("season_note")
    return ends.isoformat(), status, (str(note).strip() if note else None)


def build_freshness_fields(page: dict, as_of_date: date, link_cache: dict, overrides: dict, gsc_signals: dict) -> dict:
    """가이드 1건의 신선도 6개 필드(+프로모션 만료 추적 필드)를 계산합니다(확인된 값만 사용 — 임의 추정 금지)."""
    price_basis = page.get("price_basis") if isinstance(page.get("price_basis"), dict) else {}
    pb_checked = normalize_iso(price_basis.get("checked_at")) if price_basis.get("checked_at") else None
    updated_at = page.get("updated_at") or None
    header_time = page.get("_header_time") or None
    date_modified = page.get("_date_modified") or None

    # 1) last_checked_at — price_basis.checked_at → updated_at → dateModified(마지막 폴백)
    last_checked_at = pb_checked or updated_at or date_modified
    # 2) price_checked_at — price_basis.checked_at → 본문 <time datetime> → updated_at, 없으면 null
    price_checked_at = pb_checked or header_time or updated_at or None

    # 3) link_status — 캐시에 없으면 항상 "unknown"
    link_status = FRESHNESS_LINK_DEFAULT
    for key in (page.get("id"), page.get("url")):
        if key and key in link_cache:
            link_status = link_cache[key]
            break

    # 4) freshness_tier
    tier = promoted_freshness_tier(page, base_freshness_tier(page), overrides, gsc_signals)

    # 5) next_review_at · 6) freshness_status
    base_dt = _parse_iso_dt(last_checked_at)
    if base_dt is not None:
        next_review_at = (
            base_dt.date() + timedelta(days=FRESHNESS_TIER_INTERVALS_DAYS[tier])
        ).isoformat()
        days_past_due = (as_of_date - date.fromisoformat(next_review_at)).days
        if days_past_due < 0:
            freshness_status = "fresh"
        elif days_past_due < FRESHNESS_OVERDUE_DAYS:
            freshness_status = "due"
        else:
            freshness_status = "overdue"
    else:
        next_review_at = None
        freshness_status = "unknown"

    # 7) 프로모션 만료 추적(선택) — PROMO_SCHEDULE 에 등록된 가이드만 값이 들어갑니다.
    promo_expires_at, promo_note = _promo_meta(page.get("id"))
    effective_review_at = next_review_at
    review_reason = "scheduled_refresh" if next_review_at else None
    if promo_expires_at:
        promo_days_left = (date.fromisoformat(promo_expires_at) - as_of_date).days
        if effective_review_at is None or promo_expires_at < effective_review_at:
            effective_review_at = promo_expires_at
        if promo_days_left <= PROMO_EXPIRY_NOTICE_DAYS or effective_review_at == promo_expires_at:
            review_reason = "promo_expiry"

    # 8) 시즌 종료 추적(선택) — SEASON_SCHEDULE 에 등록된 가이드만 값이 들어갑니다.
    season_ends_at, season_status, season_note = _season_meta(page.get("id"), as_of_date)
    if season_status == "expired":
        freshness_status = "expired"

    return {
        "last_checked_at": last_checked_at,
        "price_checked_at": price_checked_at,
        "link_status": link_status,
        "freshness_tier": tier,
        "next_review_at": next_review_at,
        "freshness_status": freshness_status,
        "effective_review_at": effective_review_at,
        "review_reason": review_reason,
        "promo_expires_at": promo_expires_at,
        "promo_note": promo_note,
        "season_ends_at": season_ends_at,
        "season_status": season_status,
        "season_note": season_note,
    }


def apply_freshness(pages: list, as_of_date: date, link_cache=None, overrides=None, gsc_signals=None) -> None:
    """모든 가이드에 신선도 6개 필드를 붙이고 내부 원문 근거 필드를 제거합니다."""
    link_cache = {} if link_cache is None else link_cache
    overrides = {} if overrides is None else overrides
    gsc_signals = {} if gsc_signals is None else gsc_signals
    for page in pages:
        page.update(build_freshness_fields(page, as_of_date, link_cache, overrides, gsc_signals))
        page.pop("_header_time", None)
        page.pop("_date_modified", None)


def _review_reason(item: dict, days_past_due, promo_days_left=None) -> str:
    if item.get("review_reason") == "promo_expiry" and item.get("promo_expires_at"):
        promo = item["promo_expires_at"]
        if promo_days_left is None:
            head = f"프로모션 만료일 {promo}"
        elif promo_days_left < 0:
            head = f"프로모션 만료일 {promo} — 만료 {abs(promo_days_left)}일 경과"
        elif promo_days_left == 0:
            head = f"프로모션 만료 당일 — {promo}"
        else:
            head = f"프로모션 만료 D-{promo_days_left} ({promo})"
        note = item.get("promo_note")
        return f"{head} — {note}" if note else head
    status = item.get("freshness_status")
    tier = item.get("freshness_tier")
    next_review_at = item.get("next_review_at")
    if status == "expired":
        ends = item.get("season_ends_at")
        note = item.get("season_note")
        head = f"시즌 종료({ends}) — freshness_status=expired"
        return f"{head} — {note}" if note else head
    if status == "overdue":
        return f"재점검 기한 {next_review_at} 경과 {days_past_due}일 (등급 {tier})"
    if status == "due":
        return f"재점검 기한 당일 — next_review_at {next_review_at} (등급 {tier})"
    if status == "fresh":
        return (
            f"기한 전 D-{abs(days_past_due)} — 확인일이 가장 오래된 순 "
            f"(last_checked_at {item.get('last_checked_at')}, 등급 {tier})"
        )
    return f"확인일 미확인 — last_checked_at {item.get('last_checked_at')}"


def build_review_queue_document(catalog: dict, as_of_date: date, size: int = REVIEW_QUEUE_SIZE) -> dict:
    """만료 임박 프로모션(promo_expiry) → 기한 지난 것 → 기한 당일 → 기한 전 순,
    같은 무리에서는 가장 오래된 last_checked_at 순 상위 N개."""
    items = catalog.get("items", [])
    counts_by_tier = {t: 0 for t in FRESHNESS_TIER_ORDER}
    counts_by_status = {"fresh": 0, "due": 0, "overdue": 0, "expired": 0, "unknown": 0}
    counts_by_review_reason = {"promo_expiry": 0, "scheduled_refresh": 0}
    promo_watch = []
    rows = []
    for item in items:
        tier = item.get("freshness_tier")
        counts_by_tier[tier] = counts_by_tier.get(tier, 0) + 1
        status = item.get("freshness_status")
        counts_by_status[status] = counts_by_status.get(status, 0) + 1
        next_review_at = item.get("next_review_at")
        days_past_due = (
            (as_of_date - date.fromisoformat(next_review_at)).days if next_review_at else None
        )
        promo_expires_at = item.get("promo_expires_at")
        promo_days_left = (
            (date.fromisoformat(promo_expires_at) - as_of_date).days if promo_expires_at else None
        )
        review_reason = item.get("review_reason")
        if review_reason:
            counts_by_review_reason[review_reason] = (
                counts_by_review_reason.get(review_reason, 0) + 1
            )
        effective_review_at = item.get("effective_review_at") or next_review_at
        if promo_expires_at:
            promo_watch.append(
                {
                    "id": item.get("id"),
                    "url": item.get("url"),
                    "title": item.get("title", ""),
                    "locale": item.get("locale", ""),
                    "promo_expires_at": promo_expires_at,
                    "days_until_promo_expiry": promo_days_left,
                    "effective_review_at": effective_review_at,
                    "review_reason": review_reason,
                    "promo_note": item.get("promo_note"),
                }
            )
        if review_reason == "promo_expiry":
            sort_key = (
                -1,
                promo_expires_at or "",
                item.get("last_checked_at") or "",
                item.get("id") or "",
            )
        else:
            group = {"expired": 0, "overdue": 1, "due": 2, "fresh": 3}.get(status, 4)
            sort_key = (
                group,
                item.get("last_checked_at") or "",
                next_review_at or "",
                item.get("id") or "",
            )
        rows.append(
            {
                "sort_key": sort_key,
                "item": item,
                "days_past_due": days_past_due,
                "promo_days_left": promo_days_left,
                "effective_review_at": effective_review_at,
            }
        )
    rows.sort(key=lambda r: r["sort_key"])
    promo_watch.sort(key=lambda r: (r["promo_expires_at"] or "", r.get("id") or ""))
    queue = []
    for rank, row in enumerate(rows[:size], 1):
        item = row["item"]
        days_past_due = row["days_past_due"]
        promo_days_left = row["promo_days_left"]
        queue.append(
            {
                "rank": rank,
                "id": item.get("id"),
                "url": item.get("url"),
                "title": item.get("title", ""),
                "category": item.get("category", ""),
                "locale": item.get("locale", ""),
                "freshness_tier": item.get("freshness_tier"),
                "freshness_status": item.get("freshness_status"),
                "last_checked_at": item.get("last_checked_at"),
                "price_checked_at": item.get("price_checked_at"),
                "next_review_at": item.get("next_review_at"),
                "effective_review_at": row["effective_review_at"],
                "days_past_due": days_past_due,
                "link_status": item.get("link_status"),
                "review_reason": item.get("review_reason"),
                "promo_expires_at": item.get("promo_expires_at"),
                "days_until_promo_expiry": promo_days_left,
                "promo_note": item.get("promo_note"),
                "reason": _review_reason(item, days_past_due, promo_days_left),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "site_name": SITE_NAME,
        "site_url": SITE_URL,
        "as_of": as_of_date.isoformat(),
        "source": "feeds/catalog.json",
        "tier_intervals_days": dict(FRESHNESS_TIER_INTERVALS_DAYS),
        "overdue_threshold_days": FRESHNESS_OVERDUE_DAYS,
        "promo_expiry_notice_days": PROMO_EXPIRY_NOTICE_DAYS,
        "total_items": len(items),
        "queue_size": len(queue),
        "counts_by_tier": counts_by_tier,
        "counts_by_status": counts_by_status,
        "counts_by_review_reason": counts_by_review_reason,
        "promo_watch": promo_watch,
        "queue": queue,
    }


def build_catalog():
    pages = []
    for path in sorted(ROOT.glob("*.html")):
        if path.name == "index.html":
            continue
        item = extract_page(path)
        if item is not None:
            pages.append(item)
    # 영문(/en/) 가이드 — en/*.html (en/index.html 제외)
    if EN_DIR.exists():
        for path in sorted(EN_DIR.glob("*.html")):
            if path.name == "index.html":
                continue
            item = extract_page(path, locale="en")
            if item is not None:
                pages.append(item)

    if not pages:
        raise SystemExit("비교 페이지를 찾지 못했습니다")

    category_index = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    pages.sort(key=lambda p: (category_index.get(p["category"], len(CATEGORY_ORDER)), p["id"]))

    # 신선도 6개 필드 자동 부여 (오늘 KST 날짜 기준, 선택 입력: 링크 캐시·오버라이드·GSC 신호)
    # link_status: feeds/link_status.json 캐시가 있으면 그것을, 없으면 07:00 KST 자동 점검 결과를 요약해 채웁니다.
    now_dt = datetime.now(KST).replace(microsecond=0)
    link_cache = load_link_status()
    auto_link_details = {}
    if not link_cache:
        auto_link_details = build_link_status_details(pages)
        link_cache = {gid: d["status"] for gid, d in auto_link_details.items()}
    apply_freshness(
        pages,
        now_dt.date(),
        link_cache,
        load_freshness_overrides(),
        load_gsc_signals(),
    )
    if auto_link_details:
        for p in pages:
            detail = auto_link_details.get(p.get("id"))
            if detail:
                p["link_status_checked_at"] = detail["checked_at"]
                p["link_status_counts"] = detail["counts"]

    # 시즌 종료 배너(`data-season-status="expired"`)가 붙은 가이드는 활성 피드에서 제외합니다.
    # (HTML 파일·배너는 그대로 두어 기존 유입·예약 확인자가 열람할 수 있고, 제외 사실은
    #  feeds/index.json 의 excluded_expired[] · feeds/index.html · llms.txt 에 기록합니다.)
    excluded_expired = []
    active_pages = []
    for p in pages:
        banner_status = (p.pop("_season_banner_status", None) or "").strip().lower()
        banner_text = p.pop("_season_banner_text", "") or ""
        if banner_status == SEASON_EXPIRED_STATUS:
            slug = p.get("id")
            season_ends_at = p.get("season_ends_at")
            reason = (
                f"시즌 종료 안내 배너(data-season-status=\"{SEASON_EXPIRED_STATUS}\") 부착"
                + (f" · 시즌 종료일 {season_ends_at}" if season_ends_at else "")
                + " — HTML 페이지와 배너는 유지하되 활성 피드·분할 조각·규모 수치에서 제외"
            )
            excluded_expired.append({
                "slug": slug,
                "id": slug,
                "url": p.get("url"),
                "html_url": p.get("url"),
                "title": p.get("title"),
                "locale": p.get("locale"),
                "category": p.get("category"),
                "page_updated_at": p.get("updated_at"),
                "product_count": p.get("product_count"),
                "banner_status": banner_status,
                "season_ends_at": season_ends_at,
                "season_status": p.get("season_status"),
                "season_note": p.get("season_note"),
                "reason": reason,
                "banner_text": banner_text,
            })
        else:
            active_pages.append(p)
    excluded_count = len(pages) - len(active_pages)
    if excluded_count:
        print(
            f"excluded from active feeds — season banner expired: {excluded_count} "
            f"({', '.join(e['slug'] for e in excluded_expired)})"
        )
    pages = active_pages

    counts = {}
    for p in pages:
        counts[p["category"]] = counts.get(p["category"], 0) + 1
    ordered_categories = [c for c in CATEGORY_ORDER if c in counts] + sorted(
        c for c in counts if c not in CATEGORY_ORDER
    )
    categories = [
        {
            "id": c,
            "name": c,
            "locale": "ko" if c in CATEGORY_DESCRIPTIONS else "en",
            "count": counts[c],
            "description": CATEGORY_DESCRIPTIONS.get(c, EN_CATEGORY_DESCRIPTIONS.get(c, "기타 비교 페이지")),
        }
        for c in ordered_categories
    ]
    locale_counts = {}
    for p in pages:
        locale_counts[p["locale"]] = locale_counts.get(p["locale"], 0) + 1

    now = now_dt.isoformat()
    excluded_note = (
        f" 시즌 종료 안내 배너(data-season-status=\"{SEASON_EXPIRED_STATUS}\")가 붙어 활성 카탈로그에서 제외한 페이지 "
        f"{len(excluded_expired)}건은 feeds/index.json 의 excluded_expired[] 에 기록하며 HTML·배너는 그대로 열람할 수 있습니다."
        if excluded_expired
        else ""
    )
    catalog = {
        "schema_version": SCHEMA_VERSION,
        "site_name": SITE_NAME,
        "site_url": SITE_URL,
        "updated_at": now,
        "description": (
            f"{SITE_NAME}가 공개한 활성 비교 페이지 {len(pages)}건을 카테고리·제목·요약·조사 기준일·"
            "제품(옵션)명·가격·핵심 특징·제휴 URL과 함께 정리한 정적 카탈로그입니다."
            + excluded_note
            + " 모든 수치는 각 페이지에 적힌 조사 기준일(updated_at)의 값이며 판매처 사정에 따라 변동될 수 있습니다."
        ),
        "count": len(pages),
        "locale_counts": locale_counts,
        "categories": categories,
        "items": pages,
        # 아래 두 키는 빌드 내부용(피드 파일에는 쓰지 않음 — feeds/index.json 에 기록)
        "excluded_expired": excluded_expired,
    }
    # 신선도 점검 큐 상위 5개(전체 큐는 feeds/review_queue.json)
    catalog["review_queue_top5"] = build_review_queue_document(catalog, now_dt.date())["queue"]
    return catalog


# --------------------------------------------------------------------------
# 카테고리 허브 (/category/*.html)
# --------------------------------------------------------------------------

def short_summary(text, limit=130):
    """가이드 요약을 목록용 한 줄 문장으로 다듬습니다(결론 문장은 뺌)."""
    text = clean(text)
    if not text:
        return ""
    text = re.split(r"\s*결론부터 말하면", text)[0].strip()
    first = re.split(r"(?<=[.!?])\s+", text)[0].strip()
    if len(first) <= limit:
        return first
    cut = first[:limit]
    boundary = max(cut.rfind(" "), cut.rfind(","), cut.rfind("·"))
    if boundary >= int(limit * 0.6):
        cut = cut[:boundary]
    return cut.rstrip(" ,·") + "…"


def _hub_for_category(name):
    return next((h for h in CATEGORY_HUBS if h["category"] == name), None)


def _hub_url(slug):
    return f"{SITE_URL}category/{slug}.html"


HUB_CSS = """
    :root {
      --bg: #f6f3ed;
      --surface: #ffffff;
      --surface-2: #fbf9f5;
      --ink: #1d1c18;
      --ink-2: #44413a;
      --muted: #6f6a60;
      --line: #e4ddd1;
      --accent: #c2410c;
      --accent-dark: #9a3310;
      --accent-soft: #fdf1e8;
      --green: #1c6b47;
      --green-soft: #e9f4ee;
      --radius: 16px;
      --radius-sm: 12px;
      --shadow: 0 1px 2px rgba(29, 28, 24, .04), 0 10px 30px rgba(29, 28, 24, .06);
      --max: 960px;
    }

    *, *::before, *::after { box-sizing: border-box; }

    html {
      scroll-behavior: smooth;
      scroll-padding-top: 64px;
      -webkit-text-size-adjust: 100%;
    }

    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: "Pretendard Variable", Pretendard, -apple-system, BlinkMacSystemFont,
        "Apple SD Gothic Neo", "Noto Sans KR", "Malgun Gothic", system-ui, sans-serif;
      font-size: 16px;
      line-height: 1.72;
      word-break: keep-all;
      overflow-wrap: anywhere;
      -webkit-font-smoothing: antialiased;
    }

    a { color: var(--accent-dark); }
    a:hover { color: var(--accent); }
    :focus-visible { outline: 3px solid rgba(194, 65, 12, .45); outline-offset: 2px; border-radius: 6px; }

    .skip-link {
      position: absolute;
      left: -9999px;
      top: 0;
      z-index: 100;
      padding: 10px 16px;
      background: var(--ink);
      color: #fff;
      font-weight: 700;
      text-decoration: none;
      border-radius: 0 0 10px 0;
    }
    .skip-link:focus { left: 0; }

    .site-header {
      border-bottom: 1px solid var(--line);
      background: rgba(246, 243, 237, .92);
      -webkit-backdrop-filter: saturate(1.4) blur(12px);
      backdrop-filter: saturate(1.4) blur(12px);
      position: sticky;
      top: 0;
      z-index: 20;
    }
    .site-header .wrap {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-top: 10px;
      padding-bottom: 10px;
    }
    .brand {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-weight: 800;
      letter-spacing: -.02em;
      color: var(--ink);
      text-decoration: none;
      font-size: .98rem;
    }
    .brand-mark {
      display: inline-grid;
      place-items: center;
      width: 28px;
      height: 28px;
      border-radius: 9px;
      background: var(--accent);
      color: #fff;
      font-size: .82rem;
      font-weight: 800;
      letter-spacing: 0;
    }
    .site-header nav { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 2px; }
    .site-header nav a {
      font-size: .86rem;
      font-weight: 700;
      color: var(--ink-2);
      text-decoration: none;
      padding: 6px 10px;
      border-radius: 999px;
    }
    .site-header nav a:hover { background: var(--surface); color: var(--accent-dark); }

    .wrap {
      max-width: var(--max);
      margin: 0 auto;
      padding-left: 20px;
      padding-right: 20px;
    }

    .crumbs { padding-top: 18px; font-size: .86rem; color: var(--muted); }
    .crumbs a { color: var(--ink-2); text-decoration: none; font-weight: 700; }
    .crumbs a:hover { color: var(--accent-dark); }
    .crumbs .sep { margin: 0 6px; color: var(--muted); }

    .hero { padding: 22px 0 8px; }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin: 0 0 18px;
      padding: 0;
      list-style: none;
    }
    .chips li {
      padding: 4px 11px;
      border-radius: 999px;
      background: var(--surface);
      border: 1px solid var(--line);
      color: var(--ink-2);
      font-size: .8rem;
      font-weight: 700;
      letter-spacing: .01em;
    }
    .chips li.hot { background: var(--accent); border-color: var(--accent); color: #fff; }

    h1 {
      margin: 0 0 14px;
      font-size: clamp(1.8rem, 4.8vw, 2.6rem);
      line-height: 1.28;
      letter-spacing: -.035em;
      font-weight: 800;
      text-wrap: balance;
    }
    .lede {
      margin: 0;
      max-width: 760px;
      color: var(--ink-2);
      font-size: 1.02rem;
    }

    .section { padding: 34px 0 6px; }
    .section-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }
    h2 {
      margin: 0;
      font-size: clamp(1.24rem, 2.8vw, 1.5rem);
      letter-spacing: -.025em;
      line-height: 1.35;
    }
    .section-lead { margin: 4px 0 14px; color: var(--muted); font-size: .94rem; }

    .criteria {
      display: grid;
      gap: 10px;
      margin: 0;
    }
    .criteria div {
      padding: 14px 16px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius-sm);
    }
    .criteria dt {
      font-size: .78rem;
      font-weight: 800;
      letter-spacing: .04em;
      color: var(--accent-dark);
    }
    .criteria dd { margin: 4px 0 0; color: var(--ink-2); font-size: .95rem; }

    .hub-links {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 12px;
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .hub-links a {
      display: flex;
      flex-direction: column;
      gap: 4px;
      height: 100%;
      padding: 14px 16px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 12px;
      text-decoration: none;
      color: var(--ink);
    }
    .hub-links a:hover { border-color: var(--accent); }
    .hub-links strong { font-size: 1rem; letter-spacing: -.01em; }
    .hub-links span { color: var(--muted); font-size: .84rem; line-height: 1.55; }

    .guide-list {
      display: grid;
      gap: 12px;
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .guide-item {
      display: flex;
      gap: 14px;
      padding: 18px 20px;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
    }
    .guide-num {
      flex: 0 0 auto;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 34px;
      height: 34px;
      border-radius: 10px;
      background: var(--ink);
      color: #fff;
      font-size: .78rem;
      font-weight: 800;
      letter-spacing: .03em;
      font-variant-numeric: tabular-nums;
    }
    .guide-body { min-width: 0; }
    .guide-body h3 {
      margin: 2px 0 4px;
      font-size: 1.08rem;
      line-height: 1.45;
      letter-spacing: -.02em;
    }
    .guide-body h3 a { color: var(--ink); text-decoration: none; }
    .guide-body h3 a:hover { color: var(--accent-dark); text-decoration: underline; }
    .guide-summary { margin: 0; color: var(--ink-2); font-size: .93rem; line-height: 1.62; }
    .guide-meta { margin: 6px 0 0; color: var(--muted); font-size: .8rem; }

    .site-footer {
      margin-top: 46px;
      padding: 26px 0 34px;
      border-top: 1px solid var(--line);
      background: var(--surface-2);
      color: var(--muted);
      font-size: .86rem;
    }
    .site-footer p { margin: 0 0 8px; }
    .site-footer a { color: var(--ink-2); }

    @media (max-width: 720px) {
      .hub-links { grid-template-columns: 1fr; }
      .site-header nav { display: none; }
      .guide-item { padding: 16px; gap: 12px; }
    }
    @media (prefers-reduced-motion: reduce) {
      html { scroll-behavior: auto; }
      * { transition: none !important; }
    }
"""


def render_category_hub(catalog, hub, hub_items, counts_by_category):
    """카테고리 허브 HTML을 만듭니다(BreadcrumbList + CollectionPage/ItemList, Product·Offer 없음)."""
    esc = html_lib.escape
    name = hub["category"]
    hub_url = _hub_url(hub["slug"])
    ordered = sorted(sorted(hub_items, key=lambda i: i["id"]), key=lambda i: i["updated_at"], reverse=True)
    guide_count = len(ordered)
    product_count = sum(i["product_count"] for i in ordered)
    lastmod = max((i["updated_at"] for i in ordered), default="")[:10]
    lastmod_label = f"{lastmod[:4]}년 {int(lastmod[5:7])}월 {int(lastmod[8:10])}일" if lastmod else ""

    meta_desc = trim_text(
        f"{hub['short']} — {name} 비교 가이드 {guide_count}개·제품·옵션 {product_count}건을 최신 갱신순으로 "
        f"모은 허브입니다. 가격 기준: {hub['price_basis']} 최종 갱신 {lastmod}.",
        300,
    )

    breadcrumb_ld = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "@id": f"{hub_url}#breadcrumb",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": name, "item": hub_url},
        ],
    }
    collection_ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "@id": f"{hub_url}#collection",
        "name": hub["title"],
        "description": meta_desc,
        "url": hub_url,
        "inLanguage": "ko",
        "dateModified": lastmod,
        "isPartOf": {"@type": "WebSite", "@id": f"{SITE_URL}#website", "name": SITE_NAME, "url": SITE_URL},
        "publisher": {"@type": "Organization", "name": "A2A Labs", "url": SITE_URL.rstrip("/")},
        "breadcrumb": {"@id": f"{hub_url}#breadcrumb"},
        "mainEntity": {
            "@type": "ItemList",
            "name": f"{name} 비교 가이드 {guide_count}개",
            "numberOfItems": guide_count,
            "itemListElement": [
                {"@type": "ListItem", "position": pos, "url": item["url"], "name": item["title"]}
                for pos, item in enumerate(ordered, 1)
            ],
        },
    }

    other_items = []
    for other in CATEGORY_HUBS:
        if other["slug"] == hub["slug"]:
            continue
        c = counts_by_category.get(other["category"], 0)
        other_items.append(
            f'        <li><a href="{esc(other["slug"])}.html"><strong>{esc(other["category"])}</strong>'
            f'<span>가이드 {c}개 · {esc(other["short"])}</span></a></li>'
        )

    guide_rows = []
    for idx, item in enumerate(ordered, 1):
        d = item["updated_at"][:10]
        guide_rows.append(
            '        <li class="guide-item">\n'
            f'          <span class="guide-num" aria-hidden="true">{idx:02d}</span>\n'
            '          <div class="guide-body">\n'
            f'            <h3><a href="../{esc(item["id"])}.html">{esc(item["title"])}</a></h3>\n'
            f'            <p class="guide-summary">{esc(short_summary(item["summary"]))}</p>\n'
            f'            <p class="guide-meta">기준일 <time datetime="{d}">{d}</time> · 제품·옵션 {item["product_count"]}건</p>\n'
            '          </div>\n'
            '        </li>'
        )

    json_opts = {"ensure_ascii": False, "indent": 2}
    page = f"""<!DOCTYPE html>
<html lang="ko">
<head>
{TRAVELPAYOUTS_SCRIPT}
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(hub['title'])} — 가이드 {guide_count}개·제품·옵션 {product_count}건 | {esc(SITE_NAME)}</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{hub_url}">
  <meta name="robots" content="index, follow, max-snippet:-1, max-image-preview:large">
  <meta name="theme-color" content="#f6f3ed">
  <meta property="og:type" content="website">
  <meta property="og:locale" content="ko_KR">
  <meta property="og:site_name" content="{esc(SITE_NAME)}">
  <meta property="og:title" content="{esc(hub['title'])}">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:url" content="{hub_url}">
  <meta name="twitter:card" content="summary">

  <!-- Schema.org: BreadcrumbList (홈 > 카테고리) -->
  <script type="application/ld+json">
{json.dumps(breadcrumb_ld, **json_opts)}
  </script>

  <!-- Schema.org: CollectionPage + ItemList (Product·Offer 없음) -->
  <script type="application/ld+json">
{json.dumps(collection_ld, **json_opts)}
  </script>

  <style>{HUB_CSS}</style>
{CF_ANALYTICS_SNIPPET}{GA4_SNIPPET}</head>
<body>
  <a class="skip-link" href="#main">본문으로 바로 가기</a>

  <header class="site-header">
    <div class="wrap">
      <a class="brand" href="../" aria-label="A2A Labs 비교 가이드 홈">
        <span class="brand-mark" aria-hidden="true">비</span>
        A2A Labs 비교 가이드
      </a>
      <nav aria-label="사이트 메뉴">
        <a href="../#guides">비교 가이드</a>
        <a href="../#categories">카테고리</a>
        <a href="../about.html">소개</a>
        <a href="../methodology.html">조사 방법</a>
        <a href="../terms.html">이용약관</a>
        <a href="../media-kit.html">미디어 키트</a>
      </nav>
    </div>
  </header>

  <main id="main" class="wrap">
    <nav class="crumbs" aria-label="위치">
      <a href="../">홈</a><span class="sep" aria-hidden="true">›</span><span aria-current="page">{esc(name)}</span>
    </nav>

    <header class="hero">
      <ul class="chips" aria-label="카테고리 정보">
        <li class="hot">최종 갱신 {esc(lastmod_label)}</li>
        <li>가이드 {guide_count}개</li>
        <li>제품·옵션 {product_count}건</li>
        <li>{esc(hub['short'])}</li>
      </ul>
      <h1>{esc(hub['title'])}</h1>
      <p class="lede">{esc(hub['definition'])}</p>
    </header>

    <!-- 카테고리 정의 · 가격 기준 · 조사 기준일 · 규모 -->
    <section class="section" id="criteria" aria-labelledby="criteria-title">
      <h2 id="criteria-title">카테고리 기준</h2>
      <dl class="criteria">
        <div><dt>카테고리 정의</dt><dd>{esc(hub['definition'])}</dd></div>
        <div><dt>가격 기준</dt><dd>{esc(hub['price_basis'])}</dd></div>
        <div><dt>조사 기준일</dt><dd>최종 갱신 <time datetime="{lastmod}">{esc(lastmod_label)}</time> · 가이드별 조사 기준일은 아래 목록에 표시했습니다.</dd></div>
        <div><dt>규모</dt><dd>가이드 {guide_count}개 · 제품·옵션 {product_count}건</dd></div>
      </dl>
    </section>

    <!-- 다른 카테고리 허브 3개 -->
    <section class="section" id="other-categories" aria-labelledby="other-categories-title">
      <div class="section-head">
        <h2 id="other-categories-title">다른 카테고리 허브</h2>
      </div>
      <ul class="hub-links">
{chr(10).join(other_items)}
      </ul>
    </section>

    <!-- 최신 갱신순 가이드 목록 -->
    <section class="section" id="guides" aria-labelledby="guides-title">
      <div class="section-head">
        <h2 id="guides-title">{esc(name)} 비교 가이드 {guide_count}개</h2>
      </div>
      <p class="section-lead">조사 기준일 최신 갱신순으로 정렬했습니다. 각 가이드의 가격·조건은 링크된 페이지의 기준일 값을 따릅니다.</p>
      <ol class="guide-list">
{chr(10).join(guide_rows)}
      </ol>
      <p class="section-lead" style="margin-top:14px">기계 판독용 전체 카탈로그: <a href="../feeds/catalog.json">/feeds/catalog.json</a> · 전체 가이드 목록: <a href="../">A2A Labs 비교 가이드 홈</a></p>
    </section>
  </main>

  <footer class="site-footer">
    <div class="wrap">
      <p>가격·평점·리뷰 수·재고는 각 가이드 페이지에 적힌 조사 기준일의 값이며, 판매처 사정에 따라 수시로 변동될 수 있습니다. 실제 결제 금액과 제품 사양·옵션가는 구매 시점의 판매처 페이지에서 확인하세요.</p>
      <p>A2A Labs 비교 가이드 · <a href="https://a2alabs.dev/about.html">소개</a> · <a href="https://a2alabs.dev/methodology.html">조사 방법</a> · <a href="https://a2alabs.dev/terms.html">이용약관</a> · <a href="https://a2alabs.dev/media-kit.html">미디어 키트</a> · <a href="https://a2alabs.dev/">전체 비교 목록으로</a></p>
      <p>© 2026 A2A Labs 비교 가이드</p>
    </div>
  </footer>
</body>
</html>
"""
    return page, lastmod


def build_category_hubs(catalog):
    """카테고리 허브 4개를 /category/*.html 로 다시 생성합니다."""
    HUB_DIR.mkdir(parents=True, exist_ok=True)
    counts = {}
    for item in catalog["items"]:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    written = []
    for hub in CATEGORY_HUBS:
        hub_items = [i for i in catalog["items"] if i["category"] == hub["category"]]
        page, lastmod = render_category_hub(catalog, hub, hub_items, counts)
        out = HUB_DIR / f"{hub['slug']}.html"
        out.write_text(page, encoding="utf-8")
        written.append((hub, out.relative_to(ROOT).as_posix(), len(hub_items), lastmod))
    return written


def _ld_date_modified(path):
    """HTML의 JSON-LD dateModified 중 가장 최근 날짜(YYYY-MM-DD)를 찾습니다."""
    html = path.read_text(encoding="utf-8")
    dates = re.findall(r'"dateModified"\s*:\s*"(\d{4}-\d{2}-\d{2})', html)
    if dates:
        return max(dates)
    m = re.search(r'<time[^>]*datetime="(\d{4}-\d{2}-\d{2})', html)
    if m:
        return m.group(1)
    return datetime.fromtimestamp(path.stat().st_mtime, KST).date().isoformat()


def build_sitemap(catalog):
    """sitemap.xml을 실제 콘텐츠 갱신일(lastmod) 기준으로 다시 생성합니다."""
    urls = []
    urls.append((SITE_URL, _ld_date_modified(ROOT / "index.html"), "weekly", "1.0"))
    feeds_index = ROOT / "feeds" / "index.html"
    if feeds_index.exists():
        urls.append((f"{SITE_URL}feeds/", _ld_date_modified(feeds_index), "daily", "0.9"))
    # 카테고리 허브 4개 (lastmod = 해당 카테고리 가이드의 최신 갱신일)
    for hub in CATEGORY_HUBS:
        dates = [
            item["updated_at"][:10]
            for item in catalog["items"]
            if item["category"] == hub["category"]
        ]
        if dates:
            urls.append((_hub_url(hub["slug"]), max(dates), "weekly", "0.8"))
    # 영문(/en/) 홈 — en/index.html + 영문 가이드가 있을 때만
    en_items = [item for item in catalog["items"] if item.get("locale") == "en"]
    if EN_INDEX_PATH.exists():
        en_dates = [item["updated_at"][:10] for item in en_items]
        en_dates.append(_ld_date_modified(EN_INDEX_PATH))
        urls.append((f"{SITE_URL}en/", max(en_dates), "weekly", "0.8"))
    for item in catalog["items"]:
        urls.append((item["url"], item["updated_at"][:10], "weekly", "0.9"))
    # 시즌 종료로 활성 피드에서 뺀 HTML 페이지도 그대로 열람 가능하므로 사이트맵에는 남깁니다.
    for e in catalog.get("excluded_expired") or []:
        if not e.get("url"):
            continue
        lastmod = str(e.get("page_updated_at") or "")[:10]
        if not lastmod:
            path = ROOT / f"{e.get('slug')}.html"
            lastmod = _ld_date_modified(path) if path.exists() else ""
        urls.append((e["url"], lastmod, "monthly", "0.5"))
    for name, freq, prio in SITEMAP_EXTRA_PAGES:
        path = ROOT / name
        if path.exists():
            urls.append((f"{SITE_URL}{name}", _ld_date_modified(path), freq, prio))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc, lastmod, freq, prio in urls:
        lines += [
            "  <url>",
            f"    <loc>{loc}</loc>",
            f"    <lastmod>{lastmod}</lastmod>",
            f"    <changefreq>{freq}</changefreq>",
            f"    <priority>{prio}</priority>",
            "  </url>",
        ]
    lines.append("</urlset>")
    SITEMAP_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(urls)


def sync_openapi(catalog):
    """openapi.json의 페이지 수·제품 수·예시 응답을 실제 카탈로그와 동기화합니다."""
    if not OPENAPI_PATH.exists():
        return False
    data = json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))
    count = catalog["count"]
    product_total = sum(item["product_count"] for item in catalog["items"])
    info = data.get("info", {})
    desc = info.get("description", "")
    desc = re.sub(
        r"비교 페이지 \d+건(?:\(제품·옵션 \d+건\))?",
        f"비교 페이지 {count}건(제품·옵션 {product_total}건)",
        desc,
    )
    info["description"] = desc
    try:
        example = (
            data["paths"]["/feeds/catalog.json"]["get"]["responses"]["200"]
            ["content"]["application/json"]["example"]
        )
        example["schema_version"] = catalog["schema_version"]
        example["site_name"] = catalog["site_name"]
        example["site_url"] = catalog["site_url"]
        example["updated_at"] = catalog["updated_at"]
        example["description"] = catalog["description"]
        example["count"] = catalog["count"]
        example["categories"] = catalog["categories"]
        example["items"] = [catalog["items"][0]] if catalog["items"] else []
        example["review_queue_top5"] = catalog.get("review_queue_top5", [])
    except (KeyError, IndexError, TypeError):
        pass
    OPENAPI_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return True


def sync_mcp_registry_version():
    """공식 MCP Registry 에 실제 게시된 버전(mcp-worker/registry_live.json)을 `bigyo-guide-mcp@X.Y.Z` 표기와 동기화합니다.

    registry_live.json 이 없으면 예전처럼 mcp-worker/server.json 의 version 을 씁니다.
    """
    version = ""
    if MCP_REGISTRY_LIVE_PATH.exists():
        version = str(json.loads(MCP_REGISTRY_LIVE_PATH.read_text(encoding="utf-8")).get("published_version", "")).strip()
    elif MCP_SERVER_JSON_PATH.exists():
        version = str(json.loads(MCP_SERVER_JSON_PATH.read_text(encoding="utf-8")).get("version", "")).strip()
    if not version:
        return None, 0
    changed = 0
    for path in MCP_REGISTRY_VERSION_FILES:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        new_text = MCP_REGISTRY_REF_RE.sub(lambda m: m.group(1) + version, text)
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed += 1
    return version, changed


# --------------------------------------------------------------------------
# 사이트 규모(가이드·제품 수·기준일) 자동 동기화
#   llms.txt·llms-full.txt·about.html·index.html·media-kit.html·feeds/index.html 의
#   하드코딩된 가이드/제품 수와 기준일을 실제 카탈로그(한국어 + 영문 /en/) 기준으로 맞춥니다.
# --------------------------------------------------------------------------
EN_MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
# 영문 카테고리(/en/) — about.html·media-kit.html 카테고리 표에 없으면 행을 추가합니다.
EN_CATEGORY_ROWS = {
    "AI & SaaS Tools": (
        "영문 AI·SaaS 툴 비교·요금제 해설 — 각 사 공식 요금제 페이지 기준(USD)",
        "English-language AI & SaaS tool comparisons and pricing breakdowns (USD)",
    ),
    "Travel & Tickets": (
        "영문 여행 투어·티켓·eSIM 비교 — 4사 표시 최저가(USD)",
        "English-language tours, tickets and eSIM comparisons (USD)",
    ),
}


def _iso_to_ko_date(iso):
    y, m, d = iso[:10].split("-")
    return f"{int(y)}년 {int(m)}월 {int(d)}일"


def _iso_to_en_date(iso):
    y, m, d = iso[:10].split("-")
    return f"{EN_MONTHS[int(m) - 1]} {int(d)}, {y}"


def catalog_stats(catalog):
    """카탈로그에서 사이트에 표기할 규모 수치를 계산합니다(한국어 ko · 영문 en 분리)."""
    items = catalog.get("items", [])
    cat_guides, cat_products = {}, {}
    ko_guides = en_guides = ko_products = en_products = 0
    latest = ""
    for it in items:
        loc = "en" if it.get("locale") == "en" else "ko"
        pc = int(it.get("product_count", len(it.get("products") or [])) or 0)
        if loc == "en":
            en_guides += 1
            en_products += pc
        else:
            ko_guides += 1
            ko_products += pc
        name = it.get("category") or "기타"
        cat_guides[name] = cat_guides.get(name, 0) + 1
        cat_products[name] = cat_products.get(name, 0) + pc
        u = str(it.get("updated_at") or "")
        if u > latest:
            latest = u
    latest_iso = (latest or catalog.get("updated_at", ""))[:10]
    catalog_iso = str(catalog.get("updated_at", ""))[:10]
    categories = [c.get("name") or c.get("id") for c in catalog.get("categories", [])]
    for name in cat_guides:
        if name not in categories:
            categories.append(name)
    return {
        "total_guides": len(items),
        "total_products": ko_products + en_products,
        "ko_guides": ko_guides,
        "en_guides": en_guides,
        "ko_products": ko_products,
        "en_products": en_products,
        "excluded_expired_count": len(catalog.get("excluded_expired") or []),
        "total_html_pages": len(items) + len(catalog.get("excluded_expired") or []),
        "cat_guides": cat_guides,
        "cat_products": cat_products,
        "categories": categories,
        "category_count": len(catalog.get("categories", [])) or len(categories),
        "latest_iso": latest_iso,
        "latest_date_ko": _iso_to_ko_date(latest_iso),
        "latest_date_en": _iso_to_en_date(latest_iso),
        "catalog_iso": catalog_iso,
    }


def _write_if_changed(path, text, orig):
    if text != orig:
        path.write_text(text, encoding="utf-8")
        return True
    return False


def _insert_en_category_rows(text, st, desc_index, anchor_re, indent_re):
    """영문 카테고리 행이 없는 표에만 `anchor_re`가 가리키는 행 다음에 한꺼번에 추가합니다."""
    m = re.search(anchor_re, text)
    if not m:
        return text
    indent = (re.match(indent_re, m.group(0)) or re.match(r"[ \t]*", "")).group(0)
    rows = []
    for name, descs in EN_CATEGORY_ROWS.items():
        count = st["cat_guides"].get(name, 0)
        esc = html_lib.escape(name)
        if count <= 0 or f"<td>{esc}" in text:
            continue
        rows.append(
            f"{indent}<tr><td>{esc} (영문)</td><td>{count}</td>"
            f"<td>{html_lib.escape(descs[desc_index])}</td></tr>\n"
        )
    if not rows:
        return text
    return text[: m.end()] + "".join(rows) + text[m.end():]


def _sync_stats_llms(st):
    if not LLMS_PATH.exists():
        return False
    text = LLMS_PATH.read_text(encoding="utf-8")
    orig = text
    breakdown = " · ".join(f"{n} {st['cat_guides'].get(n, 0)}" for n in st["categories"])
    excluded_count = st.get("excluded_expired_count", 0)
    excluded_note = (
        f" · 시즌 종료 제외 {excluded_count}건 별도(HTML 열람 가능)" if excluded_count else ""
    )
    text = re.sub(
        r"^- 최근 갱신: .*$",
        lambda m: (
            f"- 최근 갱신: {st['latest_date_ko']} — 비교 가이드 {st['total_guides']}개"
            f"(한국어 {st['ko_guides']} · 영문 {st['en_guides']}) · 제품·옵션 {st['total_products']}건 "
            f"({breakdown}; 활성 피드 기준{excluded_note})"
        ),
        text, count=1, flags=re.M,
    )
    text = re.sub(
        r"^(- 전체 비교 카탈로그\(JSON\): https://a2alabs\.dev/feeds/catalog\.json — )\d+개 페이지 · \d+개 제품·옵션",
        lambda m: f"{m.group(1)}{st['total_guides']}개 페이지 · {st['total_products']}개 제품·옵션",
        text, count=1, flags=re.M,
    )
    for hub in CATEGORY_HUBS:
        name = hub["category"]
        text = re.sub(
            rf"^(- {re.escape(name)}: https://a2alabs\.dev/category/{re.escape(hub['slug'])}\.html — 가이드 )\d+(개·제품 )\d+(건)",
            lambda m, n=name: f"{m.group(1)}{st['cat_guides'].get(n, 0)}{m.group(2)}{st['cat_products'].get(n, 0)}{m.group(3)}",
            text, flags=re.M,
        )
    text = re.sub(
        r"^## 카테고리별 비교 가이드 \(.*\)$",
        lambda m: (
            f"## 카테고리별 비교 가이드 (한국어 {st['ko_guides']}개 · 영문 {st['en_guides']}개"
            + (f" · 시즌 종료 제외 {excluded_count}건 별도" if excluded_count else "")
            + ")"
        ),
        text, count=1, flags=re.M,
    )
    for hub in CATEGORY_HUBS:
        name = hub["category"]
        text = re.sub(
            rf"^### {re.escape(name)} \(\d+개\)$",
            lambda m, n=name: f"### {n} ({st['cat_guides'].get(n, 0)}개)",
            text, count=1, flags=re.M,
        )
    return _write_if_changed(LLMS_PATH, text, orig)


def _sync_stats_llms_full(st):
    path = ROOT / "llms-full.txt"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    orig = text
    text = re.sub(
        r"^(- 최근 갱신: )\d{4}년 \d{1,2}월 \d{1,2}일$",
        lambda m: f"{m.group(1)}{st['latest_date_ko']}", text, count=1, flags=re.M,
    )
    text = re.sub(
        r"(— 전체 비교 페이지 카탈로그 피드 \(비교 페이지 )\d+(건·제품 )\d+(건:)",
        lambda m: f"{m.group(1)}{st['total_guides']}{m.group(2)}{st['total_products']}{m.group(3)}",
        text, count=1,
    )
    breakdown = " · ".join(f"{n} {st['cat_guides'].get(n, 0)}" for n in st["categories"])
    text = re.sub(
        r"^(  - 카테고리: ).*$",
        lambda m: f"{m.group(1)}{breakdown}", text, count=1, flags=re.M,
    )
    return _write_if_changed(path, text, orig)


def _sync_stats_about(st):
    path = ROOT / "about.html"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    orig = text
    text = re.sub(
        r"— \d{4}년 \d{1,2}월 \d{1,2}일 기준 <strong>비교 가이드 \d+개(?:\(한국어 \d+ · 영문 \d+\))?, 제품·옵션 \d+건</strong>",
        lambda m: (
            f"— {st['latest_date_ko']} 기준 <strong>비교 가이드 {st['total_guides']}개"
            f"(한국어 {st['ko_guides']} · 영문 {st['en_guides']}), 제품·옵션 {st['total_products']}건</strong>"
        ),
        text, count=1,
    )
    text = re.sub(
        r"<caption>\d{4}년 \d{1,2}월 \d{1,2}일 기준 · 비교 가이드 \d+개(?:\(한국어 \d+ · 영문 \d+\))?</caption>",
        lambda m: (
            f"<caption>{st['latest_date_ko']} 기준 · 비교 가이드 {st['total_guides']}개"
            f"(한국어 {st['ko_guides']} · 영문 {st['en_guides']})</caption>"
        ),
        text, count=1,
    )
    for name in list(st["cat_guides"]):
        esc = html_lib.escape(name)
        text = re.sub(
            rf"(<tr><td>{re.escape(esc)}</td><td>)\d+(</td><td>)",
            lambda m, n=name: f"{m.group(1)}{st['cat_guides'].get(n, 0)}{m.group(2)}",
            text,
        )
    text = _insert_en_category_rows(
        text, st, 0,
        r"[ \t]*<tr><td>AI·SaaS 툴</td><td>\d+</td><td>[^\n]*</tr>\n",
        r"[ \t]*",
    )
    text = re.sub(
        r"(https://a2alabs\.dev/feeds/catalog\.json</a> — )\d+개 페이지 · \d+개 제품·옵션",
        lambda m: f"{m.group(1)}{st['total_guides']}개 페이지 · {st['total_products']}개 제품·옵션",
        text, count=1,
    )
    return _write_if_changed(path, text, orig)


def _sync_stats_index(st):
    path = ROOT / "index.html"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    orig = text
    text = re.sub(
        r"(<title>[^<]*) \d+개 비교 가이드(?=</title>)",
        lambda m: f"{m.group(1)} {st['total_guides']}개 비교 가이드", text, count=1,
    )
    clause = (
        f"생활·가전 {st['cat_guides'].get('생활·가전', 0)}개, 여행 티켓·투어 {st['cat_guides'].get('여행·티켓·투어', 0)}개, "
        f"여행 호텔·숙소 {st['cat_guides'].get('여행·호텔·숙소', 0)}개, AI·SaaS 툴 {st['cat_guides'].get('AI·SaaS 툴', 0)}개, "
        f"영문 가이드 {st['en_guides']}개 등 비교 가이드 {st['total_guides']}개·제품 {st['total_products']}건"
    )
    text = re.sub(
        r"생활·가전 \d+개, 여행 티켓·투어 \d+개, 여행 호텔·숙소 \d+개, AI·SaaS 툴 \d+개[^\n]{0,30}?비교 가이드 \d+개·제품 \d+건",
        lambda m: clause, text,
    )
    text = re.sub(
        r"\d{4}년 \d{1,2}월 \d{1,2}일 기준 생활·가전",
        lambda m: f"{st['latest_date_ko']} 기준 생활·가전", text,
    )
    text = re.sub(
        r"(— )\d+개 비교 가이드·\d+제품",
        lambda m: f"{m.group(1)}{st['total_guides']}개 비교 가이드·{st['total_products']}제품", text, count=1,
    )
    text = re.sub(
        r"(AI·SaaS 툴 )\d+개 비교 가이드\(제품 \d+건\)를",
        lambda m: f"{m.group(1)}{st['total_guides']}개 비교 가이드(제품 {st['total_products']}건)를", text,
    )
    text = re.sub(
        r"비교합니다\. \d{4}년 \d{1,2}월 \d{1,2}일 기준\.",
        lambda m: f"비교합니다. {st['latest_date_ko']} 기준.", text, count=1,
    )
    text = re.sub(
        r'(<li class="hot">최종 갱신 )\d{4}년 \d{1,2}월 \d{1,2}일(</li>)',
        lambda m: f"{m.group(1)}{st['latest_date_ko']}{m.group(2)}", text, count=1,
    )
    # (2027-01-01) index.html 히어로 칩의 비교 가이드·제품 수 줄은 mcpservers.org 문서 섹션이
    # 긁어가는 값이라 고정 숫자 대신 상시 문구(「…개 이상 — 최신 수치는 llms.txt」)로 바꿨다.
    # 이 줄은 빌드마다 숫자를 치환하지 않고 그대로 둔다(실시간 정확한 숫자는 llms.txt·about.html·feeds/* 에서 유지).
    text = re.sub(
        r"\d{4}-\d{2}-\d{2} 기준 \d+개 페이지 · 제품 \d+건",
        lambda m: f"{st['latest_iso']} 기준 {st['total_guides']}개 페이지 · 제품 {st['total_products']}건", text,
    )
    text = re.sub(
        r"(/feeds/catalog\.json</a> · )\d+개 페이지",
        lambda m: f"{m.group(1)}{st['total_guides']}개 페이지", text, count=1,
    )
    inline = ", ".join(f"{n} {st['cat_guides'].get(n, 0)}" for n in st["categories"])
    text = re.sub(
        r"공개된 모든 비교 페이지\([^)]*\)를",
        lambda m: f"공개된 모든 비교 페이지({inline})를", text, count=1,
    )
    text = re.sub(
        r'("dateModified": ")\d{4}-\d{2}-\d{2}(")',
        lambda m: f"{m.group(1)}{st['latest_iso']}{m.group(2)}", text, count=1,
    )
    # 카테고리 허브 카드 숫자(가이드 수 · 제품 수) — catalog.json 기준으로 배포마다 자동 동기화
    # (2026-12-31: 홈 카드가 옛 고정값 43/171·29/116·30/120·9/33 으로 남아 상단·llms.txt 와 어긋난 것을 수정)
    for hub in CATEGORY_HUBS:
        cat_name, hub_slug = hub["category"], hub["slug"]
        gc = st["cat_guides"].get(cat_name, 0)
        pc = st["cat_products"].get(cat_name, 0)
        text = re.sub(
            rf'(<li><a href="category/{re.escape(hub_slug)}\.html"><strong>[^<]+</strong><span>가이드 )\d+(개 · 제품 )\d+(건)',
            lambda m, gc=gc, pc=pc: f"{m.group(1)}{gc}{m.group(2)}{pc}{m.group(3)}",
            text,
        )
    return _write_if_changed(path, text, orig)


def _sync_stats_media_kit(st):
    path = ROOT / "media-kit.html"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    orig = text
    text = re.sub(
        r"실제 규모\(\d{4}년 \d{1,2}월 \d{1,2}일 기준 비교 가이드 \d+개·제품 \d+건\)",
        lambda m: (
            f"실제 규모({st['latest_date_ko']} 기준 비교 가이드 {st['total_guides']}개·제품 {st['total_products']}건)"
        ),
        text,
    )
    text = re.sub(
        r'(<li class="hot">)\d{4}년 \d{1,2}월 \d{1,2}일( 기준</li>)',
        lambda m: f"{m.group(1)}{st['latest_date_ko']}{m.group(2)}", text, count=1,
    )
    text = re.sub(
        r"<li>비교 가이드 \d+개 · 제품 \d+건</li>",
        lambda m: f"<li>비교 가이드 {st['total_guides']}개 · 제품 {st['total_products']}건</li>", text, count=1,
    )
    text = re.sub(
        r"<tr><th>규모 \(\d{4}-\d{2}-\d{2} 기준\)</th><td>[^<]*</td></tr>",
        lambda m: (
            f"<tr><th>규모 ({st['latest_iso']} 기준)</th><td>비교 가이드 {st['total_guides']}개"
            f"(한국어 {st['ko_guides']} · 영문 {st['en_guides']}) · 제품·옵션 {st['total_products']}건 · "
            f"카테고리 {st['category_count']}개</td></tr>"
        ),
        text, count=1,
    )
    text = re.sub(
        r"\d{4}년 \d{1,2}월 \d{1,2}일 기준 (생활·가전, 여행 티켓·투어,\s*여행 호텔·숙소, AI·SaaS 툴(?:을|, 영문 가이드를) <strong>)\d+(개 가이드·)\d+(개 제품·옵션</strong>으로)",
        lambda m: (
            f"{st['latest_date_ko']} 기준 {m.group(1).replace('AI·SaaS 툴을', 'AI·SaaS 툴, 영문 가이드를')}"
            f"{st['total_guides']}{m.group(2)}{st['total_products']}{m.group(3)}"
        ),
        text, count=1,
    )
    text = re.sub(
        r"As of [A-Z][a-z]+ \d{1,2}, \d{4}, it publishes <strong>\d+ comparison guides(?: \(\d+ Korean, \d+ English\))? covering \d+ products and options</strong>",
        lambda m: (
            f"As of {st['latest_date_en']}, it publishes <strong>{st['total_guides']} comparison guides "
            f"({st['ko_guides']} Korean, {st['en_guides']} English) covering {st['total_products']} products and options</strong>"
        ),
        text, count=1,
    )
    text = text.replace(
        "is a Korean-language comparison guide operated by <strong>A2A Labs</strong>",
        "is a Korean- and English-language comparison guide operated by <strong>A2A Labs</strong>",
        1,
    )
    text = re.sub(
        r'(<h2 id="scale-title">사이트 규모 \()\d{4}년 \d{1,2}월 \d{1,2}일( 기준\)</h2>)',
        lambda m: f"{m.group(1)}{st['latest_date_ko']}{m.group(2)}", text, count=1,
    )
    for name in list(st["cat_guides"]):
        esc = html_lib.escape(name)
        text = re.sub(
            rf"(<tr><td>{re.escape(esc)}</td><td>)\d+(</td><td>)",
            lambda m, n=name: f"{m.group(1)}{st['cat_guides'].get(n, 0)}{m.group(2)}",
            text,
        )
    text = _insert_en_category_rows(
        text, st, 1,
        r"[ \t]*<tr><td>AI·SaaS 툴</td><td>\d+</td><td>[^\n]*</tr>\n",
        r"[ \t]*",
    )
    text = re.sub(
        r"<tr><th>합계</th><th>\d+</th><td>[^<]*</td></tr>",
        lambda m: (
            f"<tr><th>합계</th><th>{st['total_guides']}</th><td>제품·옵션 {st['total_products']}건 "
            f"(한국어 {st['ko_guides']}개·{st['ko_products']}건 · 영문 {st['en_guides']}개·{st['en_products']}건)</td></tr>"
        ),
        text, count=1,
    )
    total_html = st["total_guides"] + st.get("excluded_expired_count", 0)
    text = re.sub(
        r"<li>공개된 HTML 비교 페이지 \d+개(?: 중 활성 \d+개)? 모두",
        lambda m: f"<li>공개된 HTML 비교 페이지 {total_html}개 중 활성 {st['total_guides']}개 모두",
        text, count=1,
    )
    text = re.sub(
        r"(feeds/catalog\.json</a> — )\d+개 페이지 · \d+개 제품·옵션의",
        lambda m: f"{m.group(1)}{st['total_guides']}개 페이지 · {st['total_products']}개 제품·옵션의", text, count=1,
    )
    return _write_if_changed(path, text, orig)


def _sync_stats_feeds_index(st):
    path = ROOT / "feeds" / "index.html"
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    orig = text
    text = re.sub(
        r"비교 페이지 \d+건과 제품 \d+건의",
        lambda m: f"비교 페이지 {st['total_guides']}건과 제품 {st['total_products']}건의", text, count=1,
    )
    text = re.sub(
        r'<li class="hot">갱신 \d{4}년 \d{1,2}월 \d{1,2}일</li>',
        lambda m: f'<li class="hot">갱신 {st["latest_date_ko"]}</li>', text, count=1,
    )
    text = re.sub(
        r'<span class="tag tag--plain">\d{4}-\d{2}-\d{2} 기준 \d+개 페이지 · 제품 \d+건</span>',
        lambda m: (
            f'<span class="tag tag--plain">{st["latest_iso"]} 기준 {st["total_guides"]}개 페이지 · 제품 {st["total_products"]}건</span>'
        ),
        text, count=1,
    )
    text = re.sub(
        r"<li>갱신 \d{4}-\d{2}-\d{2} \(KST\)</li>",
        lambda m: f"<li>갱신 {st['catalog_iso']} (KST)</li>", text, count=1,
    )
    text = re.sub(
        r"<li>items \d+개 페이지 · products \d+건</li>",
        lambda m: f"<li>items {st['total_guides']}개 페이지 · products {st['total_products']}건</li>", text, count=1,
    )
    inline = ", ".join(f"{n}({st['cat_guides'].get(n, 0)})" for n in st["categories"])
    text = re.sub(
        r"생활·가전\(\d+\), 여행·티켓·투어\(\d+\), 여행·호텔·숙소\(\d+\), AI·SaaS 툴\(\d+\)(?:, AI & SaaS Tools\(\d+\))?(?:, Travel & Tickets\(\d+\))?",
        lambda m: inline, text, count=1,
    )
    text = re.sub(
        r"비교 페이지 \d+건·제품 \d+건",
        lambda m: f"비교 페이지 {st['total_guides']}건·제품 {st['total_products']}건", text,
    )
    text = re.sub(
        r'("dateModified": ")\d{4}-\d{2}-\d{2}(")',
        lambda m: f"{m.group(1)}{st['catalog_iso']}{m.group(2)}", text, count=1,
    )
    return _write_if_changed(path, text, orig)


def sync_site_stats(catalog):
    """가이드·제품 수와 기준일을 실제 카탈로그 기준으로 모든 안내 페이지에 맞춥니다.

    반환값: 변경된 파일의 상대 경로 목록.
    """
    st = catalog_stats(catalog)
    changed = []
    for rel, fn in (
        ("llms.txt", _sync_stats_llms),
        ("llms-full.txt", _sync_stats_llms_full),
        ("about.html", _sync_stats_about),
        ("index.html", _sync_stats_index),
        ("media-kit.html", _sync_stats_media_kit),
        ("feeds/index.html", _sync_stats_feeds_index),
    ):
        if fn(st):
            changed.append(rel)
    return changed, st


# --------------------------------------------------------------------------
# llms.txt — `## English Guides` 섹션 자동 동기화
# --------------------------------------------------------------------------

def build_english_guides_section(catalog):
    """llms.txt 에 들어갈 `## English Guides` 섹션 본문(영문 가이드가 없으면 빈 문자열)."""
    en_items = [i for i in catalog["items"] if i.get("locale") == "en"]
    if not en_items:
        return ""
    lines = [EN_GUIDES_HEADING]
    lines.append(
        f"- {SITE_URL}en/ — A2A Labs Comparison Guide (English home, USD): "
        f"{len(en_items)} English guides"
    )
    for it in en_items:
        d = it["updated_at"][:10]
        lines.append(
            f"- {it['url']} — {it['title']} (checked {d} · {it.get('currency', 'USD')} · "
            f"{it['product_count']} options)"
        )
    lines.append(
        "- English guides use English price basis and sources with USD prices; each page states its own "
        "checked date (KST). In /feeds/catalog.json they carry locale \"en\" and currency \"USD\"."
    )
    return "\n".join(lines)


def sync_llms(catalog):
    """llms.txt 의 `## English Guides` 섹션을 자동 생성/갱신합니다(없으면 삽입)."""
    if not LLMS_PATH.exists():
        return False
    section = build_english_guides_section(catalog)
    if not section:
        return False
    text = LLMS_PATH.read_text(encoding="utf-8")
    block = section + "\n\n"
    pattern = re.compile(r"^## English Guides[^\n]*\n.*?(?=^## |\Z)", re.S | re.M)
    m = pattern.search(text)
    if m:
        new_text = text[: m.start()] + block + text[m.end():]
    else:
        anchor = text.find("## 인용 시 참고")
        if anchor != -1:
            new_text = text[:anchor] + block + text[anchor:]
        else:
            new_text = text.rstrip("\n") + "\n\n" + block
    if new_text != text:
        LLMS_PATH.write_text(new_text, encoding="utf-8")
        return True
    return False


# --------------------------------------------------------------------------
# 영문 홈 (/en/index.html) — catalog 의 영문 가이드로부터 자동 생성
# --------------------------------------------------------------------------

EN_INDEX_CSS = """
    :root {
      --bg: #f6f3ed;
      --surface: #ffffff;
      --surface-2: #fbf9f5;
      --ink: #1d1c18;
      --ink-2: #44413a;
      --muted: #6f6a60;
      --line: #e4ddd1;
      --accent: #c2410c;
      --accent-dark: #9a3310;
      --radius: 16px;
      --radius-sm: 12px;
      --shadow: 0 1px 2px rgba(29, 28, 24, .04), 0 10px 30px rgba(29, 28, 24, .06);
      --max: 960px;
    }
    *, *::before, *::after { box-sizing: border-box; }
    html { scroll-behavior: smooth; -webkit-text-size-adjust: 100%; }
    body {
      margin: 0; background: var(--bg); color: var(--ink);
      font-family: "Pretendard Variable", Pretendard, -apple-system, BlinkMacSystemFont,
        "Segoe UI", Roboto, "Noto Sans", system-ui, sans-serif;
      font-size: 16px; line-height: 1.72; overflow-wrap: anywhere;
      -webkit-font-smoothing: antialiased;
    }
    a { color: var(--accent-dark); }
    a:hover { color: var(--accent); }
    :focus-visible { outline: 3px solid rgba(194, 65, 12, .45); outline-offset: 2px; border-radius: 6px; }
    .skip-link { position: absolute; left: -9999px; top: 0; z-index: 100; padding: 10px 16px;
      background: var(--ink); color: #fff; font-weight: 700; text-decoration: none; border-radius: 0 0 10px 0; }
    .skip-link:focus { left: 0; }
    .site-header { border-bottom: 1px solid var(--line); background: rgba(246, 243, 237, .92);
      -webkit-backdrop-filter: saturate(1.4) blur(12px); backdrop-filter: saturate(1.4) blur(12px); position: sticky; top: 0; z-index: 20; }
    .site-header .wrap { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-top: 10px; padding-bottom: 10px; }
    .brand { display: inline-flex; align-items: center; gap: 8px; font-weight: 800; letter-spacing: -.02em; color: var(--ink); text-decoration: none; font-size: .98rem; }
    .brand-mark { display: inline-grid; place-items: center; width: 28px; height: 28px; border-radius: 9px; background: var(--accent); color: #fff; font-size: .82rem; font-weight: 800; }
    .site-header nav { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 2px; }
    .site-header nav a { font-size: .86rem; font-weight: 700; color: var(--ink-2); text-decoration: none; padding: 6px 10px; border-radius: 999px; }
    .site-header nav a:hover { background: var(--surface); color: var(--accent-dark); }
    .wrap { max-width: var(--max); margin: 0 auto; padding-left: 20px; padding-right: 20px; }
    .crumbs { padding-top: 18px; font-size: .86rem; color: var(--muted); }
    .hero { padding: 22px 0 8px; }
    .chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 18px; padding: 0; list-style: none; }
    .chips li { padding: 4px 11px; border-radius: 999px; background: var(--surface); border: 1px solid var(--line); color: var(--ink-2); font-size: .8rem; font-weight: 700; }
    .chips li.hot { background: var(--accent); border-color: var(--accent); color: #fff; }
    h1 { margin: 0 0 14px; font-size: clamp(1.8rem, 4.8vw, 2.6rem); line-height: 1.28; letter-spacing: -.035em; font-weight: 800; text-wrap: balance; }
    .lede { margin: 0; max-width: 760px; color: var(--ink-2); font-size: 1.02rem; }
    .section { padding: 34px 0 6px; }
    .section-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 12px; }
    h2 { margin: 0; font-size: clamp(1.24rem, 2.8vw, 1.5rem); letter-spacing: -.025em; line-height: 1.35; }
    .section-lead { margin: 4px 0 14px; color: var(--muted); font-size: .94rem; }
    .guide-list { display: grid; gap: 12px; margin: 0; padding: 0; list-style: none; }
    .guide-item { display: flex; gap: 14px; padding: 18px 20px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); box-shadow: var(--shadow); }
    .guide-num { flex: 0 0 auto; display: inline-flex; align-items: center; justify-content: center; width: 34px; height: 34px; border-radius: 10px; background: var(--ink); color: #fff; font-size: .78rem; font-weight: 800; letter-spacing: .03em; font-variant-numeric: tabular-nums; }
    .guide-body { min-width: 0; }
    .guide-body h3 { margin: 2px 0 4px; font-size: 1.08rem; line-height: 1.45; letter-spacing: -.02em; }
    .guide-body h3 a { color: var(--ink); text-decoration: none; }
    .guide-body h3 a:hover { color: var(--accent-dark); text-decoration: underline; }
    .guide-summary { margin: 0; color: var(--ink-2); font-size: .93rem; line-height: 1.62; }
    .guide-meta { margin: 6px 0 0; color: var(--muted); font-size: .8rem; }
    .hub-links { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 0; padding: 0; list-style: none; }
    .hub-links a { display: flex; flex-direction: column; gap: 4px; height: 100%; padding: 14px 16px; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; text-decoration: none; color: var(--ink); }
    .hub-links a:hover { border-color: var(--accent); }
    .hub-links strong { font-size: 1rem; letter-spacing: -.01em; }
    .hub-links span { color: var(--muted); font-size: .84rem; line-height: 1.55; }
    .site-footer { margin-top: 46px; padding: 26px 0 34px; border-top: 1px solid var(--line); background: var(--surface-2); color: var(--muted); font-size: .86rem; }
    .site-footer p { margin: 0 0 8px; }
    .site-footer a { color: var(--ink-2); }
    .disclosure { margin-bottom: 12px; padding: 12px 14px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-sm); }
    .disclosure strong { display: block; font-size: .82rem; color: var(--ink); }
    .disclosure p { margin: 4px 0 0; }
    @media (max-width: 760px) {
      .hub-links { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .site-header nav { display: none; }
      .guide-item { padding: 16px; gap: 12px; }
    }
    @media (max-width: 480px) { .hub-links { grid-template-columns: 1fr; } }
    @media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } * { transition: none !important; } }
"""

EN_DISCLOSURE_TEXT = (
    "Disclosure: Some links on this page are affiliate links. If you purchase through them, "
    "A2A Labs Comparison Guide may earn a commission at no extra cost to you."
)


def render_en_index(catalog):
    """영문 홈 /en/index.html — 영문 가이드 카드 · 신뢰 링크 4종 · 한국어 전환 · Travelpayouts Drive."""
    esc = html_lib.escape
    en_items = sorted(
        (i for i in catalog["items"] if i.get("locale") == "en"),
        key=lambda i: i["updated_at"], reverse=True,
    )
    en_url = f"{SITE_URL}en/"
    lastmod = max((i["updated_at"][:10] for i in en_items), default="2026-12-26")
    title = "A2A Labs Comparison Guide — English comparison guides in USD"
    description = (
        "English comparison guides from A2A Labs: travel eSIMs, tours and attraction tickets, and AI software "
        "tools compared in USD — prices, what is included, cancellation terms and the date each number was checked."
    )

    website_ld = {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "@id": f"{en_url}#website",
        "name": "A2A Labs Comparison Guide",
        "url": en_url,
        "inLanguage": "en",
        "publisher": {"@type": "Organization", "name": "A2A Labs", "url": SITE_URL.rstrip("/")},
    }
    collection_ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "@id": f"{en_url}#collection",
        "name": title,
        "description": description,
        "url": en_url,
        "inLanguage": "en",
        "dateModified": lastmod,
        "isPartOf": {"@id": f"{en_url}#website"},
        "publisher": {"@type": "Organization", "name": "A2A Labs", "url": SITE_URL.rstrip("/")},
        "mainEntity": {
            "@type": "ItemList",
            "name": "English comparison guides",
            "numberOfItems": len(en_items),
            "itemListElement": [
                {"@type": "ListItem", "position": pos, "url": it["url"], "name": it["title"]}
                for pos, it in enumerate(en_items, 1)
            ],
        },
    }

    cards = []
    for idx, it in enumerate(en_items, 1):
        d = it["updated_at"][:10]
        spec = EN_PAGES.get(it["id"], {})
        blurb = spec.get("blurb") or short_summary(it["summary"], 180)
        href = it["url"].rsplit("/", 1)[-1]
        cards.append(
            '        <li class="guide-item">\n'
            f'          <span class="guide-num" aria-hidden="true">{idx:02d}</span>\n'
            '          <div class="guide-body">\n'
            f'            <h3><a href="{esc(href)}">{esc(it["title"])}</a></h3>\n'
            f'            <p class="guide-summary">{esc(blurb)}</p>\n'
            f'            <p class="guide-meta">Checked <time datetime="{d}">{d}</time> · {esc(it.get("currency", "USD"))} · {it["product_count"]} options</p>\n'
            '          </div>\n'
            '        </li>'
        )

    lastmod_label = f"{lastmod[:4]}-{lastmod[5:7]}-{lastmod[8:10]}"
    json_opts = {"ensure_ascii": False, "indent": 2}
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
{EN_DRIVE_SCRIPT}
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(description)}">
  <link rel="canonical" href="{en_url}">
  <link rel="alternate" hreflang="ko" href="https://a2alabs.dev/">
  <link rel="alternate" hreflang="en" href="{en_url}">
  <link rel="alternate" hreflang="x-default" href="https://a2alabs.dev/">
  <meta name="robots" content="index, follow, max-snippet:-1, max-image-preview:large">
  <meta name="theme-color" content="#f6f3ed">
  <meta property="og:type" content="website">
  <meta property="og:locale" content="en_US">
  <meta property="og:site_name" content="A2A Labs Comparison Guide">
  <meta property="og:title" content="{esc(title)}">
  <meta property="og:description" content="{esc(description)}">
  <meta property="og:url" content="{en_url}">
  <meta property="og:image" content="https://a2alabs.dev/assets/a2a-labs-logo.png">
  <meta name="twitter:card" content="summary">

  <!-- Schema.org: WebSite -->
  <script type="application/ld+json">
{json.dumps(website_ld, **json_opts)}
  </script>

  <!-- Schema.org: CollectionPage + ItemList -->
  <script type="application/ld+json">
{json.dumps(collection_ld, **json_opts)}
  </script>

  <style>{EN_INDEX_CSS}</style>
{CF_ANALYTICS_SNIPPET}{GA4_SNIPPET}</head>
<body>
  <a class="skip-link" href="#main">Skip to content</a>

  <header class="site-header">
    <div class="wrap">
      <a class="brand" href="./" aria-label="A2A Labs Comparison Guide — English home">
        <span class="brand-mark" aria-hidden="true">A</span>
        A2A Labs Comparison Guide
      </a>
      <nav aria-label="Site menu">
        <a href="#guides">Comparison guides</a>
        <a href="../about.html">About</a>
        <a href="../methodology.html">Methodology</a>
        <a href="../terms.html">Terms</a>
        <a href="../media-kit.html">Media Kit</a>
        <a href="../" lang="ko">한국어</a>
      </nav>
    </div>
  </header>

  <main id="main" class="wrap">
    <header class="hero">
      <ul class="chips" aria-label="Site facts">
        <li class="hot">Updated <time datetime="{lastmod}">{lastmod_label}</time></li>
        <li>English · USD</li>
        <li>{len(en_items)} comparison guides</li>
      </ul>
      <h1>A2A Labs Comparison Guide</h1>
      <p class="lede">English-language comparison guides for people who plan a trip or a purchase and want the numbers checked on the provider's own page: what is included, what is excluded, and what could not be confirmed. Every guide states the date it was checked (KST), uses USD prices and lists its sources.</p>
    </header>

    <section class="section" id="guides" aria-labelledby="guides-title">
      <div class="section-head">
        <h2 id="guides-title">English comparison guides ({len(en_items)})</h2>
      </div>
      <p class="section-lead">Newest checked date first. Prices and conditions follow the checked date printed on each guide.</p>
      <ul class="guide-list">
{chr(10).join(cards)}
      </ul>
    </section>

    <section class="section" id="trust" aria-labelledby="trust-title">
      <div class="section-head">
        <h2 id="trust-title">Trust &amp; transparency</h2>
      </div>
      <ul class="hub-links">
        <li><a href="../about.html"><strong>About</strong><span>Who runs A2A Labs and how the guides are funded.</span></a></li>
        <li><a href="../methodology.html"><strong>Methodology</strong><span>How prices are checked, how “Not confirmed” is handled and how corrections are made.</span></a></li>
        <li><a href="../terms.html"><strong>Terms</strong><span>Terms of use and disclaimer.</span></a></li>
        <li><a href="../media-kit.html"><strong>Media Kit</strong><span>Brand and citation information for editors and AI agents.</span></a></li>
      </ul>
      <p class="section-lead" style="margin-top:14px">Korean guides (한국어): <a href="../" lang="ko">A2A Labs 비교 가이드</a> · Machine-readable catalog: <a href="../feeds/catalog.json">/feeds/catalog.json</a> · <a href="../llms.txt">llms.txt</a> · MCP server: <a href="https://mcp.a2alabs.dev/mcp">mcp.a2alabs.dev/mcp</a></p>
    </section>
  </main>

  <footer class="site-footer">
    <div class="wrap">
      <div class="disclosure">
        <strong>Affiliate disclosure</strong>
        <p>{esc(EN_DISCLOSURE_TEXT)}</p>
      </div>
      <p>Prices, inclusions and conditions are as listed on each provider's page at the checked date printed on the guide and may change at any time. This site provides reference information from public sources, not a recommendation to buy or book.</p>
      <p>A2A Labs Comparison Guide · <a href="../about.html">About</a> · <a href="../methodology.html">Methodology</a> · <a href="../terms.html">Terms</a> · <a href="../media-kit.html">Media Kit</a> · <a href="../" lang="ko">한국어</a></p>
      <p>Machine-readable catalog: <a href="https://a2alabs.dev/feeds/catalog.json">feeds/catalog.json</a> · <a href="https://a2alabs.dev/openapi.json">openapi.json</a> · <a href="https://a2alabs.dev/llms.txt">llms.txt</a> · MCP server: <a href="https://mcp.a2alabs.dev/mcp">mcp.a2alabs.dev/mcp</a> (list_guides · search_products · get_guide)</p>
      <p>© 2026 A2A Labs Comparison Guide</p>
    </div>
  </footer>
</body>
</html>
"""
    return page


def build_en_index(catalog):
    """영문 홈(/en/index.html)을 catalog 기준으로 다시 씁니다."""
    if not any(i.get("locale") == "en" for i in catalog["items"]):
        return None
    EN_DIR.mkdir(parents=True, exist_ok=True)
    EN_INDEX_PATH.write_text(render_en_index(catalog), encoding="utf-8")
    return EN_INDEX_PATH.relative_to(ROOT).as_posix()


# --------------------------------------------------------------------------
# 경량 분할 피드 (2026-12-30, P1) — 기존 feeds/catalog.json 은 그대로 두고 추가 생성
#   feeds/index.json        : 메타 요약 + 분할 파일 목록(개수·제품 수·바이트·URL)
#   feeds/catalog-ko.json   : 한국어 가이드만 (catalog.json 과 같은 스키마)
#   feeds/catalog-en.json   : 영문 /en/ 가이드만 (catalog.json 과 같은 스키마)
#   feeds/cat-<slug>.json   : 카테고리별(예: cat-home-appliances.json, cat-travel-tickets.json, cat-hotels.json,
#                             cat-ai-tools.json, cat-ai-tools-en.json, cat-travel-tickets-en.json)
#   분할 파일은 catalog.json 과 같은 최상위 키(schema_version·site_name·site_url·updated_at·description·
#   count·locale_counts·categories·items·review_queue_top5)를 가지므로, catalog.json 을 읽던 AI 클라이언트가
#   URL 만 바꿔서 그대로 읽을 수 있습니다.
# --------------------------------------------------------------------------
FEED_DIR = OUT_PATH.parent
FEEDS_INDEX_PATH = FEED_DIR / "index.json"
CATEGORY_FEED_SLUGS = {
    "생활·가전": "home-appliances",
    "여행·티켓·투어": "travel-tickets",
    "여행·호텔·숙소": "hotels",
    "AI·SaaS 툴": "ai-tools",
    "AI & SaaS Tools": "ai-tools-en",
    "Travel & Tickets": "travel-tickets-en",
}


def _category_feed_slug(name, used):
    slug = CATEGORY_FEED_SLUGS.get(name) or re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") or "other"
    base = slug
    n = 2
    while slug in used:
        slug = f"{base}-{n}"
        n += 1
    used.add(slug)
    return slug


def _feed_subset(catalog, items, categories, description):
    locale_counts = {}
    for it in items:
        loc = it.get("locale") or "ko"
        locale_counts[loc] = locale_counts.get(loc, 0) + 1
    ids = {it.get("id") for it in items}
    return {
        "schema_version": catalog["schema_version"],
        "site_name": catalog["site_name"],
        "site_url": catalog["site_url"],
        "updated_at": catalog["updated_at"],
        "description": description,
        "count": len(items),
        "locale_counts": locale_counts,
        "categories": categories,
        "items": items,
        "review_queue_top5": [q for q in catalog.get("review_queue_top5", []) if q.get("id") in ids],
    }


def _write_feed_file(path, doc):
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


# --------------------------------------------------------------------------
# 1MB 이하 자동 분할 (2026-12-31)
#   1,000,000바이트를 넘는 피드를 feeds/parts/<stem>-part-NN.json 조각으로 나눕니다.
#   조각 스키마: schema_version·version·site_name·site_url·updated_at·part·total_parts·
#               feed·feed_file·feed_url·guides_count·count·product_count·locale_counts·
#               guides(가이드 배열 — 전체 피드 items[] 와 같은 항목 스키마)·review_queue_top5
#   원본 파일(catalog.json·catalog-ko/en.json·cat-*.json)은 하위 호환을 위해 그대로 유지합니다.
# --------------------------------------------------------------------------
PARTS_DIR = FEED_DIR / PARTS_DIR_NAME
PAGES_DIR = FEED_DIR / PAGES_DIR_NAME
PAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _page_doc(catalog, item):
    """가이드 1개만 담은 페이지별 JSON 문서(feeds/pages/{id}.json).

    카탈로그 전체의 updated_at(생성 시각)은 넣지 않고 가이드 자신의 조사 기준일(updated_at)을
    씁니다. 그래야 내용이 그대로인 가이드의 파일은 바이트 단위로 동일하게 유지되어(멱등성)
    매일 다시 만들어도 바뀐 가이드 파일만 달라집니다.
    """
    gid = item.get("id")
    title = item.get("title") or gid
    return {
        "schema_version": catalog["schema_version"],
        "version": catalog["schema_version"],
        "kind": "page",
        "site_name": catalog["site_name"],
        "site_url": catalog["site_url"],
        "id": gid,
        "locale": item.get("locale") or "ko",
        "currency": item.get("currency") or "",
        "category": item.get("category"),
        "title": title,
        "url": item.get("url"),
        "summary": item.get("summary") or "",
        "updated_at": item.get("updated_at"),
        "page_url": f"{SITE_URL}feeds/{PAGES_DIR_NAME}/{gid}.json",
        "index_url": f"{SITE_URL}feeds/index.json",
        "source_feed": f"{SITE_URL}feeds/catalog.json",
        "description": (
            f"{catalog['site_name']} — '{title}' 가이드 1개만 담은 페이지별 JSON입니다. "
            "전체 피드(feeds/catalog.json) items[] 의 해당 가이드 항목과 같은 스키마를 guide 에 담았습니다."
        ),
        "guide": item,
    }


def build_page_files(catalog):
    """활성 가이드마다 feeds/pages/{id}.json 을 쓰고 요약(count·max_bytes·total_bytes)을 돌려줍니다."""
    PAGES_DIR.mkdir(parents=True, exist_ok=True)
    written = set()
    max_bytes = 0
    total_bytes = 0
    max_id = None
    for item in catalog["items"]:
        gid = str(item.get("id") or "")
        if not PAGE_ID_RE.match(gid):
            raise SystemExit(f"feeds/pages: 파일 이름으로 쓸 수 없는 가이드 id: {gid!r}")
        text = json.dumps(_page_doc(catalog, item), ensure_ascii=False, indent=2) + "\n"
        raw = text.encode("utf-8")
        if len(raw) > PAGES_MAX_BYTES:
            raise SystemExit(
                f"feeds/pages/{gid}.json: {len(raw)}바이트 — 페이지별 JSON 상한 {PAGES_MAX_BYTES}바이트를 넘습니다"
            )
        (PAGES_DIR / f"{gid}.json").write_bytes(raw)
        written.add(f"{gid}.json")
        total_bytes += len(raw)
        if len(raw) > max_bytes:
            max_bytes = len(raw)
            max_id = gid
    # 이번 실행에서 만들지 않은 옛 페이지 파일(제외·삭제된 가이드)은 지웁니다.
    removed = 0
    for old in PAGES_DIR.glob("*.json"):
        if old.name not in written:
            old.unlink()
            removed += 1
    return {
        "count": len(written),
        "max_bytes": max_bytes,
        "max_id": max_id,
        "total_bytes": total_bytes,
        "removed": removed,
    }


def _feed_part_doc(catalog, feed_meta, part_no, total_parts, part_items):
    locale_counts = {}
    for it in part_items:
        loc = it.get("locale") or "ko"
        locale_counts[loc] = locale_counts.get(loc, 0) + 1
    ids = {it.get("id") for it in part_items}
    doc = {
        "schema_version": catalog["schema_version"],
        "version": catalog["schema_version"],
        "site_name": catalog["site_name"],
        "site_url": catalog["site_url"],
        "updated_at": catalog["updated_at"],
        "part": part_no,
        "total_parts": total_parts,
        "feed": feed_meta["id"],
        "feed_file": feed_meta["file"],
        "feed_url": feed_meta["url"],
    }
    for key in ("type", "locale", "category", "slug"):
        if feed_meta.get(key) is not None:
            doc[key] = feed_meta[key]
    doc["description"] = (
        f"{catalog['site_name']} 자동 분할 조각 — {feed_meta['file']} part {part_no}/{total_parts} "
        f"(가이드 {len(part_items)}개). 1,000,000바이트 이하로 자동 분할된 조각이며 조각 목록·바이트·"
        "가이드 수는 https://a2alabs.dev/feeds/index.json 의 parts[] 에 있습니다."
    )
    doc.update({
        "guides_count": len(part_items),
        "count": len(part_items),
        "product_count": sum(it.get("product_count", 0) for it in part_items),
        "locale_counts": locale_counts,
        "guides": part_items,
        "review_queue_top5": [q for q in catalog.get("review_queue_top5", []) if q.get("id") in ids],
    })
    return doc


def _item_blocks(items):
    """items 각각이 조각 JSON 배열 안에서 차지하는 바이트 모양을 미리 계산합니다."""
    blocks = []
    for it in items:
        s = json.dumps(it, ensure_ascii=False, indent=2)
        blocks.append(("    " + s.replace("\n", "\n    ")).encode("utf-8"))
    return blocks


def _split_feed_into_parts(catalog, feed_meta, items, written_parts):
    """1,000,000바이트를 넘는 피드를 1MB 이하 조각으로 나눠 파일로 쓰고 parts[] 메타를 돌려줍니다.

    조각 하나는 목표 PART_TARGET_BYTES(850,000) 이하로 묶고, 실제 직렬화 바이트가
    PART_MAX_BYTES(1,000,000)를 넘으면 그 조각을 반으로 나눠 다시 매깁니다(상한 보장).
    """
    stem = Path(feed_meta["file"]).stem
    blocks = _item_blocks(items)
    groups = []
    cur, cur_bytes = [], 0
    for it, blk in zip(items, blocks):
        add = len(blk) + 2  # 쉼표·줄바꿈 여유
        if cur and cur_bytes + add + PART_HEADER_RESERVE_BYTES > PART_TARGET_BYTES:
            groups.append(cur)
            cur, cur_bytes = [], 0
        cur.append(it)
        cur_bytes += add
    if cur:
        groups.append(cur)

    while True:
        total_parts = len(groups)
        docs, oversize_idx = [], None
        for i, g in enumerate(groups, 1):
            text = json.dumps(
                _feed_part_doc(catalog, feed_meta, i, total_parts, g), ensure_ascii=False, indent=2
            ) + "\n"
            size = len(text.encode("utf-8"))
            if size > PART_MAX_BYTES:
                oversize_idx = i - 1
                break
            docs.append((i, g, text, size))
        if oversize_idx is None:
            break
        g = groups[oversize_idx]
        if len(g) <= 1:
            raise SystemExit(
                f"{feed_meta['file']}: 가이드 1건({g[0].get('id')})이 {PART_MAX_BYTES}바이트를 넘어 분할할 수 없습니다"
            )
        mid = len(g) // 2
        groups[oversize_idx:oversize_idx + 1] = [g[:mid], g[mid:]]

    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    parts = []
    for i, g, text, size in docs:
        path = PARTS_DIR / f"{stem}-part-{i:02d}.json"
        path.write_text(text, encoding="utf-8")
        written_parts.add(path.name)
        parts.append({
            "part": i,
            "total_parts": total_parts,
            "file": f"{PARTS_DIR_NAME}/{path.name}",
            "url": f"{SITE_URL}feeds/{PARTS_DIR_NAME}/{path.name}",
            "bytes": size,
            "guides_count": len(g),
            "product_count": sum(it.get("product_count", 0) for it in g),
            "first_id": g[0].get("id") if g else None,
            "last_id": g[-1].get("id") if g else None,
        })
    return parts


def _attach_parts(catalog, entry, items, written_parts):
    """피드 항목에 needs_split·parts 를 붙입니다(1,000,000바이트를 넘을 때만 분할)."""
    size = entry.get("bytes") or 0
    if size > PART_SPLIT_THRESHOLD_BYTES:
        entry["needs_split"] = True
        entry["parts"] = _split_feed_into_parts(catalog, entry, items, written_parts)
    else:
        entry["needs_split"] = False
        entry["parts"] = []
    return entry


def build_split_feeds(catalog):
    """경량 분할 피드(index.json·catalog-ko/en.json·cat-<slug>.json)와 1MB 이하 조각을 생성하고 요약을 돌려줍니다."""
    FEED_DIR.mkdir(parents=True, exist_ok=True)
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    written_parts = set()
    total_products = sum(it.get("product_count", 0) for it in catalog["items"])
    files = []

    # 0) 전체 피드(catalog.json)가 1,000,000바이트를 넘으면 조각으로도 나눕니다.
    catalog_size = OUT_PATH.stat().st_size if OUT_PATH.exists() else None
    catalog_entry = {
        "id": "catalog",
        "type": "all",
        "file": "catalog.json",
        "url": f"{SITE_URL}feeds/catalog.json",
        "count": catalog["count"],
        "product_count": total_products,
        "bytes": catalog_size,
    }
    _attach_parts(catalog, catalog_entry, catalog["items"], written_parts)

    # 1) 언어별 분할
    locale_entries = {}
    for loc, label in (("ko", "한국어"), ("en", "영문")):
        items = [it for it in catalog["items"] if (it.get("locale") or "ko") == loc]
        cats = [dict(c) for c in catalog["categories"] if (c.get("locale") or "ko") == loc]
        doc = _feed_subset(
            catalog, items, cats,
            f"{catalog['site_name']} {label} 가이드 분할 피드 — {len(items)}개 페이지. "
            "전체 피드 feeds/catalog.json 과 같은 스키마이며 이 언어(locale)의 가이드만 담았습니다.",
        )
        path = FEED_DIR / f"catalog-{loc}.json"
        size = _write_feed_file(path, doc)
        entry = {
            "id": f"catalog-{loc}",
            "type": "locale",
            "locale": loc,
            "file": path.name,
            "url": f"{SITE_URL}feeds/{path.name}",
            "count": len(items),
            "product_count": sum(it.get("product_count", 0) for it in items),
            "bytes": size,
        }
        _attach_parts(catalog, entry, items, written_parts)
        locale_entries[loc] = entry
        files.append(entry)

    # 2) 카테고리별 분할
    used_slugs = set()
    cat_entries = []
    for cat in catalog["categories"]:
        name = cat["name"]
        items = [it for it in catalog["items"] if it.get("category") == name]
        if not items:
            continue
        slug = _category_feed_slug(name, used_slugs)
        doc = _feed_subset(
            catalog, items, [dict(cat)],
            f"{catalog['site_name']} 카테고리 '{name}' 분할 피드 — {len(items)}개 페이지. "
            "전체 피드 feeds/catalog.json 과 같은 스키마이며 이 카테고리의 가이드만 담았습니다.",
        )
        path = FEED_DIR / f"cat-{slug}.json"
        size = _write_feed_file(path, doc)
        entry = {
            "id": f"cat-{slug}",
            "type": "category",
            "category": name,
            "slug": slug,
            "locale": cat.get("locale") or "ko",
            "file": path.name,
            "url": f"{SITE_URL}feeds/{path.name}",
            "count": len(items),
            "product_count": sum(it.get("product_count", 0) for it in items),
            "bytes": size,
        }
        _attach_parts(catalog, entry, items, written_parts)
        cat_entries.append(entry)
        files.append(entry)

    # 이번 실행에서 만들지 않은 옛 조각 파일은 지웁니다(피드가 작아져 조각 수가 줄어든 경우).
    for old in PARTS_DIR.glob("*.json"):
        if old.name not in written_parts:
            old.unlink()

    # 2.5) 페이지별 JSON — 활성 가이드 1개씩 feeds/pages/{id}.json
    pages_summary = build_page_files(catalog)
    pages_policy = {
        "dir": f"{PAGES_DIR_NAME}/",
        "url_pattern": f"{SITE_URL}feeds/{PAGES_DIR_NAME}/{{id}}.json",
        "naming": f"feeds/{PAGES_DIR_NAME}/{{id}}.json ({{id}} = feeds/catalog.json items[].id — 영문 가이드는 en- 접두어 포함)",
        "max_bytes": PAGES_MAX_BYTES,
        "keys": [
            "schema_version", "version", "kind", "site_name", "site_url", "id", "locale",
            "currency", "category", "title", "url", "summary", "updated_at", "page_url",
            "index_url", "source_feed", "description", "guide",
        ],
        "how_to": (
            "가이드 하나만 필요하면 전체 피드 대신 https://a2alabs.dev/feeds/pages/{id}.json 을 받으세요. "
            "{id}는 feeds/catalog.json items[].id(또는 list_guides 의 id)와 같고 영문 가이드는 en- 접두어가 붙습니다. "
            "문서의 guide 는 전체 피드 items[] 의 해당 항목과 같은 스키마(제품·가격·offers·신선도 필드)이며, "
            "문서의 updated_at 은 그 가이드의 조사 기준일입니다. 파일마다 1,000,000바이트 이하이고 "
            "시즌 종료(excluded_expired) 가이드는 생성하지 않습니다."
        ),
    }

    # 3) 분할 피드 안내(index.json)
    all_parts = (catalog_entry.get("parts") or []) + [p for e in files for p in (e.get("parts") or [])]
    excluded_expired = catalog.get("excluded_expired") or []
    index_doc = {
        "schema_version": catalog["schema_version"],
        "site_name": catalog["site_name"],
        "site_url": catalog["site_url"],
        "updated_at": catalog["updated_at"],
        "description": (
            f"{catalog['site_name']} 분할 피드 안내입니다. 활성 카탈로그(feeds/catalog.json, "
            f"{catalog['count']}개 페이지·{total_products}개 제품)가 커져서, 같은 스키마를 유지한 채 "
            "언어별(catalog-ko.json·catalog-en.json)과 카테고리별(cat-<slug>.json)로 나눈 경량 피드를 함께 제공합니다. "
            f"1,000,000바이트(약 1MB)를 넘는 피드는 feeds/parts/<피드>-part-NN.json 조각(각 ≤ 1,000,000바이트)으로 "
            "자동 분할되며, 각 피드의 parts[] 에 조각 경로·바이트 크기·가이드 수를 기록했습니다. "
            "원본 전체 피드는 하위 호환을 위해 그대로 유지됩니다."
            + (
                f" 시즌 종료 안내 배너가 붙어 활성 피드에서 제외한 페이지 {len(excluded_expired)}건은 excluded_expired 에 기록했습니다."
                if excluded_expired
                else ""
            )
        ),
        "count": catalog["count"],
        "product_count": total_products,
        "locale_counts": catalog.get("locale_counts", {}),
        "categories": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "locale": c.get("locale") or "ko",
                "count": c.get("count"),
                "description": c.get("description") or "",
            }
            for c in catalog["categories"]
        ],
        "feeds": {
            "catalog": catalog_entry,
            "by_locale": {e["locale"]: e["file"] for e in locale_entries.values()},
            "by_category": {e["category"]: e["file"] for e in cat_entries},
            "by_category_slug": {e["slug"]: e["file"] for e in cat_entries},
        },
        "files": files,
        "parts_policy": {
            "max_bytes": PART_MAX_BYTES,
            "split_threshold_bytes": PART_SPLIT_THRESHOLD_BYTES,
            "target_bytes": PART_TARGET_BYTES,
            "parts_dir": f"{PARTS_DIR_NAME}/",
            "naming": "feeds/parts/<feed-stem>-part-NN.json (NN = 01..total_parts)",
            "part_keys": [
                "schema_version", "version", "site_name", "site_url", "updated_at",
                "part", "total_parts", "feed", "feed_file", "feed_url", "guides_count",
                "count", "product_count", "locale_counts", "guides", "review_queue_top5",
            ],
            "how_to": (
                "1,000,000바이트를 넘는 피드는 1MB 이하 조각으로 자동 분할됩니다. "
                "feeds.catalog.parts[] 또는 files[].parts[] 에서 조각 파일 경로·바이트 크기·가이드 수를 확인하고 "
                "part 1..total_parts 순서로 이어 읽으세요. parts 가 빈 배열이면 원본 파일이 이미 1,000,000바이트 이하입니다. "
                "조각의 guides[] 는 전체 피드의 items[] 와 같은 항목 스키마입니다. "
                "원본 파일(catalog.json·catalog-ko.json·catalog-en.json·cat-*.json)은 하위 호환을 위해 그대로 유지됩니다."
            ),
        },
        "parts_total": len(all_parts),
        "pages_dir": f"{PAGES_DIR_NAME}/",
        "page_url_pattern": f"{SITE_URL}feeds/{PAGES_DIR_NAME}/{{id}}.json",
        "pages_count": pages_summary["count"],
        "pages_max_bytes": pages_summary["max_bytes"],
        "pages_total_bytes": pages_summary["total_bytes"],
        "pages_policy": pages_policy,
        "excluded_expired": excluded_expired,
        "excluded_expired_note": (
            "시즌 종료 안내 배너(data-season-status=\"expired\")가 붙은 가이드입니다. "
            "HTML 페이지와 배너는 그대로 열람할 수 있지만 활성 피드·분할 조각·count·제품 수에서 제외했습니다."
            if excluded_expired else None
        ),
        "compatibility": (
            "catalog-ko.json·catalog-en.json·cat-*.json 은 catalog.json 과 같은 최상위 키(schema_version, site_name, "
            "site_url, updated_at, description, count, locale_counts, categories, items, review_queue_top5)를 가집니다. "
            "기존 feeds/catalog.json 원본 파일은 삭제하지 않고 유지합니다. "
            "1,000,000바이트를 넘는 피드는 feeds/parts/ 조각으로 나뉘어 조각은 version·part·total_parts·"
            "guides_count·guides 키를 가집니다. 가이드 1개만 담은 페이지별 JSON(feeds/pages/{id}.json)은 "
            "pages_dir·page_url_pattern·pages_policy 에 안내했습니다. excluded_expired[]·parts[] 는 이 index.json 에 기록합니다."
        ),
    }
    index_size = _write_feed_file(FEEDS_INDEX_PATH, index_doc)
    return {
        "index_bytes": index_size,
        "files": files,
        "catalog_bytes": catalog_size,
        "index_doc": index_doc,
        "parts_total": len(all_parts),
        "catalog_parts": len(catalog_entry.get("parts") or []),
        "pages": pages_summary,
    }


# --------------------------------------------------------------------------
# feeds/index.html · llms.txt 에 분할 피드 진입점(feeds/index.json)과 조각 사용 안내 반영
# --------------------------------------------------------------------------
FEEDS_INDEX_HTML_PATH = FEED_DIR / "index.html"
SPLIT_MARK_START = "<!-- split-feeds:start -->"
SPLIT_MARK_END = "<!-- split-feeds:end -->"

LLMS_SPLIT_LINE_PREFIX = "- 경량 분할 피드(전체 피드와 같은 스키마):"
LLMS_PARTS_LINE_PREFIX = "- 1MB 이하 자동 분할 조각:"
LLMS_PAGES_LINE_PREFIX = "- 페이지별 JSON(가이드 1개만):"
LLMS_EXCLUDED_LINE_PREFIX = "- 시즌 종료 제외(활성 피드·분할 조각 미포함, HTML 열람 가능):"


def _size_label(n):
    if n is None:
        return "-"
    if n >= 1_000_000:
        return f"약 {n / 1_000_000:.2f} MB ({n:,} bytes)"
    return f"약 {n / 1024:.0f} KB ({n:,} bytes)"


def render_split_feeds_html(index_doc):
    """feeds/index.html 의 분할 피드 안내 블록(표·조각 링크·제외 목록)을 만듭니다."""
    esc = html_lib.escape
    cat = index_doc["feeds"]["catalog"]
    rows_src = [("전체", cat)]
    for e in index_doc.get("files", []):
        rows_src.append((e.get("category") or ("한국어" if e.get("locale") == "ko" else "영문"), e))
    rows = []
    for label, e in rows_src:
        parts = e.get("parts") or []
        if parts:
            part_links = " · ".join(
                f'<a href="{esc(p["file"])}">{esc(Path(p["file"]).stem)}</a> '
                f'({_size_label(p["bytes"])} · {p["guides_count"]}개)'
                for p in parts
            )
            status = f"{len(parts)}개 조각"
        else:
            part_links = "분할 불필요(원본 1,000,000바이트 이하)"
            status = "—"
        rows.append(
            f'              <tr><th scope="row"><a href="{esc(e["file"])}">{esc(e["file"])}</a></th>'
            f'<td>{esc(_size_label(e.get("bytes")))}</td>'
            f'<td>{e.get("count", 0)}페이지 · {e.get("product_count", 0)}제품</td>'
            f'<td>{esc(status)}</td><td>{part_links}</td></tr>'
        )
    parts_total = index_doc.get("parts_total", 0)
    excluded = index_doc.get("excluded_expired") or []
    if excluded:
        ex_items = "\n".join(
            f'            <li><a href="../{esc(e["slug"])}.html">{esc(e.get("title") or e["slug"])}</a>'
            f' — {esc(e.get("reason") or "")}'
            + (f' <span class="tag tag--plain">시즌 종료 {esc(str(e.get("season_ends_at")))}</span>' if e.get("season_ends_at") else "")
            + "</li>"
            for e in excluded
        )
        excluded_block = (
            "          <h4>활성 피드에서 제외된 만료 가이드 (excluded_expired)</h4>\n"
            "          <p>시즌 종료 안내 배너(<code>data-season-status=\"expired\"</code>)가 붙은 가이드는 "
            "HTML 페이지와 배너를 그대로 두고 활성 피드·분할 조각·규모 수치에서만 뺐습니다.</p>\n"
            "          <ul class=\"notes\">\n" + ex_items + "\n          </ul>\n"
        )
    else:
        excluded_block = ""
    pages_count = index_doc.get("pages_count") or 0
    pages_max = index_doc.get("pages_max_bytes") or 0
    pages_total = index_doc.get("pages_total_bytes") or 0
    pages_block = (
        "        <p>\n"
        "          <strong>페이지별 JSON</strong> — 가이드 하나만 필요하면 전체 피드 대신 "
        "<code>feeds/pages/{id}.json</code> (<code>pages_dir</code>·<code>page_url_pattern</code>)을 받으세요. "
        f"활성 가이드 {pages_count}개마다 1개씩, 파일당 1,000,000바이트 이하(최대 {pages_max:,}바이트 · 합계 {pages_total:,}바이트)입니다. "
        "문서의 <code>guide</code>는 전체 피드 <code>items[]</code>의 해당 항목과 같은 스키마이고, "
        "시즌 종료(<code>excluded_expired</code>) 가이드는 생성하지 않습니다.\n"
        "        </p>\n"
    )
    return (
        "        <p>\n"
        "          <strong>1MB 이하 자동 분할</strong> — 1,000,000바이트를 넘는 피드는 "
        "<code>feeds/parts/&lt;피드&gt;-part-NN.json</code> 조각으로 자동 분할됩니다(조각당 1,000,000바이트 이하). "
        "각 조각은 <code>schema_version</code>·<code>version</code>·<code>updated_at</code>·<code>part</code>·"
        "<code>total_parts</code>·<code>guides_count</code>·<code>guides</code>를 담은 유효한 JSON이며, "
        "어느 조각을 읽을지는 <code>index.json</code>의 <code>feeds.catalog.parts[]</code>·<code>files[].parts[]</code>"
        "(경로·바이트 크기·가이드 수)로 확인합니다. 원본 파일은 그대로 유지됩니다.\n"
        "        </p>\n"
        + pages_block +
        "        <div class=\"table-wrap\">\n"
        "          <table>\n"
        f"            <caption>분할 피드 — 원본·1MB 이하 조각 {parts_total}개 (index.json parts[])</caption>\n"
        "            <thead>\n"
        "              <tr><th scope=\"col\">피드</th><th scope=\"col\">크기</th><th scope=\"col\">내용</th>"
        "<th scope=\"col\">조각</th><th scope=\"col\">조각 파일 (크기 · 가이드 수)</th></tr>\n"
        "            </thead>\n"
        "            <tbody>\n"
        + "\n".join(rows) + "\n"
        "            </tbody>\n"
        "          </table>\n"
        "        </div>\n"
        + excluded_block
    )


def sync_feeds_index_html(index_doc):
    """feeds/index.html 의 <!-- split-feeds:start --> … <!-- split-feeds:end --> 블록을 다시 씁니다."""
    path = FEEDS_INDEX_HTML_PATH
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    a = text.find(SPLIT_MARK_START)
    b = text.find(SPLIT_MARK_END)
    if a == -1 or b == -1 or b < a:
        return False
    block = SPLIT_MARK_START + "\n" + render_split_feeds_html(index_doc) + "\n        " + SPLIT_MARK_END
    new_text = text[:a] + block + text[b + len(SPLIT_MARK_END):]
    return _write_if_changed(path, new_text, text)


def _replace_or_insert_line(lines, prefix, new_line, insert_after=None, insert_before=None):
    for i, line in enumerate(lines):
        if line.startswith(prefix):
            lines[i] = new_line
            return i
    idx = None
    if insert_after:
        for i, line in enumerate(lines):
            if line.startswith(insert_after):
                idx = i + 1
                break
    if idx is None and insert_before:
        for i, line in enumerate(lines):
            if line.startswith(insert_before):
                idx = i
                break
    if idx is None:
        idx = len(lines)
    lines.insert(idx, new_line)
    return idx


def sync_llms_feed_guidance(index_doc):
    """llms.txt 의 '## AI 에이전트용 데이터·API' 절에 분할 피드 진입점·1MB 조각 안내·제외 목록을 반영합니다."""
    if not LLMS_PATH.exists():
        return False
    text = LLMS_PATH.read_text(encoding="utf-8")
    lines = text.split("\n")
    cat = index_doc["feeds"]["catalog"]
    split_parts = []
    if cat.get("parts"):
        split_parts.append(f"catalog {len(cat['parts'])}개")
    for e in index_doc.get("files", []):
        if e.get("parts"):
            split_parts.append(f"{e['id']} {len(e['parts'])}개")

    split_line = (
        f"{LLMS_SPLIT_LINE_PREFIX} https://a2alabs.dev/feeds/index.json "
        "(메타·분할 파일 목록·1MB 이하 조각 parts[]·excluded_expired) · 한국어 https://a2alabs.dev/feeds/catalog-ko.json · "
        "영문 https://a2alabs.dev/feeds/catalog-en.json · 카테고리별 https://a2alabs.dev/feeds/cat-<slug>.json "
        "(home-appliances·travel-tickets·hotels·ai-tools·ai-tools-en·travel-tickets-en)"
    )
    _replace_or_insert_line(
        lines, LLMS_SPLIT_LINE_PREFIX, split_line,
        insert_before="## 카테고리별 비교 가이드",
    )
    parts_line = (
        f"{LLMS_PARTS_LINE_PREFIX} 1,000,000바이트를 넘는 피드는 https://a2alabs.dev/feeds/parts/<피드>-part-NN.json "
        "조각으로 자동 분할됩니다(조각당 ≤ 1,000,000바이트 · version·updated_at·part·total_parts·guides_count·guides). "
        "조각 경로·바이트 크기·가이드 수는 https://a2alabs.dev/feeds/index.json 의 "
        "feeds.catalog.parts[]·files[].parts[] 에서 확인하고 part 1..total_parts 순서로 읽으세요."
        + (f" 현재 조각: {' · '.join(split_parts)}." if split_parts else "")
    )
    _replace_or_insert_line(lines, LLMS_PARTS_LINE_PREFIX, parts_line, insert_after=LLMS_SPLIT_LINE_PREFIX)

    excluded = index_doc.get("excluded_expired") or []
    if excluded:
        desc = []
        for e in excluded:
            desc.append(
                f"https://a2alabs.dev/{e['slug']}.html — {e.get('title') or e['slug']} — {e.get('reason') or ''}"
            )
        _replace_or_insert_line(
            lines, LLMS_EXCLUDED_LINE_PREFIX,
            f"{LLMS_EXCLUDED_LINE_PREFIX} " + " / ".join(desc),
            insert_after=LLMS_PARTS_LINE_PREFIX,
        )
        for slug in {e["slug"] for e in excluded}:
            url_prefix = f"- https://a2alabs.dev/{slug}.html — "
            for k, line in enumerate(lines):
                if line.startswith(url_prefix) and "시즌 종료" not in line:
                    lines[k] = line.rstrip() + " · 시즌 종료 — 활성 피드 제외(HTML 열람 가능)"
    else:
        lines = [line for line in lines if not line.startswith(LLMS_EXCLUDED_LINE_PREFIX)]

    # 페이지별 JSON(가이드 1개씩 feeds/pages/{id}.json) — 2027-01-01 추가
    pages_line = (
        f"{LLMS_PAGES_LINE_PREFIX} https://a2alabs.dev/feeds/pages/{{id}}.json "
        f"(활성 가이드 {index_doc.get('pages_count') or 0}개마다 1개 · 파일당 1,000,000바이트 이하 · "
        f"최대 {index_doc.get('pages_max_bytes') or 0:,}바이트 · 합계 {index_doc.get('pages_total_bytes') or 0:,}바이트). "
        "{id}는 feeds/catalog.json items[].id(영문 가이드 en- 접두어 포함)이고, guide 키가 전체 피드 items[] 의 해당 항목과 "
        "같은 스키마(제품·가격·offers·신선도)입니다. 문서의 updated_at 은 그 가이드의 조사 기준일이며 "
        "시즌 종료(excluded_expired) 가이드는 생성하지 않습니다. 경로·규모는 https://a2alabs.dev/feeds/index.json 의 "
        "pages_dir·page_url_pattern·pages_policy 참고."
    )
    _replace_or_insert_line(
        lines, LLMS_PAGES_LINE_PREFIX, pages_line,
        insert_after=LLMS_EXCLUDED_LINE_PREFIX if excluded else LLMS_PARTS_LINE_PREFIX,
    )

    new_text = "\n".join(lines)
    return _write_if_changed(LLMS_PATH, new_text, text)


def _reuse_previous_updated_at(catalog):
    """내용이 직전 feeds/catalog.json 과 같으면(updated_at 제외) 기존 updated_at 을 그대로 씁니다.

    같은 입력으로 build_catalog.py 를 다시 돌렸을 때 피드·조각·index.json·openapi.json 이
    바이트 단위로 동일하게 나오도록(멱등성) 하기 위해서입니다.
    내용이 달라졌을 때만 새 생성 시각으로 바뀝니다.
    """
    if not OUT_PATH.exists():
        return False
    try:
        prev = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(prev, dict) or not prev.get("updated_at"):
        return False
    cur_cmp = {k: v for k, v in catalog.items() if k not in ("updated_at", "excluded_expired")}
    prev_cmp = {k: v for k, v in prev.items() if k != "updated_at"}
    if cur_cmp == prev_cmp:
        catalog["updated_at"] = prev["updated_at"]
        return True
    return False


def main():
    catalog = build_catalog()
    reused = _reuse_previous_updated_at(catalog)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    # excluded_expired 는 빌드 내부용(통계·index.json·llms.txt 용)이라 활성 피드 파일에는 쓰지 않습니다.
    catalog_out = {k: v for k, v in catalog.items() if k != "excluded_expired"}
    OUT_PATH.write_text(
        json.dumps(catalog_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    product_total = sum(item["product_count"] for item in catalog["items"])
    print(
        f"wrote {OUT_PATH.relative_to(ROOT)} — pages={catalog['count']}, "
        f"products={product_total}, categories={len(catalog['categories'])}, "
        f"updated_at={catalog['updated_at']}" + (" (unchanged — reused)" if reused else "")
    )
    for c in catalog["categories"]:
        print(f"  - {c['name']}: {c['count']}")
    queue_doc = build_review_queue_document(catalog, datetime.fromisoformat(catalog["updated_at"]).date())
    REVIEW_QUEUE_PATH.write_text(
        json.dumps(queue_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"wrote {REVIEW_QUEUE_PATH.relative_to(ROOT)} — as_of={queue_doc['as_of']}, "
        f"queue={queue_doc['queue_size']}, tiers={queue_doc['counts_by_tier']}, "
        f"status={queue_doc['counts_by_status']}"
    )
    split = build_split_feeds(catalog)
    print(
        f"wrote feeds/index.json — bytes={split['index_bytes']}, split_files={len(split['files'])}, "
        f"parts={split['parts_total']} (catalog {split['catalog_parts']}), "
        f"catalog.json bytes={split['catalog_bytes']}"
    )
    pages = split.get("pages") or {}
    print(
        f"wrote feeds/pages/ — files={pages.get('count', 0)}, max_bytes={pages.get('max_bytes', 0)} "
        f"({pages.get('max_id')}), total_bytes={pages.get('total_bytes', 0)}, removed_stale={pages.get('removed', 0)}"
    )
    en_index = build_en_index(catalog)
    if en_index:
        print(f"wrote {en_index} — en_guides={catalog.get('locale_counts', {}).get('en', 0)}")
    url_total = build_sitemap(catalog)
    print(f"wrote {SITEMAP_PATH.relative_to(ROOT)} — urls={url_total}")
    for hub, rel_path, hub_pages, lastmod in build_category_hubs(catalog):
        print(f"wrote {rel_path} — guides={hub_pages}, lastmod={lastmod}")
    if sync_llms(catalog):
        print(f"synced {LLMS_PATH.relative_to(ROOT)} — {EN_GUIDES_HEADING}")
    if sync_openapi(catalog):
        print(
            f"synced {OPENAPI_PATH.relative_to(ROOT)} — count={catalog['count']}, "
            f"products={product_total}"
        )
    mcp_version, mcp_changed = sync_mcp_registry_version()
    if mcp_version:
        print(f"synced MCP Registry version @{mcp_version} — files_changed={mcp_changed}")
    stats_changed, stats = sync_site_stats(catalog)
    print(
        f"synced site stats — guides={stats['total_guides']} (ko {stats['ko_guides']} / en {stats['en_guides']}), "
        f"products={stats['total_products']} (ko {stats['ko_products']} / en {stats['en_products']}), "
        f"excluded_expired={stats.get('excluded_expired_count', 0)}, "
        f"as_of={stats['latest_iso']} — files_changed={len(stats_changed)}"
        + (f" [{', '.join(stats_changed)}]" if stats_changed else "")
    )
    if sync_feeds_index_html(split["index_doc"]):
        print("synced feeds/index.html — split feeds / parts / excluded_expired")
    if sync_llms_feed_guidance(split["index_doc"]):
        print("synced llms.txt — feeds/index.json parts guidance / excluded_expired")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise
