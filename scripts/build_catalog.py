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

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "feeds" / "catalog.json"
SITEMAP_PATH = ROOT / "sitemap.xml"
OPENAPI_PATH = ROOT / "openapi.json"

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

CATEGORY_ORDER = ["생활·가전", "여행·티켓·투어", "여행·호텔·숙소", "AI·SaaS 툴"]
CATEGORY_DESCRIPTIONS = {
    "생활·가전": "쿠팡 판매 인기 생활·주방·계절 가전을 배송비 포함 실구매가·평점·리뷰 수로 비교",
    "여행·티켓·투어": "마이리얼트립·클룩·트립닷컴·KKday 4사 가격·후기·포함 조건으로 비교하는 입장권·패스·버스투어·온천",
    "여행·호텔·숙소": "마이리얼트립·클룩·트립닷컴·KKday 4사 1박 요금과 객실·조식·취소 조건을 비교하는 도시 호텔",
    "AI·SaaS 툴": "각 사 공식 요금제 페이지의 무료 한도·유료 요금제·기능을 비교하는 AI·업무 자동화 툴",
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


def classify_category(disclosure, title, chips_text, page_id):
    if "쿠팡 파트너스" in disclosure:
        return "생활·가전"
    if any(name in disclosure for name in ("마이리얼트립", "클룩", "트립닷컴")):
        if "호텔" in title or page_id.endswith("hotels"):
            return "여행·호텔·숙소"
        return "여행·티켓·투어"
    if "AI" in title or "툴" in chips_text or "SaaS" in title:
        return "AI·SaaS 툴"
    return "기타"


# --------------------------------------------------------------------------
# 페이지 추출
# --------------------------------------------------------------------------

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
        offers.append({"provider": provider, "url": href})
    # 같은 URL 중복 제거(순서 유지)
    seen = set()
    unique = []
    for o in offers:
        if o["url"] in seen:
            continue
        seen.add(o["url"])
        unique.append(o)
    return unique


def extract_product(card):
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
    dl = find(card, tag="dl", cls="specs") or find(card, tag="dl", cls="spec")
    if dl is not None:
        current_dt = None
        for child in dl.children:
            if not isinstance(child, Node):
                continue
            if child.tag == "dt":
                current_dt = clean(node_text(child))
            elif child.tag == "dd" and current_dt:
                specs.append((current_dt, clean(node_text(child))))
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
        if verdict:
            product["verdict"] = verdict

    offers = extract_offers(card)
    if offers:
        product["url"] = offers[0]["url"]
        product["offers"] = offers
    return product


def extract_page(path):
    html = path.read_text(encoding="utf-8")
    dom = parse_html(html)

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

    page_id = path.stem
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

    header = find(dom, tag="header", cls="hero") or find(dom, tag="header")
    updated_raw = None
    search_root = header if header is not None else dom
    for t in find_all(search_root, tag="time"):
        dt = (t.attrs.get("datetime") or "").strip()
        if dt:
            updated_raw = dt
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

    products = []
    for card in find_all(cards_root, tag="article", cls="card"):
        if (find(card, tag="dl", cls="specs") or find(card, tag="dl", cls="spec")) is None:
            continue
        product = extract_product(card)
        if product:
            products.append(product)
    if not products:
        raise ValueError(f"{path.name}: 제품 카드를 찾지 못했습니다")

    return {
        "id": page_id,
        "category": category,
        "title": title,
        "url": url,
        "summary": summary,
        "updated_at": updated_at,
        "disclosure": disclosure,
        "product_count": len(products),
        "products": products,
    }


def build_catalog():
    pages = []
    for path in sorted(ROOT.glob("*.html")):
        if path.name == "index.html":
            continue
        item = extract_page(path)
        if item is not None:
            pages.append(item)

    if not pages:
        raise SystemExit("비교 페이지를 찾지 못했습니다")

    category_index = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    pages.sort(key=lambda p: (category_index.get(p["category"], len(CATEGORY_ORDER)), p["id"]))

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
            "count": counts[c],
            "description": CATEGORY_DESCRIPTIONS.get(c, "기타 비교 페이지"),
        }
        for c in ordered_categories
    ]

    now = datetime.now(KST).replace(microsecond=0).isoformat()
    catalog = {
        "schema_version": SCHEMA_VERSION,
        "site_name": SITE_NAME,
        "site_url": SITE_URL,
        "updated_at": now,
        "description": (
            f"{SITE_NAME}가 공개한 비교 페이지 {len(pages)}건을 카테고리·제목·요약·조사 기준일·"
            "제품(옵션)명·가격·핵심 특징·제휴 URL과 함께 정리한 정적 카탈로그입니다. "
            "모든 수치는 각 페이지에 적힌 조사 기준일(updated_at)의 값이며 판매처 사정에 따라 변동될 수 있습니다."
        ),
        "count": len(pages),
        "categories": categories,
        "items": pages,
    }
    return catalog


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
    for item in catalog["items"]:
        urls.append((item["url"], item["updated_at"][:10], "weekly", "0.9"))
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
    except (KeyError, IndexError, TypeError):
        pass
    OPENAPI_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return True


def main():
    catalog = build_catalog()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    product_total = sum(item["product_count"] for item in catalog["items"])
    print(
        f"wrote {OUT_PATH.relative_to(ROOT)} — pages={catalog['count']}, "
        f"products={product_total}, categories={len(catalog['categories'])}"
    )
    for c in catalog["categories"]:
        print(f"  - {c['name']}: {c['count']}")
    url_total = build_sitemap(catalog)
    print(f"wrote {SITEMAP_PATH.relative_to(ROOT)} — urls={url_total}")
    if sync_openapi(catalog):
        print(
            f"synced {OPENAPI_PATH.relative_to(ROOT)} — count={catalog['count']}, "
            f"products={product_total}"
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise
