// 네이버 브랜드스토어 재고 감시 — Cloudflare Worker (Cron 1분 주기, 1분당 3회 점검)
// 알림: ntfy(폰 앱) 기본, 텔레그램 선택
//
// 환경변수(Settings > Variables and Secrets):
//   NTFY_TOPIC        (필수 권장) 추측하기 어려운 긴 문자열. 예: nongshim-x7k29qpl4m
//   ADMIN_KEY         (필수) /?test=1, /?check=1 접근용 비밀키
//   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   (선택)
//   ROUNDS (기본 3), GAP_SEC (기본 20)
// KV 바인딩(선택, 권장): 변수명 STATE  -> 중복 알림 방지 + 차단 상태 알림

const PRODUCTS = [
  { label: "상품A 13629198472", url: "https://m.brand.naver.com/nongshim/products/13629198472" },
  { label: "상품B 13678306472", url: "https://m.brand.naver.com/nongshim/products/13678306472" },
  { label: "상품C 13678298476", url: "https://m.brand.naver.com/nongshim/products/13678298476" },
];

const HEADERS = {
  "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
  "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
  "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
  "Cache-Control": "no-cache",
};

const IN_AVAIL = ["instock", "limitedavailability", "preorder", "presale", "onlineonly"];
const OUT_AVAIL = ["outofstock", "soldout", "discontinued", "backorder"];

// ---------------------------------------------------------------- 재고 판정
function collectSignals(html) {
  const sig = {};
  const avails = [];
  for (const m of html.matchAll(/<script[^>]+application\/ld\+json[^>]*>([\s\S]*?)<\/script>/gi)) {
    let data;
    try { data = JSON.parse(m[1].trim()); } catch { continue; }
    for (const node of Array.isArray(data) ? data : [data]) {
      if (!node || typeof node !== "object") continue;
      const offers = node.offers;
      for (const off of Array.isArray(offers) ? offers : [offers]) {
        if (off && typeof off === "object" && off.availability) avails.push(String(off.availability));
      }
    }
  }
  for (const m of html.matchAll(/"availability"\s*:\s*"([^"]+)"/g)) avails.push(m[1]);
  if (avails.length) sig.availability = avails;

  const status = [...html.matchAll(/"(?:saleStatus|productSaleStatus|statusType|productStatusType)"\s*:\s*"([A-Z_]+)"/g)].map(m => m[1]);
  if (status.length) sig.saleStatus = [...new Set(status)].sort();

  const stocks = [...html.matchAll(/"stockQuantity"\s*:\s*(\d+)/g)].map(m => parseInt(m[1], 10));
  if (stocks.length) sig.stockQuantity = stocks;

  const sold = [...html.matchAll(/"(?:soldOut|soldout|isSoldOut)"\s*:\s*(true|false)/g)].map(m => m[1]);
  if (sold.length) sig.soldOutFlag = [...new Set(sold)].sort();

  sig.text_품절 = (html.match(/품\s*절/g) || []).length;
  sig.text_구매하기 = (html.match(/구매하기|바로구매|즉시구매/g) || []).length;
  sig.text_재입고알림 = (html.match(/재입고\s*알림/g) || []).length;
  return sig;
}

function verdict(html) {
  const sig = collectSignals(html);
  if (html.includes("에러페이지") || html.length < 3000) return ["BLOCKED", sig, "에러/차단 페이지로 보임"];

  const av = (sig.availability || []).map(a => a.toLowerCase());
  if (av.some(a => IN_AVAIL.some(k => a.includes(k)))) return ["IN", sig, "availability=InStock"];
  if (av.some(a => OUT_AVAIL.some(k => a.includes(k)))) return ["OUT", sig, "availability=OutOfStock"];

  const st = sig.saleStatus || [];
  const stocks = sig.stockQuantity || [];
  const maxStock = stocks.length ? Math.max(...stocks) : 0;
  if (st.includes("SALE") && stocks.length && maxStock > 0) return ["IN", sig, `saleStatus=SALE, stock=${maxStock}`];
  if (["OUTOFSTOCK", "SUSPENSION", "CLOSE", "PROHIBITION"].some(s => st.includes(s))) return ["OUT", sig, `saleStatus=${st.join(",")}`];
  if (stocks.length && maxStock === 0) return ["OUT", sig, "stock=0"];

  const sf = sig.soldOutFlag;
  if (sf && sf.length === 1 && sf[0] === "true") return ["OUT", sig, "soldOut=true"];
  if (sf && sf.length === 1 && sf[0] === "false") return ["IN", sig, "soldOut=false"];

  if (sig.text_재입고알림 > 0 || sig.text_품절 > 0) return ["OUT", sig, "화면에 품절/재입고알림 문구"];
  if (sig.text_구매하기 > 0) return ["IN", sig, "화면에 구매하기 버튼"];
  return ["UNKNOWN", sig, "판정 신호 없음"];
}

// ---------------------------------------------------------------- 조회
async function checkOne(p) {
  try {
    const res = await fetch(p.url, { headers: HEADERS, redirect: "follow", signal: AbortSignal.timeout(10000) });
    const html = await res.text();
    if (res.status !== 200) return { state: "BLOCKED", why: `HTTP ${res.status}`, sig: {} };
    const [state, sig, why] = verdict(html);
    return { state, why, sig };
  } catch (e) {
    return { state: "BLOCKED", why: `요청 실패: ${e}`, sig: {} };
  }
}

// ---------------------------------------------------------------- 알림
async function notify(env, { title, message, click, priority = 5, tags = "rotating_light" }) {
  const jobs = [];
  if (env.NTFY_TOPIC) {
    const body = { topic: env.NTFY_TOPIC, title, message, priority, tags: tags.split(",") };
    if (click) { body.click = click; body.actions = [{ action: "view", label: "구매하러 가기", url: click }]; }
    jobs.push(fetch("https://ntfy.sh", { method: "POST", body: JSON.stringify(body) }));
  }
  if (env.TELEGRAM_BOT_TOKEN && env.TELEGRAM_CHAT_ID) {
    const text = `${title}\n${message}${click ? "\n" + click : ""}`;
    jobs.push(fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text }),
    }));
  }
  const results = await Promise.allSettled(jobs);
  return results.map(r => r.status === "fulfilled" ? r.value.status : String(r.reason));
}

// ---------------------------------------------------------------- 메인 루프
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function run(env) {
  const rounds = parseInt(env.ROUNDS || "3", 10);
  const gap = parseInt(env.GAP_SEC || "20", 10) * 1000;
  const kv = env.STATE;
  const alertedThisRun = new Set();
  let anyOk = false;

  for (let i = 0; i < rounds; i++) {
    const results = await Promise.all(PRODUCTS.map(async p => [p, await checkOne(p)]));
    for (const [p, r] of results) {
      if (r.state === "IN" || r.state === "OUT") anyOk = true;
      if (r.state !== "IN" && r.state !== "OUT") continue;
      const prev = kv ? await kv.get("s:" + p.url) : null;
      if (kv && prev !== r.state) await kv.put("s:" + p.url, r.state);   // 변화가 있을 때만 쓰기
      if (r.state === "IN" && (kv ? prev !== "IN" : true) && !alertedThisRun.has(p.url)) {
        alertedThisRun.add(p.url);
        await notify(env, { title: `재고 입고! ${p.label}`, message: `${r.why}\n지금 바로 구매하세요`, click: p.url });
      }
    }
    if (i < rounds - 1) await sleep(gap);
  }

  // 차단/오류 상태 알림 (KV 있을 때만)
  if (kv) {
    const was = await kv.get("health");
    const now = anyOk ? "ok" : "blocked";
    if (was !== now) {
      await kv.put("health", now);
      if (now === "blocked") await notify(env, { title: "감시 중단됨", message: "네이버가 Cloudflare 접속을 차단하고 있습니다. 재고 알림을 받을 수 없는 상태입니다.", priority: 4, tags: "warning" });
      else if (was === "blocked") await notify(env, { title: "감시 정상 복구", message: "네이버 조회가 다시 정상입니다.", priority: 2, tags: "white_check_mark" });
    }
  }
}

// ---------------------------------------------------------------- 엔트리
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(run(env));
  },

  // 설정 확인용. 예) https://<이름>.<계정>.workers.dev/?key=<ADMIN_KEY>&check=1
  async fetch(request, env) {
    const u = new URL(request.url);
    if (!env.ADMIN_KEY || u.searchParams.get("key") !== env.ADMIN_KEY) return new Response("forbidden", { status: 403 });

    if (u.searchParams.get("test")) {
      const r = await notify(env, { title: "알림 테스트", message: "이 알림이 보이면 설정 성공입니다.", click: PRODUCTS[0].url, priority: 4, tags: "white_check_mark" });
      return new Response("sent: " + JSON.stringify(r) + (env.NTFY_TOPIC ? "" : "\n(NTFY_TOPIC 미설정)"), { status: 200 });
    }
    if (u.searchParams.get("check")) {
      const debug = u.searchParams.get("debug");
      const out = [];
      for (const p of PRODUCTS) {
        const r = await checkOne(p);
        out.push(`${p.label}: ${r.state} (${r.why})` + (debug ? "\n  " + JSON.stringify(r.sig) : ""));
      }
      return new Response(out.join("\n"), { status: 200, headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
    return new Response("usage: ?key=KEY&test=1  |  ?key=KEY&check=1[&debug=1]", { status: 200 });
  },
};
