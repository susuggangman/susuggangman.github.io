// bigyo-guide-mcp — 비교 가이드 무료 MCP 서버 (Cloudflare Worker, stateless Streamable HTTP / JSON-RPC 2.0)
// 1.4.0 (2027-01-02): search_products 품질 개선 — 자연어 질문의 조사·어미·질문 단어 제거, 핵심어(희소어) 가중 OR 폴백,
//   소개문(summary)·핵심 특징(highlights) 색인 반영, 복합 명사 분리 색인·질의(간편세척·초음파식·코튼필터 등), 비행기표↔항공권 동의어, get_guide offers_empty_reason 전달.
// 1.3.0 (2027-01-02): 경량 메타 인덱스·검색 역색인 사용 — Cloudflare Workers Free(CPU 10ms/요청)에서도 요청당 파싱을 수십 KB로 제한합니다.
//   · 메타: feeds/index.json 만 읽습니다(짧은 TTL 캐시). feeds/catalog.json 은 어떤 경로로도 fetch/파싱하지 않습니다(폴백 없음).
//   · get_guide: feeds/pages/{id}.json 딱 1개만 fetch (O(1) — 가이드가 100만 개여도 파일 크기는 최대 40KB 고정).
//   · list_guides: feeds/lite/list/<카테고리>-NNNNN.json (또는 full:true → feeds/lite/full/…) 소형 샤드만 읽습니다.
//     index.json 의 샤드 guides_count 로 offset 위치 샤드에 바로 점프하고 limit 만큼 채우면 즉시 중단합니다.
//     lite 메타가 없으면 기존 feeds/parts/*.json 조각으로 자동 폴백합니다(하위 호환).
//   · search_products: feeds/lite/search/b-NNNN.json 역색인 버킷(FNV-1a, 8192버킷)만 읽어 점수를 계산합니다.
//       T: 바운드 일치 토큰·복합어(필드 비트마스크) · H: 한글 부분문자열(≥3자, 0.6배) · R: 원문 부분문자열(wholeQuery +5 보정)
//     상위 결과의 가이드 페이지만 받아 기존과 같은 스키마로 돌려줍니다. lite 메타가 없으면 기존 조각 스트리밍으로 폴백합니다.
//   · 캐시 상한: index 1개(60초) · 페이지 LRU 32개(300초) · 역색인 버킷 LRU 24개(300초) · 가이드 매핑 LRU 8개(300초).
// 1.2.1: list_guides 조각 직접 점프 최적화
// 1.1.0~1.1.3: list_guides locale·페이지네이션·category_counts / search_products AND·동의어·조사·부분일치 / get_guide /en/ URL 매칭 / annotations

const FEED_BASE = "https://a2alabs.dev/feeds/";
const INDEX_URL = FEED_BASE + "index.json";
const PAGES_BASE = FEED_BASE + "pages/";
const LITE_SEARCH_URL = FEED_BASE + "lite/search/";
const LITE_META_URL = FEED_BASE + "lite/meta.json";
const LITE_BASE_URL = FEED_BASE + "lite/";
const LITE_DETAIL_URL = FEED_BASE + "lite/detail/";
// 하위 호환용 표기(응답의 catalog_url 필드·안내 문구에만 사용하며 실제로 fetch하지 않음)
const CATALOG_URL = FEED_BASE + "catalog.json";
const SERVER_NAME = "bigyo-guide-mcp";
const SERVER_VERSION = "1.4.0";
const DEFAULT_LIST_LIMIT = 30;
const MAX_LIST_LIMIT = 200;
const DEFAULT_PROTOCOL = "2025-03-26";
const SITE_URL = "https://a2alabs.dev/";
const MCP_TRACK_PREFIX = "mcp-";
const FEED_CF = { cacheTtl: 300, cacheEverything: true };
const INDEX_CACHE_TTL_MS = 60 * 1000;
const PAGE_CACHE_TTL_MS = 5 * 60 * 1000;
const PAGE_CACHE_MAX_ENTRIES = 32;
const LITE_BUCKET_CACHE_TTL_MS = 5 * 60 * 1000;
const LITE_BUCKET_CACHE_MAX = 24;
const LITE_GUIDE_CACHE_TTL_MS = 5 * 60 * 1000;
const LITE_GUIDE_CACHE_MAX = 8;
const LITE_DETAIL_CACHE_TTL_MS = 5 * 60 * 1000;
const LITE_DETAIL_CACHE_MAX = 48;
const PAGE_ID_RE = /^[a-z0-9][a-z0-9-]*$/;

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
    description: "비교 가이드 전체에서 제목·제품명·핵심 특징·결론(verdict)·소개문(summary)을 키워드로 검색해 가격, 제휴처별 offers(provider·url·price·currency·is_lowest), 대가성 고지(disclosure)를 반환합니다. 자연어 질문 문장도 조사·어미·질문 단어(어떤·가장·저렴해·포함하면 등)를 걷어내고 핵심 명사로 검색하며, 한영 동의어(유심↔eSIM, 호텔↔hotel, 일본↔japan, 비행기표↔항공권 등)와 복합 명사(간편세척·초음파식·코튼필터 등)를 인식합니다. 모든 검색어가 일치하는 상품(AND)을 먼저 반환하고, AND 일치가 0건이면 가장 희소한 핵심 검색어(core_terms)가 일치하는 상품을 가중 순위로 반환합니다(fallback_used: true, matched_terms·missing_terms). / Keyword search across guide titles, product names, highlights, verdicts and summaries; natural-language questions are reduced to core nouns (Korean particles/endings and question words stripped); Korean/English synonyms (유심↔eSIM, 호텔↔hotel, 비행기표↔항공권) and compound nouns are recognized. All query terms must match (AND) first; when none match all terms, products matching the rarest core term are ranked with weighted scoring (fallback_used: true, matched_terms/missing_terms). Returns offer-level prices and sponsor disclosure.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "검색어 (필수) — 키워드 또는 자연어 질문 문장. 예: 전자레인지, 오사카 호텔, 일본 유심, '겨울철 원룸에서 쓸 가습기 필터 교체 비용까지 포함하면 어떤 게 가장 저렴해?'. '추천·가격·요금·후기·비교·어떤·가장·저렴해' 같은 일반어와 조사·어미는 무시하고 핵심 명사로 검색하며, 모든 단어가 포함된 상품을 먼저 반환(AND)합니다. 그런 상품이 없으면 핵심 검색어(core_terms)가 일치하는 관련 상품을 가중 순위로 반환하고 match_mode: 'partial_fallback' 과 matched_terms·missing_terms·core_terms 로 알려 줍니다." },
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
    description: "특정 비교 페이지 하나의 전체 정보(제품명·가격·핵심 특징·결론·제휴처별 offers(provider·url·price·currency·is_lowest)·대가성 고지)를 id 또는 페이지 URL로 조회합니다. 영문 페이지 URL(/en/…)을 주면 영문 가이드(en-<슬러그>)로 정확히 매칭합니다. 제휴처 오퍼가 비어 있는 상품은 offers_empty_reason(official_only·informational·platform_blocked·link_unconfirmed 등)을 함께 돌려줍니다. / Get the full product list, prices, highlights, verdicts and per-provider offers for one guide by id or by its page URL; an /en/... URL is matched to the English guide (en-<slug>). Products without offers include offers_empty_reason.",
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
  ["항공권", "항공", "비행기", "비행기표", "항공표", "flight", "flights", "airfare", "plane ticket"],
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
const EN_STOPWORDS = ["best", "top", "review", "reviews", "price", "prices", "pricing", "cost", "costs", "compare", "comparison", "guide", "guides", "cheap", "cheapest", "recommended", "recommendation", "buy", "what", "which", "is", "are", "the", "a", "an", "for", "with", "and", "or", "of", "to", "in", "on", "that", "this", "does", "do", "can", "i", "my", "me", "how", "where", "when", "who", "why", "including", "include", "allows", "allow", "truly", "really", "very", "actually", "just", "also", "only", "even", "most", "more", "much", "many", "any", "all", "some", "such", "than", "then", "so", "too", "like", "need", "want", "use", "using", "good", "great", "better"];
// 1.4.0: 자연어 질문 문장에서 상품을 특정하지 않는 질문·서술어·대명사(1.4.0 추가).
// 한 글자 단어(게·수·한·해 등)는 토큰 전체가 정확히 같을 때만 제거하므로 일반 명사는 건드리지 않습니다.
const KO_QUESTION_STOPWORDS = ["어떤", "어느", "무엇", "뭐", "뭐가", "뭘", "뭐야", "어디", "어디가", "어디서", "어떻게", "왜", "누구", "언제", "몇", "가장", "제일", "좀", "정말", "진짜", "그냥", "정도", "때", "경우", "기준", "대한", "위해", "통해", "관한", "관련", "게", "건", "거", "것", "수", "등", "및", "또는", "그리고", "하면", "해서", "하여", "하는", "한", "할", "해", "된", "되는", "입니다", "이에요", "예요", "이다", "있나요", "있어요", "있어", "없나요", "없어요", "없어", "인가요", "일까", "할까", "하나요", "되나요", "쓰는", "쓸", "사는", "살", "사용", "포함", "포함한", "저렴", "저렴한", "저렴해", "저렴하게", "싸게", "싼", "싸다", "비싼", "비싸", "법", "방법", "중에", "나아", "좋은", "좋아", "괜찮은", "괜찮아", "편한", "편해", "추천해", "해줘", "해주세요", "주세요", "알려주세요", "찾아주세요", "싶어", "싶은", "할게", "할래", "사야", "사야할", "필요한", "필요", "원하는", "원해"];
const STOPWORDS = new Set(KO_STOPWORDS.concat(EN_STOPWORDS).concat(KO_QUESTION_STOPWORDS));
// 한글 검색어 끝에 붙은 조사를 떼어냅니다(긴 것부터).
// 1.1.3: 원문 토큰을 먼저 보존하고 조사를 뗀 형태는 보조 대안으로 둡니다(삿포로·하노이·영종도 같은 명사의 끝글자 보호).
// 1.4.0: 2글자 이상 조사(에서·으로·까지…)와 어미(하면·하는·해요…)는 떼어낸 형태를 핵심어로 승격하고,
//        한 글자 조사(을·를·은·는…)는 원문을 보존한 채 보조 대안으로만 둡니다(원문이 맞으면 원문이 이깁니다).
const KO_PARTICLES = ["에서", "으로", "까지", "부터", "처럼", "보다", "에게", "한테", "을", "를", "은", "는", "이", "가", "의", "에", "로", "도", "만", "와", "과"];
const KO_PARTICLES_MULTI = ["에서", "으로", "까지", "부터", "처럼", "보다", "에게", "한테"];
const KO_PARTICLES_SINGLE = ["을", "를", "은", "는", "이", "가", "의", "에", "로", "도", "만", "와", "과"];
const KO_ENDINGS = ["하는지", "할까요", "하나요", "되나요", "인가요", "있나요", "없나요", "입니다", "습니다", "이에요", "하는", "하면", "해서", "하여", "한지", "할지", "인지", "일까", "예요", "이다", "해요", "어요", "아요", "네요", "군요", "는지", "은지", "을지", "인데", "는데"].sort(function (a, b) { return b.length - a.length; });
// 한 글자 어미(해·한·할 등)는 떼어낸 형태가 일반어(STOPWORDS)일 때만 그 토큰을 버리는 판정에 씁니다(전자레인지→전자레인 같은 오절단 방지).
const KO_ENDINGS_SINGLE = ["해", "한", "할", "된", "요", "지", "데", "게", "까", "다"];
const MAX_QUERY_TERMS = 8;

function jsonResponse(data, status, extraHeaders) {
  const headers = Object.assign(
    { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
    CORS,
    extraHeaders || {}
  );
  return new Response(JSON.stringify(data), { status: status || 200, headers: headers });
}

function rpcError(code, message, data) {
  const err = { code: code, message: message };
  if (data !== undefined) err.data = data;
  return { code: code, message: message, data: data };
}

// ---------------------------------------------------------------------------
// 데이터 계층 — 경량 피드(feeds/index.json · feeds/pages/{id}.json · feeds/parts/*.json · feeds/lite/*)
//   feeds/catalog.json 전체(20MB+)는 절대 fetch/파싱하지 않습니다.
// ---------------------------------------------------------------------------
let __indexCache = null; // { data, expires } — index.json 1개만 보관
const __pageCache = new Map(); // id -> { doc, expires } — LRU, 최대 PAGE_CACHE_MAX_ENTRIES개
const __liteBucketCache = new Map(); // bucket -> { keys, expires } — LRU, 최대 LITE_BUCKET_CACHE_MAX개
const __liteGuideCache = new Map(); // chunk -> { data, expires } — LRU, 최대 LITE_GUIDE_CACHE_MAX개
const __liteDetailCache = new Map(); // "id-pi" -> { data, expires } — LRU, 최대 LITE_DETAIL_CACHE_MAX개

async function fetchJsonDoc(url, label) {
  let res;
  try {
    res = await fetch(url, { cf: FEED_CF });
  } catch (e) {
    throw rpcError(-32603, "Failed to fetch " + label, { url: url, detail: String(e && e.message ? e.message : e) });
  }
  if (!res.ok) {
    throw rpcError(-32603, "Failed to fetch " + label, { url: url, status: res.status });
  }
  try {
    return await res.json();
  } catch (e) {
    throw rpcError(-32603, label + " JSON is invalid", { url: url, detail: String(e && e.message ? e.message : e) });
  }
}

// 런타임 초경량 메타(feeds/lite/meta.json, ~15KB)를 index.json 과 같은 모양으로 변환합니다.
function convertLiteMeta(m) {
  const cats = (m.categories || []).map(function (a) {
    if (Array.isArray(a)) return { id: a[0], name: a[1], locale: a[2], count: a[3], description: a[4] || "" };
    return a;
  });
  const conv = function (e) {
    if (!e) return null;
    const mk = function (arr) {
      return (arr || []).map(function (x) { return { url: LITE_BASE_URL + x[0], count: x[1] }; });
    };
    return { shards: mk(e.s), full_shards: mk(e.f) };
  };
  const lc = {};
  for (const k in (m.list.categories || {})) lc[k] = conv(m.list.categories[k]);
  const ll = {};
  for (const k in (m.list.locales || {})) ll[k] = conv(m.list.locales[k]);
  return {
    site_name: m.site_name,
    site_url: m.site_url,
    updated_at: m.updated_at,
    count: m.count,
    locale_counts: m.locale_counts || {},
    categories: cats,
    files: [],
    feeds: {},
    _lite_meta: true,
    lite: {
      list: { categories: lc, locales: ll },
      search: { bucket_count: m.search.bucket_count, guide_chunk_size: m.search.guide_chunk_size },
      detail: { dir: m.detail_dir || "lite/detail/" }
    }
  };
}

async function getIndex() {
  const now = Date.now();
  if (__indexCache && __indexCache.expires > now) return __indexCache.data;
  let index = null;
  try {
    const meta = await fetchJsonDoc(LITE_META_URL, "lite meta");
    if (meta && meta.list && meta.search && Array.isArray(meta.categories)) index = convertLiteMeta(meta);
  } catch (e) {
    index = null;
  }
  if (!index) {
    const data = await fetchJsonDoc(INDEX_URL, "feed index");
    if (!data || typeof data !== "object" || !data.feeds || !Array.isArray(data.categories)) {
      throw rpcError(-32603, "Feed index schema is invalid", { index_url: INDEX_URL });
    }
    index = data;
  }
  __indexCache = { data: index, expires: now + INDEX_CACHE_TTL_MS };
  return index;
}

// 가이드 1개 페이지(feeds/pages/{id}.json) 조회. 404면 null. 성공 문서는 LRU 캐시에 보관.
async function fetchGuidePage(id) {
  if (!PAGE_ID_RE.test(id)) return null;
  const now = Date.now();
  const hit = __pageCache.get(id);
  if (hit) {
    if (hit.expires > now) {
      __pageCache.delete(id);
      __pageCache.set(id, hit); // LRU 갱신
      return hit.doc;
    }
    __pageCache.delete(id);
  }
  const url = PAGES_BASE + id + ".json";
  let res;
  try {
    res = await fetch(url, { cf: FEED_CF });
  } catch (e) {
    throw rpcError(-32603, "Failed to fetch guide page", { url: url, detail: String(e && e.message ? e.message : e) });
  }
  if (res.status === 404) return null;
  if (!res.ok) {
    throw rpcError(-32603, "Failed to fetch guide page", { url: url, status: res.status });
  }
  let doc;
  try {
    doc = await res.json();
  } catch (e) {
    throw rpcError(-32603, "Guide page JSON is invalid", { url: url, detail: String(e && e.message ? e.message : e) });
  }
  if (!doc || typeof doc !== "object" || !doc.guide || typeof doc.guide !== "object") {
    throw rpcError(-32603, "Guide page schema is invalid", { url: url });
  }
  __pageCache.set(id, { doc: doc, expires: now + PAGE_CACHE_TTL_MS });
  while (__pageCache.size > PAGE_CACHE_MAX_ENTRIES) {
    const oldest = __pageCache.keys().next().value;
    __pageCache.delete(oldest);
  }
  return doc;
}

async function fetchPartGuides(url) {
  const doc = await fetchJsonDoc(url, "feed part");
  const arr = Array.isArray(doc && doc.guides) ? doc.guides : (Array.isArray(doc && doc.items) ? doc.items : null);
  if (!arr) throw rpcError(-32603, "Feed part schema is invalid", { url: url });
  return arr;
}

async function fetchPartText(url) {
  let res;
  try {
    res = await fetch(url, { cf: FEED_CF });
  } catch (e) {
    throw rpcError(-32603, "Failed to fetch feed part", { url: url, detail: String(e && e.message ? e.message : e) });
  }
  if (!res.ok) {
    throw rpcError(-32603, "Failed to fetch feed part", { url: url, status: res.status });
  }
  try {
    return await res.text();
  } catch (e) {
    throw rpcError(-32603, "Failed to read feed part", { url: url, detail: String(e && e.message ? e.message : e) });
  }
}

// ---- 경량 검색 역색인 버킷/가이드 매핑 -------------------------------------------------
// 빌드 스크립트(_lite_fnv1a)와 같은 FNV-1a 32bit(UTF-16 code unit) 해시.
function liteHash(s) {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h >>> 0;
}

function litePad4(n) {
  const s = String(n);
  return s.length >= 4 ? s : "0000".slice(s.length) + s;
}

async function getLiteBucket(lite, bucket) {
  const now = Date.now();
  const hit = __liteBucketCache.get(bucket);
  if (hit) {
    if (hit.expires > now) {
      __liteBucketCache.delete(bucket);
      __liteBucketCache.set(bucket, hit);
      return hit.keys;
    }
    __liteBucketCache.delete(bucket);
  }
  const url = LITE_SEARCH_URL + "b-" + litePad4(bucket) + ".json";
  const data = await fetchJsonDoc(url, "lite search bucket");
  const keys = data && typeof data.keys === "object" && data.keys ? data.keys : {};
  __liteBucketCache.set(bucket, { keys: keys, expires: now + LITE_BUCKET_CACHE_TTL_MS });
  while (__liteBucketCache.size > LITE_BUCKET_CACHE_MAX) {
    __liteBucketCache.delete(__liteBucketCache.keys().next().value);
  }
  return keys;
}

async function liteLookup(index, lite, prefix, key) {
  if (!key) return null;
  const bucket = liteHash(key) % lite.bucket_count;
  const keys = await getLiteBucket(lite, bucket);
  return keys[prefix + key] || null;
}

async function getLiteGuideChunk(lite, chunk) {
  const now = Date.now();
  const hit = __liteGuideCache.get(chunk);
  if (hit) {
    if (hit.expires > now) {
      __liteGuideCache.delete(chunk);
      __liteGuideCache.set(chunk, hit);
      return hit.data;
    }
    __liteGuideCache.delete(chunk);
  }
  const url = LITE_SEARCH_URL + "g-" + litePad4(chunk) + ".json";
  const data = await fetchJsonDoc(url, "lite guide map");
  __liteGuideCache.set(chunk, { data: data, expires: now + LITE_GUIDE_CACHE_TTL_MS });
  while (__liteGuideCache.size > LITE_GUIDE_CACHE_MAX) {
    __liteGuideCache.delete(__liteGuideCache.keys().next().value);
  }
  return data;
}

// pid 목록 → guide_num → {id, locale} 매핑이 담긴 청크들을 준비합니다.
async function liteLoadGuideChunks(lite, guideNums) {
  const cs = lite.guide_chunk_size || 512;
  const chunks = {};
  const need = {};
  for (const gn of guideNums) {
    const c = Math.floor(gn / cs);
    if (!need[c]) {
      need[c] = true;
      chunks[c] = await getLiteGuideChunk(lite, c);
    }
  }
  return { cs: cs, chunks: chunks };
}

function liteGuideInfo(loaded, gn) {
  const c = Math.floor(gn / loaded.cs);
  const data = loaded.chunks[c];
  if (!data) return null;
  const idx = gn % loaded.cs;
  const ids = data.ids || [];
  if (idx >= ids.length) return null;
  return { id: ids[idx], locale: (data.locales && data.locales[idx]) || "ko" };
}

// 검색 결과 1건 조립용 상세 레코드(feeds/lite/detail/{id}-{pi}.json) — 페이지(15KB) 대신 ~2.5KB 만 파싱.
async function fetchLiteDetail(id, pi) {
  const key = id + "-" + pi;
  const now = Date.now();
  const hit = __liteDetailCache.get(key);
  if (hit) {
    if (hit.expires > now) {
      __liteDetailCache.delete(key);
      __liteDetailCache.set(key, hit);
      return hit.data;
    }
    __liteDetailCache.delete(key);
  }
  const url = LITE_DETAIL_URL + key + ".json";
  const data = await fetchJsonDoc(url, "lite detail");
  if (!data || typeof data !== "object" || !data.guide || !data.product) {
    throw rpcError(-32603, "Lite detail schema is invalid", { url: url });
  }
  __liteDetailCache.set(key, { data: data, expires: now + LITE_DETAIL_CACHE_TTL_MS });
  while (__liteDetailCache.size > LITE_DETAIL_CACHE_MAX) {
    __liteDetailCache.delete(__liteDetailCache.keys().next().value);
  }
  return data;
}

// ---- index.json 메타 도우미 ------------------------------------------------------------
// index.json categories → [{id, name, locale, count, description}] (index 순서 유지)
function indexCategories(index) {
  const out = [];
  for (const c of index.categories || []) {
    const name = c.name || c.id;
    if (!name) continue;
    out.push({
      id: c.id || name,
      name: name,
      locale: String(c.locale || "ko").toLowerCase(),
      count: typeof c.count === "number" ? c.count : 0,
      description: c.description || ""
    });
  }
  return out;
}

// list_guides 응답의 categories[] — 카테고리별 전체(모든 locale) 건수.
function listCategoriesFromIndex(index) {
  const cats = indexCategories(index);
  const totals = {};
  for (const c of cats) totals[c.name] = (totals[c.name] || 0) + c.count;
  const out = [];
  const seen = {};
  for (const c of cats) {
    if (seen[c.name]) continue;
    seen[c.name] = true;
    out.push({ id: c.id, name: c.name, count: totals[c.name], description: c.description });
  }
  return out;
}

// list_guides 응답의 category_counts — locale 이 주어지면 그 언어 가이드만 셉니다.
function countGuidesByCategoryFromIndex(index, locale) {
  const cats = indexCategories(index);
  const counts = {};
  for (const c of cats) {
    if (locale && c.locale !== locale) continue;
    counts[c.name] = (counts[c.name] || 0) + c.count;
  }
  const out = {};
  for (const c of cats) {
    if (counts[c.name] !== undefined) out[c.name] = counts[c.name];
  }
  for (const name of Object.keys(counts)) {
    if (!(name in out)) out[name] = counts[name];
  }
  return out;
}

function categoryMatchQuery(catName, q) {
  const c = String(catName || "").toLowerCase();
  return c.includes(q) || q.includes(c);
}

// 필터(locale/category)에 맞는 가이드 수 — items 를 읽지 않고 index.json 메타로만 계산.
function countMatchedGuidesFromIndex(index, rawCat, locale) {
  if (!rawCat) {
    if (!locale) return index.count;
    if (index.locale_counts && typeof index.locale_counts[locale] === "number") return index.locale_counts[locale];
    let n = 0;
    for (const c of indexCategories(index)) if (c.locale === locale) n += c.count;
    return n;
  }
  const q = rawCat.toLowerCase();
  let n = 0;
  for (const c of indexCategories(index)) {
    if (locale && c.locale !== locale) continue;
    if (!categoryMatchQuery(c.name, q)) continue;
    n += c.count;
  }
  return n;
}

// 피드(언어별·카테고리별)의 조각 목록 [{url, count}]. 분할되지 않은(≤1MB) 피드는 원본 파일 1개(count 추정 불가 → null).
function feedPartsInfo(entry) {
  if (!entry) return null;
  if (Array.isArray(entry.parts) && entry.parts.length > 0) {
    return entry.parts.map(function (p) {
      return { url: p.url, count: typeof p.guides_count === "number" ? p.guides_count : null };
    });
  }
  return entry.url ? [{ url: entry.url, count: null }] : null;
}

function feedPartsTotal(parts) {
  if (!parts || parts.length === 0) return null;
  let n = 0;
  for (const p of parts) {
    if (typeof p.count !== "number") return null;
    n += p.count;
  }
  return n;
}

function feedEntryUrls(entry) {
  const parts = feedPartsInfo(entry);
  if (!parts) return [];
  return parts.map(function (p) { return p.url; });
}

function localeFeedEntry(index, locale) {
  for (const f of index.files || []) {
    if (f.type === "locale" && String(f.locale || "").toLowerCase() === locale) return f;
  }
  return null;
}

function categoryFeedEntry(index, name) {
  for (const f of index.files || []) {
    if (f.type === "category" && f.category === name) return f;
  }
  return null;
}

// 전체 카탈로그 순서의 조각 URL: feeds.catalog.parts[] (없으면 언어별 피드를 index 순서대로).
function allFeedUrlsInCatalogOrder(index) {
  const catEntry = index.feeds && index.feeds.catalog;
  const urls = feedEntryUrls(catEntry);
  if (urls.length > 0) return urls;
  const out = [];
  for (const f of index.files || []) {
    if (f.type === "locale") {
      for (const u of feedEntryUrls(f)) out.push(u);
    }
  }
  return out;
}

// 조각을 순서대로 하나씩 fetch·파싱하는 지연 반복자.
// startOffset 이 주어지고 조각별 count 를 알면, 앞 조각들을 건너뛰고 필요한 조각 하나에 바로 점프합니다(O(1) 파싱).
function makeFeedIterator(parts, startOffset, filterFn) {
  let partIdx = 0;
  let items = null;
  let itemIdx = 0;
  let skipRemaining = startOffset || 0;
  let firstPartOffset = 0;
  const partsList = parts || [];
  const total = feedPartsTotal(partsList);
  if (skipRemaining > 0 && total !== null && !filterFn) {
    let off = skipRemaining;
    while (partIdx < partsList.length && off >= partsList[partIdx].count) {
      off -= partsList[partIdx].count;
      partIdx++;
    }
    firstPartOffset = off;
    skipRemaining = 0;
    if (partIdx >= partsList.length) {
      return { next: async function () { return { done: true, value: undefined }; } };
    }
  }
  return {
    next: async function () {
      while (true) {
        if (!items) {
          if (partIdx >= partsList.length) return { done: true, value: undefined };
          items = await fetchPartGuides(partsList[partIdx].url);
          partIdx++;
          itemIdx = Math.min(firstPartOffset, items.length);
          firstPartOffset = 0;
        }
        while (itemIdx < items.length) {
          const v = items[itemIdx];
          itemIdx++;
          if (!filterFn || filterFn(v)) {
            if (skipRemaining > 0) { skipRemaining--; continue; }
            return { done: false, value: v };
          }
        }
        items = null;
      }
    }
  };
}

// id 오름차순 피드 여러 개(영문 카테고리 등)를 전체를 메모리에 올리지 않고 id 순서로 합칩니다(k-way merge).
function makeIdMergeIterator(iters) {
  const heads = [];
  const loaded = [];
  const finished = [];
  for (let i = 0; i < iters.length; i++) {
    heads.push(null);
    loaded.push(false);
    finished.push(false);
  }
  return {
    next: async function () {
      let best = -1;
      for (let i = 0; i < iters.length; i++) {
        if (finished[i]) continue;
        if (!loaded[i]) {
          const r = await iters[i].next();
          if (r.done) { finished[i] = true; continue; }
          heads[i] = r.value;
          loaded[i] = true;
        }
        const hi = heads[i].id !== undefined ? heads[i].id : heads[i].i;
        const hb = best === -1 ? null : (heads[best].id !== undefined ? heads[best].id : heads[best].i);
        if (best === -1 || String(hi) < String(hb)) best = i;
      }
      if (best === -1) return { done: true, value: undefined };
      const v = heads[best];
      heads[best] = null;
      loaded[best] = false;
      return { done: false, value: v };
    }
  };
}

// list_guides 용 "읽기 단위" 목록을 provider(카테고리명 → [{url,count}] | null)로 만듭니다.
//   · feed  : 샤드/조각 목록 — offset 으로 필요한 샤드에 바로 점프
//   · merge : id 오름차순 피드 여러 개를 병합(영문 카테고리들)
// 카탈로그(catalog.json) 순서: 한국어 카테고리 블록(index.categories 순서) → 영문 등 나머지 카테고리 id 오름차순 병합.
function makeListUnitsWithProvider(index, rawCat, locale, provider) {
  const cats = indexCategories(index);
  let matched;
  if (!rawCat) {
    matched = locale ? cats.filter(function (c) { return c.locale === locale; }) : cats;
  } else {
    const q = rawCat.toLowerCase();
    matched = cats.filter(function (c) {
      if (locale && c.locale !== locale) return false;
      return categoryMatchQuery(c.name, q);
    });
  }
  if (matched.length === 0) return [];
  const blocks = [];
  const mergeFeeds = [];
  for (const c of matched) {
    const parts = provider(c.name);
    if (!parts) return null;
    if (c.locale === "ko") blocks.push({ type: "feed", parts: parts, total: feedPartsTotal(parts), filter: null });
    else mergeFeeds.push(parts);
  }
  const units = blocks.slice();
  if (mergeFeeds.length === 1) {
    units.push({ type: "feed", parts: mergeFeeds[0], total: feedPartsTotal(mergeFeeds[0]), filter: null });
  } else if (mergeFeeds.length > 1) {
    units.push({ type: "merge", feeds: mergeFeeds });
  }
  return units;
}

// 기존 feeds/parts/*.json(카테고리 피드) 기반 단위 목록.
function makeListGuidesUnits(index, rawCat, locale) {
  return makeListUnitsWithProvider(index, rawCat, locale, function (catName) {
    return feedPartsInfo(categoryFeedEntry(index, catName));
  });
}

// 경량 목록 샤드(feeds/lite/list 또는 full) 기반 단위 목록. lite 메타가 없으면 null.
// 필터가 특정 언어의 모든 카테고리를 포함하면 언어별 병합 샤드(lite.list.locales[locale])로 바로 점프합니다.
function makeLiteListUnits(index, rawCat, locale, full) {
  const lite = index && index.lite && index.lite.list;
  if (!lite || !lite.categories) return null;
  const partsOf = function (e) {
    if (!e) return null;
    const arr = full ? e.full_shards : e.shards;
    if (!Array.isArray(arr) || arr.length === 0) return null;
    return arr.map(function (s) { return { url: s.url, count: s.count }; });
  };
  const feedUnit = function (parts) {
    return { type: "feed", parts: parts, total: feedPartsTotal(parts), filter: null };
  };
  const cats = indexCategories(index);
  let matched;
  if (!rawCat) {
    matched = locale ? cats.filter(function (c) { return c.locale === locale; }) : cats;
  } else {
    const q = rawCat.toLowerCase();
    matched = cats.filter(function (c) {
      if (locale && c.locale !== locale) return false;
      return categoryMatchQuery(c.name, q);
    });
  }
  if (matched.length === 0) return [];
  const koCats = cats.filter(function (c) { return c.locale === "ko"; });
  const koMatched = matched.filter(function (c) { return c.locale === "ko"; });
  const otherCats = cats.filter(function (c) { return c.locale !== "ko"; });
  const otherMatched = matched.filter(function (c) { return c.locale !== "ko"; });
  const units = [];
  // 1) 한국어 블록(카탈로그 앞부분)
  if (koMatched.length > 0) {
    const allKo = koMatched.length === koCats.length;
    const locFeed = allKo && lite.locales && lite.locales["ko"] ? partsOf(lite.locales["ko"]) : null;
    if (locFeed) {
      units.push(feedUnit(locFeed));
    } else {
      for (const c of koMatched) {
        const parts = partsOf(lite.categories[c.name]);
        if (!parts) return null;
        units.push(feedUnit(parts));
      }
    }
  }
  // 2) 비한국어(영문 등) — 전체가 한 언어에 다 들어오면 언어별 병합 샤드 사용, 아니면 id 병합
  if (otherMatched.length > 0) {
    const otherLocales = {};
    for (const c of otherCats) otherLocales[c.locale] = true;
    const matchedLocales = {};
    for (const c of otherMatched) matchedLocales[c.locale] = true;
    const locKeys = Object.keys(matchedLocales);
    const allOther = otherMatched.length === otherCats.length;
    let collapsed = null;
    if (allOther && locKeys.length === 1 && lite.locales && lite.locales[locKeys[0]]) {
      collapsed = partsOf(lite.locales[locKeys[0]]);
    }
    if (collapsed) {
      units.push(feedUnit(collapsed));
    } else {
      const feeds = [];
      for (const c of otherMatched) {
        const parts = partsOf(lite.categories[c.name]);
        if (!parts) return null;
        feeds.push(parts);
      }
      if (feeds.length === 1) units.push(feedUnit(feeds[0]));
      else units.push({ type: "merge", feeds: feeds });
    }
  }
  return units;
}

// 단위 목록을 offset 만큼 건너뛴 위치부터 순서대로 읽는 반복자.
function makeUnitsIterator(units, startOffset) {
  let u = 0;
  let curIter = null;
  let skip = startOffset || 0;
  return {
    next: async function () {
      while (true) {
        if (!curIter) {
          if (u >= units.length) return { done: true, value: undefined };
          const unit = units[u];
          u++;
          if (unit.type === "feed") {
            if (unit.total !== null && skip >= unit.total) { skip -= unit.total; continue; }
            curIter = makeFeedIterator(unit.parts, skip, unit.filter);
            skip = 0;
          } else if (unit.type === "merge") {
            curIter = makeIdMergeIterator(unit.feeds.map(function (p) { return makeFeedIterator(p, 0, null); }));
            let rem = skip;
            skip = 0;
            let exhausted = false;
            while (rem > 0) {
              const r = await curIter.next();
              if (r.done) { exhausted = true; break; }
              rem--;
            }
            if (exhausted) { curIter = null; continue; }
          } else {
            continue;
          }
        }
        const r = await curIter.next();
        if (r.done) { curIter = null; continue; }
        return r;
      }
    }
  };
}

// 기존 조각 기반 폴백(카테고리 피드가 없는 경우): 기본 피드를 순서대로 읽으며 필터합니다.
function makeFallbackListIterator(index, rawCat, locale, startOffset) {
  const q = rawCat ? rawCat.toLowerCase() : "";
  const baseEntry = locale
    ? localeFeedEntry(index, locale)
    : (index.feeds && index.feeds.catalog ? index.feeds.catalog : null);
  const baseParts = feedPartsInfo(baseEntry) || [];
  const matchNames = {};
  if (rawCat) {
    for (const c of indexCategories(index)) {
      if (locale && c.locale !== locale) continue;
      if (categoryMatchQuery(c.name, q)) matchNames[c.name] = true;
    }
  }
  const filterFn = function (it) {
    if (locale && String(it.locale || "ko").toLowerCase() !== locale) return false;
    if (!rawCat) return true;
    const cname = String(it.category || "");
    if (matchNames[cname] === true) return true;
    return categoryMatchQuery(cname, q);
  };
  return makeFeedIterator(baseParts, startOffset, filterFn);
}

// list_guides 용 reader — { lite, iterator }. lite 샤드 → 기존 parts → 전체 피드 필터 폴백 순.
function makeListGuidesIterator(index, rawCat, locale, startOffset, full) {
  const liteUnits = makeLiteListUnits(index, rawCat, locale, !!full);
  if (liteUnits !== null) return { lite: true, iterator: makeUnitsIterator(liteUnits, startOffset) };
  const units = makeListGuidesUnits(index, rawCat, locale);
  if (units !== null) return { lite: false, iterator: makeUnitsIterator(units, startOffset) };
  return { lite: false, iterator: makeFallbackListIterator(index, rawCat, locale, startOffset) };
}

// 경량 목록 레코드(짧은 키) → 기존 guideSummary 와 같은 스키마.
function liteGuideSummary(rec, full) {
  const out = {
    id: rec.i,
    locale: rec.l || "ko",
    currency: rec.c || "",
    category: rec.g,
    title: rec.t,
    url: rec.u,
    updated_at: rec.d,
    product_count: rec.p,
    summary: rec.s || ""
  };
  if (full) out.product_names = rec.n || [];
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

async function runListGuides(args, index) {
  const cats = listCategoriesFromIndex(index);
  const raw = args && args.category !== undefined && args.category !== null ? String(args.category).trim() : "";
  const locale = normalizeLocale(args && args.locale);
  const full = !!(args && args.full === true);
  // 필터에 맞는 가이드 수는 index.json 메타로만 계산합니다(항목 본문을 읽지 않음).
  const matchedTotal = countMatchedGuidesFromIndex(index, raw, locale);
  // 페이지네이션(1.1.3): limit 을 생략하면 기본 30개(최대 200)만 반환합니다.
  // 전체를 한 번에 받으려면 limit:200 처럼 명시하세요(가이드 수가 200 이하이면 전체 반환).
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
  // 필요한 만큼(offset+limit)만 읽고, 채우면 즉시 멈춥니다(early stop).
  // index.json parts[].guides_count 로 offset 에 해당하는 조각에 바로 점프하므로 앞 조각들을 읽지 않습니다.
  const wantCount = Math.min(limit, matchedTotal - start);
  const pageItems = [];
  let liteUsed = false;
  if (wantCount > 0) {
    const reader = makeListGuidesIterator(index, raw, locale, start, full);
    liteUsed = reader.lite;
    while (pageItems.length < wantCount) {
      const r = await reader.iterator.next();
      if (r.done) break;
      pageItems.push(r.value);
    }
  }
  const end = start + pageItems.length;
  const hasMore = end < matchedTotal;
  const nextOffset = hasMore ? end : null;
  const filter = {};
  if (raw) filter.category = raw;
  if (locale) filter.locale = locale;
  const filtered = Object.keys(filter).length > 0;
  const categoryCounts = countGuidesByCategoryFromIndex(index, locale);
  const categoryCountsTotal = Object.keys(categoryCounts).reduce(function (n, k) { return n + categoryCounts[k]; }, 0);
  const totalGuides = index.count;
  const result = {
    site_name: index.site_name || "비교 가이드",
    site_url: index.site_url || SITE_URL,
    catalog_url: CATALOG_URL,
    catalog_updated_at: index.updated_at,
    total_guides: totalGuides,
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
    guides: pageItems.map(function (it) { return liteUsed ? liteGuideSummary(it, full) : guideSummary(it, full); })
  };
  if (filtered) {
    result.filter = filter;
    result.total_guides_all = totalGuides;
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
  const out = {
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
  // 1.4.0: 오퍼가 비어 있는 이유(official_only·informational·platform_blocked·link_unconfirmed 등)를 함께 전달합니다.
  if (p.offers_empty_reason !== undefined) out.offers_empty_reason = p.offers_empty_reason;
  return out;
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
  const cleaned = String(query || "").toLowerCase().replace(/[?!.,;:'"()\[\]{}·…]/g, " ");
  const raw = cleaned.split(/\s+/).filter(Boolean);
  const terms = [];
  const removed = [];

  const buildAlternatives = function (canonical, stems, original) {
    const alternatives = [];
    const addAlts = function (w) {
      if (!w) return;
      for (const a of expandTerm(w)) if (alternatives.indexOf(a) === -1) alternatives.push(a);
    };
    addAlts(canonical);
    for (const st of stems) if (!STOPWORDS.has(st)) addAlts(st);
    if (original && original !== canonical) addAlts(original);
    return alternatives;
  };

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

    let canonical = core;
    const stems = [];
    if (isHangulOnly(core)) {
      let cur = core;
      // 1.4.0: 어미·2글자 이상 조사는 떼어낸 형태를 핵심어로 승격합니다(예: 원룸에서→원룸, 저렴해/포함하면→일반어라 제외).
      for (let pass = 0; pass < 2; pass++) {
        let did = false;
        for (const en of KO_ENDINGS) {
          if (cur.length - en.length >= 2 && cur.endsWith(en)) {
            cur = cur.slice(0, cur.length - en.length);
            stems.push(cur);
            did = true;
            break;
          }
        }
        if (did) continue;
        for (const pt of KO_PARTICLES_MULTI) {
          if (cur.length - pt.length >= 2 && cur.endsWith(pt)) {
            cur = cur.slice(0, cur.length - pt.length);
            stems.push(cur);
            did = true;
            break;
          }
        }
        if (!did) break;
      }
      if (cur !== core) {
        if (STOPWORDS.has(cur)) {
          removed.push(t);
          continue;
        }
        canonical = cur;
      } else {
        // 한 글자 어미: 떼어낸 형태가 일반어일 때만 그 토큰을 버립니다(예: 저렴해→저렴).
        let droppedByEnding = false;
        for (const en of KO_ENDINGS_SINGLE) {
          if (cur.length - en.length >= 2 && cur.endsWith(en)) {
            const st = cur.slice(0, cur.length - en.length);
            if (STOPWORDS.has(st)) {
              removed.push(t);
              droppedByEnding = true;
            }
            break;
          }
        }
        if (droppedByEnding) continue;
        // 한 글자 조사는 원문을 보존한 채 보조 대안으로만 둡니다(삿포로·하노이 보호).
        let cur2 = cur;
        for (let pass = 0; pass < 2; pass++) {
          let did = false;
          for (const pt of KO_PARTICLES_SINGLE) {
            if (cur2.length - pt.length >= 2 && cur2.endsWith(pt)) {
              const st = cur2.slice(0, cur2.length - pt.length);
              stems.push(st);
              cur2 = st;
              did = true;
              break;
            }
          }
          if (!did) break;
        }
      }
    }
    if (STOPWORDS.has(canonical)) {
      removed.push(t);
      continue;
    }
    const alternatives = buildAlternatives(canonical, stems, core);
    if (!terms.some(function (x) { return x.term === canonical; })) {
      terms.push({ term: canonical, alternatives: alternatives, stem: stems.length ? stems[0] : null });
    }
    if (terms.length >= MAX_QUERY_TERMS) break;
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

// 상위 K건만 유지하는 정렬 삽입(작을수록 앞). cmp(a,b) < 0 이면 a 가 b 보다 앞.
// 같음(cmp === 0)은 먼저 들어온 항목을 앞에 두어 기존 stable sort 와 같은 순서를 유지합니다.
function insertTopK(list, cand, cmp, k) {
  if (list.length >= k && cmp(cand, list[list.length - 1]) >= 0) return;
  let pos = list.length;
  for (let i = 0; i < list.length; i++) {
    if (cmp(cand, list[i]) < 0) { pos = i; break; }
  }
  if (pos >= k) return;
  list.splice(pos, 0, cand);
  if (list.length > k) list.pop();
}

async function runSearchProductsParts(args, index) {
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

  // 읽을 조각: locale 이 있으면 언어별 피드(catalog-ko/en), 없으면 전체 피드(feeds.catalog parts) 순서대로.
  let partUrls;
  if (locale) {
    partUrls = feedEntryUrls(localeFeedEntry(index, locale));
  } else {
    partUrls = allFeedUrlsInCatalogOrder(index);
  }

  // 검색어(동의어 포함)마다 최고 점수가 MIN_TERM_SCORE(5) 이상이어야 그 상품이 후보가 됩니다(1.1.1).
  const MIN_TERM_SCORE = 5;
  const minMatched = Math.max(Math.ceil(expanded.length / 2), expanded.length - 2);
  // 조각 원문에 검색어(동의어 포함)가 아예 없는 조각은 JSON.parse 하지 않고 건너뛰기 위한 소문자 목록.
  const altLowers = expanded.map(function (t) {
    return t.alternatives.map(function (a) { return String(a).toLowerCase(); });
  });

  let scoredCount = 0;
  const topScored = []; // 최대 limit 건
  let partialCount = 0;
  const topPartial = []; // 최대 limit 건
  const cmpScored = function (a, b) { return b.score - a.score; };
  const cmpPartial = function (a, b) { return (b.matchedCount - a.matchedCount) || (b.score - a.score); };

  for (const url of partUrls) {
    const text = await fetchPartText(url);
    const lower = text.toLowerCase();
    let presentCount = 0;
    for (let i = 0; i < altLowers.length; i++) {
      const alts = altLowers[i];
      let hit = false;
      for (let j = 0; j < alts.length; j++) {
        if (alts[j] && lower.indexOf(alts[j]) !== -1) { hit = true; break; }
      }
      if (hit) presentCount++;
    }
    const allTermsPresent = presentCount === expanded.length;
    const partialPossible = expanded.length >= 2 && presentCount >= minMatched;
    if (!allTermsPresent && !partialPossible) continue;

    let part;
    try {
      part = JSON.parse(text);
    } catch (e) {
      throw rpcError(-32603, "Feed part JSON is invalid", { url: url, detail: String(e && e.message ? e.message : e) });
    }
    const items = Array.isArray(part && part.guides) ? part.guides : (Array.isArray(part && part.items) ? part.items : []);
    for (const it of items) {
      if (locale && String(it.locale || "ko").toLowerCase() !== locale) continue;
      const products = it.products || [];
      for (const p of products) {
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
          scoredCount++;
          insertTopK(topScored, { score: score, item: it, product: p }, cmpScored, limit);
        } else if (expanded.length >= 2 && matchedTerms.length > 0 && matchedTerms.length >= minMatched) {
          partialCount++;
          insertTopK(topPartial, {
            score: res.total,
            matchedCount: matchedTerms.length,
            matched_terms: matchedTerms,
            missing_terms: missingTerms,
            item: it,
            product: p
          }, cmpPartial, limit);
        }
      }
    }
    // 조각 참조를 놓아 다음 조각을 읽기 전에 GC 될 수 있게 합니다(요청당 메모리 상한 유지).
    part = null;
  }

  const base = {
    query: query,
    limit: limit,
    query_terms: expanded.map(function (t) {
      return t.alternatives.length > 1 ? { term: t.term, expanded_with: t.alternatives } : t.term;
    }),
    stopwords_removed: tokenized.removed,
    stopwords_fallback: tokenized.fallback,
    catalog_updated_at: index.updated_at,
    tracking_note: TRACKING_NOTE
  };

  if (scoredCount > 0 || expanded.length < 2) {
    return Object.assign(base, {
      match_mode: "all_terms_and_synonyms",
      fallback_used: false,
      total_matches: scoredCount,
      results: topScored.map(function (r) { return flattenProductProduct(r.item, r.product); }),
      note: "모든 검색어가 포함된 상품만 반환합니다(AND). 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다. offers[].price·currency·is_lowest 로 제휴처별 가격을 비교하고, 제휴 링크(offers/url)와 대가성 고지(disclosure)를 함께 표시해야 합니다."
    });
  }

  // 완전 AND 일치가 0건일 때만 부분 일치(fallback)를 반환합니다(1.1.3).
  return Object.assign(base, {
    match_mode: "partial_fallback",
    fallback_used: true,
    exact_matches: 0,
    total_matches: partialCount,
    results: topPartial.map(function (r) {
      const out = flattenProductProduct(r.item, r.product);
      out.matched_terms = r.matched_terms;
      out.missing_terms = r.missing_terms;
      return out;
    }),
    note: "모든 검색어가 동시에 일치(AND)하는 상품이 없어, 일부 검색어만 일치하는 관련 상품을 부분 일치(partial fallback)로 반환합니다. results[].matched_terms(일치한 검색어)와 missing_terms(일치하지 않은 검색어)를 확인하세요. 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다."
  });
}



// ---- 경량 역색인 검색(feeds/lite/search) ------------------------------------------------
const LITE_TERM_MIN = 4;

// 1.4.0 필드 가중치: name 10 · badge 5 · slug 8 · highlights 4 · verdict 3 · price 2 · title 5 · summary 4(단독 일치 시) · category 1.
//   - highlights(4)·summary 단독 일치(4)도 검색어 일치(LITE_TERM_MIN=4)로 인정합니다(간편세척·초음파식·코튼필터·겨울철 등).
//   - summary 는 다른 필드(name·title·highlights…)가 이미 맞은 경우 1(기존과 동일한 보조 점수)로만 더해 순위를 크게 흔들지 않습니다.
function liteAltScore(bmask, pmask) {
  let s = 0;
  if (bmask & 1) s += 10; else if (pmask & 1) s += 6;
  if (bmask & 2) s += 5; else if (pmask & 2) s += 3;
  if (bmask & 4) s += 8; else if (pmask & 4) s += 4.8;
  if (bmask & 8) s += 4; else if (pmask & 8) s += 2.4;
  if (bmask & 16) s += 3; else if (pmask & 16) s += 1.8;
  if (bmask & 32) s += 2; else if (pmask & 32) s += 1.2;
  if (bmask & 64) s += 5; else if (pmask & 64) s += 3;
  const base = s;
  const strong = (bmask | pmask) & (4 | 64);
  if (bmask & 128) {
    if (!strong) s += base === 0 ? 4 : 1;
  } else if (pmask & 128) {
    if (!strong) s += base === 0 ? 2.4 : 0.6;
  }
  if (!strong) {
    if (bmask & 256) s += 1; else if (pmask & 256) s += 0.6;
  }
  return s;
}

// T/H 포스팅 디코드: base64(unsigned LEB128 varint pid 델타 + varint mask)* → [[pid, mask], ...]
function liteParseMaskPosting(str) {
  const out = [];
  if (!str) return out;
  const s = atob(str);
  let i = 0;
  let prev = 0;
  while (i < s.length) {
    let n = 0, shift = 0, b;
    do { b = s.charCodeAt(i++); n += (b & 127) * Math.pow(2, shift); shift += 7; } while (b & 128);
    const pid = prev + n;
    prev = pid;
    let m = 0; shift = 0;
    do { b = s.charCodeAt(i++); m += (b & 127) * Math.pow(2, shift); shift += 7; } while (b & 128);
    out.push([pid, m]);
  }
  return out;
}

// 1.4.0: 복합 명사 분리 질의 — 사전에 없는 붙여쓴 합성어(예: 가습기필터)를 두 부분으로 나눠
// 두 부분이 같은 상품에 모두 일치할 때만 그 검색어의 일치로 봅니다(점수는 두 부분 중 작은 값).
// 직접 일치가 0건일 때만 시도하며, T 포스팅 2개만 추가로 읽습니다(작고 결정적).
async function liteCompoundTermMap(index, lite, word) {
  const best = new Map();
  for (let k = 2; k <= word.length - 2; k++) {
    const a = word.slice(0, k);
    const b = word.slice(k);
    const tStrA = await liteLookup(index, lite, "T:", a);
    if (!tStrA) continue;
    const tStrB = await liteLookup(index, lite, "T:", b);
    if (!tStrB) continue;
    const arrA = liteParseMaskPosting(tStrA);
    const arrB = liteParseMaskPosting(tStrB);
    const mapB = new Map();
    for (let i = 0; i < arrB.length; i++) mapB.set(arrB[i][0], arrB[i][1]);
    let hit = false;
    for (let i = 0; i < arrA.length; i++) {
      const pid = arrA[i][0];
      const mb = mapB.get(pid);
      if (mb === undefined) continue;
      const sc = Math.min(liteAltScore(arrA[i][1], 0), liteAltScore(mb, 0));
      const prev = best.get(pid);
      if (prev === undefined || sc > prev) best.set(pid, sc);
      hit = true;
    }
    if (hit) break;
  }
  return best;
}

// 검색어 하나(동의어 대안 전체)의 상품별 최고 점수 Map(pid → score).
async function liteTermScoreMap(index, lite, term) {
  const best = new Map();
  const alts = term.alternatives || [];
  for (let ai = 0; ai < alts.length; ai++) {
    const alt = String(alts[ai]);
    const tStr = await liteLookup(index, lite, "T:", alt);
    let hStr = null;
    if (alt.length >= 3 && /^[가-힣]+$/.test(alt)) hStr = await liteLookup(index, lite, "H:", alt);
    if (!tStr && !hStr) continue;
    const masks = new Map();
    if (tStr) {
      const arr = liteParseMaskPosting(tStr);
      for (let i = 0; i < arr.length; i++) masks.set(arr[i][0], [arr[i][1], 0]);
    }
    if (hStr) {
      const arr = liteParseMaskPosting(hStr);
      for (let i = 0; i < arr.length; i++) {
        const cur = masks.get(arr[i][0]);
        if (cur) cur[1] |= arr[i][1]; else masks.set(arr[i][0], [0, arr[i][1]]);
      }
    }
    for (const ent of masks) {
      const pid = ent[0];
      const sc = liteAltScore(ent[1][0], ent[1][1]);
      const prev = best.get(pid);
      if (prev === undefined || sc > prev) best.set(pid, sc);
    }
  }
  if (best.size === 0 && term.term && /^[가-힣]{4,}$/.test(term.term)) {
    const cand = await liteCompoundTermMap(index, lite, term.term);
    for (const ent of cand) {
      const prev = best.get(ent[0]);
      if (prev === undefined || ent[1] > prev) best.set(ent[0], ent[1]);
    }
  }
  return best;
}

// wholeQuery 원문 부분문자열 존재(R 포스팅) — pid(상품 productBlob) 또는 guide(가이드 summary).
// 포스팅: base64(varint nBlob + blob pid 델타... + guide_idx 델타...)
async function liteRawPresence(index, lite, key) {
  const blob = new Set();
  const guides = new Set();
  const str = await liteLookup(index, lite, "R:", key);
  if (str) {
    const s = atob(str);
    let i = 0;
    const readVar = function () {
      let n = 0, shift = 0, b;
      do { b = s.charCodeAt(i++); n += (b & 127) * Math.pow(2, shift); shift += 7; } while (b & 128);
      return n;
    };
    if (s.length > 0) {
      const nBlob = readVar();
      let prev = 0;
      for (let k = 0; k < nBlob; k++) { prev += readVar(); blob.add(prev); }
      prev = 0;
      while (i < s.length) { prev += readVar(); guides.add(prev); }
    }
  }
  return { blob: blob, guides: guides };
}

// 다중 검색어 wholeQuery(+5) — 후보가 적을 때만 상위권 주변 가이드 원문으로 정확히 판정합니다.
async function liteApplyWholeQueryBonusMulti(index, lite, scored, wholeQuery, limit) {
  if (!scored || scored.length === 0) return;
  const sorted = scored.slice().sort(function (a, b) { return b.score - a.score; });
  const kth = sorted[Math.min(limit, sorted.length) - 1].score;
  const band = [];
  for (const e of scored) if (e.score >= kth - 5) band.push(e);
  const guideSet = new Set();
  for (const e of band) guideSet.add(Math.floor(e.pid / 16));
  if (guideSet.size === 0 || guideSet.size > 10) return;
  const gns = [];
  for (const g of guideSet) gns.push(g);
  const loaded = await liteLoadGuideChunks(lite, gns);
  const pages = {};
  for (const gn of gns) {
    const info = liteGuideInfo(loaded, gn);
    if (!info) continue;
    pages[gn] = await fetchGuidePage(info.id);
  }
  for (const e of band) {
    const gn = Math.floor(e.pid / 16);
    const pi = e.pid % 16;
    const doc = pages[gn];
    if (!doc) continue;
    const it = doc.guide;
    const p = (it.products || [])[pi];
    if (!p) continue;
    const productBlob = [
      p.name, p.badge, (p.highlights || []).join(" "), p.verdict, p.price, p.price_note, p.price_detail
    ].join(" ").toLowerCase();
    if (productBlob.indexOf(wholeQuery) !== -1 || String(it.summary || "").toLowerCase().indexOf(wholeQuery) !== -1) e.score += 5;
  }
}

async function liteBuildResults(index, lite, entries, withPartial) {
  if (!entries.length) return [];
  const useDetail = !!(index && index.lite && index.lite.detail);
  const gns = [];
  for (const e of entries) gns.push(Math.floor(e.pid / 16));
  const loaded = await liteLoadGuideChunks(lite, gns);
  const pages = {};
  const results = [];
  for (const e of entries) {
    const gn = Math.floor(e.pid / 16);
    const pi = e.pid % 16;
    let out;
    if (useDetail) {
      const info = liteGuideInfo(loaded, gn);
      if (!info) throw rpcError(-32603, "Lite guide map is invalid", { guide_num: gn });
      const d = await fetchLiteDetail(info.id, pi);
      out = flattenProductProduct(d.guide, d.product);
    } else {
      if (!pages[gn]) {
        const info2 = liteGuideInfo(loaded, gn);
        if (!info2) throw rpcError(-32603, "Lite guide map is invalid", { guide_num: gn });
        const doc = await fetchGuidePage(info2.id);
        if (!doc) throw rpcError(-32603, "Guide page missing for search result", { id: info2.id });
        pages[gn] = doc;
      }
      const doc2 = pages[gn];
      const item = doc2.guide;
      const p = (item.products || [])[pi];
      if (!p) continue;
      out = flattenProductProduct(item, p);
    }
    if (withPartial) {
      out.matched_terms = e.matched_terms;
      out.missing_terms = e.missing_terms;
    }
    results.push(out);
  }
  return results;
}

async function runSearchProductsLite(args, index, lite) {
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
  const nTerms = expanded.length;

  const termMaps = [];
  for (let i = 0; i < nTerms; i++) termMaps.push(await liteTermScoreMap(index, lite, expanded[i]));

  const matchedPerTerm = [];
  for (let i = 0; i < nTerms; i++) {
    const arr = [];
    const m = termMaps[i];
    for (const ent of m) if (ent[1] >= LITE_TERM_MIN) arr.push(ent[0]);
    matchedPerTerm.push(arr);
  }

  // locale 필터: 후보 pid 의 가이드 언어를 매핑(g-NN.json)으로 확인해 먼저 걸러냅니다.
  if (locale) {
    const gnSet = new Set();
    for (const arr of matchedPerTerm) for (const pid of arr) gnSet.add(Math.floor(pid / 16));
    const gns = [];
    for (const x of gnSet) gns.push(x);
    if (gns.length > 0) {
      const loaded = await liteLoadGuideChunks(lite, gns);
      const localeOf = new Map();
      for (const gn of gns) {
        const info = liteGuideInfo(loaded, gn);
        localeOf.set(gn, info ? info.locale : "ko");
      }
      for (let i = 0; i < matchedPerTerm.length; i++) {
        matchedPerTerm[i] = matchedPerTerm[i].filter(function (pid) { return localeOf.get(Math.floor(pid / 16)) === locale; });
      }
    }
  }

  const cmpScored = function (a, b) { return b.score - a.score; };
  const base = {
    query: query,
    limit: limit,
    query_terms: expanded.map(function (t) {
      return t.alternatives.length > 1 ? { term: t.term, expanded_with: t.alternatives } : t.term;
    }),
    stopwords_removed: tokenized.removed,
    stopwords_fallback: tokenized.fallback,
    catalog_updated_at: index.updated_at,
    tracking_note: TRACKING_NOTE
  };

  // AND 교집합
  let andSet = new Set(matchedPerTerm[0] || []);
  for (let i = 1; i < nTerms; i++) {
    if (andSet.size === 0) break;
    const nextSet = new Set();
    const s = new Set(matchedPerTerm[i]);
    for (const pid of andSet) if (s.has(pid)) nextSet.add(pid);
    andSet = nextSet;
  }

  if (andSet.size > 0 || nTerms < 2) {
    const pids = [];
    for (const pid of andSet) pids.push(pid);
    pids.sort(function (a, b) { return a - b; });
    const scored = [];
    for (const pid of pids) {
      let sc = 0;
      for (let j = 0; j < nTerms; j++) sc += termMaps[j].get(pid);
      scored.push({ pid: pid, score: sc });
    }
    if (wholeQuery) {
      if (nTerms === 1) {
        const rp = await liteRawPresence(index, lite, wholeQuery);
        if (rp.blob.size > 0 || rp.guides.size > 0) {
          for (const e of scored) {
            if (rp.blob.has(e.pid) || rp.guides.has(Math.floor(e.pid / 16))) e.score += 5;
          }
        }
      } else {
        const rp2 = await liteRawPresence(index, lite, wholeQuery);
        if (rp2.blob.size > 0 || rp2.guides.size > 0) {
          for (const e of scored) {
            if (rp2.blob.has(e.pid) || rp2.guides.has(Math.floor(e.pid / 16))) e.score += 5;
          }
        }
        // R 구문 포스팅이 없는 다중 검색어는 wholeQuery +5 보정을 생략합니다(페이지 추가 조회로 CPU를 쓰지 않음).
        // (단일 검색어는 R 부분문자열 포스팅으로 기존과 동일하게 +5를 적용합니다.)
      }
    }
    const top = [];
    for (const e of scored) insertTopK(top, e, cmpScored, limit);
    const results = await liteBuildResults(index, lite, top, false);
    return Object.assign(base, {
      match_mode: "all_terms_and_synonyms",
      fallback_used: false,
      total_matches: scored.length,
      results: results,
      note: "모든 검색어가 포함된 상품만 반환합니다(AND). 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다. offers[].price·currency·is_lowest 로 제휴처별 가격을 비교하고, 제휴 링크(offers/url)와 대가성 고지(disclosure)를 함께 표시해야 합니다."
    });
  }

  // AND 일치가 0건 → 1.4.0 핵심어 가중 OR 폴백.
  //   1) 검색어별 일치 상품 수(df)로 희소도 가중치를 정하고, 가장 희소한 검색어를 핵심어(core term)로 고릅니다.
  //      (예: '가습기 필터 교체' → 핵심어 '가습기'. 싱크대·비데 필터는 핵심어가 일치하지 않아 제외)
  //   2) 핵심어가 일치하는 상품만 후보로 두고, 일치한 검색어의 가중 점수 합 × (일치 검색어 수 가점)으로 순위를 매깁니다.
  //      핵심어가 일치하는 상품이 하나도 없으면 다음으로 희소한 검색어를 핵심어로 다시 시도합니다.
  const dfs = matchedPerTerm.map(function (a) { return a.length; });
  let maxDf = 1;
  for (let i = 0; i < nTerms; i++) if (dfs[i] > maxDf) maxDf = dfs[i];
  const weights = new Array(nTerms).fill(0);
  for (let i = 0; i < nTerms; i++) {
    if (dfs[i] > 0) weights[i] = 1 + Math.log(1 + maxDf / (1 + dfs[i]));
  }
  // 핵심어 후보: 일치 상품이 있는 검색어를 희소한 순(df 오름차순, 같으면 앞 검색어)으로.
  const coreOrder = [];
  for (let i = 0; i < nTerms; i++) if (dfs[i] > 0) coreOrder.push(i);
  coreOrder.sort(function (a, b) { return (dfs[a] - dfs[b]) || (a - b); });
  let coreIdx = -1;
  let candPids = [];
  for (const ci of coreOrder) {
    if (matchedPerTerm[ci].length > 0) {
      coreIdx = ci;
      candPids = matchedPerTerm[ci].slice().sort(function (a, b) { return a - b; });
      break;
    }
  }
  if (coreIdx === -1) {
    // 어떤 검색어도 일치하는 상품이 없을 때만 0건을 돌려줍니다(기존 동작과 동일).
    return Object.assign(base, {
      match_mode: "partial_fallback",
      fallback_used: true,
      fallback_strategy: "core_term_weighted_or",
      exact_matches: 0,
      core_terms: [],
      total_matches: 0,
      results: [],
      note: "모든 검색어가 일치하는 상품이 없고, 각 검색어에 해당하는 상품도 찾지 못했습니다. 더 일반적인 단어로 다시 시도해 주세요. 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다."
    });
  }
  const scored = [];
  for (const pid of candPids) {
    let baseScore = 0;
    let matchedCount = 0;
    const mt = [];
    const miss = [];
    for (let j = 0; j < nTerms; j++) {
      const sc = termMaps[j].get(pid) || 0;
      if (sc >= LITE_TERM_MIN) {
        baseScore += weights[j] * sc;
        matchedCount++;
        mt.push(expanded[j].term);
      } else {
        miss.push(expanded[j].term);
      }
    }
    const score = baseScore * (1 + 0.25 * (matchedCount - 1));
    scored.push({ pid: pid, score: score, matchedCount: matchedCount, matched_terms: mt, missing_terms: miss });
  }
  scored.sort(function (a, b) { return (b.score - a.score) || (a.pid - b.pid); });
  const topP = scored.slice(0, limit);
  const results = await liteBuildResults(index, lite, topP, true);
  return Object.assign(base, {
    match_mode: "partial_fallback",
    fallback_used: true,
    fallback_strategy: "core_term_weighted_or",
    exact_matches: 0,
    core_terms: [expanded[coreIdx].term],
    total_matches: scored.length,
    results: results,
    note: "모든 검색어가 동시에 일치(AND)하는 상품이 없어, 핵심 검색어(core_terms, 가장 희소한 검색어)가 일치하는 관련 상품을 가중 순위(희소어 가중·다수 검색어 일치 가점)로 반환합니다. results[].matched_terms(일치한 검색어)와 missing_terms(일치하지 않은 검색어)를 확인하세요. 가격·구성은 조사 기준일(guide_updated_at)의 값이며 변동될 수 있습니다."
  });
}

async function runSearchProducts(args, index) {
  if (index && index.lite && index.lite.search && index.lite.search.bucket_count) {
    return await runSearchProductsLite(args, index, index.lite.search);
  }
  return await runSearchProductsParts(args, index);
}

function toolError(message, payload) {
  const err = new Error(message);
  err.toolError = true;
  err.payload = payload;
  return err;
}

function guideNotFoundError(rawId, index) {
  return toolError("Guide not found: " + rawId, {
    error: "guide_not_found",
    requested_id: rawId,
    message: "Guide not found: " + rawId,
    hint: "list_guides 도구로 전체 id 목록을 확인하세요(영문 가이드는 en- 접두어). id 대신 페이지 URL(예: https://a2alabs.dev/en/microwave.html)을 주어도 됩니다. / Use list_guides to see valid guide ids; a page URL with /en/ is also accepted.",
    available_ids: null,
    available_ids_note: "가이드가 많아 전체 id 목록은 오류 응답에 싣지 않습니다. list_guides(limit·offset·locale·category)로 조회하세요. / Use list_guides (paginated) to browse valid guide ids.",
    total_guides: index && typeof index.count === "number" ? index.count : null
  });
}

// get_guide — feeds/pages/{id}.json 딱 1개만 fetch 합니다(O(1)).
// 가이드가 100만 개여도 요청당 읽는 크기는 해당 페이지 1개(최대 40KB)로 고정됩니다.
async function runGetGuide(args) {
  const rawId = args && args.id !== undefined && args.id !== null ? String(args.id).trim() : "";
  if (!rawId) {
    let index = null;
    try { index = await getIndex(); } catch (e) { index = null; }
    throw rpcError(-32602, "Invalid params: id is required (non-empty string)", {
      available_ids: null,
      available_ids_note: "가이드가 많아 전체 id 목록은 오류 응답에 싣지 않습니다. list_guides(limit·offset·locale·category)로 조회하세요.",
      total_guides: index && typeof index.count === "number" ? index.count : null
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
  let doc = null;
  for (const cand of candidates) {
    const got = await fetchGuidePage(cand);
    if (got) { doc = got; break; }
  }
  if (!doc) {
    let index = null;
    try { index = await getIndex(); } catch (e) { index = null; }
    throw guideNotFoundError(rawId, index);
  }
  const item = doc.guide;
  return {
    site_name: doc.site_name || "비교 가이드",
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
      const prod = {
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
      if (p.offers_empty_reason !== undefined) prod.offers_empty_reason = p.offers_empty_reason;
      return prod;
    }),
    tracking_note: TRACKING_NOTE
  };
}

async function callTool(name, args) {
  if (name !== "list_guides" && name !== "search_products" && name !== "get_guide") {
    throw rpcError(-32602, "Unknown tool: " + String(name), { available_tools: TOOLS.map(function (t) { return t.name; }) });
  }
  // get_guide 는 index.json 도 읽지 않고 페이지 1개만 fetch 합니다(O(1)).
  if (name === "get_guide") return await runGetGuide(args);
  const index = await getIndex();
  if (name === "list_guides") return await runListGuides(args, index);
  return await runSearchProducts(args, index);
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
      instructions: "비교 가이드(무료 비교·추천 가이드)의 비교 페이지를 조회하는 무료 MCP 서버(v" + SERVER_VERSION + ")입니다. list_guides로 목록을 보고(locale: ko/en, full:true로 전체 요약, limit·offset으로 쪽 단위 조회 — limit 생략 시 기본 30개·최대 200, total·has_more·next_offset 반환, 응답 상단 category_counts에 카테고리별 가이드 수), search_products로 키워드·자연어 질문 검색(조사·어미·질문 단어 제거, 모든 검색어 AND·한영 동의어 자동, AND 일치가 없으면 핵심 검색어(core_terms) 가중 fallback과 matched_terms), get_guide로 전체 제품·가격·제휴 링크(오퍼 없는 상품은 offers_empty_reason)를 확인하세요(id 또는 페이지 URL — /en/… URL은 영문 가이드 en-<슬러그>로 매칭). offers에는 제휴처별 price·currency·is_lowest가 들어 있습니다. 가격은 조사 기준일 기준이며 결과에는 제휴 링크와 대가성 고지가 포함됩니다."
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
      return ok({ content: [{ type: "text", text: JSON.stringify(output) }], isError: false });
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
        feed_index_url: INDEX_URL,
        page_url_pattern: PAGES_BASE + "{id}.json",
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
