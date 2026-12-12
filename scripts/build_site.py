"""
Build the static Pensieve search site from an Obsidian vault.

    python scripts/build_site.py --out _site                 # uses vault.path from config
    python scripts/build_site.py --vault ../pensieve-vault --out _site --embed none

What it writes into --out:
    index.html, app.js, style.css, assets/      the page (copied from site/)
    data/site.json      title, tagline, links, relay URL (from the `site:` config section)
    data/notes.json     one entry per paper note (metadata, summary, your notes)
    data/chunks.json    searchable passages, each pointing at a note
    data/vectors.bin    one int8 embedding per passage (OpenAI text-embedding-3-small, 512 dims)

Embeddings
----------
--embed openai (default when OPENAI_API_KEY is set) embeds each passage. Passages
whose text hasn't changed reuse the vectors already in --out (from the last build),
so a rebuild only pays for what changed. --embed none builds a keyword-only index.

Notes with `publish: false` in their properties are left out of the site.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import load_config  # noqa: E402
from vault import PaperNote, Vault, split_authors, vault_from_config  # noqa: E402

EMBED_MODEL = "text-embedding-3-small"
DIMS = 512
CHUNK_CHARS = 1100
SITE_DIR = ROOT / "site"


# ------------------------------------------------------------------ chunking

def _split(lines: list[str], limit: int = CHUNK_CHARS) -> list[str]:
    """Group note lines/paragraphs into passages of about `limit` characters."""
    out, buf, size = [], [], 0
    for ln in lines:
        ln = ln.rstrip()
        if not ln.strip():
            continue
        if size + len(ln) > limit and buf:
            out.append("\n".join(buf))
            buf, size = [], 0
        buf.append(ln)
        size += len(ln) + 1
    if buf:
        out.append("\n".join(buf))
    return out


def pretty_bucket(folder: str) -> str:
    """'03_Cognitive_and_Affective_Mechanisms' -> 'Cognitive and Affective Mechanisms'"""
    return re.sub(r"^\d+[_ -]+", "", folder).replace("_", " ").strip() or folder


def note_to_entry(n: PaperNote, idx: int) -> dict:
    m = n.meta
    sections = [{"name": s.name, "md": "\n".join(s.lines).strip()} for s in n.sections if s.lines or s.name]
    has_notes = any(s["md"] for s in sections)
    return {
        "i": idx,
        "id": str(m.get("pensieve_id") or ""),
        "title": str(m.get("title") or "Untitled"),
        "authors": split_authors(m.get("authors")),
        "author_short": str(m.get("author_short") or ""),
        "year": str(m.get("year") or ""),
        "bucket": str(m.get("bucket") or ""),
        "bucket_title": str(m.get("bucket_title") or pretty_bucket(str(m.get("bucket") or ""))),
        "subtopic": str(m.get("subtopic") or ""),
        "semester": str(m.get("semester") or ""),
        "doi": str(m.get("doi") or ""),
        "url": str(m.get("url") or ""),
        "concepts": [str(c) for c in (m.get("concepts") or [])][:15],
        "summary": n.summary.strip(),
        "summary_source": str(m.get("summary_source") or ""),
        "sections": sections,
        "has_notes": has_notes,
        "source": str(m.get("source") or ""),
        "added": str(m.get("added") or ""),
    }


def chunks_for(e: dict) -> list[dict]:
    """Passages for one note. `t` is shown to readers; `ctx` is prepended only for embedding."""
    who = e["author_short"] or ", ".join(e["authors"][:3])
    ctx = f"{e['title']}. {who} ({e['year'] or 'n.d.'}). Topic: {e['subtopic'] or e['bucket_title']}."
    out = [{"n": e["i"], "k": "meta", "s": "",
            "t": " · ".join(x for x in [e["title"], who, e["year"], e["subtopic"], ", ".join(e["concepts"])] if x),
            "ctx": ""}]
    if e["summary"]:
        for t in _split(e["summary"].splitlines()):
            out.append({"n": e["i"], "k": "summary", "s": "Summary", "t": t, "ctx": ctx})
    for s in e["sections"]:
        for t in _split(s["md"].splitlines()):
            out.append({"n": e["i"], "k": "notes", "s": s["name"], "t": t, "ctx": ctx})
    for c in out:
        c["h"] = hashlib.sha1((c["ctx"] + "\n" + c["t"]).encode("utf-8")).hexdigest()[:16]
    return out


# ------------------------------------------------------------------ embeddings

def openai_embed(texts: list[str], key: str) -> list[list[float]]:
    body = json.dumps({"model": EMBED_MODEL, "input": texts, "dimensions": DIMS}).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/embeddings", data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read())
            return [d["embedding"] for d in sorted(data["data"], key=lambda d: d["index"])]
        except Exception as ex:  # noqa: BLE001
            if attempt == 4:
                raise
            print(f"    embedding call failed ({ex}); retrying")
            time.sleep(2 ** attempt)
    return []


def fake_embed(texts: list[str]) -> list[list[float]]:
    """Deterministic stand-in for tests: bag of hashed words, so overlapping text is 'similar'."""
    out = []
    for t in texts:
        v = [0.0] * DIMS
        for w in re.findall(r"[a-z]{3,}", t.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIMS] += 1.0
        out.append(v)
    return out


def quantize(v: list[float]) -> tuple[bytes, float]:
    norm = sum(x * x for x in v) ** 0.5 or 1.0
    v = [x / norm for x in v]
    scale = (max(abs(x) for x in v) or 1.0) / 127.0
    q = [max(-127, min(127, round(x / scale))) for x in v]
    return struct.pack(f"{DIMS}b", *q), scale


def load_previous(out: Path, mode: str) -> dict[str, tuple[bytes, float]]:
    """hash -> (int8 bytes, scale) from the last build in `out`, for reuse."""
    try:
        chunks = json.loads((out / "data" / "chunks.json").read_text(encoding="utf-8"))
        meta = json.loads((out / "data" / "meta.json").read_text(encoding="utf-8"))
        blob = (out / "data" / "vectors.bin").read_bytes()
    except Exception:  # noqa: BLE001
        return {}
    if (meta.get("dims") != DIMS or meta.get("model") != EMBED_MODEL or not meta.get("has_vectors")
            or meta.get("embed_mode", "openai") != mode):
        return {}
    prev = {}
    for i, c in enumerate(chunks):
        if "h" in c and "q" in c and (i + 1) * DIMS <= len(blob):
            prev[c["h"]] = (blob[i * DIMS:(i + 1) * DIMS], c["q"])
    return prev


# ------------------------------------------------------------------ main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vault", default="", help="Vault folder (default: vault.path from config).")
    ap.add_argument("--out", default="_site", help="Output folder (default: _site).")
    ap.add_argument("--embed", choices=["openai", "none", "fake"], default="",
                    help="openai (default if OPENAI_API_KEY is set), none, or fake (tests).")
    args = ap.parse_args()

    cfg = load_config(ROOT)
    vault = Vault(Path(args.vault)) if args.vault else vault_from_config(cfg, ROOT)
    out = Path(args.out)
    mode = args.embed or ("openai" if os.getenv("OPENAI_API_KEY") else "none")
    key = os.getenv("OPENAI_API_KEY", "")
    if mode == "openai" and not key:
        sys.exit("OPENAI_API_KEY is not set (use --embed none for a keyword-only build).")

    print(f"Vault: {vault.root}\nOut:   {out}\nEmbeddings: {mode}")
    notes = [n for n in vault.iter_notes() if n.meta.get("publish", True) is not False]
    notes.sort(key=lambda n: (str(n.meta.get("bucket") or ""), str(n.meta.get("subtopic") or ""),
                              str(n.meta.get("title") or "").lower()))
    entries = [note_to_entry(n, i) for i, n in enumerate(notes)]
    chunks = [c for e in entries for c in chunks_for(e)]
    print(f"Notes: {len(entries)}  Passages: {len(chunks)}")

    prev = load_previous(out, mode) if mode in ("openai", "fake") else {}

    # Page files (fresh copy each build; data/ is rewritten below)
    out.mkdir(parents=True, exist_ok=True)
    for f in SITE_DIR.iterdir():
        dest = out / f.name
        if f.is_dir():
            shutil.copytree(f, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(f, dest)
    img = ROOT / "assets" / "pensieve.jpg"
    if img.exists():
        (out / "assets").mkdir(exist_ok=True)
        shutil.copy2(img, out / "assets" / "pensieve.jpg")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    data = out / "data"
    data.mkdir(exist_ok=True)

    # Embeddings
    has_vectors = mode in ("openai", "fake")
    blob = bytearray()
    if has_vectors:
        todo = [i for i, c in enumerate(chunks) if c["h"] not in prev]
        print(f"Embedding {len(todo)} new/changed passages (reusing {len(chunks) - len(todo)})")
        fresh: dict[int, tuple[bytes, float]] = {}
        for b in range(0, len(todo), 96):
            idx = todo[b:b + 96]
            texts = [(chunks[i]["ctx"] + "\n" + chunks[i]["t"]).strip() for i in idx]
            vecs = openai_embed(texts, key) if mode == "openai" else fake_embed(texts)
            for i, v in zip(idx, vecs):
                fresh[i] = quantize(v)
        for i, c in enumerate(chunks):
            qb, scale = fresh.get(i) or prev[c["h"]]
            blob += qb
            c["q"] = round(scale, 8)
    (data / "vectors.bin").write_bytes(bytes(blob))

    for c in chunks:
        c.pop("ctx", None)
    (data / "notes.json").write_text(json.dumps(entries, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (data / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    scfg = cfg.get("site", {}) or {}
    site = {
        "title": scfg.get("title", "Pensieve"),
        "tagline": scfg.get("tagline", "A memory basin for **papers** and **notes**."),
        "description": scfg.get("description", ""),
        "github_url": scfg.get("github_url") or (cfg.get("app", {}) or {}).get("github_url", ""),
        "home_url": scfg.get("home_url", ""),
        "home_label": scfg.get("home_label", ""),
        "relay_url": (scfg.get("relay_url") or "").rstrip("/"),
        "image": "assets/pensieve.jpg" if img.exists() else "",
        "footer": scfg.get("footer", ""),
    }
    (data / "site.json").write_text(json.dumps(site, ensure_ascii=False, indent=1), encoding="utf-8")
    buckets = {}
    for e in entries:
        b = buckets.setdefault(e["bucket"], {"title": e["bucket_title"] or e["bucket"], "subtopics": {}})
        b["subtopics"][e["subtopic"]] = b["subtopics"].get(e["subtopic"], 0) + 1
    (data / "meta.json").write_text(json.dumps({
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": EMBED_MODEL, "dims": DIMS, "has_vectors": has_vectors, "embed_mode": mode,
        "notes": len(entries), "chunks": len(chunks),
        "with_notes": sum(1 for e in entries if e["has_notes"]),
        "semesters": sorted({e["semester"] for e in entries if e["semester"]},
                            key=lambda s: (s.split()[-1], {"Spring": 0, "Summer": 1, "Fall": 2}.get(s.split()[0], 3))),
        "buckets": buckets,
    }, ensure_ascii=False), encoding="utf-8")
    cname = (scfg.get("cname") or "").strip()
    if cname:
        (out / "CNAME").write_text(cname + "\n", encoding="utf-8")
    size = sum(f.stat().st_size for f in data.iterdir())
    print(f"Wrote {out} (data: {size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
