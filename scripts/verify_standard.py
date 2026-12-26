#!/usr/bin/env python3
"""apply_standard.py 적용 전/후 비교 검증 — 브레드크럼 외 변경이 0인지 확인합니다.

표준 라이브러리만 사용하며 저장소 파일을 수정하지 않습니다.
`git show HEAD:<file>` 의 원본과 작업 트리의 파일을 비교합니다.

검사 항목 (모두 100% 일치해야 PASS)
- href 값 목록(순서 포함) — 제휴 링크 포함 모든 링크
- rel 속성 값 목록 — rel="sponsored" 포함
- <time datetime> 값 목록 — 조사 기준일
- meta 태그 목록(소유확인·theme-color·og:* 등) — 소유확인 메타 포함
- 가격 표시 문자열(원·$·US$·฿ 등 통화 토큰) 목록
- Travelpayouts Drive 스크립트 원문
- 브레드크럼(nav.crumbs · BreadcrumbList JSON-LD · #crumbs-css) 3종 존재 및 3단계 구조

사용법
    python3 scripts/verify_standard.py            # 전체 한국어 가이드
    python3 scripts/verify_standard.py gyeongju-hotels.html
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import build_catalog as bc  # noqa: E402

HREF_RE = re.compile(r'href="([^"]*)"')
REL_RE = re.compile(r'\brel="([^"]*)"')
TIME_RE = re.compile(r'<time[^>]*datetime="([^"]*)"')
META_RE = re.compile(r"<meta\b[^>]*>")
PRICE_RE = re.compile(r"(?:US\$|\$|฿|€|¥)\s?\d[\d,.]*|\d[\d,]*\s?원")
DRIVE_MARK = "emrld.ltd/NjIzOTU3.js?t=623957"


def drive_scripts(text: str) -> list[str]:
    """Travelpayouts Drive 스크립트 태그 원문(그 스크립트 태그만) 목록."""
    out = []
    start = 0
    while True:
        i = text.find(DRIVE_MARK, start)
        if i == -1:
            break
        a = text.rfind("<script", 0, i)
        b = text.find("</script>", i)
        if a != -1 and b != -1:
            out.append(text[a : b + len("</script>")])
        start = i + len(DRIVE_MARK)
    return out


def default_base() -> str:
    """이 스크립트(apply_standard.py)가 처음 추가된 커밋의 부모 = 백필 직전 기준점."""
    out = subprocess.run(
        ["git", "log", "--diff-filter=A", "--format=%H", "--", "scripts/apply_standard.py"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    ).stdout.split()
    return (out[-1] + "^") if out else "HEAD"


BASE = default_base()


def gold(text: str) -> str:
    return subprocess.run(
        ["git", "show", f"{BASE}:{text}"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def stats(text: str) -> dict:
    return {
        "hrefs": HREF_RE.findall(text),
        "rels": REL_RE.findall(text),
        "times": TIME_RE.findall(text),
        "metas": META_RE.findall(text),
        "prices": PRICE_RE.findall(text),
        "drive": drive_scripts(text),
    }


CRUMB_NAV_RE = re.compile(r'[ \t]*<nav class="crumbs" aria-label="위치">.*?</nav>\n', re.S)
CRUMB_STYLE_RE = re.compile(r'  <style id="crumbs-css">.*?</style>\n', re.S)
# 2단계에서 한국어 원본에 추가한 hreflang alternate 링크(브레드크럼·제휴 무관)
ALT_LINK_RE = re.compile(r'[ \t]*<link rel="alternate"[^>]*>\n')


def check_guide(path: Path, old: str, new: str) -> list[str]:
    errs = []
    # 새로 넣은 브레드크럼(nav HTML·CSS)과 hreflang alternate 를 뺀 나머지가 원본과 같은지 비교
    stripped = ALT_LINK_RE.sub("", CRUMB_STYLE_RE.sub("", CRUMB_NAV_RE.sub("", new, count=1)))
    a, b = stats(old), stats(stripped)
    for key in ("hrefs", "rels", "times", "metas", "prices", "drive"):
        if a[key] != b[key]:
            errs.append(f"{path.name}: {key} 변경됨 ({len(a[key])} → {len(b[key])})")
    # 브레드크럼 3종
    dom = bc.parse_html(new)
    nav = None
    for n in bc.iter_nodes(dom):
        if n.tag == "nav" and n.has_class("crumbs"):
            nav = n
            break
    if nav is None:
        errs.append(f"{path.name}: 화면 브레드크럼 nav.crumbs 없음")
    else:
        nav_text = bc.clean(bc.node_text(nav))
        lds = []
        for n in bc.iter_nodes(dom):
            if n.tag == "script" and (n.attrs.get("type") or "").strip().lower() == "application/ld+json":
                try:
                    lds.append(json.loads("".join(c for c in n.children if isinstance(c, str))))
                except json.JSONDecodeError:
                    pass
        bcs = [d for d in lds if d.get("@type") == "BreadcrumbList"]
        if len(bcs) != 1:
            errs.append(f"{path.name}: BreadcrumbList JSON-LD {len(bcs)}개")
        else:
            els = bcs[0].get("itemListElement", [])
            if len(els) != 3:
                errs.append(f"{path.name}: BreadcrumbList 항목 {len(els)}개(3개여야 함)")
            else:
                hub_url = els[1].get("item", "")
                if not re.match(r"^https://a2alabs\.dev/category/[a-z-]+\.html$", hub_url):
                    errs.append(f"{path.name}: 2단계 item 이 카테고리 허브가 아님: {hub_url}")
                if els[0].get("item") != "https://a2alabs.dev/":
                    errs.append(f"{path.name}: 1단계 item 이 홈이 아님: {els[0].get('item')}")
                if f"category/{hub_url.rsplit('/', 1)[-1]}" not in new:
                    errs.append(f"{path.name}: 화면 브레드크럼에 허브 링크 없음")
                if els[2].get("name") not in nav_text:
                    errs.append(f"{path.name}: 화면 브레드크럼에 가이드 이름 없음")
    if 'id="crumbs-css"' not in new:
        errs.append(f"{path.name}: #crumbs-css 없음")
    if "nav.crumbs" in new and new.count('class="crumbs"') != 1:
        errs.append(f"{path.name}: nav.crumbs 개수 {new.count('class=\"crumbs\"')}")
    return errs


def main() -> int:
    names = sys.argv[1:]
    if names:
        paths = [ROOT / n for n in names]
    else:
        paths = [
            p
            for p in sorted(ROOT.glob("*.html"))
            if p.name != "index.html"
            and any(
                '"@type": "ItemList"' in p.read_text(encoding="utf-8")
                for _ in [0]
            )
        ]
    all_errs = []
    for p in paths:
        old = gold(p.name)
        new = p.read_text(encoding="utf-8")
        errs = check_guide(p, old, new)
        all_errs.extend(errs)
        print(("PASS " if not errs else "FAIL ") + p.name)
    print(f"\nchecked={len(paths)} failed={sum(1 for e in all_errs)}")
    for e in all_errs:
        print("  " + e)
    return 1 if all_errs else 0


if __name__ == "__main__":
    raise SystemExit(main())
