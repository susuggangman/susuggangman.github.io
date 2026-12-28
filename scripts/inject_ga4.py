#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Google Analytics 4 (GA4, a2alabs.dev) gtag.js 스니펫을 모든 공개 HTML <head> 끝에 주입합니다.

- 대상: 저장소 루트의 *.html(OAuth 콜백 2개 제외) · en/*.html · category/*.html · feeds/index.html
- 멱등(idempotent): 이미 같은 스니펫(측정 ID G-CMKTTQT491)이 있으면 건드리지 않고,
  다른 GA4 측정 ID가 이미 들어 있으면 오류로 알립니다.
- 카테고리 허브·영문 홈은 scripts/build_catalog.py 가 다시 생성하므로, 같은 상수
  (GA4_SNIPPET) 를 build_catalog.py 에도 넣어 재생성 시 유지되게 했습니다.
- GA4 속성: 계정 "A2A Labs" · 속성 "a2alabs.dev (비교 가이드)" · 웹 스트림 "a2alabs.dev"
  (스트림 URL https://a2alabs.dev, 스트림 ID 16639010915, 2026-12-28 개설).
- Cloudflare Web Analytics 비콘(scripts/inject_cf_analytics.py)은 그대로 유지됩니다.

사용법
    python3 scripts/inject_ga4.py           # 주입
    python3 scripts/inject_ga4.py --check   # 모두 들어 있으면 exit 0
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MEASUREMENT_ID = "G-CMKTTQT491"
MARK = "googletagmanager.com/gtag/js"
SNIPPET = (
    "  <!-- Google tag (gtag.js) — Google Analytics 4 (a2alabs.dev) -->\n"
    f"  <script async src=\"https://www.googletagmanager.com/gtag/js?id={MEASUREMENT_ID}\"></script>\n"
    "  <script>\n"
    "    window.dataLayer = window.dataLayer || [];\n"
    "    function gtag(){dataLayer.push(arguments);}\n"
    "    gtag('js', new Date());\n"
    f"    gtag('config', '{MEASUREMENT_ID}');\n"
    "  </script>\n"
    "</head>"
)
EXCLUDE = {"instagram-callback.html", "tiktok-callback.html"}


def targets() -> list[Path]:
    files = [p for p in sorted(ROOT.glob("*.html")) if p.name not in EXCLUDE]
    for sub in ("en", "category"):
        d = ROOT / sub
        if d.exists():
            files += sorted(d.glob("*.html"))
    feeds_index = ROOT / "feeds" / "index.html"
    if feeds_index.exists():
        files.append(feeds_index)
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description="Google Analytics 4 (gtag.js) 주입(멱등)")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    changed, ok, errors = [], [], []
    for p in targets():
        text = p.read_text(encoding="utf-8")
        if MARK in text:
            if MEASUREMENT_ID in text:
                ok.append(p)
            else:
                errors.append(f"{p.relative_to(ROOT)}: 다른 GA4 측정 ID가 이미 있음")
            continue
        if text.count("</head>") != 1:
            errors.append(f"{p.relative_to(ROOT)}: </head> {text.count('</head>')}개")
            continue
        if args.check:
            changed.append(p)
            continue
        p.write_text(text.replace("</head>", SNIPPET, 1), encoding="utf-8")
        changed.append(p)

    verb = "missing" if args.check else "updated"
    print(f"targets={len(targets())} already={len(ok)} {verb}={len(changed)} errors={len(errors)}")
    for p in changed:
        print(f"  {verb}: {p.relative_to(ROOT)}")
    for e in errors:
        print(f"  error: {e}", file=sys.stderr)
    if errors:
        return 1
    if args.check and changed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
