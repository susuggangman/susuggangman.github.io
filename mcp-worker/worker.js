// bigyo-guide-mcp — 비교 가이드 무료 MCP 서버 (Cloudflare Worker, stateless Streamable HTTP / JSON-RPC 2.0)
// 데이터 소스: https://a2alabs.dev/feeds/catalog.json (매 요청 fetch, cf.cacheTtl 300s)
// 1.1.0: list_guides locale 필터·compact(기본) / search_products AND 검색·한영 동의어 / MCP 링크 mcp- 추적(sub_id·trip_sub1)
// 1.1.1: search_products 검색 정밀화(슬러그 가중치 8·제목 5, 검색어별 최소 점수 5 — highlights·verdict 부수 언급만으로는 매치 안 함) / list_guides 전체·필터 건수 분리 / get_guide 없는 id → 도구 레벨 isError:true
// 1.1.2: search_products 검색어에서 추천·가격·요금·비교·후기 같은 일반어(노이즈)·한글 조사 제거(전부 일반어면 원문 유지) / 메이크↔make·오푸스클립↔opusclip 등 한글 음차 동의어 추가 / 한글 3글자 이상 복합어 부분 일치(가중치 60%) 허용
// 1.1.3: search_products — 한국어 조사(로·이·도·은·는·가·을·를…)로 끝나는 토큰은 원문을 그대로 보존하고 조사를 뗀 형태는 보조 대안으로만 시도(삿포로·하노이·영종도·손난로 등 고유명사·명사 끝글자를 자르지 않음) / 모든 검색어 AND 일치가 0건일 때만 부분 일치(fallback, matched_terms·missing_terms) 반환 / list_guides 에 limit·offset 페이지네이션(total·has_more·next_offset) 추가 — limit 생략 시 기본 30개(최대 200), limit=200 이면 전체 한 번에 조회 가능
// 1.1.3(annotations): tools/list 도구 3종에 title·annotations 추가(readOnlyHint:true, destructiveHint:false, idempotentHint:true, openWorldHint:false) — 읽기 전용 도구임을 MCP 클라이언트·디렉터리에 명시
// 1.1.3(2027-01-01 보강): get_guide 는 /en/ URL(예: https://a2alabs.dev/en/<slug>.html)을 받으면 영문 가이드 id(en-<slug>)로 정확히 매칭하고, 없으면 한국어 슬러그로 되돌립니다(한국어 URL·슬러그·id 기존 동작 유지). list_guides 응답 상단에 카테고리별 가이드 건수 요약(category_counts·category_counts_total·category_counts_scope)을 추가했습니다. 버전은 1.1.3 유지(공식 Registry @1.1.3 동기화).

const CATALOG_URL = "https://a2alabs.dev/feeds/catalog.json";
const SERVER_NAME = "bigyo-guide-mcp";
const SERVER_VERSION = "1.1.3";
const DEFAULT_LIST_LIMIT = 30;
const MAX_LIST_LIMIT = 200;
const DEFAULT_PROTOCOL = "2025-03-26";
const SITE_URL = "https://a2alabs.dev/";
const MCP_TRACK_PREFIX = "mcp-";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Authorization, Mcp-Session-Id",
  "Access-Control-Max-Age": "86400"
};

const TOOLS = [
  {
    name: "list_guides",
    title: "List Comparison Guides",
    description: "비교 가이드(a2alabs.dev)에 공개된 전체 비교 페이지 목록과 카테고리별 요약을 반환합니다. category(카테고리)와 locale(ko/en)로 필터링할 수 있습니다. 응답 상단의 category_counts 에 카테고리별 가이드 건수 요약이 들어 있습니다(locale 필터를 주면 그 언어 기준). 기본은 compact 목록(요약 140자)이며 full:true 로 전체 요약·제품명을 받습니다. limit·offset 으로 쪽 단위로 나눠 받으며, limit 을 생략하면 기본 30개(최대 200)를 반환하고 응답의 total·has_more·next_offset 으로 다음 쪽을 확인합니다. 전체를 한 번에 받으려면 limit:200 을 주세요. / List all comparison guides with per-category summaries; filter by category and locale (ko/en). The response starts with category_counts (number of guides per category, scoped to the locale filter when given). Compact by default; set full:true for full summaries and product names. limit defaults to 30 (max 200); use limit/offset with total, has_more, next_offset to page through results, or limit:200 to get all at once.",
    inputSchema: {
      type: "object",
      properties: {
        category: {
          type: "string",
          description: "카테고리 이름 또는 일부 (선택). 예: 생활·가전, 여행·호텔·숙소, 여행·티켓·투어, AI·SaaS 툴, Travel & Tickets. 생략하면 전체 목록."
        },
        locale: {
          type: "string",
          enum: ["ko", "en"],
          description: "언어 필터 (선택): ko = 한국어 가이드, en = 영문 /en/ 가이드. 생략하면 전체."
        },
        full: {
          type: "boolean",
          description: "true 면 각 가이드의 전체 summary 와 product_names 를 포함합니다 (기본 false = compact, 응답 크기 절약).",
          default: false
        },
        limit: {
          type: "number",
          description: "한 번에 반환할 가이드 수 (선택, 1~200, 기본 30). 생략하면 30개만 반환하고 has_more·next_offset 으로 다음 쪽을 안내합니다. 전체는 limit:200 으로 조회합니다.",
          default: 30
        },
        offset: {
          type: "number",
          description: "건너뛸 가이드 수 (선택, 기본 0). limit 과 함께 사용해 다음 쪽을 조회합니다.",
          default: 0
        }
      },
      additionalProperties: false
    },
    annotations: {
      title: "List Comparison Guides",
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false
    }
  },
  {
    name: "search_products",
    title: "Search Products & Offers",
    description: "비교 가이드 전체에서 제목·제품명·핵심 특징·결론(verdict)을 키워드로 검색해 가격, 제휴처별 offers(provider·url·price·currency·is_lowest), 대가성 고지(disclosure)를 반환합니다. 모든 검색어가 포함된 상품을 먼저 찾는 AND 검색이며 한영 동의어(유심↔eSIM, 호텔↔hotel, 일본↔japan 등)를 자동 확장합니다. AND 일치가 0건일 때만 일부 검색어가 맞는 관련 상품을 부분 일치(fallback, matched_terms·missing_terms)로 반환합니다. / Keyword search across guide titles, product names, highlights and verdicts. All query terms must match (AND); Korean/English synonyms (유심↔eSIM, 호텔↔hotel, 일본↔japan) are expanded automatically; when no product matches all terms, a partial-match fallback (matched_terms/missing_terms) is returned; returns offer-level prices and sponsor disclosure.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "검색 키워드 (필수). 예: 전자레인지, 오사카 호텔, 일본 유심, 에어프라이어. '추천·가격·요금·후기·비교' 같은 일반어는 무시하고 검색하며, 모든 단어가 포함된 상품을 먼저 반환(AND)합니다. 그런 상품이 없으면 일부 단어만 맞는 관련 상품을 match_mode: 'partial_fallback' 과 matched_terms·missing_terms 로 알려 줍니다." },
        limit: { type: "number", description: "최대 반환 개수 (기본 5, 최대 20).", default: 5 },
        locale: {
          type: "string",
          enum: ["ko", "en"],
          description: "언어 필터 (선택): ko = 한국어 가이드, en = 영문 /en/ 가이드. 생략하면 전체."
        }
      },
      required: ["query"],
      additionalProperties: false
    },
    annotations: {
      title: "Search Products & Offers",
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false
    }
  },
  {
    name: "get_guide",
    title: "Get Comparison Guide Detail",
    description: "특정 비교 페이지 하나의 전체 정보(제품명·가격·핵심 특징·결론·제휴처별 offers(provider·url·price·currency·is_lowest)·대가성 고지)를 id 또는 페이지 URL로 조회합니다. 영문 페이지 URL(/en/…)을 주면 영문 가이드(en-<슬러그>)로 정확히 매칭합니다. / Get the full product list, prices, highlights, verdicts and per-provider offers for one guide by id or by its page URL; an /en/... URL is matched to the English guide (en-<slug>).",
    inputSchema: {
      type: "object",
      properties: {
        id: { type: "string", description: "비교 페이지 id 또는 페이지 URL. 예: microwave, en-microwave, https://a2alabs.dev/microwave.html, https://a2alabs.dev/en/microwave.html. 전체 목록은 list_guides로 확인." }
      },
      required: ["id"],
      additionalProperties: false
    },
    annotations: {
      title: "Get Comparison Guide Detail",
      readOnlyHint: true,
      destructiveHint: false,
      idempotentHint: true,
      openWorldHint: false
    }
  }
];

// 한영 동의어 그룹(검색어 토큰이 그룹 항목과 같거나 항목을 포함하면 그룹 전체로 확장)
const SYNONYM_GROUPS = [
  ["유심", "esim", "e-sim", "이심", "sim"],
  ["호텔", "숙소", "숙박", "hotel", "hotels", "stay"],
  ["항공권", "항공", "비행기", "flight", "flights", "airfare"],
  ["입장권", "티켓", "ticket", "tickets", "패스", "pass"],
  ["투어", "tour", "tours", "day trip"],
  ["여행", "travel", "trip"],
  ["온천", "onsen"],
  ["전망대", "observatory"],
  ["가습기", "humidifier"],
  ["전기요", "electric blanket"],
  ["온풍기", "fan heater"],
  ["에어프라이어", "air fryer", "airfryer"],
  ["전자레인지", "microwave"],
  ["청소기", "vacuum", "vacuum cleaner"],
  ["음식물처리기", "food waste disposer", "food waste"],
  ["인덕션", "induction"],
  ["프라이팬", "frying pan"],
  ["가성비", "best value", "budget"],
  ["비교", "comparison", "compare"],
  ["후기", "review", "reviews"],
  ["최저가", "lowest price", "cheapest"],
  ["자동화", "automation", "automate"],
  ["편집", "editor", "editing", "video editor"],
  ["쇼츠", "shorts"],
  ["AI", "인공지능"],
  ["일본", "japan"],
  ["도쿄", "tokyo"],
  ["오사카", "osaka"],
  ["교토", "kyoto"],
  ["후쿠오카", "fukuoka"],
  ["삿포로", "sapporo"],
  ["오키나와", "okinawa"],
  ["간사이", "kansai"],
  ["하코네", "hakone"],
  ["홋카이도", "hokkaido"],
  ["태국", "thailand"],
  ["방콕", "bangkok"],
  ["치앙마이", "chiang mai", "chiangmai"],
  ["푸꾸옥", "phu quoc", "phuquoc"],
  ["베트남", "vietnam", "viet nam"],
  ["다낭", "da nang", "danang"],
  ["나트랑", "nha trang", "nhatrang"],
  ["하노이", "hanoi"],
  ["발리", "bali"],
  ["프랑스", "france"],
  ["파리", "paris"],
  ["싱가포르", "singapore"],
  ["홍콩", "hong kong", "hongkong"],
  ["마카오", "macau"],
  ["대만", "taiwan"],
  ["타이베이", "taipei"],
  ["가오슝", "kaohsiung"],
  ["상하이", "shanghai"],
  ["세부", "cebu"],
  ["괌", "guam"],
  ["한국", "korea", "south korea"],
  ["서울", "seoul"],
  ["부산", "busan"],
  ["제주", "jeju"],
  ["강릉", "gangneung"],
  ["속초", "sokcho"],
  ["경주", "gyeongju"],
  ["전주", "jeonju"],
  ["여수", "yeosu"],
  ["통영", "tongyeong"],
  ["거제", "geoje"],
  ["대구", "daegu"],
  ["인천", "incheon"],
  ["평창", "pyeongchang"],
  ["정선", "jeongseon"],
  ["포항", "pohang"],
  ["울산", "ulsan"],
  ["미국", "united states", "usa"],
  ["뉴욕", "new york", "newyork"],
  ["두바이", "dubai"],
  ["말레이시아", "malaysia"],
  ["쿠알라룸푸르", "kuala lumpur", "kualalumpur"],
  ["런던", "london"],
  ["영국", "united kingdom"],
  ["메이크", "메이크닷컴", "make", "make.com"],
  ["오푸스클립", "옵스클립", "opusclip", "opus clip"],
  ["재피어", "잽어", "zapier"],
  ["엔에잇엔", "n8n"],
  ["캡컷", "capcut"],
  ["비자드", "vizard"],
  ["투쇼트", "2short", "2short.ai"]
];

// 검색 의도만 나타내고 상품 자체를 특정하지 않는 일반어(노이즈). 검색어에서 빼고 매칭합니다.
// 예: '온풍기 추천' → '온풍기', 'Make 요금' → 'make'
const KO_STOPWORDS = ["추천", "가격", "요금제", "요금", "비교", "후기", "리뷰", "정리", "가이드", "최저가", "할인", "종류", "순위", "구매", "구입", "비용", "알려줘", "찾아줘", "추천해줘", "보여줘", "골라줘"];
const EN_STOPWORDS = ["best", "top", "review", "reviews", "price", "prices", "pricing", "cost", "costs", "compare", "comparison", "guide", "guides", "cheap", "cheapest", "recommended", "recommendation", "buy"];
const STOPWORDS = new Set(KO_STOPWORDS.concat(EN_STOPWORDS));
// 한글 검색어 끝에 붙은 조사를 '보조 대안'으로 분리할 때 씁니다(긴 것부터).
// 1.1.3 부터는 원문 토큰을 먼저 보존하고, 조사를 뗀 형태는 원문이 안 맞을 때만 시도합니다
// (예: 삿포로→[삿포로·sapporo + 보조 삿포], 온풍기를→[온풍기를 + 보조 온풍기]).
const KO_PARTICLES = ["에서", "으로", "까지", "부터", "처럼", "보다", "에게", "한테", "을", "를", "은", "는", "이", "가", "의", "에", "로", "도", "만", "와", "과"];

function jsonResponse(data, status, extraHeaders) {
  const headers = Object.assign(
    { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
    CORS,
    extraHeaders || {}
  );
  return new Response(JSON.stringify(data, null, 2), { status: status || 200, headers: headers });
}

function rpcError(code, message, data) {
  const err = { code: code, message: message };
  if (data !== undefined) err.data = data;
  return { code: code, message: message, data: data };
}

async function getCatalog() {
  let res;
  try {
    res = await fetch(CATALOG_URL, { cf: { cacheTtl: 300, cacheEverything: true } });
  } catch (e) {
    throw rpcError(-32603, "Failed to fetch catalog", { catalog_url: CATALOG_URL, detail: String(e && e.message ? e.message : e) });
  }
  if (!res.ok) {
    throw rpcError(-32603, "Failed to fetch catalog", { catalog_url: CATALOG_URL, status: res.status });
  }
  let data;
  try {
    data = await res.json();
  } catch (e) {
    throw rpcError(-32603, "Catalog JSON is invalid", { catalog_url: CATALOG_URL, detail: String(e && e.message ? e.message : e) });
  }
  if (!data || !Array.isArray(data.items)) {
    throw rpcError(-32603, "Catalog schema is invalid", { catalog_url: CATALOG_URL });
  }
  return data;
}

// 카테고리별 가이드 건수 요약(2027-01-01). locale 이 주어지면 그 언어 가이드만 셉니다.
// 카테고리 필터와 무관하게 locale 기준 카탈로그 전체를 세어, 필터를 좁혀도 카테고리별 규모를 볼 수 있게 합니다.
function countGuidesByCategory(catalog, locale) {
  const counts = {};
  for (const it of catalog.items) {
    if (locale && String(it.locale || "ko").toLowerCase() !== locale) continue;
    const c = it.category || "기타";
    counts[c] = (counts[c] || 0) + 1;
  }
  const out = {};
  for (const c of catalog.categories || []) {
    const name = c.name || c.id;
    if (counts[name] !== undefined) out[name] = counts[name];
  }
  for (const name of Object.keys(counts)) {
    if (!(name in out)) out[name] = counts[name];
  }
  return out;
}

function listCategories(catalog) {
  const counts = {};
  for (const it of catalog.items) {
    const c = it.category || "기타";
    counts[c] = (counts[c] || 0) + 1;
  }
  const out = [];
  const seen = {};
  for (const c of catalog.categories || []) {
    const name = c.name || c.id;
    out.push({ id: c.id || name, name: name, count: counts[name] !== undefined ? counts[name] : (c.count || 0), description: c.description || "" });
    seen[name] = true;
  }
  for (const name of Object.keys(counts)) {
    if (!seen[name]) out.push({ id: name, name: name, count: counts[name], description: "" });
  }
  return out;
}

function guideSummary(it, full) {
  const out = {
    id: it.id,
    locale: it.locale || "ko",
    currency: it.currency || "",
    category: it.category,
    title: it.title,
    url: it.url,
    updated_at: it.updated_at,
    product_count: it.product_count !== undefined ? it.product_count : (it.products || []).length
  };
  const summary = String(it.summary || "");
  if (full) {
    out.summary = summary;
    out.product_names = (it.products || []).map(function (p) { return p.name; });
  } else {
    out.summary = summary.length > 140 ? summary.slice(0, 140).trimEnd() + "…" : summary;
  }
  return out;
}

function normalizeLocale(v) {
  const s = v === undefined || v === null ? "" : String(v).trim().toLowerCase();
  if (s === "ko" || s === "kr" || s === "korean" || s === "한국어") return "ko";
  if (s === "en" || s === "english" || s === "영문" || s === "영어") return "en";
  return "";
}

function runListGuides(args, catalog) {
  const cats = listCategories(catalog);
  const raw = args && args.category !== undefined && args.category !== null ? String(args.category).trim() : "";
  const locale = normalizeLocale(args && args.locale);
  const full = !!(args && args.full === true);
  let items = catalog.items;
  if (locale) {
    items = items.filter(function (it) { return String(it.locale || "ko").toLowerCase() === locale; });
  }
  if (raw) {
    const q = raw.toLowerCase();
    items = items.filter(function (it) {
      const c = String(it.category || "").toLowerCase();
      return c.includes(q) || q.includes(c);
    });
  }
  // 페이지네이션(1.1.3): limit 을 생략하면 기본 30개(최대 200)만 반환합니다.
  // 전체를 한 번에 받으려면 limit:200 처럼 명시하세요(가이드 수가 200 이하이면 전체 반환).
  const matchedTotal = items.length;
  let limit = DEFAULT_LIST_LIMIT;
  if (args && args.limit !== undefined && args.limit !== null && args.limit !== "") {
    const n = Number(args.limit);
    if (isFinite(n) && n >= 1) limit = Math.min(MAX_LIST_LIMIT, Math.floor(n));
  }
  let offset = 0;
  if (args && args.offset !== undefined && args.offset !== null && args.offset !== "") {
    const o = Number(args.offset);
    if (isFinite(o) && o > 0) offset = Math.floor(o);
  }
  const start = Math.min(offset, matchedTotal);
  const pageItems = items.slice(start, start + limit);
  const end = start + pageItems.length;
  const hasMore = end < matchedTotal;
  const nextOffset = hasMore ? end : null;
  const filter = {};
  if (raw) filter.category = raw;
  if (locale) filter.locale = locale;
  const filtered = Object.keys(filter).length > 0;
  const categoryCounts = countGuidesByCategory(catalog, locale);
  const categoryCountsTotal = Object.keys(categoryCounts).reduce(function (n, k) { return n + categoryCounts[k]; }, 0);
  const result = {
    site_name: catalog.site_name || "비교 가이드",
    site_url: catalog.site_url || SITE_URL,
    catalog_url: CATALOG_URL,
    catalog_updated_at: catalog.updated_at,
    total_guides: catalog.items.length,
    category_counts: categoryCounts,
    category_counts_total: categoryCountsTotal,
    category_counts_scope: locale ? "locale=" + locale : "all",
    matched_guides: matchedTotal,
    total: matchedTotal,
    count: pageItems.length,
    offset: start,
    limit: limit,
    has_more: hasMore,
    next_offset: nextOffset,
    count_note: (filtered
      ? "total_guides = 카탈로그 전체 가이드 수(필터 적용 전) · matched_guides(및 total) = filter(locale/category)에 맞는 가이드 수 · count = 이번 응답의 guides 배열 길이"
      : "total_guides = 카탈로그 전체 가이드 수 · matched_guides(및 total) = 이번 응답에 담긴 가이드 수(필터 없음) · count = 이번 응답의 guides 배열 길이")
      + " · category_counts = 카테고리별 가이드 수(" + (locale ? "locale=" + locale + " 기준" : "전체 카탈로그 기준") + ", category 필터와 무관) · category_counts_total = 그 합계"
      + " · limit 생략 시 기본 " + DEFAULT_LIST_LIMIT + "개(최대 " + MAX_LIST_LIMIT + "): has_more=true 이면 next_offset 을 offset 으로 다시 호출하세요(전체는 limit:200).",
    categories: cats,
    compact: !full,
    guides: pageItems.map(function (it) { return guideSummary(it, full); })
  };
  if (filtered) {
    result.filter = filter;
    result.total_guides_all = catalog.items.length;
    result.total_guides_filtered = matchedTotal;
    if (matchedTotal === 0) {
      result.note = "해당 필터에 맞는 비교 페이지가 없습니다. categories와 locale(ko/en)을 확인하세요.";
    }
  }
  if (matchedTotal > 0 && pageItems.length === 0) {
    result.note = (result.note ? result.note + " " : "") + "offset(" + offset + ")이 total(" + matchedTotal + ")보다 커서 이번 쪽에는 가이드가 없습니다.";
  }
  if (!full) {
    const compactNote = "compact 목록입니다(요약 140자). 전체 요약·제품명이 필요하면 full:true 로 호출하세요.";
    result.note = result.note ? result.note + " " + compactNote : compactNote;
  }
  return result;
}

// MCP 응답 링크에만 mcp- 접두어 추적을 붙입니다.
//   · Travelpayouts(tp.media 등): sub_id=<guide> -> sub_id=mcp-<guide>
//   · Trip.com: trip_sub1=<slug> -> trip_sub1=mcp-<slug>
//   · Klook(aid=)·마이리얼트립·쿠팡 단축링크는 URL 규칙상 붙일 수 없어 원문 그대로 둡니다.
function addMcpTracking(rawUrl, guideId) {
  if (!rawUrl || typeof rawUrl !== "string") return rawUrl;
  let u;
  try {
    u = new URL(rawUrl);
  } catch (e) {
    return rawUrl;
  }
  let changed = false;
  try {
    const host = u.hostname.toLowerCase();
    if (u.searchParams.has("sub_id")) {
      const v = u.searchParams.get("sub_id") || guideId || "guide";
      if (v.indexOf(MCP_TRACK_PREFIX) !== 0) {
        u.searchParams.set("sub_id", MCP_TRACK_PREFIX + v);
        changed = true;
      }
    } else if (host.endsWith("tp.media")) {
      u.searchParams.set("sub_id", MCP_TRACK_PREFIX + (guideId || "guide"));
      changed = true;
    }
    if (u.searchParams.has("trip_sub1")) {
      const v = u.searchParams.get("trip_sub1") || guideId || "guide";
      if (v.indexOf(MCP_TRACK_PREFIX) !== 0) {
        u.searchParams.set("trip_sub1", MCP_TRACK_PREFIX + v);
        changed = true;
      }
    }
  } catch (e) {
    return rawUrl;
  }
  return changed ? u.toString() : rawUrl;
}

function mapOffersForMcp(it, p) {
  const offers = p.offers && p.offers.length ? p.offers : (p.url ? [{ provider: "판매처", url: p.url }] : []);
  return offers.map(function (o) {
    const copy = Object.assign({}, o);
    copy.url = addMcpTracking(o.url, it.id);
    if (copy.price === undefined) copy.price = null;
    if (copy.currency === undefined) copy.currency = it.currency || "";
    if (copy.is_lowest === undefined) copy.is_lowest = null;
    return copy;
  });
}

const TRACKING_NOTE = "MCP 응답의 제휴 링크는 AI 유입 측정을 위해 mcp- 접두어가 붙습니다(Travelpayouts sub_id=mcp-<guide>, Trip.com trip_sub1=mcp-<guide>). Klook(aid)·마이리얼트립·쿠팡 단축링크는 제휴처 URL 규칙상 원문 그대로입니다.";

function flattenProductProduct(it, p) {
  return {
    guide_id: it.id,
    guide_title: it.title,
    guide_url: it.url,
    guide_locale: it.locale || "ko",
    guide_currency: it.currency || "",
    category: it.category,
    guide_updated_at: it.updated_at,
    disclosure: it.disclosure || "",
    name: p.name,
    badge: p.badge || "",
    price: p.price || "",
    price_note: p.price_note || "",
    price_detail: p.price_detail || "",
    highlights: p.highlights || [],
    verdict: p.verdict || "",
    url: addMcpTracking(p.url || "", it.id),
    offers: mapOffersForMcp(it, p)
  };
}

function expandTerm(term) {
  const out = new Set([term]);
  for (const group of SYNONYM_GROUPS) {
    if (group.indexOf(term) !== -1) {
      for (const g of group) out.add(g);
    }
  }
  return Array.from(out);
}

// 단어 경계(앞뒤가 공백·기호·문장 끝)에서 일치할 때만 점수를 줍니다.
// 다른 단어 안에 우연히 들어 있는 경우(예: '사파리' 속 '파리', 'Yesim' 속 'esim')는 잡음으로 보고 0점 처리합니다.
function isWordChar(ch) {
  return !!ch && /[0-9a-z가-힣]/.test(ch);
}

function hasBoundaryMatch(text, needle) {
  let from = 0;
  while (true) {
    const i = text.indexOf(needle, from);
    if (i === -1) return false;
    const before = i > 0 ? text.charAt(i - 1) : "";
    const after = text.charAt(i + needle.length);
    if (!isWordChar(before) && !isWordChar(after)) return true;
    from = i + 1;
  }
}

function isHangulOnly(s) {
  return /^[가-힣]+$/.test(s);
}

function termHitScore(text, needle, weight) {
  if (text.indexOf(needle) === -1) return 0;
  if (hasBoundaryMatch(text, needle)) return weight;
  // 한글 복합어(예: '무선가습기' 속 '가습기')는 3글자 이상일 때만 부분 일치로 인정(가중치 60%).
  // '사파리' 속 '파리'(2글자), 'Yesim' 속 'esim'(영문) 같은 우연 일치는 제외합니다.
  if (needle.length >= 3 && isHangulOnly(needle)) return weight * 0.6;
  return 0;
}

// 검색어 토큰화 + 일반어(노이즈) 제거. 전부 일반어라 남는 토큰이 없으면 원문 토큰을 그대로 씁니다.
// 1.1.3: 한국어 조사(로·이·도·은·는·가·을·를·에·의·와·과…)로 끝나는 토큰은 원문을 그대로 보존하고,
//        조사를 뗀 형태는 '보조 대안'으로만 덧붙입니다(원문이 맞으면 그 점수, 원문이 안 맞을 때만 보조 대안이 매칭).
//        → 삿포로·하노이·영종도·손난로 같은 고유명사·명사의 끝글자를 자르지 않습니다.
//        → 반대로 '온풍기를'처럼 원문('온풍기를')이 안 맞는 검색어는 보조 대안('온풍기')이 매칭됩니다.
function tokenizeQuery(query) {
  const cleaned = String(query || "").toLowerCase().replace(/[?!.,;:'"()\[\]{}]/g, " ");
  const raw = cleaned.split(/\s+/).filter(Boolean);
  const terms = [];
  const removed = [];
  for (const t of raw) {
    let core = t;
    let dropped = false;
    if (STOPWORDS.has(core)) {
      dropped = true;
    } else if (isHangulOnly(core)) {
      // 붙여 쓴 한글 일반어(예: 온풍기추천 → 온풍기)는 뒤에서부터 떼어 냅니다.
      let changed = true;
      while (changed) {
        changed = false;
        for (const sw of KO_STOPWORDS) {
          if (core.length - sw.length >= 2 && core.endsWith(sw)) {
            core = core.slice(0, core.length - sw.length);
            removed.push(sw);
            changed = true;
            break;
          }
        }
      }
      if (STOPWORDS.has(core)) dropped = true;
    }
    if (dropped) {
      removed.push(t);
      continue;
    }
    let stem = null;
    if (isHangulOnly(core)) {
      // 끝에 붙은 조사 '하나'만 보조 대안으로 분리합니다(원문 core 는 그대로 둡니다).
      for (const pt of KO_PARTICLES) {
        if (core.length - pt.length >= 2 && core.endsWith(pt)) {
          stem = core.slice(0, core.length - pt.length);
          break;
        }
      }
      if (stem && STOPWORDS.has(stem)) {
        // 예: '가격은' → 조사를 떼면 일반어 '가격'. 상품을 특정하지 않는 일반어이므로 제외합니다.
        removed.push(t);
        continue;
      }
    }
    const alternatives = [];
    for (const a of expandTerm(core)) if (alternatives.indexOf(a) === -1) alternatives.push(a);
    if (stem) for (const a of expandTerm(stem)) if (alternatives.indexOf(a) === -1) alternatives.push(a);
    if (!terms.some(function (x) { return x.term === core; })) {
      terms.push({ term: core, alternatives: alternatives, stem: stem || null });
    }
  }
  if (terms.length === 0) {
    const fallback = [];
    for (const t of raw) {
      if (!fallback.some(function (x) { return x.term === t; })) {
        fallback.push({ term: t, alternatives: expandTerm(t), stem: null });
      }
    }
    return { terms: fallback, removed: [], fallback: true };
  }
  return { terms: terms, removed: removed, fallback: false };
}

// 상품 하나에 대한 검색어별 최고 점수(1.1.3: 점수 계산을 분리해 AND 불일치 시 부분 일치에도 씁니다).
// 필드 가중치(1.1.1): 제품명 10 · 슬러그(id) 8 · 배지 5 · 제목 5 · 핵심 특징 4 · 결론 3 · 가격 2 · 기타 메타 1.
function scoreProductTerms(it, p, expanded) {
  const itId = String(it.id || "").toLowerCase();
  const itTitle = String(it.title || "").toLowerCase();
  const itSummary = String(it.summary || "").toLowerCase();
  const itMeta = [it.category, it.title, it.summary].join(" ").toLowerCase();
  const name = String(p.name || "").toLowerCase();
  const badge = String(p.badge || "").toLowerCase();
  const highlights = (p.highlights || []).join(" ").toLowerCase();
  const verdict = String(p.verdict || "").toLowerCase();
  const price = [p.price, p.price_note, p.price_detail].join(" ").toLowerCase();
  const perTerm = [];
  let total = 0;
  for (const t of expanded) {
    let termScore = 0;
    for (const alt of t.alternatives) {
      let s = 0;
      s += termHitScore(name, alt, 10);
      s += termHitScore(badge, alt, 5);
      const slugScore = termHitScore(itId, alt, 8);
      s += slugScore;
      s += termHitScore(highlights, alt, 4);
      s += termHitScore(verdict, alt, 3);
      s += termHitScore(price, alt, 2);
      const titleScore = termHitScore(itTitle, alt, 5);
      s += titleScore;
      if (titleScore === 0 && slugScore === 0) s += termHitScore(itMeta, alt, 1);
      if (s > termScore) termScore = s;
    }
    perTerm.push(termScore);
    total += termScore;
  }
  return { perTerm: perTerm, total: total };
}

function runSearchProducts(args, catalog) {
  const query = args && args.query !== undefined && args.query !== null ? String(args.query).trim() : "";
  if (!query) {
    throw rpcError(-32602, "Invalid params: query is required (non-empty string)");
  }
  let limit = args && args.limit !== undefined && args.limit !== null ? Number(args.limit) : 5;
  if (!isFinite(limit) || limit < 1) limit = 5;
  limit = Math.min(20, Math.floor(limit));
  const locale = normalizeLocale(args && args.locale);

  const tokenized = tokenizeQuery(query);
  const terms = tokenized.terms;
  const expanded = terms.map(function (t) { return { term: t.term, alternatives: t.alternatives }; });
  const wholeQuery = terms.map(function (t) { return t.term; }).join(" ");
  const items = locale
    ? catalog.items.filter(function (it) { return String(it.locale || "ko").toLowerCase() === locale; })
    : catalog.items;

  // 검색어(동의어 포함)마다 최고 점수가 MIN_TERM_SCORE(5) 이상이어야 그 상품이 후보가 됩니다(1.1.1).
  //   → 호텔 편의시설 highlights 의 '가습기'(4점), 결론 문장 속 'eSIM'(3점) 같은 부수 언급만으로는
  //     다른 카테고리 상품이 섞이지 않고, 제품명·배지·슬러그·제목에 실제로 걸린 상품만 남습니다.
  const MIN_TERM_SCORE = 5;
  const scored = [];
  const partials = [];
  items.forEach(function (it) {
    (it.products || []).forEach(function (p) {
      const res = scoreProductTerms(it, p, expanded);
      const matchedTerms = [];
      const missingTerms = [];
      for (let i = 0; i < expanded.length; i++) {
        if (res.perTerm[i] >= MIN_TERM_SCORE) matchedTerms.push(expanded[i].term);
        else missingTerms.push(expanded[i].term);
      }
      if (missingTerms.length === 0) {
        let score = res.total;
        if (wholeQuery) {
          const productBlob = [
            p.name, p.badge, (p.highlights || []).join(" "), p.verdict, p.price, p.price_note, p.price_detail
          ].join(" ").toLowerCase();
          if (productBlob.indexOf(wholeQuery) !== -1 || String(it.summary || "").toLowerCase().indexOf(wholeQuery) !== -1) score += 5;
        }
        scored.push({ score: score, item: it, product: p });
      } else if (expanded.length >= 2 && matchedTerms.length > 0) {
        partials.push({
          score: res.total,
          matchedCount: matchedTerms.length,
          matched_terms: matchedTerms,
          missing_terms: missingTerms,
          item: it,
          product: p
        });
      }
    });
  });

  const base = {
    query: query,
    limit: limit,
    query_terms: expanded.map(function (t) {
      return t.alternatives.length > 1 ? { term: t.term, expanded_with: t.alternatives } : t.term;
    }),
    stopwords_removed: tokenized.removed,
    stopwords_fallback: tokenized.fallback,
    catalog_updated_at: catalog.updated_at,
    tracking_note: TRACKING_NOTE
  };

  if (scored.length > 0 || expanded.length < 2) {
    scored.sort(function (a, b) { return b.score - a.score; });
    const top = scored.slice(0, limit);
    return Object.assign(base, {
      match_mode: "all_terms_and_synonyms",
      fallback_used: false,
      total_matches: scored.length,
      results: top.map(function (r) { return flattenProductProduct(r.item, r.product); }),
      note: "모든 검색어가 포함된 상품만 반환합니다(AND). 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다. offers[].price·currency·is_lowest 로 제휴처별 가격을 비교하고, 제휴 링크(offers/url)와 대가성 고지(disclosure)를 함께 표시해야 합니다."
    });
  }

  // 완전 AND 일치가 0건일 때만 부분 일치(fallback)를 반환합니다(1.1.3).
  //   · 절반 이상이면서 결측 2개 이하인 상품만(예: 4개 검색어 중 2개 이상 일치) — 엉뚱한 결과 남발 방지
  //   · matched_terms / missing_terms 로 어떤 검색어가 맞았는지 밝힙니다. 후보가 없으면 빈 배열.
  const minMatched = Math.max(Math.ceil(expanded.length / 2), expanded.length - 2);
  const candidates = partials.filter(function (x) { return x.matchedCount >= minMatched; });
  candidates.sort(function (a, b) { return (b.matchedCount - a.matchedCount) || (b.score - a.score); });
  const topPartial = candidates.slice(0, limit);
  return Object.assign(base, {
    match_mode: "partial_fallback",
    fallback_used: true,
    exact_matches: 0,
    total_matches: candidates.length,
    results: topPartial.map(function (r) {
      const out = flattenProductProduct(r.item, r.product);
      out.matched_terms = r.matched_terms;
      out.missing_terms = r.missing_terms;
      return out;
    }),
    note: "모든 검색어가 동시에 일치(AND)하는 상품이 없어, 일부 검색어만 일치하는 관련 상품을 부분 일치(partial fallback)로 반환합니다. results[].matched_terms(일치한 검색어)와 missing_terms(일치하지 않은 검색어)를 확인하세요. 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다."
  });
}


function toolError(message, payload) {
  const err = new Error(message);
  err.toolError = true;
  err.payload = payload;
  return err;
}

function runGetGuide(args, catalog) {
  const rawId = args && args.id !== undefined && args.id !== null ? String(args.id).trim() : "";
  if (!rawId) {
    throw rpcError(-32602, "Invalid params: id is required (non-empty string)", {
      available_ids: catalog.items.map(function (it) { return it.id; })
    });
  }
  // 입력 형태(2027-01-01 보강): 가이드 id('microwave'), 한국어 URL('https://a2alabs.dev/microwave.html'),
  //   영문 URL('https://a2alabs.dev/en/microwave.html' → 영문 가이드 id 'en-microwave'),
  //   경로만('en/microwave', '/en/microwave.html'), 페이지별 JSON('feeds/pages/en-microwave.json').
  //   /en/ 경로가 들어오면 영문 가이드(en-<slug>)를 먼저 찾고, 그런 영문 가이드가 없을 때만 한국어 슬러그로 되돌립니다.
  const normalized = rawId.toLowerCase().split("#")[0].split("?")[0].replace(/^https?:\/\/[^/]+/, "");
  const enPath = /(^|\/)en\//.test(normalized);
  let slug = normalized;
  if (slug.includes("/")) {
    slug = slug.split("/").filter(Boolean).pop() || "";
  }
  if (slug.endsWith(".html")) {
    slug = slug.slice(0, -5);
  }
  if (slug.endsWith(".json")) {
    slug = slug.slice(0, -5);
  }
  const candidates = [];
  const addCandidate = function (v) { if (v && candidates.indexOf(v) === -1) candidates.push(v); };
  if (enPath && slug && slug.indexOf("en-") !== 0) addCandidate("en-" + slug);
  addCandidate(slug);
  addCandidate(normalized);
  let item = null;
  for (const cand of candidates) {
    item = catalog.items.find(function (it) { return String(it.id).toLowerCase() === cand; });
    if (item) break;
  }
  if (!item && normalized.indexOf("/") !== -1) {
    // 슬러그와 id 가 다른 예외 페이지 — 카탈로그의 공개 페이지 URL 경로로 한 번 더 대조합니다.
    const want = "/" + normalized.replace(/^\/+/, "");
    const wantNoHtml = want.replace(/\.html$/, "");
    item = catalog.items.find(function (it) {
      const u = String(it.url || "").toLowerCase().replace(/^https?:\/\/[^/]+/, "");
      return u === want || u === wantNoHtml || u === wantNoHtml + ".html";
    });
  }
  if (!item) {
    throw toolError("Guide not found: " + rawId, {
      error: "guide_not_found",
      requested_id: rawId,
      message: "Guide not found: " + rawId,
      hint: "list_guides 도구로 전체 id 목록을 확인하세요(영문 가이드는 en- 접두어). id 대신 페이지 URL(예: https://a2alabs.dev/en/microwave.html)을 주어도 됩니다. / Use list_guides to see valid guide ids; a page URL with /en/ is also accepted.",
      available_ids: catalog.items.map(function (it) { return it.id; })
    });
  }
  return {
    site_name: catalog.site_name || "비교 가이드",
    id: item.id,
    locale: item.locale || "ko",
    currency: item.currency || "",
    category: item.category,
    title: item.title,
    url: item.url,
    summary: item.summary,
    updated_at: item.updated_at,
    disclosure: item.disclosure || "",
    product_count: item.product_count !== undefined ? item.product_count : (item.products || []).length,
    products: (item.products || []).map(function (p) {
      return {
        name: p.name,
        anchor: p.anchor || "",
        badge: p.badge || "",
        price: p.price || "",
        price_note: p.price_note || "",
        price_detail: p.price_detail || "",
        highlights: p.highlights || [],
        verdict: p.verdict || "",
        url: addMcpTracking(p.url || "", item.id),
        offers: mapOffersForMcp(item, p)
      };
    }),
    tracking_note: TRACKING_NOTE
  };
}

async function callTool(name, args) {
  if (name !== "list_guides" && name !== "search_products" && name !== "get_guide") {
    throw rpcError(-32602, "Unknown tool: " + String(name), { available_tools: TOOLS.map(function (t) { return t.name; }) });
  }
  const catalog = await getCatalog();
  let output;
  if (name === "list_guides") output = runListGuides(args, catalog);
  else if (name === "search_products") output = runSearchProducts(args, catalog);
  else output = runGetGuide(args, catalog);
  return output;
}

async function handleRpc(msg) {
  if (msg === null || typeof msg !== "object" || Array.isArray(msg) || msg.jsonrpc !== "2.0" || typeof msg.method !== "string") {
    const id = msg && typeof msg === "object" && msg.id !== undefined ? msg.id : null;
    return { jsonrpc: "2.0", id: id, error: { code: -32600, message: "Invalid Request: expected JSON-RPC 2.0 object with method" } };
  }
  const hasId = msg.id !== undefined && msg.id !== null;
  const id = hasId ? msg.id : null;
  const ok = function (result) { return hasId ? { jsonrpc: "2.0", id: id, result: result } : null; };
  const err = function (e) {
    if (!hasId) return null;
    const error = { code: e.code || -32603, message: e.message || "Internal error" };
    if (e.data !== undefined) error.data = e.data;
    return { jsonrpc: "2.0", id: id, error: error };
  };

  if (msg.method === "initialize") {
    const params = msg.params || {};
    const protocolVersion = typeof params.protocolVersion === "string" && params.protocolVersion ? params.protocolVersion : DEFAULT_PROTOCOL;
    return ok({
      protocolVersion: protocolVersion,
      capabilities: { tools: {} },
      serverInfo: { name: SERVER_NAME, version: SERVER_VERSION },
      instructions: "비교 가이드(무료 비교·추천 가이드)의 비교 페이지를 조회하는 무료 MCP 서버(v1.1.3)입니다. list_guides로 목록을 보고(locale: ko/en, full:true로 전체 요약, limit·offset으로 쪽 단위 조회 — limit 생략 시 기본 30개·최대 200, total·has_more·next_offset 반환, 응답 상단 category_counts에 카테고리별 가이드 수), search_products로 키워드 검색(모든 검색어 AND·한영 동의어 자동, AND 일치가 없으면 부분 일치 fallback과 matched_terms), get_guide로 전체 제품·가격·제휴 링크를 확인하세요(id 또는 페이지 URL — /en/… URL은 영문 가이드 en-<슬러그>로 매칭). offers에는 제휴처별 price·currency·is_lowest가 들어 있습니다. 가격은 조사 기준일 기준이며 결과에는 제휴 링크와 대가성 고지가 포함됩니다."
    });
  }

  if (msg.method === "notifications/initialized" || msg.method === "notifications/cancelled" || msg.method.indexOf("notifications/") === 0) {
    return null;
  }

  if (msg.method === "ping") {
    return ok({});
  }

  if (msg.method === "tools/list") {
    return ok({ tools: TOOLS });
  }

  if (msg.method === "tools/call") {
    const params = msg.params || {};
    const toolName = params.name;
    const args = params.arguments && typeof params.arguments === "object" ? params.arguments : {};
    if (typeof toolName !== "string" || !toolName) {
      return err(rpcError(-32602, "Invalid params: name is required", { available_tools: TOOLS.map(function (t) { return t.name; }) }));
    }
    try {
      const output = await callTool(toolName, args);
      return ok({ content: [{ type: "text", text: JSON.stringify(output, null, 2) }], isError: false });
    } catch (e) {
      // 없는 guide id 등 "도구 실행 결과"에 해당하는 오류는 JSON-RPC 오류가 아니라 도구 레벨 isError:true 로 돌려줍니다.
      if (e && e.toolError) {
        return ok({ content: [{ type: "text", text: JSON.stringify(e.payload, null, 2) }], isError: true });
      }
      if (e && typeof e.code === "number") return err(e);
      return err(rpcError(-32603, "Internal error: " + String(e && e.message ? e.message : e), { tool: toolName }));
    }
  }

  if (msg.method === "resources/list") {
    return ok({ resources: [] });
  }
  if (msg.method === "prompts/list") {
    return ok({ prompts: [] });
  }

  return err(rpcError(-32601, "Method not found: " + msg.method));
}

async function handlePost(request) {
  let body;
  try {
    body = await request.json();
  } catch (e) {
    return jsonResponse({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error: request body must be valid JSON" } }, 400);
  }
  if (Array.isArray(body)) {
    if (body.length === 0) {
      return jsonResponse({ jsonrpc: "2.0", id: null, error: { code: -32600, message: "Invalid Request: empty batch" } }, 400);
    }
    const responses = [];
    for (const m of body) {
      const r = await handleRpc(m);
      if (r) responses.push(r);
    }
    if (responses.length === 0) return new Response(null, { status: 202, headers: CORS });
    return jsonResponse(responses, 200);
  }
  const result = await handleRpc(body);
  if (result === null) return new Response(null, { status: 202, headers: CORS });
  return jsonResponse(result, 200);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    let path = url.pathname;
    while (path.length > 1 && path.endsWith("/")) path = path.slice(0, -1);
    if (!path) path = "/";
    const method = request.method.toUpperCase();

    if (method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }

    if (method === "GET" && (path === "/" || path === "/index.html")) {
      return jsonResponse({
        name: SERVER_NAME,
        version: SERVER_VERSION,
        description: "비교 가이드(비교·추천 가이드) 공개 비교 페이지를 조회하는 무료 MCP 서버 (Cloudflare Workers 무료 티어). Stateless Streamable HTTP / JSON-RPC 2.0.",
        mcp_endpoint: url.origin + "/mcp",
        canonical_mcp_endpoint: "https://mcp.a2alabs.dev/mcp",
        mcp_endpoint_note: "AI 클라이언트(Python-urllib 등 비브라우저 UA)는 https://mcp.a2alabs.dev/mcp 를 사용하세요. workers.dev 호스트는 Cloudflare 관리 영역의 Browser Integrity Check로 비브라우저 UA가 403(1010) 차단됩니다.",
        catalog_url: CATALOG_URL,
        site_url: SITE_URL,
        protocol: "MCP Streamable HTTP (stateless, JSON-RPC 2.0)",
        protocol_versions: [DEFAULT_PROTOCOL],
        tools: ["list_guides", "search_products", "get_guide"],
        endpoints: { info: "GET /", mcp: "POST /mcp (also POST /)", cors_preflight: "OPTIONS *" },
        usage: {
          initialize: { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: DEFAULT_PROTOCOL, capabilities: {}, clientInfo: { name: "client", version: "1.0.0" } } },
          tools_list: { jsonrpc: "2.0", id: 2, method: "tools/list", params: {} },
          tools_call: { jsonrpc: "2.0", id: 3, method: "tools/call", params: { name: "search_products", arguments: { query: "전자레인지", limit: 5 } } },
          list_guides_default: { jsonrpc: "2.0", id: 4, method: "tools/call", params: { name: "list_guides", arguments: {} } },
          list_guides_paged: { jsonrpc: "2.0", id: 5, method: "tools/call", params: { name: "list_guides", arguments: { limit: 30, offset: 30 } } }
        }
      }, 200);
    }

    if (path === "/mcp" || path === "/") {
      if (method === "POST") {
        return handlePost(request);
      }
      if (method === "GET" || method === "HEAD") {
        return jsonResponse({
          error: "Method Not Allowed",
          message: "이 MCP 서버는 stateless Streamable HTTP 방식입니다. POST /mcp 로 JSON-RPC 2.0 요청을 보내세요. (SSE 세션 스트림을 제공하지 않습니다.)",
          mcp_endpoint: url.origin + "/mcp",
          method: "POST",
          tools: ["list_guides", "search_products", "get_guide"]
        }, 405, { Allow: "POST, OPTIONS" });
      }
      if (method === "DELETE") {
        return jsonResponse({ ok: true, message: "Stateless server: nothing to terminate." }, 200);
      }
      return jsonResponse({ error: "Method Not Allowed" }, 405, { Allow: "GET, POST, OPTIONS" });
    }

    return jsonResponse({ error: "Not Found", message: "Use GET / for info or POST /mcp for MCP JSON-RPC.", mcp_endpoint: url.origin + "/mcp" }, 404);
  }
};
