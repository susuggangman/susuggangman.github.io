#!/usr/bin/env python3
"""/en/ 시범 2건 제휴 링크 실링크 치환 스크립트 (멱등).

- 대상: en/japan-esim-5-days.html, en/bangkok-tours-tickets.html, en/vietnam-esim-7-days.html,
  en/thailand-esim-7-days.html, en/paris-tours-tickets.html, en/london-tours-tickets.html,
  en/ai-shorts-editors.html, en/ai-workflow-automation.html
- 도구 페이지(ai-shorts-editors·ai-workflow-automation)는 자리표시자 href="#affiliate-link" + data-tool 조합입니다.
  · 제휴 실링크(OpusClip·Make.com)는 rel="sponsored noopener noreferrer", 미제휴 도구는 공식 가격 URL + rel="sponsored" 제거.
  · AFFILIATE-SLOT 주석은 치환 시 함께 제거합니다.
- 자리표시자 href="#<provider>-affiliate-link" + data-product 조합을 실제 제휴 링크로 치환합니다.
  · Travelpayouts 프로그램(Yesim·Saily·Airalo·KKday·Tiqets): tp.media/r?campaign_id=…&marker=828803&p=…&trs=623957&sub_id=<페이지 슬러그>&u=<대상 URL>
    (2026-12-26 app.travelpayouts.com 'Create link' 도구에서 확인한 프로그램별 p 값 그대로)
  · Klook: 대상 URL 에 ?aid=149230 (기존 한국어 페이지와 동일한 Klook 제휴 코드)
  · Trip.com: 대상 URL 에 ?Allianceid=11789912&SID=338791993&trip_sub1=…&trip_sub3=… (기존 파트너 파라미터 그대로)
- 제휴 연결이 없는 제공처(Holafly·Ubigi)는 일반 안내 버튼으로 안전 처리:
  공식 스토어 URL 로 연결하고 rel 에서 sponsored 만 떼어 rel="noopener noreferrer" 로 둡니다.
- 멱등: 이미 치환된 페이지는 그대로 둡니다(자리표시자가 없으면 변경 0).

사용법:
    python3 scripts/apply_en_affiliates.py            # 치환 실행
    python3 scripts/apply_en_affiliates.py --dry-run  # 변경 예정만 출력
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
EN_DIR = ROOT / "en"

TP_MARKER = "828803"
TP_TRS = "623957"


def tp_link(campaign_id: int, p: int, sub_id: str, url: str) -> str:
    """Travelpayouts tp.media/r 범용 링크(HTML 속성용 &amp; 이스케이프 포함)."""
    encoded = quote(url, safe="")
    return (
        f"https://tp.media/r?campaign_id={campaign_id}&amp;marker={TP_MARKER}"
        f"&amp;p={p}&amp;sub_id={sub_id}&amp;trs={TP_TRS}&amp;u={encoded}"
    )


def klook(activity_url: str) -> str:
    return f"{activity_url}?aid=149230"


def trip(url: str, sub1: str, sub3: str) -> str:
    return (
        f"{url}?Allianceid=11789912&SID=338791993"
        f"&trip_sub1={sub1}&trip_sub3={sub3}"
    )


# ---------------------------------------------------------------------------
# en/japan-esim-5-days.html  (sub_id = en-japan-esim-5-days)
#   key = (placeholder href, data-product)  /  value = (새 href, 제휴 여부)
# ---------------------------------------------------------------------------
JAPAN_SUB = "en-japan-esim-5-days"
JAPAN_CTA = {
    ("#airalo-affiliate-link", "Airalo"): (
        tp_link(541, 8310, JAPAN_SUB, "https://www.airalo.com/japan-esim"),
        True,
    ),
    ("#saily-affiliate-link", "Saily"): (
        tp_link(629, 8979, JAPAN_SUB, "https://saily.com/esim-japan/"),
        True,
    ),
    ("#yesim-affiliate-link", "Yesim"): (
        tp_link(224, 5998, JAPAN_SUB,
                "https://yesim.app/country/japan/5days-unlimited-esim-data-plan/"),
        True,
    ),
    # Travelpayouts 미연결 → 공식 스토어 일반 안내 버튼(rel=sponsored 제거)
    ("#holafly-affiliate-link", "Holafly"): (
        "https://esim.holafly.com/esim-japan/",
        False,
    ),
    ("#ubigi-affiliate-link", "Ubigi"): (
        "https://cellulardata.ubigi.com/esim-japan/",
        False,
    ),
}

# ---------------------------------------------------------------------------
# en/bangkok-tours-tickets.html  (sub_id = en-bangkok-tours-tickets)
# ---------------------------------------------------------------------------
BKK_SUB = "en-bangkok-tours-tickets"
BKK_CTA = {
    # ① Chao Phraya Princess Dinner Cruise
    ("#klook-affiliate-link", "chao-phraya-princess-cruise"): (
        klook("https://www.klook.com/en-US/activity/375-chao-phraya-princess-cruise-bangkok/"), True),
    ("#trip-affiliate-link", "chao-phraya-princess-cruise"): (
        trip("https://www.trip.com/travel-guide/attraction/bangkok/chao-phraya-princess-33566792/",
             "bangkok-chao-phraya-princess-cruise", "D22667773"), True),
    ("#kkday-affiliate-link", "chao-phraya-princess-cruise"): (
        tp_link(633, 9074, BKK_SUB,
                "https://www.kkday.com/en-us/product/2567-chao-phraya-princess-river-cruise-with-dinner-buffet-thailand"), True),
    ("#tiqets-affiliate-link", "chao-phraya-princess-cruise"): (
        tp_link(89, 2074, BKK_SUB,
                "https://www.tiqets.com/en/bangkok-attractions-c78586/tickets-for-bangkok-chao-phraya-princess-dinner-cruise-p976592/"), True),
    # ② King Power Mahanakhon SkyWalk
    ("#klook-affiliate-link", "mahanakhon-skywalk"): (
        klook("https://www.klook.com/en-US/activity/16870-king-power-mahanakhon-skywalk-ticket-bangkok/"), True),
    ("#trip-affiliate-link", "mahanakhon-skywalk"): (
        trip("https://www.trip.com/travel-guide/attraction/bangkok/king-power-mahanakhon-sky-walk-56594174/",
             "bangkok-mahanakhon-skywalk", "D22667815"), True),
    ("#kkday-affiliate-link", "mahanakhon-skywalk"): (
        tp_link(633, 9074, BKK_SUB,
                "https://www.kkday.com/en-us/product/20739-king-power-mahanakhon-sky-walk-bangkok-ticket"), True),
    ("#tiqets-affiliate-link", "mahanakhon-skywalk"): (
        tp_link(89, 2074, BKK_SUB,
                "https://www.tiqets.com/en/bangkok-attractions-c78586/tickets-for-mahanakhon-skywalk-observation-deck-p976953/"), True),
    # ③ Damnoen Saduak Floating Market & Maeklong Railway Market (Tiqets: 동일 조건 상품 없음 → 버튼 없음)
    ("#klook-affiliate-link", "damnoen-saduak-maeklong"): (
        klook("https://www.klook.com/en-US/activity/127327-damnoen-saduak-floating-market-maeklong-railway-market/"), True),
    ("#trip-affiliate-link", "damnoen-saduak-maeklong"): (
        trip("https://www.trip.com/things-to-do/detail/49278954/",
             "bangkok-damnoen-saduak-floating-market", "D22667822"), True),
    ("#kkday-affiliate-link", "damnoen-saduak-maeklong"): (
        tp_link(633, 9074, BKK_SUB,
                "https://www.kkday.com/en-us/product/9912-maeklong-railway-damnoen-saduak-floating-market-day-tour-from-bangkok"), True),
    # ④ Ayutthaya Day Tour
    ("#klook-affiliate-link", "ayutthaya-day-tour"): (
        klook("https://www.klook.com/en-US/activity/33742-ayuthaya-must-visit-temples-tour-bangkok/"), True),
    ("#trip-affiliate-link", "ayutthaya-day-tour"): (
        trip("https://www.trip.com/things-to-do/detail/53546769/",
             "bangkok-ayutthaya-tour", "D22667857"), True),
    ("#kkday-affiliate-link", "ayutthaya-day-tour"): (
        tp_link(633, 9074, BKK_SUB,
                "https://www.kkday.com/en-us/product/152912-ayutthaya-day-tour-from-bangkok-thailand"), True),
    ("#tiqets-affiliate-link", "ayutthaya-day-tour"): (
        tp_link(89, 2074, BKK_SUB,
                "https://www.tiqets.com/en/bangkok-attractions-c78586/tickets-for-ayutthaya-historical-temples-guided-day-trip-from-bangkok-boat-tour-lunch-p1110735/"), True),
}

# ---------------------------------------------------------------------------
# en/vietnam-esim-7-days.html  (sub_id = en-vietnam-esim-7-days)
#   2026-12-26 app.travelpayouts.com 'Create link' 도구에서 만든 실링크 그대로.
# ---------------------------------------------------------------------------
VIETNAM_SUB = "en-vietnam-esim-7-days"
VIETNAM_CTA = {
    ("#airalo-affiliate-link", "Airalo"): (
        tp_link(541, 8310, VIETNAM_SUB, "https://www.airalo.com/vietnam-esim"),
        True,
    ),
    ("#saily-affiliate-link", "Saily"): (
        tp_link(629, 8979, VIETNAM_SUB, "https://saily.com/esim-vietnam/"),
        True,
    ),
    ("#yesim-affiliate-link", "Yesim"): (
        tp_link(224, 5998, VIETNAM_SUB,
                "https://yesim.app/country/vietnam/7days-unlimited-esim-data-plan/"),
        True,
    ),
    # Travelpayouts 미연결 → 공식 스토어 일반 안내 버튼(rel=sponsored 제거)
    ("#holafly-affiliate-link", "Holafly"): (
        "https://esim.holafly.com/esim-vietnam/",
        False,
    ),
    ("#ubigi-affiliate-link", "Ubigi"): (
        "https://cellulardata.ubigi.com/esim-vietnam/",
        False,
    ),
}

# ---------------------------------------------------------------------------
# en/thailand-esim-7-days.html  (sub_id = en-thailand-esim-7-days)
#   2026-12-27 app.travelpayouts.com 'Create link' 도구에서 만든 실링크 그대로.
# ---------------------------------------------------------------------------
THAILAND_SUB = "en-thailand-esim-7-days"
THAILAND_CTA = {
    ("#airalo-affiliate-link", "Airalo"): (
        tp_link(541, 8310, THAILAND_SUB, "https://www.airalo.com/thailand-esim"),
        True,
    ),
    ("#saily-affiliate-link", "Saily"): (
        tp_link(629, 8979, THAILAND_SUB, "https://saily.com/esim-thailand/"),
        True,
    ),
    ("#yesim-affiliate-link", "Yesim"): (
        tp_link(224, 5998, THAILAND_SUB,
                "https://yesim.app/country/thailand/7days-unlimited-esim-data-plan/"),
        True,
    ),
    # Travelpayouts 미연결 → 공식 스토어 일반 안내 버튼(rel=sponsored 제거)
    ("#holafly-affiliate-link", "Holafly"): (
        "https://esim.holafly.com/esim-thailand/",
        False,
    ),
    ("#ubigi-affiliate-link", "Ubigi"): (
        "https://cellulardata.ubigi.com/esim-thailand/",
        False,
    ),
}

# ---------------------------------------------------------------------------
# en/paris-tours-tickets.html  (sub_id = en-paris-tours-tickets)
#   2026-12-27 Travelpayouts 'Create link'에서 만든 KKday·Tiqets 실링크 그대로,
#   Klook → ?aid=149230, Trip.com → 파트너 포털 Custom link(신규 Ad ID 4개).
# ---------------------------------------------------------------------------
PARIS_SUB = "en-paris-tours-tickets"
PARIS_CTA = {
    # ① Louvre Museum Ticket
    ("#klook-affiliate-link", "louvre-museum"): (
        klook("https://www.klook.com/en-US/activity/7467-louvre-museum-skip-the-line-ticket-paris/"), True),
    ("#trip-affiliate-link", "louvre-museum"): (
        trip("https://www.trip.com/things-to-do/attraction/louvre-museum-78773/",
             "paris-louvre-museum", "D22752963"), True),
    ("#kkday-affiliate-link", "louvre-museum"): (
        tp_link(633, 9074, PARIS_SUB, "https://www.kkday.com/en-us/product/598074"), True),
    ("#tiqets-affiliate-link", "louvre-museum"): (
        tp_link(89, 2074, PARIS_SUB,
                "https://www.tiqets.com/en/things-to-do-in-paris-c66746/tickets-for-louvre-museum-dedicated-entry-guided-evening-tour-p1130223/"), True),
    # ② Eiffel Tower — 2nd Floor or Summit Access
    ("#klook-affiliate-link", "eiffel-tower"): (
        klook("https://www.klook.com/en-US/activity/3303-eiffel-tower-skip-the-line-entry-paris/"), True),
    ("#trip-affiliate-link", "eiffel-tower"): (
        trip("https://www.trip.com/things-to-do/attraction/eiffel-tower-78772/",
             "paris-eiffel-tower", "D22753040"), True),
    ("#kkday-affiliate-link", "eiffel-tower"): (
        tp_link(633, 9074, PARIS_SUB,
                "https://www.kkday.com/en-us/product/18865-paris-eiffel-tower-skip-the-line-tickets"), True),
    ("#tiqets-affiliate-link", "eiffel-tower"): (
        tp_link(89, 2074, PARIS_SUB,
                "https://www.tiqets.com/en/things-to-do-in-paris-c66746/tickets-for-eiffel-tower-2nd-floor-access-tour-p1111387/"), True),
    # ③ Palace of Versailles Passport
    ("#klook-affiliate-link", "palace-of-versailles"): (
        klook("https://www.klook.com/en-US/activity/17463-chateau-versailles-tickets-paris/"), True),
    ("#trip-affiliate-link", "palace-of-versailles"): (
        trip("https://www.trip.com/things-to-do/attraction/palace-of-versailles-78771/",
             "paris-palace-of-versailles", "D22753117"), True),
    ("#kkday-affiliate-link", "palace-of-versailles"): (
        tp_link(633, 9074, PARIS_SUB, "https://www.kkday.com/en-us/product/267641"), True),
    ("#tiqets-affiliate-link", "palace-of-versailles"): (
        tp_link(89, 2074, PARIS_SUB,
                "https://www.tiqets.com/en/versailles-attractions-c66594/tickets-for-palace-of-versailles-access-all-areas-audio-guide-p974127/"), True),
    # ④ Seine River 1-Hour Sightseeing Cruise
    ("#klook-affiliate-link", "seine-river-cruise"): (
        klook("https://www.klook.com/en-US/activity/18008-seine-river-sightseeing-combo-experience-paris/"), True),
    ("#trip-affiliate-link", "seine-river-cruise"): (
        trip("https://www.trip.com/things-to-do/attraction/seine-river-cruise-10530807/",
             "paris-seine-river-cruise", "D22753187"), True),
    ("#kkday-affiliate-link", "seine-river-cruise"): (
        tp_link(633, 9074, PARIS_SUB, "https://www.kkday.com/en-us/product/604533"), True),
    ("#tiqets-affiliate-link", "seine-river-cruise"): (
        tp_link(89, 2074, PARIS_SUB,
                "https://www.tiqets.com/en/things-to-do-in-paris-c66746/tickets-for-seine-river-cruise-by-bateaux-mouches-p982823/"), True),
}

# ---------------------------------------------------------------------------
# en/london-tours-tickets.html  (sub_id = en-london-tours-tickets)
#   Klook → ?aid=149230, Trip.com → 파트너 포털 Custom link(신규 Ad ID 4개),
#   KKday·Tiqets → Travelpayouts tp.media 템플릿.
# ---------------------------------------------------------------------------
LONDON_SUB = "en-london-tours-tickets"
LONDON_CTA = {
    # ① London Eye — Standard Entry Ticket
    ("#klook-affiliate-link", "london-eye"): (
        klook("https://www.klook.com/en-US/activity/3403-london-eye-ticket-london/"), True),
    ("#trip-affiliate-link", "london-eye"): (
        trip("https://www.trip.com/things-to-do/attraction/london-eye-81747/",
             "london-eye", "D22792065"), True),
    ("#kkday-affiliate-link", "london-eye"): (
        tp_link(633, 9074, LONDON_SUB,
                "https://www.kkday.com/en/product/1417-london-eye-discounted-admission-ticket-uk"), True),
    ("#tiqets-affiliate-link", "london-eye"): (
        tp_link(89, 2074, LONDON_SUB,
                "https://www.tiqets.com/en/london-attractions-c67458/tickets-for-london-eye-standard-entrance-p981472/"), True),
    # ② The View from The Shard — Entry Ticket
    ("#klook-affiliate-link", "the-view-from-the-shard"): (
        klook("https://www.klook.com/en-US/activity/3485-view-from-the-shard-ticket-london/"), True),
    ("#trip-affiliate-link", "the-view-from-the-shard"): (
        trip("https://www.trip.com/things-to-do/attraction/the-view-from-the-shard-149956571/",
             "london-the-view-from-the-shard", "D22792086"), True),
    ("#kkday-affiliate-link", "the-view-from-the-shard"): (
        tp_link(633, 9074, LONDON_SUB, "https://www.kkday.com/en/product/602396"), True),
    ("#tiqets-affiliate-link", "the-view-from-the-shard"): (
        tp_link(89, 2074, LONDON_SUB,
                "https://www.tiqets.com/en/london-attractions-c67458/tickets-for-the-view-from-the-shard-p973995/"), True),
    # ③ Westminster Abbey — Entry Ticket
    ("#klook-affiliate-link", "westminster-abbey"): (
        klook("https://www.klook.com/en-US/activity/3480-westminster-abbey-entry-ticket-london/"), True),
    ("#trip-affiliate-link", "westminster-abbey"): (
        trip("https://www.trip.com/things-to-do/attraction/westminster-abbey-78693/",
             "london-westminster-abbey", "D22792114"), True),
    ("#kkday-affiliate-link", "westminster-abbey"): (
        tp_link(633, 9074, LONDON_SUB, "https://www.kkday.com/en/product/530805"), True),
    ("#tiqets-affiliate-link", "westminster-abbey"): (
        tp_link(89, 2074, LONDON_SUB,
                "https://www.tiqets.com/en/london-attractions-c67458/tickets-for-westminster-abbey-p976342/"), True),
    # ④ St Paul's Cathedral — Entry Ticket
    ("#klook-affiliate-link", "st-pauls-cathedral"): (
        klook("https://www.klook.com/en-US/activity/3490-st-pauls-cathedral-ticket-london/"), True),
    ("#trip-affiliate-link", "st-pauls-cathedral"): (
        trip("https://www.trip.com/things-to-do/attraction/st-paul-s-cathedral-78697/",
             "london-st-pauls-cathedral", "D22792135"), True),
    ("#kkday-affiliate-link", "st-pauls-cathedral"): (
        tp_link(633, 9074, LONDON_SUB,
                "https://www.kkday.com/en/product/6815-st-pauls-cathedral-admission-ticket-london-england-uk"), True),
    ("#tiqets-affiliate-link", "st-pauls-cathedral"): (
        tp_link(89, 2074, LONDON_SUB,
                "https://www.tiqets.com/en/london-attractions-c67458/tickets-for-st-pauls-cathedral-p975047/"), True),
}

# ---------------------------------------------------------------------------
# en/ai-shorts-editors.html · en/ai-workflow-automation.html  (data-tool)
#   한국어 페이지의 실링크 그대로 — OpusClip ?via=jeongjin, Make.com ?pc=bigyoguide.
#   미제휴 도구는 공식 요금제 페이지 + sponsored 제거.
# ---------------------------------------------------------------------------
AI_SHORTS_TOOLS = {
    "opusclip": ("https://opus.pro/?via=jeongjin", True),
    "submagic": ("https://www.submagic.co/pricing", False),
    "vizard": ("https://vizard.ai/pricing", False),
    "klap": ("https://klap.app/pricing", False),
}

AI_WORKFLOW_TOOLS = {
    "make-com": ("https://www.make.com/en/register?pc=bigyoguide", True),
    "pabbly-connect": ("https://www.pabbly.com/connect/pricing/", False),
    "n8n": ("https://n8n.io/pricing/", False),
    "zapier": ("https://zapier.com/pricing", False),
}

PAGES = [
    (EN_DIR / "japan-esim-5-days.html", JAPAN_CTA),
    (EN_DIR / "bangkok-tours-tickets.html", BKK_CTA),
    (EN_DIR / "vietnam-esim-7-days.html", VIETNAM_CTA),
    (EN_DIR / "thailand-esim-7-days.html", THAILAND_CTA),
    (EN_DIR / "paris-tours-tickets.html", PARIS_CTA),
    (EN_DIR / "london-tours-tickets.html", LONDON_CTA),
]

TOOL_PAGES = [
    (EN_DIR / "ai-shorts-editors.html", AI_SHORTS_TOOLS),
    (EN_DIR / "ai-workflow-automation.html", AI_WORKFLOW_TOOLS),
]

ANCHOR_RE = re.compile(r"<a\b[^>]*>")
HREF_RE = re.compile(r'href="([^"]*)"')
DP_RE = re.compile(r'data-product="([^"]*)"')
TOOL_RE = re.compile(r'data-tool="([^"]*)"')
REL_RE = re.compile(r'rel="([^"]*)"')
SLOT_COMMENT_RE = re.compile(r"[ \t]*<!-- AFFILIATE-SLOT:[^\n]*-->\n")


def apply_page(path: Path, mapping: dict, dry_run: bool) -> dict:
    text = path.read_text(encoding="utf-8")
    counts: dict[str, int] = {}
    unmatched: list[str] = []

    def repl(m: re.Match) -> str:
        tag = m.group(0)
        href_m = HREF_RE.search(tag)
        if not (href_m and href_m.group(1).startswith("#")
                and href_m.group(1).endswith("-affiliate-link")):
            return tag
        dp_m = DP_RE.search(tag)
        key = (href_m.group(1), dp_m.group(1) if dp_m else "")
        if key not in mapping:
            unmatched.append(f"{key[0]} data-product={key[1]!r}")
            return tag
        new_href, affiliate = mapping[key]
        counts[dp_m.group(1)] = counts.get(dp_m.group(1), 0) + 1
        new_tag = HREF_RE.sub(lambda _: f'href="{new_href}"', tag, count=1)
        rel_m = REL_RE.search(new_tag)
        if rel_m and not affiliate:
            new_rel = " ".join(t for t in rel_m.group(1).split() if t != "sponsored")
            new_tag = new_tag[: rel_m.start(1)] + new_rel + new_tag[rel_m.end(1):]
        return new_tag

    new_text = ANCHOR_RE.sub(repl, text)
    changed = new_text != text
    if changed and not dry_run:
        path.write_text(new_text, encoding="utf-8")
    return {
        "path": path.name,
        "changed": changed,
        "counts": counts,
        "replaced": sum(counts.values()),
        "unmatched": unmatched,
        "placeholders_left": new_text.count("-affiliate-link"),
    }


def apply_tool_page(path: Path, mapping: dict, dry_run: bool) -> dict:
    """도구 가이드(ai-shorts-editors·ai-workflow-automation) — href="#affiliate-link" + data-tool 치환."""
    text = path.read_text(encoding="utf-8")
    counts: dict[str, int] = {}
    unmatched: list[str] = []

    def repl(m: re.Match) -> str:
        tag = m.group(0)
        href_m = HREF_RE.search(tag)
        if not (href_m and href_m.group(1) == "#affiliate-link"):
            return tag
        tool_m = TOOL_RE.search(tag)
        key = tool_m.group(1) if tool_m else ""
        if key not in mapping:
            unmatched.append(f"data-tool={key!r}")
            return tag
        new_href, affiliate = mapping[key]
        counts[key] = counts.get(key, 0) + 1
        new_tag = HREF_RE.sub(lambda _: f'href="{new_href}"', tag, count=1)
        rel_m = REL_RE.search(new_tag)
        if rel_m:
            toks = [t for t in rel_m.group(1).split() if t != "sponsored"]
            if affiliate:
                toks.insert(0, "sponsored")
            if "noopener" in toks and "noreferrer" not in toks:
                toks.append("noreferrer")
            new_rel = " ".join(toks)
            new_tag = new_tag[: rel_m.start(1)] + new_rel + new_tag[rel_m.end(1):]
        return new_tag

    new_text = ANCHOR_RE.sub(repl, text)
    new_text = SLOT_COMMENT_RE.sub("", new_text)
    changed = new_text != text
    if changed and not dry_run:
        path.write_text(new_text, encoding="utf-8")
    return {
        "path": path.name,
        "changed": changed,
        "counts": counts,
        "replaced": sum(counts.values()),
        "unmatched": unmatched,
        "placeholders_left": new_text.count("#affiliate-link"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="/en/ 제휴 링크 실링크 치환(멱등)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    rc = 0
    jobs = [(p, m, apply_page) for p, m in PAGES] + [(p, m, apply_tool_page) for p, m in TOOL_PAGES]
    for path, mapping, fn in jobs:
        if not path.exists():
            print(f"error: {path} 없음", file=sys.stderr)
            rc = 1
            continue
        res = fn(path, mapping, args.dry_run)
        print(
            f"{path.name}: changed={res['changed']} replaced={res['replaced']} "
            f"placeholders_left={res['placeholders_left']} counts={res['counts']}"
        )
        for u in res["unmatched"]:
            print(f"  error: 미매핑 CTA {u}", file=sys.stderr)
            rc = 1
        if res["placeholders_left"]:
            print(f"  error: {path.name} 미치환 자리표시자 {res['placeholders_left']}개", file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
