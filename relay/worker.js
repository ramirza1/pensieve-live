/**
 * Pensieve relay: a Cloudflare Worker that holds your OpenAI key for the static site.
 *
 *   POST /embed    {text}                      -> {vector}   query embedding for meaning search
 *   POST /insight  {query, id, title, text}    -> {text}     query-focused insights for one note
 *   GET  /health                               -> {ok, spent_today_usd, budget_usd}
 *
 * Settings (Worker > Settings > Variables and Secrets):
 *   OPENAI_API_KEY      secret, required
 *   ALLOWED_ORIGINS     comma-separated site origins, e.g. "https://pensieve.example.com,https://you.github.io"
 *   DAILY_BUDGET_USD    default "1"; insights stop for the day once this is reached
 *   INSIGHT_MODEL       default "gpt-4.1-mini"
 *   INPUT_PRICE_PER_M / OUTPUT_PRICE_PER_M   USD per million tokens for INSIGHT_MODEL (default 0.40 / 1.60)
 * KV namespace binding (Worker > Settings > Bindings):
 *   PENSIEVE_KV         stores the day's spend and cached insights
 *
 * The daily cap is a soft guard. Also set a monthly budget on the OpenAI project that owns
 * the key (platform.openai.com > Settings > Limits) as the hard stop.
 */

const EMBED_MODEL = "text-embedding-3-small";
const DIMS = 512;
const MAX_QUERY = 300;
const MAX_TEXT = 20000;
const PER_MINUTE = 30;          // per visitor, best effort (per Worker instance)

const SYSTEM = "You are a careful research assistant. You must ONLY use the provided document text. " +
  "If the document does not clearly address the query, say so.";

function userPrompt(query, title, text) {
  return `Query: ${query}
Document: ${title}
Source type: research notes and paper summary

Task:
Produce a query-focused summary of what THIS document says about the query.

Output (markdown):
- Start with a 1–2 sentence direct answer (or 'Limited coverage' if appropriate).
- Then 3–6 bullets of specific insights/claims tied to the query.
- If there are caveats/nuance/competing interpretations present, include them.
- End with: "Confidence: High/Medium/Low" based on how directly the text speaks to the query.

Rules:
- Do NOT invent details not in the text.
- Prefer abstract, high-level phrasing. Do not reproduce distinctive sentences or extended passages from the document.
- If the text is broad, explain what is and isn't supported.

DOCUMENT TEXT:
${text}`;
}

const hits = new Map();   // ip -> [minute, count]

function rateLimited(ip) {
  const minute = Math.floor(Date.now() / 60000);
  const [m, c] = hits.get(ip) || [minute, 0];
  const count = m === minute ? c + 1 : 1;
  hits.set(ip, [minute, count]);
  if (hits.size > 5000) hits.clear();
  return count > PER_MINUTE;
}

function corsHeaders(origin, env) {
  const allowed = (env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
  const ok = origin && (allowed.includes(origin) || allowed.includes("*"));
  return {
    ok,
    headers: ok ? {
      "Access-Control-Allow-Origin": origin,
      "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
      "Access-Control-Max-Age": "86400",
      "Vary": "Origin",
    } : { "Vary": "Origin" },
  };
}

function json(body, status, headers) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json", ...headers },
  });
}

const today = () => new Date().toISOString().slice(0, 10);

async function spentToday(env) {
  if (!env.PENSIEVE_KV) return 0;
  return parseFloat((await env.PENSIEVE_KV.get("spend:" + today())) || "0") || 0;
}

async function addSpend(env, usd) {
  if (!env.PENSIEVE_KV || !(usd > 0)) return;
  const key = "spend:" + today();
  const now = parseFloat((await env.PENSIEVE_KV.get(key)) || "0") || 0;
  await env.PENSIEVE_KV.put(key, String(now + usd), { expirationTtl: 3 * 86400 });
}

async function sha256(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function openai(env, path, body) {
  const r = await fetch("https://api.openai.com/v1/" + path, {
    method: "POST",
    headers: { "Authorization": "Bearer " + env.OPENAI_API_KEY, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((out.error && out.error.message) || "OpenAI error " + r.status);
  return out;
}

async function handleEmbed(req, env, ctx, cors) {
  const { text } = await req.json().catch(() => ({}));
  const q = String(text || "").trim().slice(0, MAX_QUERY);
  if (!q) return json({ error: "Empty query." }, 400, cors);

  // Identical searches are answered from Cloudflare's cache (free, no OpenAI call)
  const cacheKey = new Request("https://pensieve-relay.cache/embed/" + (await sha256(q.toLowerCase())));
  const cache = typeof caches !== "undefined" ? caches.default : null;
  const hit = cache && (await cache.match(cacheKey));
  if (hit) return json(await hit.json(), 200, cors);

  const out = await openai(env, "embeddings", { model: EMBED_MODEL, input: q, dimensions: DIMS });
  const body = { vector: out.data[0].embedding.map((x) => Math.round(x * 1e5) / 1e5) };
  if (cache) {
    ctx.waitUntil(cache.put(cacheKey, new Response(JSON.stringify(body), {
      headers: { "Content-Type": "application/json", "Cache-Control": "public, max-age=2592000" },
    })));
  }
  return json(body, 200, cors);
}

async function handleInsight(req, env, ctx, cors) {
  const b = await req.json().catch(() => ({}));
  const query = String(b.query || "").trim().slice(0, MAX_QUERY);
  const text = String(b.text || "").slice(0, MAX_TEXT);
  const title = String(b.title || "").slice(0, 400);
  if (!query || !text) return json({ error: "Missing query or text." }, 400, cors);

  const model = env.INSIGHT_MODEL || "gpt-4.1-mini";
  const key = "ins:" + (await sha256([model, query.toLowerCase(), b.id || title, text].join("␟")));
  if (env.PENSIEVE_KV) {
    const cached = await env.PENSIEVE_KV.get(key);
    if (cached) return json({ text: cached, cached: true }, 200, cors);
  }

  const budget = parseFloat(env.DAILY_BUDGET_USD || "1");
  if ((await spentToday(env)) >= budget) {
    return json({ error: "AI insights have reached today's budget. They'll be back tomorrow; search still works." }, 429, cors);
  }

  const out = await openai(env, "chat/completions", {
    model,
    messages: [{ role: "system", content: SYSTEM }, { role: "user", content: userPrompt(query, title, text) }],
    max_tokens: 700,
    temperature: 0.2,
  });
  const answer = ((out.choices && out.choices[0] && out.choices[0].message.content) || "").trim();
  const u = out.usage || {};
  const cost = ((u.prompt_tokens || 0) * parseFloat(env.INPUT_PRICE_PER_M || "0.40") +
                (u.completion_tokens || 0) * parseFloat(env.OUTPUT_PRICE_PER_M || "1.60")) / 1e6;
  ctx.waitUntil((async () => {
    await addSpend(env, cost);
    if (env.PENSIEVE_KV && answer) await env.PENSIEVE_KV.put(key, answer, { expirationTtl: 30 * 86400 });
  })());
  return json({ text: answer || "_No output returned._" }, 200, cors);
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    const { ok, headers: cors } = corsHeaders(req.headers.get("Origin"), env);

    if (req.method === "OPTIONS") return new Response(null, { status: ok ? 204 : 403, headers: cors });
    if (req.method === "GET" && url.pathname === "/health") {
      return json({ ok: true, spent_today_usd: Math.round((await spentToday(env)) * 1e4) / 1e4,
                    budget_usd: parseFloat(env.DAILY_BUDGET_USD || "1") }, 200, cors);
    }
    if (req.method !== "POST") return json({ error: "Not found." }, 404, cors);
    if (!ok) return json({ error: "This site isn't allowed to use the relay (check ALLOWED_ORIGINS)." }, 403, cors);
    if (!env.OPENAI_API_KEY) return json({ error: "The relay has no OPENAI_API_KEY set." }, 500, cors);
    if (rateLimited(req.headers.get("CF-Connecting-IP") || "?")) {
      return json({ error: "Too many requests; please slow down." }, 429, cors);
    }
    try {
      if (url.pathname === "/embed") return await handleEmbed(req, env, ctx, cors);
      if (url.pathname === "/insight") return await handleInsight(req, env, ctx, cors);
      return json({ error: "Not found." }, 404, cors);
    } catch (e) {
      return json({ error: "Upstream error: " + (e.message || e) }, 502, cors);
    }
  },
};
