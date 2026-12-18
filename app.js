/* Pensieve search site: all search runs in the browser.
 *
 *  data/notes.json   one entry per paper note
 *  data/chunks.json  searchable passages {n: note index, k: kind, s: section, t: text, q: vector scale}
 *  data/vectors.bin  int8 embeddings, one per passage (512 dims), if built with embeddings
 *  data/site.json    title, tagline, links, relay URL
 *
 * Ranking = keyword search (BM25) fused with meaning search (cosine similarity to the
 * query's embedding, fetched from the relay) using reciprocal rank fusion. Without a
 * relay, or if it's down / over its daily cap, the site falls back to keywords only.
 */
(function () {
  "use strict";

  const S = { notes: [], chunks: [], vectors: null, dims: 512, meta: {}, site: {},
              bm25: null, qcache: new Map(), insights: new Map(), pending: new Set(), lastQuery: "", seq: 0 };
  const $ = (id) => document.getElementById(id);

  // ------------------------------------------------------------ text utils
  const STOP = new Set(("a an and are as at be but by for from has have how i if in into is it its of on or " +
    "that the their them then there these they this to was were what when where which who why will with " +
    "about after also can do does more most not than via vs").split(" "));

  function stem(w) {
    if (w.length > 5 && w.endsWith("ies")) return w.slice(0, -3) + "y";
    if (w.length > 4 && w.endsWith("s") && !w.endsWith("ss") && !w.endsWith("us") && !w.endsWith("is")) return w.slice(0, -1);
    return w;
  }
  function tokens(text) {
    return (text.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
      .match(/[a-z0-9]+/g) || []).filter((w) => w.length > 1 && !STOP.has(w)).map(stem);
  }
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function inline(s) {
    // s is already escaped
    return s
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>')
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  /** Small markdown renderer for notes: paragraphs, nested bullets, bold/italic, links. */
  function md(src, hl) {
    const lines = String(src || "").replace(/\r/g, "").split("\n");
    let html = "", depth = -1, para = [];
    const flushPara = () => { if (para.length) { html += "<p>" + highlight(inline(esc(para.join(" "))), hl) + "</p>"; para = []; } };
    const closeTo = (d) => { while (depth > d) { html += "</li></ul>"; depth--; } };
    for (const raw of lines) {
      const m = raw.match(/^(\s*)[-*]\s+(.*)$/);
      if (m) {
        flushPara();
        const d = Math.floor(m[1].replace(/\t/g, "  ").length / 2);
        if (d > depth) { while (depth < d) { html += "<ul><li>"; depth++; } }
        else { closeTo(d); html += "</li><li>"; }
        html += highlight(inline(esc(m[2])), hl);
      } else if (!raw.trim()) {
        flushPara(); closeTo(-1);
      } else if (depth >= 0 && /^\s{2,}/.test(raw)) {
        html += " " + highlight(inline(esc(raw.trim())), hl);    // continuation of a bullet
      } else {
        closeTo(-1); para.push(raw.trim());
      }
    }
    flushPara(); closeTo(-1);
    return html;
  }

  /** Wrap words whose stem is in `terms` with <mark>, without touching tags. */
  function highlight(html, terms) {
    if (!terms || !terms.size) return html;
    return html.replace(/(<[^>]+>)|([A-Za-z0-9À-ɏ]+)/g, (all, tag, word) =>
      tag ? tag : (terms.has(stem(word.toLowerCase())) ? "<mark>" + word + "</mark>" : word));
  }

  // ------------------------------------------------------------ BM25
  function buildBM25() {
    const docs = S.chunks.map((c) => {
      const n = S.notes[c.n];
      // the 'meta' passage carries title/authors; repeat to weight it
      const extra = c.k === "meta" ? " " + [n.title, n.title, (n.authors || []).join(" "), n.author_short].join(" ") : "";
      return tokens(c.t + extra);
    });
    const df = new Map(), tfs = [];
    let total = 0;
    for (const d of docs) {
      const tf = new Map();
      for (const w of d) tf.set(w, (tf.get(w) || 0) + 1);
      tfs.push(tf); total += d.length;
      for (const w of tf.keys()) df.set(w, (df.get(w) || 0) + 1);
    }
    const index = new Map();      // term -> [[doc, tf], ...]
    tfs.forEach((tf, i) => tf.forEach((v, w) => { if (!index.has(w)) index.set(w, []); index.get(w).push([i, v]); }));
    S.bm25 = { index, df, len: docs.map((d) => d.length), avg: total / Math.max(1, docs.length), N: docs.length };
  }

  function bm25(qTerms) {
    const { index, df, len, avg, N } = S.bm25, k1 = 1.4, b = 0.7;
    const scores = new Map();
    for (const w of new Set(qTerms)) {
      const posting = index.get(w);
      if (!posting) continue;
      const idf = Math.log(1 + (N - df.get(w) + 0.5) / (df.get(w) + 0.5));
      for (const [i, tf] of posting) {
        const s = idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * len[i] / avg));
        scores.set(i, (scores.get(i) || 0) + s);
      }
    }
    return scores;
  }

  // ------------------------------------------------------------ meaning search
  async function embedQuery(q) {
    if (!S.site.relay_url || !S.vectors) return null;
    if (S.qcache.has(q)) return S.qcache.get(q);
    try {
      const r = await fetch(S.site.relay_url + "/embed", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: q }),
      });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
      const v = (await r.json()).vector;
      S.qcache.set(q, v);
      return v;
    } catch (e) {
      S.relayError = String(e.message || e);
      return null;
    }
  }

  function cosineScores(qv) {
    const D = S.dims, V = S.vectors, out = new Float32Array(S.chunks.length);
    let norm = 0;
    for (let j = 0; j < D; j++) norm += qv[j] * qv[j];
    norm = Math.sqrt(norm) || 1;
    for (let i = 0; i < S.chunks.length; i++) {
      let dot = 0;
      const off = i * D;
      for (let j = 0; j < D; j++) dot += qv[j] * V[off + j];
      out[i] = (dot * S.chunks[i].q) / norm;
    }
    return out;
  }

  // ------------------------------------------------------------ ranking
  function looksLikeAuthor(q) {
    const words = q.trim().split(/\s+/);
    return words.length >= 1 && words.length <= 3 && words.every((w) => /^[A-Z][a-zà-ÿ'’-]+$/.test(w));
  }

  function rankNotes(q, qv) {
    const qTerms = tokens(q);
    const bm = bm25(qTerms);
    const author = looksLikeAuthor(q);
    const phrase = q.toLowerCase().trim();

    // keyword ranks
    const kw = [...bm.entries()].map(([i, s]) => {
      const c = S.chunks[i];
      if (c.k === "meta" && author) s *= 2;
      if (phrase.length > 3 && c.t.toLowerCase().includes(phrase)) s *= 1.5;
      return [i, s];
    }).sort((a, b) => b[1] - a[1]).slice(0, 300);
    const fused = new Map();
    kw.forEach(([i], r) => fused.set(i, 1 / (60 + r)));

    // meaning ranks
    let cos = null;
    if (qv) {
      cos = cosineScores(qv);
      const order = Array.from(cos.keys()).sort((a, b) => cos[b] - cos[a]).slice(0, 300);
      order.forEach((i, r) => fused.set(i, (fused.get(i) || 0) + 1 / (60 + r)));
    }

    // group passages by note: best passage + a little credit for a second one
    const byNote = new Map();
    for (const [i, s] of fused) {
      const n = S.chunks[i].n;
      const g = byNote.get(n) || { note: n, scores: [], passages: [] };
      g.scores.push(s); g.passages.push([i, s]);
      byNote.set(n, g);
    }
    const qset = new Set(qTerms);
    const out = [];
    for (const g of byNote.values()) {
      g.scores.sort((a, b) => b - a);
      let score = g.scores[0] + 0.3 * (g.scores[1] || 0);
      const n = S.notes[g.note];
      const title = tokens(n.title);
      if (title.length && qTerms.length && qTerms.every((w) => title.includes(w))) score *= 1.25;
      if (author && (n.authors || []).concat(n.author_short || "").join(" ").toLowerCase().includes(q.trim().toLowerCase())) score *= 1.5;
      g.passages.sort((a, b) => b[1] - a[1]);
      const content = g.passages.filter(([i]) => S.chunks[i].k !== "meta");
      // show a second passage only when it's nearly as strong as the best one
      g.best = content.filter(([, sc], j) => j === 0 || sc >= 0.85 * content[0][1]).slice(0, 2).map(([i]) => i);
      // keyword-only builds: drop notes that matched nothing but a stray word in the metadata line
      if (!cos && !g.best.length && ![...qset].some((w) => title.includes(w))) score *= 0.6;
      g.score = score;
      out.push(g);
    }
    return { groups: out.sort((a, b) => b.score - a.score), terms: qset };
  }

  // ------------------------------------------------------------ filters
  function filtersPass(n) {
    const showNotes = $("use-notes").checked, showPapers = $("use-papers").checked;
    if (n.has_notes ? !showNotes : !showPapers) return false;
    const b = $("f-bucket").value, sub = $("f-subtopic").value, sem = $("f-semester").value;
    const subOk = !sub || (sub === NONE ? !n.subtopic : n.subtopic === sub);
    return (!b || n.bucket === b) && subOk && (!sem || n.semester === sem);
  }
  const NONE = "__none__";      // the "(no subtopic)" choice
  const subLabel = (s) => (s === NONE || s === "" ? "(no subtopic)" : s);
  const anyFilter = () => !!($("f-bucket").value || $("f-subtopic").value || $("f-semester").value);

  function fillSubtopics() {
    const b = $("f-bucket").value, sel = $("f-subtopic"), cur = sel.value;
    const subs = b && S.meta.buckets[b] ? Object.keys(S.meta.buckets[b].subtopics) : [];
    const named = subs.filter(Boolean).sort();
    const opts = named.map((s) => [s, s]);
    if (subs.includes("")) opts.push([NONE, "(no subtopic)"]);
    sel.innerHTML = '<option value="">All subtopics</option>' +
      opts.map(([v, label]) => `<option value="${esc(v)}"${v === cur ? " selected" : ""}>${esc(label)}</option>`).join("");
    sel.disabled = !b;
  }

  // ------------------------------------------------------------ rendering
  const who = (n) => n.author_short || (n.authors || []).slice(0, 2).join(", ") + ((n.authors || []).length > 2 ? " et al." : "");

  function cardHTML(n, rank, g, terms) {
    const badges = [n.subtopic && `<span class="badge">${esc(n.subtopic)}</span>`,
      n.semester && `<span class="badge">${esc(n.semester)}</span>`,
      !n.has_notes && `<span class="badge pdf">PDF summary</span>`].filter(Boolean).join("");
    const best = g && g.best.length ? S.chunks[g.best[0]] : null;
    const snippet = best ? best.t.replace(/^\s*[-*]\s+/gm, "").replace(/\s+/g, " ").slice(0, 220) : "";
    const hl = terms && terms.size ? highlight(esc(snippet), terms) : esc(snippet);
    return `<details class="card" data-note="${n.i}">
      <summary><span class="rank">${rank ? "[" + rank + "]" : ""}</span>
        <span class="card-title">${esc(n.title)}${who(n) || n.year ? `<span class="who">, ${esc(who(n))}${n.year ? (who(n) ? ", " : "") + esc(n.year) : ""}</span>` : ""}
          <span class="badges">${badges}</span></span></summary>
      ${snippet ? `<div class="card-snippet">…${hl}…</div>` : ""}
      <div class="card-body"></div>
    </details>`;
  }

  function kvHTML(n) {
    const row = (k, v) => (v ? `<dt>${k}</dt><dd>${v}</dd>` : "");
    const links = [n.doi && `<a href="https://doi.org/${esc(n.doi)}" target="_blank" rel="noopener">DOI</a>`,
      n.url && `<a href="${esc(n.url)}" target="_blank" rel="noopener">Link</a>`].filter(Boolean).join(" · ");
    return `<dl class="kv">${row("Theme", esc(n.subtopic))}${row("Bucket", esc(n.bucket_title || n.bucket))}
      ${row("Title", esc(n.title))}${row("Authors", esc((n.authors || []).join("; ") || n.author_short))}
      ${row("Year", esc(n.year))}${row("Semester", esc(n.semester))}${row("Links", links)}
      ${row("Concepts", esc((n.concepts || []).join(", ")))}</dl>`;
  }

  function fillCard(card, g, terms) {
    const body = card.querySelector(".card-body");
    if (body.dataset.filled) return;
    body.dataset.filled = "1";
    const n = S.notes[+card.dataset.note];
    let html = kvHTML(n);
    if (g && g.best.length) {
      html += `<div class="block"><h3>Matching passage${g.best.length > 1 ? "s" : ""}</h3>` +
        g.best.map((i) => {
          const c = S.chunks[i];
          return `<div class="passage"><div class="where">${esc(c.k === "summary" ? "Summary" : c.s ? "My notes · " + c.s : "My notes")}</div>
            <div class="md">${md(c.t, terms)}</div></div>`;
        }).join("") + "</div>";
    }
    const src = n.summary_source === "notes" ? "of my notes" : n.summary_source === "paper" ? "of the paper" : "";
    html += `<div class="block"><h3>Summary ${src ? `<span class="muted">(${src})</span>` : ""}</h3>` +
      (n.summary ? `<div class="md clamp">${md(n.summary)}</div><button type="button" class="link-btn more">Show more</button>`
                 : `<p class="muted"><em>No summary for this item yet.</em></p>`) + "</div>";
    if (S.site.relay_url && $("use-ai").checked && S.lastQuery) {
      html += `<div class="block"><h3>Query-focused insights</h3><div class="insight"></div>
        <button type="button" class="btn gen">Generate</button></div>`;
    }
    html += `<div class="actions"><button type="button" class="btn inline open">Open full note</button></div>`;
    body.innerHTML = html;

    const clamp = body.querySelector(".clamp");
    const more = body.querySelector(".more");
    if (clamp && more) {
      requestAnimationFrame(() => { if (clamp.scrollHeight <= clamp.clientHeight + 4) { clamp.classList.remove("clamp"); more.remove(); } });
      more.onclick = () => { clamp.classList.toggle("clamp"); more.textContent = clamp.classList.contains("clamp") ? "Show more" : "Show less"; };
    }
    body.querySelector(".open").onclick = () => openNote(n);
    const gen = body.querySelector(".gen");
    if (gen) {
      const key = S.lastQuery + "␟" + n.id;
      if (S.insights.has(key)) { body.querySelector(".insight").innerHTML = `<div class="md">${md(S.insights.get(key))}</div>`; gen.textContent = "Regenerate"; }
      if (S.pending.has(key)) { gen.disabled = true; gen.textContent = "Thinking…"; }
      gen.onclick = () => insight(n, S.lastQuery, gen, body.querySelector(".insight"));
    }
  }

  function noteText(n) {
    const parts = [`Title: ${n.title}`, `Authors: ${(n.authors || []).join("; ") || n.author_short}`, `Year: ${n.year}`];
    if (n.summary) parts.push("SUMMARY:\n" + n.summary);
    for (const s of n.sections) parts.push((s.name ? s.name.toUpperCase() + ":\n" : "") + s.md);
    return parts.join("\n\n").slice(0, 18000);
  }

  const liveBox = (n) => document.querySelector(`#results details.card[data-note="${n.i}"] .insight`);
  const liveBtn = (n) => document.querySelector(`#results details.card[data-note="${n.i}"] .gen`);

  async function insight(n, q, btn, box) {
    const key = q + "␟" + n.id;
    if (S.insights.has(key)) { box.innerHTML = `<div class="md">${md(S.insights.get(key))}</div>`; return; }
    if (S.pending.has(key)) return;
    S.pending.add(key);
    btn.disabled = true; btn.textContent = "Thinking…";
    try {
      const r = await fetch(S.site.relay_url + "/insight", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: q, id: n.id, title: `${n.title} (${who(n)}, ${n.year})`, text: noteText(n) }),
      });
      const out = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(out.error || "The insights service is unavailable right now.");
      S.insights.set(key, out.text);
      (liveBox(n) || box).innerHTML = `<div class="md">${md(out.text)}</div>`;
      (liveBtn(n) || btn).textContent = "Regenerate";
    } catch (e) {
      (liveBox(n) || box).innerHTML = `<p class="err">${esc(e.message)}</p>`;
      (liveBtn(n) || btn).textContent = "Try again";
    } finally {
      S.pending.delete(key);
      (liveBtn(n) || btn).disabled = false;
    }
  }

  function openNote(n) {
    $("note-dialog-title").textContent = n.title;
    let html = kvHTML(n);
    if (n.summary) html += `<div class="block"><h3>Summary</h3><div class="md">${md(n.summary)}</div></div>`;
    if (n.has_notes) {
      html += `<div class="block"><h3>My notes</h3>` +
        n.sections.map((s) => (s.name ? `<h4>${esc(s.name)}</h4>` : "") + `<div class="md">${md(s.md)}</div>`).join("") + "</div>";
    }
    $("note-body").innerHTML = html;
    const d = $("note-dialog");
    if (!d.open) d.showModal();
    history.replaceState(null, "", "#note=" + encodeURIComponent(n.id));
  }

  function bindCards(groupsByNote, terms) {
    document.querySelectorAll("#results details.card").forEach((card) => {
      card.addEventListener("toggle", () => { if (card.open) fillCard(card, groupsByNote.get(+card.dataset.note), terms); });
    });
  }

  function renderBrowse() {
    const b = $("f-bucket").value, sub = $("f-subtopic").value, sem = $("f-semester").value;
    if (anyFilter()) {
      // list everything matching the filters, newest first
      const list = S.notes.filter(filtersPass).sort((x, y) => (y.year || "").localeCompare(x.year || "") || x.title.localeCompare(y.title));
      $("status").textContent = `${list.length} item${list.length === 1 ? "" : "s"}` +
        [sub ? (sub === NONE ? (b ? S.meta.buckets[b].title + " · " : "") + subLabel(sub) : sub) : (b && S.meta.buckets[b].title), sem]
          .filter(Boolean).map((x) => " · " + x).join("");
      $("results").innerHTML = list.map((n) => cardHTML(n, 0, null, null)).join("");
      bindCards(new Map(), null);
      return;
    }
    const m = S.meta;
    $("status").textContent = `${m.notes} papers · ${m.with_notes} with my notes · last updated ${new Date(m.built_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`;
    $("results").innerHTML = `<div class="browse">` + Object.entries(m.buckets).sort().map(([bk, info]) => {
      const total = Object.values(info.subtopics).reduce((a, c) => a + c, 0);
      return `<div class="bucket-card"><h3>${esc(info.title)} <span class="count">${total}</span></h3><ul>` +
        Object.entries(info.subtopics).sort().map(([s, c]) =>
          `<li><button type="button" data-b="${esc(bk)}" data-s="${esc(s)}">${esc(s || "(no subtopic)")}</button><span class="count">${c}</span></li>`).join("") +
        `</ul></div>`;
    }).join("") + `</div>`;
    document.querySelectorAll(".bucket-card button").forEach((btn) => btn.onclick = () => {
      $("f-bucket").value = btn.dataset.b; fillSubtopics(); $("f-subtopic").value = btn.dataset.s || NONE; update();
    });
  }

  function renderResults(q, ranked, usedMeaning) {
    const k = +$("top-k").value;
    const groups = ranked.groups.filter((g) => filtersPass(S.notes[g.note])).slice(0, k);
    const map = new Map(groups.map((g) => [g.note, g]));
    const mode = usedMeaning ? "keyword + meaning search"
      : (S.vectors && S.site.relay_url ? `keyword search${S.relayError ? " (meaning search unavailable: " + S.relayError + ")" : " · adding meaning search…"}` : "keyword search");
    $("status").textContent = groups.length ? `Top ${groups.length} for “${q}” · ${mode}` : `No matches for “${q}”${anyFilter() ? " with these filters" : ""}.`;
    const wasOpen = new Set([...document.querySelectorAll("#results details.card[open]")].map((c) => +c.dataset.note));
    $("results").innerHTML = groups.map((g, r) => cardHTML(S.notes[g.note], r + 1, g, ranked.terms)).join("");
    bindCards(map, ranked.terms);
    document.querySelectorAll("#results details.card").forEach((c) => { if (wasOpen.has(+c.dataset.note)) c.open = true; });
  }

  // ------------------------------------------------------------ search loop
  let timer = null;
  function update() {
    $("f-clear").hidden = !anyFilter();
    const q = $("q").value.trim();
    S.lastQuery = q;
    const url = new URL(location.href);
    q ? url.searchParams.set("q", q) : url.searchParams.delete("q");
    url.hash = "";
    history.replaceState(null, "", url);
    if (!q) { renderBrowse(); return; }
    const seq = ++S.seq;
    S.relayError = "";
    renderResults(q, rankNotes(q, S.qcache.get(q) || null), S.qcache.has(q));
    if (!S.qcache.has(q)) {
      embedQuery(q).then((qv) => {
        if (seq !== S.seq) return;                // a newer search started
        renderResults(q, rankNotes(q, qv), !!qv);
      });
    }
  }

  // ------------------------------------------------------------ boot
  async function boot() {
    const get = (p) => fetch(p, { cache: "no-cache" }).then((r) => { if (!r.ok) throw new Error(p + " " + r.status); return r; });
    try {
      const [site, meta, notes, chunks] = await Promise.all(
        ["data/site.json", "data/meta.json", "data/notes.json", "data/chunks.json"].map((p) => get(p).then((r) => r.json())));
      Object.assign(S, { site, meta, notes, chunks, dims: meta.dims || 512 });
      if (meta.has_vectors) {
        const buf = await get("data/vectors.bin").then((r) => r.arrayBuffer());
        if (buf.byteLength === chunks.length * S.dims) S.vectors = new Int8Array(buf);
      }
    } catch (e) {
      $("status").innerHTML = `<span class="err">Couldn't load the search index (${esc(e.message)}).</span>`;
      return;
    }
    buildBM25();

    const st = S.site;
    document.title = st.title || "Pensieve";
    $("site-title").textContent = st.title || "Pensieve";
    $("tagline").innerHTML = inline(esc(st.tagline || ""));
    $("description").innerHTML = inline(esc(st.description || ""));
    $("links").innerHTML = [st.github_url && `<span>🔗 Code: <a href="${esc(st.github_url)}" target="_blank" rel="noopener">${esc(st.github_url)}</a></span>`,
      st.home_url && `<span>🌐 ${esc(st.home_label || "See more of my work at")} <a href="${esc(st.home_url)}" target="_blank" rel="noopener">${esc(st.home_url.replace(/^https?:\/\//, ""))}</a></span>`]
      .filter(Boolean).join("");
    if (st.image) $("hero-img").innerHTML = `<img src="${esc(st.image)}" alt="A glowing stone basin in a dark library">`;
    $("footer").innerHTML = inline(esc(st.footer || "Built with Pensieve"));
    $("ai-toggle-wrap").hidden = !st.relay_url;

    $("f-bucket").innerHTML += Object.entries(S.meta.buckets).sort().map(([b, i]) => `<option value="${esc(b)}">${esc(i.title)}</option>`).join("");
    $("f-semester").innerHTML += (S.meta.semesters || []).slice().reverse().map((s) => `<option>${esc(s)}</option>`).join("");
    fillSubtopics();

    $("q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(update, 220); });
    $("q").addEventListener("keydown", (e) => { if (e.key === "Enter") { clearTimeout(timer); update(); } });
    ["use-notes", "use-papers", "top-k", "f-semester", "f-subtopic", "use-ai"].forEach((id) => $(id).addEventListener("change", update));
    $("f-bucket").addEventListener("change", () => { fillSubtopics(); update(); });
    $("f-clear").onclick = () => { $("f-bucket").value = ""; $("f-semester").value = ""; fillSubtopics(); update(); };
    $("theme-btn").onclick = () => {
      const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = t;
      try { localStorage.setItem("pensieve-theme", t); } catch (e) {}
    };
    $("note-close").onclick = () => $("note-dialog").close();
    $("note-dialog").addEventListener("close", () => history.replaceState(null, "", location.pathname + location.search));
    $("note-dialog").addEventListener("click", (e) => { if (e.target === $("note-dialog")) $("note-dialog").close(); });

    const params = new URLSearchParams(location.search);
    const m = location.hash.match(/^#note=(.+)$/);      // read before update() resets the URL
    if (params.get("q")) $("q").value = params.get("q");
    update();
    if (m) { const n = S.notes.find((x) => x.id === decodeURIComponent(m[1])); if (n) openNote(n); }
  }

  boot();
})();
