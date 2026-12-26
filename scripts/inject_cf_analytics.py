#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cloudflare Web Analytics(a2alabs.dev, 무료·쿠키 없음) JS 비콘 스니펫을 모든 HTML <head> 끝에 주입합니다.

- 대상: 저장소 루트의 *.html(OAuth 콜백 2개 제외) · en/*.html · category/*.html · feeds/index.html
- 멱등(idempotent): 이미 같은 스니펫이 있으면 건드리지 않고, 다른 토큰이 있으면 오류로 알립니다.
- 비콘은 `type='module'` + `defer` 성격(모듈 스크립트는 자동 지연)이라 렌더링을 막지 않습니다.
- Cloudflare 대시보드 → Observability → Web analytics → a2alabs.dev → General
  "Enable with JS Snippet installation" 에서 받은 토큰(2026-12-26).
- 카테고리 허브·영문 홈은 scripts/build_catalog.py 가 다시 생성하므로, 같은 상수
  (CF_ANALYTICS_SNIPPET) 를 build_catalog.py 에도 넣어 재생성 시 유지되게 했습니다.

사용법
    python3 scripts/inject_cf_analytics.py           # 주입
    python3 scripts/inject_cf_analytics.py --check   # 모두 들어 있으면 exit 0
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "9c15e9e9c57b41a5bd6b534f110a11f4"
MARK = "cloudflareinsights.com/beacon.min.js"
SNIPPET = (
    "  <!-- Cloudflare Web Analytics (무료·쿠키 없는 방문 분석) -->\n"
    "  <script type='module' src='https://static.cloudflareinsights.com/beacon.min.js' "
    f"data-cf-beacon='{{\"token\": \"{TOKEN}\"}}'></script>\n"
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
    ap = argparse.ArgumentParser(description="Cloudflare Web Analytics 비콘 주입(멱등)")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    changed, ok, errors = [], [], []
    for p in targets():
        text = p.read_text(encoding="utf-8")
        if MARK in text:
            if TOKEN in text:
                ok.append(p)
            else:
                errors.append(f"{p.relative_to(ROOT)}: 다른 Cloudflare 토큰이 이미 있음")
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
