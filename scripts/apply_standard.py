#!/usr/bin/env python3
"""표준 자동화 — 한국어 상세 가이드 브레드크럼(화면 HTML + BreadcrumbList JSON-LD) 일괄 주입/갱신.

"자료가 1만 개가 되어도 스크립트 한 번으로 재현 가능하도록" 하는 표준 스크립트입니다.
한국어 상세 가이드(ItemList JSON-LD 를 가진 루트의 비교 페이지)마다

    홈(https://a2alabs.dev/) → 해당 카테고리 허브(/category/*.html) → 이 가이드

3단계 브레드크럼을 — 화면 표시용 `<nav class="crumbs">` HTML 과
`BreadcrumbList` JSON-LD 두 곳에 — 자동으로 주입하거나 갱신합니다.

원칙
- 멱등(idempotent): 여러 번 실행해도 결과가 같으며, 이미 기준에 맞는 페이지는 건드리지 않습니다.
- 브레드크럼 외에는 아무것도 바꾸지 않습니다: 제휴 링크(href)·가격·조사 기준일·
  rel="sponsored"·소유확인 메타·본문은 그대로 둡니다.
- 푸터 신뢰 링크 4종(about.html · methodology.html · terms.html · media-kit.html)이
  있는지 확인만 하고, 없으면 파일을 쓰지 않고 오류로 알립니다.
- 카테고리 분류와 허브 슬러그는 build_catalog.py 의 기준(classify_category ·
  CATEGORY_HUBS)을 그대로 재사용합니다.

사용법
    python3 scripts/apply_standard.py                 # 전체 한국어 가이드 적용
    python3 scripts/apply_standard.py --dry-run       # 변경 예정만 출력(파일 미변경)
    python3 scripts/apply_standard.py --only gyeongju-hotels.html   # 대표 1개 먼저 검증
    python3 scripts/apply_standard.py --check         # 기준에 맞는지 검사(다르면 exit 1)
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_catalog as bc  # noqa: E402  (같은 scripts/ 폴더의 기준 재사용)

ROOT = bc.ROOT
SITE_URL = bc.SITE_URL  # "https://a2alabs.dev/"
HOME_NAME = "홈"
TRUST_FILES = ("about.html", "methodology.html", "terms.html", "media-kit.html")

STYLE_BLOCK_ID = "crumbs-css"
STYLE_OPEN = f'  <style id="{STYLE_BLOCK_ID}">'
STYLE_CLOSE = "  </style>\n</head>"

CRUMB_CSS = f"""{STYLE_OPEN}
    /* Breadcrumb (홈 → 카테고리 허브 → 가이드) — scripts/apply_standard.py 자동 주입 */
    .hero .crumbs {{ margin: 0 0 16px; font-size: .86rem; line-height: 1.5; color: var(--muted); }}
    .hero .crumbs a {{ color: var(--ink-2); text-decoration: none; font-weight: 700; }}
    .hero .crumbs a:hover {{ color: var(--accent-dark); text-decoration: underline; }}
    .hero .crumbs .sep {{ margin: 0 6px; color: var(--muted); }}
    .hero .crumbs [aria-current="page"] {{ color: var(--muted); }}
  </style>
"""

LD_SCRIPT_RE = re.compile(
    r'(?P<indent>[ \t]*)<script type="application/ld\+json">\s*\n(?P<body>.*?)\n\s*</script>',
    re.S,
)
LD_COMMENT = "  <!-- Schema.org: BreadcrumbList -->"
HERO_OPEN_RE = re.compile(r'<header class="hero">\n')
CRUMB_NAV_RE = re.compile(
    r'[ \t]*<nav class="crumbs" aria-label="위치">.*?</nav>\n', re.S
)
STYLE_BLOCK_RE = re.compile(
    r'  <style id="' + STYLE_BLOCK_ID + r'">.*?</style>\n', re.S
)


def find_ld_blocks(text: str):
    """(match_start, match_end, parsed_json) 목록 — 파싱 실패 블록은 parsed=None."""
    out = []
    for m in LD_SCRIPT_RE.finditer(text):
        try:
            parsed = json.loads(m.group("body"))
        except json.JSONDecodeError:
            parsed = None
        out.append((m, parsed))
    return out


def guide_files():
    """한국어 상세 가이드 = 루트의 ItemList JSON-LD 를 가진 비교 페이지(index.html 제외)."""
    files = []
    for path in sorted(ROOT.glob("*.html")):
        if path.name == "index.html":
            continue
        text = path.read_text(encoding="utf-8")
        if any(p and p.get("@type") == "ItemList" for _, p in find_ld_blocks(text)):
            files.append(path)
    return files


def classify(text: str, path: Path) -> tuple[str, dict, dict]:
    """(category, hub, 기존 BreadcrumbList dict) — build_catalog.py 분류 기준 재사용."""
    dom = bc.parse_html(text)
    bc_items = None
    for _, parsed in find_ld_blocks(text):
        if parsed and parsed.get("@type") == "BreadcrumbList":
            bc_items = parsed
            break
    if bc_items is None:
        raise ValueError(f"{path.name}: 기존 BreadcrumbList JSON-LD 가 없습니다")

    h1 = bc.find(dom, tag="h1")
    title = ""
    if h1 is not None:
        parts = []
        for c in h1.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag not in ("script", "style") and not c.has_class("h1-sub"):
                parts.append(bc.node_text(c))
        title = bc.clean(" ".join(parts))
    if not title:
        items = bc_items.get("itemListElement") or []
        title = bc.clean(items[-1].get("name", "")) if items else path.stem

    disclosure_box = bc.find(dom, cls="disclosure")
    disclosure = bc.text_of(disclosure_box, tag="p") if disclosure_box is not None else ""
    chips_text = bc.text_of(dom, cls="chips")
    category = bc.classify_category(disclosure, title, chips_text, path.stem)
    hub = next((h for h in bc.CATEGORY_HUBS if h["category"] == category), None)
    if hub is None:
        raise ValueError(
            f"{path.name}: 카테고리를 분류하지 못했습니다 (category={category!r})"
        )
    return category, hub, bc_items


def build_breadcrumb(title: str, url: str, hub: dict) -> dict:
    hub_url = bc._hub_url(hub["slug"])
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": HOME_NAME, "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": hub["category"], "item": hub_url},
            {"@type": "ListItem", "position": 3, "name": title, "item": url},
        ],
    }


def build_crumb_nav(hub: dict, title: str) -> str:
    esc = lambda s: html_lib.escape(s, quote=False)  # noqa: E731
    return (
        '    <nav class="crumbs" aria-label="위치">\n'
        f'      <a href="./">{HOME_NAME}</a><span class="sep" aria-hidden="true">›</span>'
        f'<a href="category/{hub["slug"]}.html">{esc(hub["category"])}</a>'
        f'<span class="sep" aria-hidden="true">›</span>'
        f'<span aria-current="page">{esc(title)}</span>\n'
        "    </nav>\n"
    )


def check_trust_links(text: str, path: Path) -> None:
    footer_at = text.rfind("<footer")
    footer = text[footer_at:] if footer_at != -1 else ""
    missing = [name for name in TRUST_FILES if f"{name}" not in footer]
    if missing:
        raise ValueError(f"{path.name}: 푸터 신뢰 링크 누락 {missing}")


def transform(text: str, path: Path) -> tuple[str, str, dict]:
    """브레드크럼 3종(화면 HTML · BreadcrumbList JSON-LD · CSS)만 주입/갱신한 새 본문."""
    category, hub, old_bc = classify(text, path)
    old_items = old_bc.get("itemListElement") or []
    if not old_items:
        raise ValueError(f"{path.name}: 기존 BreadcrumbList 가 비어 있습니다")
    title = bc.clean(old_items[-1].get("name", ""))
    url = (old_items[-1].get("item") or "").strip()
    if not url:
        url = f"{SITE_URL}{path.name}"
    if not title:
        raise ValueError(f"{path.name}: 브레드크럼 가이드 이름을 찾지 못했습니다")

    check_trust_links(text, path)

    new_bc = build_breadcrumb(title, url, hub)
    new_bc_text = json.dumps(new_bc, ensure_ascii=False, indent=2)

    # 1) BreadcrumbList JSON-LD 갱신
    new_text = text
    replaced_ld = False
    for m, parsed in find_ld_blocks(text):
        if parsed and parsed.get("@type") == "BreadcrumbList":
            new_text = (
                text[: m.start("body")]
                + new_bc_text
                + text[m.end("body") :]
            )
            replaced_ld = True
            break
    if not replaced_ld:
        raise ValueError(f"{path.name}: BreadcrumbList JSON-LD 블록을 찾지 못했습니다")

    # 2) 화면 표시 크럼 HTML — hero 안, chips 바로 앞
    nav_html = build_crumb_nav(hub, title)
    hero_m = HERO_OPEN_RE.search(new_text)
    if hero_m is None:
        raise ValueError(f'{path.name}: <header class="hero"> 를 찾지 못했습니다')
    after_hero = new_text[hero_m.end() :]
    existing_nav = CRUMB_NAV_RE.match(after_hero)
    if existing_nav:
        new_text = (
            new_text[: hero_m.end()]
            + nav_html
            + new_text[hero_m.end() + existing_nav.end() :]
        )
    else:
        if not after_hero.startswith('    <ul class="chips"'):
            raise ValueError(f"{path.name}: hero 안 <ul class=\"chips\"> 위치를 찾지 못했습니다")
        new_text = new_text[: hero_m.end()] + nav_html + new_text[hero_m.end() :]

    # 3) 크럼 CSS — <head> 끝 바로 앞에 1블록(idempotent)
    new_text = STYLE_BLOCK_RE.sub("", new_text)
    if "</head>" not in new_text:
        raise ValueError(f"{path.name}: </head> 를 찾지 못했습니다")
    new_text = new_text.replace("</head>", CRUMB_CSS + "</head>", 1)

    return new_text, category, {"hub": hub["slug"], "title": title, "url": url}


def main() -> int:
    ap = argparse.ArgumentParser(description="한국어 가이드 브레드크럼 표준화(멱등)")
    ap.add_argument("--only", action="append", default=[], help="이 파일만 처리(여러 번 지정 가능)")
    ap.add_argument("--dry-run", action="store_true", help="파일을 쓰지 않고 변경 예정만 출력")
    ap.add_argument("--check", action="store_true", help="모두 기준에 맞으면 exit 0, 아니면 exit 1")
    args = ap.parse_args()

    files = guide_files()
    if args.only:
        wanted = set(args.only)
        files = [p for p in files if p.name in wanted]
        unknown = wanted - {p.name for p in files}
        if unknown:
            print(f"error: 한국어 가이드가 아닙니다: {sorted(unknown)}", file=sys.stderr)
            return 2
    if not files:
        print("error: 처리할 한국어 가이드가 없습니다", file=sys.stderr)
        return 2

    changed, unchanged, errors = [], [], []
    for path in files:
        old = path.read_text(encoding="utf-8")
        try:
            new, category, meta = transform(old, path)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if new == old:
            unchanged.append(path.name)
            continue
        changed.append((path.name, category, meta["hub"]))
        if not args.dry_run and not args.check:
            path.write_text(new, encoding="utf-8")

    print(
        f"guides={len(files)} changed={len(changed)} unchanged={len(unchanged)} errors={len(errors)}"
    )
    for name, category, slug in changed:
        verb = "would update" if (args.dry_run or args.check) else "updated"
        print(f"  {verb}: {name}  [{category} → /category/{slug}.html]")
    for err in errors:
        print(f"  error: {err}", file=sys.stderr)

    if errors:
        return 1
    if args.check and changed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
