"""
The private library index: your vault notes plus the full text of your Zotero papers,
kept on this computer only.

    build:  scripts/build_library_index.py   (run it again any time; only changes are redone)
    use:    scripts/pensieve_mcp.py          (Claude Desktop connector)

Storage is one SQLite file (default data/_local/library/library.sqlite):

    docs    one row per paper: vault-note metadata and/or Zotero metadata
    chunks  passages: note summary, note sections, paper full text (with PDF pages)
    chunks_fts   SQLite FTS5 keyword index over the passages
    parts   a signature per (paper, part) so unchanged papers are skipped

Meaning search uses a local Ollama embedding model (default nomic-embed-text).
Vectors are stored with each passage, normalised, as float16. Passages without a
vector yet are embedded at the end of a build, so an interrupted build just resumes.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from config import resolve_path
from vault import PaperNote

CHUNKER_VERSION = "1"
DEFAULTS = {
    "dir": "data/_local/library",
    "ollama_url": "http://localhost:11434",
    "embed_model": "nomic-embed-text",
    "doc_prefix": "search_document: ",
    "query_prefix": "search_query: ",
    "chunk_chars": 1500,
    "overlap_chars": 200,
    "drop_references": True,
    "ocr": False,
    "ocr_language": "eng",
    "max_pages": 400,
    "exclude_collections": [],
}

STOP = set("""a an and are as at be but by for from has have how i if in into is it its of on or
that the their there these they this to was were what when where which who why will with
does do did not no can could should would about between than then so such we our you your
paper papers study studies""".split())


def settings(cfg: dict) -> dict:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ((cfg or {}).get("library_index") or {}).items() if v is not None})
    return s


def index_path(cfg: dict, root: Path) -> Path:
    return resolve_path(root, settings(cfg)["dir"], DEFAULTS["dir"]) / "library.sqlite"


def sha(text: str, n: int = 16) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:n]


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").casefold()).strip()


def norm_doi(d: str) -> str:
    d = (d or "").strip().casefold()
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", d)


def short_authors(authors: list[str]) -> str:
    def surname(a: str) -> str:
        a = a.strip()
        if "," in a:
            return a.split(",")[0].strip()
        return a.split()[-1] if a.split() else a
    if len(authors or []) == 1 and "," in authors[0] and " " in authors[0].split(",")[0].strip():
        # one string holding a list ("Christin Scholz, Hang-Yee Chan, ..."), not "Surname, First"
        authors = [a.strip() for a in re.split(r",|\band\b|&", authors[0]) if a.strip()]
    if not authors:
        return ""
    if len(authors) == 1:
        return surname(authors[0])
    if len(authors) == 2:
        return f"{surname(authors[0])} & {surname(authors[1])}"
    return f"{surname(authors[0])} et al."


def pretty_bucket(folder: str) -> str:
    return re.sub(r"^\d+_", "", folder or "").replace("_", " ").strip()


# ================================================================ database

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS docs (
    doc_id TEXT PRIMARY KEY,
    pensieve_id TEXT, zotero_key TEXT,
    title TEXT, authors TEXT, author_short TEXT, year TEXT,
    doi TEXT, url TEXT, publication TEXT,
    bucket TEXT, bucket_title TEXT, subtopic TEXT, semester TEXT,
    collections TEXT, note_path TEXT,
    has_note INTEGER DEFAULT 0, has_summary INTEGER DEFAULT 0, has_fulltext INTEGER DEFAULT 0,
    pages INTEGER DEFAULT 0, fulltext_status TEXT DEFAULT '', pdf_key TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS parts (doc_id TEXT, part TEXT, sig TEXT, PRIMARY KEY (doc_id, part));
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    chunk_id TEXT UNIQUE, doc_id TEXT, part TEXT, kind TEXT, section TEXT,
    seq INTEGER, page_start INTEGER, page_end INTEGER, page_label TEXT, att_key TEXT,
    text TEXT, h TEXT, vec BLOB
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id, part, seq);
CREATE INDEX IF NOT EXISTS chunks_h ON chunks(h);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    try:
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, title, tokenize='porter unicode61')")
        con.execute("INSERT OR REPLACE INTO meta VALUES ('fts', '1')")
    except sqlite3.OperationalError:
        con.execute("INSERT OR REPLACE INTO meta VALUES ('fts', '0')")
    return con


def has_fts(con: sqlite3.Connection) -> bool:
    r = con.execute("SELECT value FROM meta WHERE key='fts'").fetchone()
    return bool(r and r[0] == "1")


def get_meta(con, key: str, default: str = "") -> str:
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(con, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))


# ================================================================ text extraction

_REF_HEAD = re.compile(r"^\s*(\d+\.?\s*)?(references|bibliography|works cited|literature cited|reference list)\s*$", re.I | re.M)


def clean_page(text: str) -> str:
    text = text.replace("­", "").replace("ﬁ", "fi").replace("ﬂ", "fl")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # re-join hyphenated words
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


@dataclass
class Page:
    no: int          # 1-based page in the PDF
    label: str       # printed page number if the PDF has one
    text: str


def pdf_pages(path: Path, ocr: bool = False, lang: str = "eng", max_pages: int = 400) -> tuple[list[Page], str]:
    """Text per page. Returns (pages, status) where status is ok / scanned / ocr / error:..."""
    try:
        import pymupdf as fitz  # PyMuPDF 1.24+
    except ImportError:
        import fitz

    try:
        doc = fitz.open(str(path))
    except Exception as e:  # noqa: BLE001
        return [], f"error: {type(e).__name__}"
    pages: list[Page] = []
    try:
        if doc.needs_pass:
            return [], "error: password-protected"
        n = min(len(doc), int(max_pages))
        for i in range(n):
            pg = doc[i]
            try:
                label = pg.get_label() or ""
            except Exception:  # noqa: BLE001
                label = ""
            pages.append(Page(i + 1, label, clean_page(pg.get_text("text", sort=True))))
        chars = sum(len(p.text) for p in pages)
        if pages and chars / len(pages) >= 200:
            return pages, "ok"
        if not ocr:
            return pages, "scanned"
        out = []
        for i in range(n):
            pg = doc[i]
            try:
                tp = pg.get_textpage_ocr(language=lang, dpi=200, full=True)
                out.append(Page(i + 1, pages[i].label, clean_page(pg.get_text("text", textpage=tp, sort=True))))
            except Exception as e:  # noqa: BLE001
                return pages, f"scanned (OCR failed: {str(e)[:80]})"
        return out, "ocr"
    finally:
        doc.close()


def drop_references(pages: list[Page]) -> list[Page]:
    """Cut the reference list: the last 'References' heading in the back half."""
    total = sum(len(p.text) for p in pages)
    if not total:
        return pages
    seen = 0
    cut: tuple[int, int] | None = None
    for i, p in enumerate(pages):
        for m in _REF_HEAD.finditer(p.text):
            if seen + m.start() > total * 0.5:
                cut = (i, m.start())
        seen += len(p.text)
    if not cut:
        return pages
    i, pos = cut
    out = pages[:i] + [Page(pages[i].no, pages[i].label, pages[i].text[:pos].rstrip())]
    return [p for p in out if p.text.strip()]


def _pieces(text: str, limit: int) -> list[str]:
    """Paragraphs, with long ones split at sentence ends."""
    out = []
    for para in re.split(r"\n\s*\n", text):
        para = re.sub(r"\s*\n\s*", " ", para).strip()
        if not para:
            continue
        while len(para) > limit:
            cut = max(para.rfind(". ", 0, limit), para.rfind("? ", 0, limit), para.rfind("; ", 0, limit))
            cut = cut + 1 if cut > limit * 0.4 else para.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            out.append(para)
    return out


def chunk_pages(pages: list[Page], limit: int = 1500, overlap: int = 200) -> list[dict]:
    """Passages of about `limit` characters that remember which pages they span.
    Each passage starts with up to `overlap` characters carried over from the last one."""
    chunks: list[dict] = []
    buf: list[tuple[str, Page]] = []
    size = fresh = 0

    def emit():
        nonlocal buf, size, fresh
        text = " ".join(t for t, _ in buf).strip()
        first, last = buf[0][1], buf[-1][1]
        label = first.label if (first.label == last.label or not last.label) else f"{first.label}–{last.label}"
        chunks.append({"text": text, "page_start": first.no, "page_end": last.no, "page_label": label})
        keep, kept = [], 0
        for t, p in reversed(buf):
            if kept + len(t) > overlap:
                break
            keep.insert(0, (t, p))
            kept += len(t) + 1
        buf, size, fresh = keep, kept, 0

    for p in pages:
        for piece in _pieces(p.text, limit):
            # Emit when full, but don't leave a scrap: small buffers absorb the next piece.
            if fresh and size + len(piece) > limit and size >= limit * 0.4:
                emit()
            buf.append((piece, p))
            size += len(piece) + 1
            fresh += 1
    if fresh:
        emit()
    return [c for c in chunks if len(c["text"]) >= 80]


def ftcache_pages(path: Path) -> list[Page]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return [Page(0, "", clean_page(text))] if text.strip() else []


# ================================================================ notes

def note_parts(n: PaperNote) -> list[dict]:
    """Chunks for one vault note (summary + each notes section)."""
    out = []

    def split(lines: list[str], limit: int = 1200) -> list[str]:
        res, buf, size = [], [], 0
        for ln in lines:
            ln = ln.rstrip()
            if not ln.strip():
                continue
            if size + len(ln) > limit and buf:
                res.append("\n".join(buf))
                buf, size = [], 0
            buf.append(ln)
            size += len(ln) + 1
        if buf:
            res.append("\n".join(buf))
        return res

    if n.summary.strip():
        for t in split(n.summary.strip().splitlines()):
            out.append({"kind": "summary", "section": "Summary", "text": t})
    for s in n.sections:
        md = [ln for ln in s.lines]
        for t in split(md):
            out.append({"kind": "notes", "section": s.name or "Notes", "text": t})
    return out


# ================================================================ embeddings

class Embedder:
    def __init__(self, s: dict):
        self.url = str(s["ollama_url"]).rstrip("/")
        self.model = str(s["embed_model"])
        self.doc_prefix = str(s.get("doc_prefix") or "")
        self.query_prefix = str(s.get("query_prefix") or "")

    @property
    def name(self) -> str:
        return f"ollama:{self.model}"

    def _embed(self, texts: list[str], timeout: float = 300) -> np.ndarray:
        body = json.dumps({"model": self.model, "input": texts, "truncate": True}).encode()
        req = urllib.request.Request(self.url + "/api/embed", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="ignore")[:200]
            if "not found" in msg:
                raise RuntimeError(f"Ollama doesn't have {self.model} yet. Run: ollama pull {self.model}") from e
            raise RuntimeError(f"Ollama error {e.code}: {msg}") from e
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"Couldn't reach Ollama at {self.url}. Is Ollama running?") from e
        v = np.asarray(data["embeddings"], dtype=np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
        return v

    def docs(self, texts: list[str]) -> np.ndarray:
        return self._embed([self.doc_prefix + t for t in texts])

    def query(self, text: str) -> np.ndarray:
        return self._embed([self.query_prefix + text], timeout=60)[0]


class FakeEmbedder(Embedder):
    """Deterministic hashed bag-of-words vectors, for tests without Ollama."""
    def __init__(self, s: dict | None = None, dims: int = 256):
        self.model, self.dims = "fake", dims
        self.doc_prefix = self.query_prefix = ""

    @property
    def name(self) -> str:
        return "fake"

    def _embed(self, texts, timeout=0):
        out = np.zeros((len(texts), self.dims), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[a-z]{3,}", t.lower()):
                out[i, int(sha(w, 8), 16) % self.dims] += 1
        out /= np.linalg.norm(out, axis=1, keepdims=True) + 1e-9
        return out


# ================================================================ building

class Builder:
    def __init__(self, con: sqlite3.Connection, s: dict, log: Callable[[str], None] = print):
        self.con, self.s, self.log = con, s, log
        self.fts = has_fts(con)
        self.touched: set[str] = set()

    # ---- docs
    def upsert_doc(self, doc_id: str, **fields) -> None:
        self.touched.add(doc_id)
        row = self.con.execute("SELECT doc_id FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
        if row is None:
            self.con.execute("INSERT INTO docs (doc_id) VALUES (?)", (doc_id,))
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            self.con.execute(f"UPDATE docs SET {cols} WHERE doc_id=?", (*fields.values(), doc_id))

    def part_sig(self, doc_id: str, part: str) -> str | None:
        r = self.con.execute("SELECT sig FROM parts WHERE doc_id=? AND part=?", (doc_id, part)).fetchone()
        return r[0] if r else None

    def replace_part(self, doc_id: str, part: str, sig: str, chunks: list[dict], title_line: str, ctx: str) -> int:
        """Swap a part's passages, reusing vectors for unchanged text."""
        old = {r["h"]: r["vec"] for r in self.con.execute(
            "SELECT h, vec FROM chunks WHERE doc_id=? AND part=? AND vec IS NOT NULL", (doc_id, part))}
        self.delete_part(doc_id, part)
        for seq, c in enumerate(chunks):
            h = sha(ctx + "\n" + c["text"])
            vec = old.get(h)
            if vec is None:
                r = self.con.execute("SELECT vec FROM chunks WHERE h=? AND vec IS NOT NULL LIMIT 1", (h,)).fetchone()
                vec = r[0] if r else None
            cur = self.con.execute(
                "INSERT INTO chunks (chunk_id, doc_id, part, kind, section, seq, page_start, page_end, page_label, "
                "att_key, text, h, vec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"{doc_id}#{part}{seq}", doc_id, part, c["kind"], c.get("section", ""), seq,
                 c.get("page_start") or 0, c.get("page_end") or 0, c.get("page_label", ""),
                 c.get("att_key", ""), c["text"], h, vec))
            if self.fts:
                self.con.execute("INSERT INTO chunks_fts (rowid, text, title) VALUES (?,?,?)",
                                 (cur.lastrowid, c["text"], title_line))
        self.con.execute("INSERT OR REPLACE INTO parts VALUES (?,?,?)", (doc_id, part, sig))
        return len(chunks)

    def delete_part(self, doc_id: str, part: str) -> None:
        if self.fts:
            self.con.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE doc_id=? AND part=?)",
                             (doc_id, part))
        self.con.execute("DELETE FROM chunks WHERE doc_id=? AND part=?", (doc_id, part))
        self.con.execute("DELETE FROM parts WHERE doc_id=? AND part=?", (doc_id, part))

    def delete_doc(self, doc_id: str) -> None:
        for (part,) in self.con.execute("SELECT DISTINCT part FROM parts WHERE doc_id=?", (doc_id,)).fetchall():
            self.delete_part(doc_id, part)
        self.delete_part(doc_id, "")
        self.con.execute("DELETE FROM docs WHERE doc_id=?", (doc_id,))

    # ---- embeddings
    def embed_missing(self, embedder: Embedder, batch: int = 32, limit: int | None = None,
                      progress: Callable[[int, int], None] | None = None) -> int:
        if get_meta(self.con, "embed_model") not in ("", embedder.name):
            self.log(f"Embedding model changed to {embedder.name}: clearing old vectors.")
            self.con.execute("UPDATE chunks SET vec=NULL")
        set_meta(self.con, "embed_model", embedder.name)
        self.con.commit()
        rows = self.con.execute(
            "SELECT c.id, c.text, d.title, d.author_short, d.year FROM chunks c JOIN docs d USING (doc_id) "
            "WHERE c.vec IS NULL ORDER BY c.id").fetchall()
        if limit is not None:
            rows = rows[:limit]
        done = 0
        for i in range(0, len(rows), batch):
            part = rows[i:i + batch]
            texts = [f"{r['title']}. {r['author_short']} ({r['year'] or 'n.d.'}).\n{r['text']}" for r in part]
            vecs = embedder.docs(texts).astype(np.float16)
            self.con.executemany("UPDATE chunks SET vec=? WHERE id=?",
                                 [(v.tobytes(), r["id"]) for v, r in zip(vecs, part)])
            self.con.commit()
            done += len(part)
            if progress:
                progress(done, len(rows))
        if rows:
            set_meta(self.con, "dims", len(vecs[0]))
        return done


# ================================================================ searching

def fts_query(q: str) -> str:
    words = [w for w in re.findall(r"[\w'-]+", q.lower()) if w not in STOP and len(w) > 1]
    words = [w.strip("'-") for w in words if w.strip("'-")]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


class Library:
    """Read side, used by the MCP server and the chat page."""

    def __init__(self, db: Path, s: dict, embedder: Embedder | None = None):
        self.db, self.s = db, s
        self.con = sqlite3.connect(str(db), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.embedder = embedder if embedder is not None else Embedder(s)
        self._loaded_at = 0.0
        self._mtime = -1.0
        self.reload()

    def reload(self, force: bool = False) -> None:
        mtime = self.db.stat().st_mtime if self.db.exists() else 0
        if not force and mtime == self._mtime:
            return
        self._mtime = mtime
        self.docs = {r["doc_id"]: dict(r) for r in self.con.execute("SELECT * FROM docs")}
        for d in self.docs.values():
            d["authors"] = json.loads(d["authors"] or "[]")
            d["collections"] = json.loads(d["collections"] or "[]")
        rows = self.con.execute("SELECT id, doc_id, kind, vec FROM chunks ORDER BY id").fetchall()
        self.ids = np.array([r["id"] for r in rows], dtype=np.int64)
        self.chunk_doc = [r["doc_id"] for r in rows]
        self.chunk_kind = [r["kind"] for r in rows]
        self.pos = {int(i): n for n, i in enumerate(self.ids)}
        dims = int(get_meta(self.con, "dims", "0") or 0)
        self.vecs = None
        self.has_vec = np.zeros(len(rows), dtype=bool)
        if dims:
            m = np.zeros((len(rows), dims), dtype=np.float16)
            for n, r in enumerate(rows):
                if r["vec"] is not None and len(r["vec"]) == dims * 2:
                    m[n] = np.frombuffer(r["vec"], dtype=np.float16)
                    self.has_vec[n] = True
            self.vecs = m
        self.fts = has_fts(self.con)
        self._loaded_at = time.time()

    # ---- filters
    def doc_matches(self, d: dict, f: dict) -> bool:
        if f.get("doc_id") and d["doc_id"] != f["doc_id"] and d.get("pensieve_id") != f["doc_id"] \
                and d.get("zotero_key") != f["doc_id"]:
            return False
        if f.get("bucket"):
            b = f["bucket"].casefold()
            if b not in (d.get("bucket") or "").casefold() and b not in (d.get("bucket_title") or "").casefold():
                return False
        if f.get("subtopic") and f["subtopic"].casefold() not in (d.get("subtopic") or "").casefold():
            return False
        if f.get("author") and f["author"].casefold() not in " ".join(d["authors"]).casefold():
            return False
        if f.get("collection") and not any(f["collection"].casefold() in c.casefold() for c in d["collections"]):
            return False
        y = int(d["year"]) if str(d.get("year") or "").isdigit() else None
        if f.get("year_from") and (y is None or y < int(f["year_from"])):
            return False
        if f.get("year_to") and (y is None or y > int(f["year_to"])):
            return False
        return True

    def search(self, query: str, k: int = 8, kinds: Iterable[str] | None = None, per_doc: int = 3,
               **filters) -> tuple[list[dict], dict]:
        self.reload()
        kinds = set(kinds or [])
        allowed_docs = {i for i, d in self.docs.items() if self.doc_matches(d, filters)}
        mask = np.array([(dd in allowed_docs) and (not kinds or kk in kinds)
                         for dd, kk in zip(self.chunk_doc, self.chunk_kind)], dtype=bool)
        info = {"meaning_search": False, "keyword_search": self.fts, "candidates": int(mask.sum())}
        if not mask.any():
            return [], info
        ranks: dict[int, float] = {}

        # keyword (BM25)
        if self.fts and query.strip():
            q = fts_query(query)
            if q:
                lim = 300 if len(allowed_docs) == len(self.docs) and not kinds else 5000
                rows = self.con.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 0.6) LIMIT ?",
                    (q, lim)).fetchall()
                r = 0
                for (rowid,) in rows:
                    n = self.pos.get(int(rowid))
                    if n is None or not mask[n]:
                        continue
                    ranks[n] = ranks.get(n, 0) + 1 / (60 + r)
                    r += 1
                    if r >= 150:
                        break

        # meaning (cosine)
        if self.vecs is not None and query.strip():
            try:
                qv = self.embedder.query(query).astype(np.float32)
                if len(qv) == self.vecs.shape[1]:
                    idx = np.where(mask & self.has_vec)[0]
                    sims = np.empty(len(idx), dtype=np.float32)
                    for s0 in range(0, len(idx), 8192):
                        part = idx[s0:s0 + 8192]
                        sims[s0:s0 + 8192] = self.vecs[part].astype(np.float32) @ qv
                    top = idx[np.argsort(-sims)[:150]]
                    for r, n in enumerate(top):
                        ranks[int(n)] = ranks.get(int(n), 0) + 1 / (60 + r)
                    info["meaning_search"] = True
                else:
                    info["note"] = "Index was built with a different embedding model; rebuild it."
            except Exception as e:  # noqa: BLE001 - keyword search still works
                info["note"] = f"Meaning search unavailable ({e}); keyword results only."

        if self.vecs is None and query.strip():
            info["note"] = "no vectors yet: run build_library_index.py with Ollama running"
        order = sorted(ranks, key=lambda n: -ranks[n])
        out, per = [], {}
        for n in order:
            d = self.chunk_doc[n]
            if per.get(d, 0) >= per_doc:
                continue
            per[d] = per.get(d, 0) + 1
            out.append(self.passage(int(self.ids[n]), score=ranks[n]))
            if len(out) >= k:
                break
        return out, info

    # ---- lookups
    def passage(self, rowid: int, score: float | None = None) -> dict:
        r = dict(self.con.execute("SELECT * FROM chunks WHERE id=?", (rowid,)).fetchone())
        return self._format(r, score)

    def _format(self, r: dict, score: float | None = None) -> dict:
        d = self.docs.get(r["doc_id"], {})
        out = {
            "passage_id": r["chunk_id"],
            "paper": cite(d),
            "doc_id": r["doc_id"],
            "kind": {"summary": "your note: summary", "notes": "your notes", "fulltext": "paper text",
                     "abstract": "abstract"}.get(r["kind"], r["kind"]),
            "section": r["section"] or "",
            "text": r["text"],
        }
        if r["kind"] == "fulltext" and r["page_start"]:
            pg = r["page_label"] or (str(r["page_start"]) if r["page_start"] == r["page_end"]
                                     else f"{r['page_start']}–{r['page_end']}")
            out["page"] = pg
            out["pdf_page"] = r["page_start"]
            if r.get("att_key"):
                out["open_in_zotero"] = f"zotero://open-pdf/library/items/{r['att_key']}?page={r['page_start']}"
        if d.get("bucket"):
            out["topic"] = " / ".join(x for x in [d.get("bucket_title"), d.get("subtopic")] if x)
        if score is not None:
            out["score"] = round(score * 1000, 1)
        return out

    def get_passage(self, passage_id: str, neighbours: int = 1) -> list[dict]:
        self.reload()
        r = self.con.execute("SELECT * FROM chunks WHERE chunk_id=?", (passage_id,)).fetchone()
        if not r:
            return []
        rows = self.con.execute(
            "SELECT * FROM chunks WHERE doc_id=? AND part=? AND seq BETWEEN ? AND ? ORDER BY seq",
            (r["doc_id"], r["part"], r["seq"] - neighbours, r["seq"] + neighbours)).fetchall()
        return [self._format(dict(x)) for x in rows]

    def find_doc(self, ref: str) -> dict | None:
        self.reload()
        ref = (ref or "").strip()
        if ref in self.docs:
            return self.docs[ref]
        for d in self.docs.values():
            if ref in (d.get("pensieve_id"), d.get("zotero_key")) or (d.get("doi") and norm_doi(ref) == norm_doi(d["doi"])):
                return d
        want = norm_title(ref)
        if not want:
            return None
        words = set(want.split())
        best, best_score = None, 0.0
        for d in self.docs.values():
            t = norm_title(d.get("title") or "")
            if t == want:
                return d
            # the paper's "words": title + author surnames + year, so "Chen 2021 bots" works
            who = norm_title(" ".join(d.get("authors") or []) + " " + (d.get("author_short") or ""))
            have = set(t.split()) | set(who.split()) | {str(d.get("year") or "")}
            covered = len(words & have) / len(words)
            score = covered + (0.2 if want in t else 0) + 0.01 * len(words & set(t.split()))
            if score > best_score:
                best, best_score = d, score
        return best if best_score >= 0.75 else None

    def list_docs(self, limit: int = 50, has_note: bool | None = None, has_fulltext: bool | None = None,
                  title_contains: str = "", sort: str = "year", **filters) -> tuple[list[dict], int]:
        self.reload()
        out = []
        for d in self.docs.values():
            if not self.doc_matches(d, filters):
                continue
            if has_note is not None and bool(d["has_note"]) != has_note:
                continue
            if has_fulltext is not None and bool(d["has_fulltext"]) != has_fulltext:
                continue
            if title_contains and title_contains.casefold() not in (d.get("title") or "").casefold():
                continue
            out.append(d)
        if sort == "title":
            out.sort(key=lambda d: (d.get("title") or "").casefold())
        elif sort == "added":
            out.sort(key=lambda d: d["doc_id"])
        else:
            out.sort(key=lambda d: (str(d.get("year") or "0"), d.get("title") or ""), reverse=True)
        return out[:limit], len(out)

    def overview(self) -> dict:
        self.reload()
        docs = list(self.docs.values())
        topics: dict[str, dict[str, int]] = {}
        for d in docs:
            if d.get("bucket"):
                b = d.get("bucket_title") or d["bucket"]
                topics.setdefault(b, {})
                sub = d.get("subtopic") or "(no subtopic)"
                topics[b][sub] = topics[b].get(sub, 0) + 1
        missing = int((~self.has_vec).sum()) if len(self.has_vec) else 0
        return {
            "papers": len(docs),
            "with_your_notes": sum(1 for d in docs if d["has_note"]),
            "with_full_text": sum(1 for d in docs if d["has_fulltext"]),
            "zotero_only": sum(1 for d in docs if not d["has_note"]),
            "passages": len(self.ids),
            "passages_without_vectors": missing,
            "embedding_model": get_meta(self.con, "embed_model"),
            "last_built": get_meta(self.con, "built_at"),
            "topics": topics,
        }


def cite(d: dict) -> str:
    who = d.get("author_short") or short_authors(d.get("authors") or [])
    yr = d.get("year") or "n.d."
    t = d.get("title") or "Untitled"
    return f"{who} ({yr}). {t}" if who else f"{t} ({yr})"
