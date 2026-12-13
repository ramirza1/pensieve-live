"""
Build (or update) the private library index: vault notes + Zotero full text.

    python scripts/build_library_index.py              # update: only new/changed papers
    python scripts/build_library_index.py --no-embed   # text only; embed later
    python scripts/build_library_index.py --rebuild    # start from scratch

Needs Zotero 7 open (for papers) and Ollama running (for meaning search). Without
Zotero it indexes just your notes; without Ollama it stops before embedding and the
next run carries on from there. Settings live under `library_index:` in config.yaml
(override them in config.local.yaml). A report is written next to the index.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import load_config  # noqa: E402
from library_index import (  # noqa: E402
    CHUNKER_VERSION, Builder, Embedder, FakeEmbedder, chunk_pages, connect, drop_references,
    ftcache_pages, index_path, norm_doi, norm_title, note_parts, pdf_pages, pretty_bucket, set_meta,
    settings, sha, short_authors,
)
from vault import split_authors, vault_from_config  # noqa: E402
import zotero_local  # noqa: E402


def log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-zotero", action="store_true", help="index vault notes only")
    ap.add_argument("--no-embed", action="store_true", help="skip the embedding step")
    ap.add_argument("--rebuild", action="store_true", help="delete the index and start again")
    ap.add_argument("--limit", type=int, default=None, help="only process this many Zotero papers (testing)")
    ap.add_argument("--fake-embed", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    cfg = load_config(ROOT)
    s = settings(cfg)
    db = index_path(cfg, ROOT)
    if args.rebuild and db.exists():
        db.unlink()
        log(f"Deleted {db}")
    con = connect(db)
    b = Builder(con, s, log)
    t0 = time.time()
    report: dict = {"scanned": [], "errors": [], "no_file": [], "excluded": 0, "matched_notes": 0}

    # ------------------------------------------------------------ vault notes
    vault = vault_from_config(cfg, ROOT)
    by_key, by_doi, by_title = {}, {}, {}
    n_notes = changed_notes = 0
    for note in vault.iter_notes():
        m = note.meta
        doc_id = note.pensieve_id
        authors = split_authors(m.get("authors"))
        title = str(m.get("title") or "Untitled")
        b.upsert_doc(
            doc_id, pensieve_id=doc_id, title=title, authors=json.dumps(authors),
            author_short=str(m.get("author_short") or short_authors(authors)), year=str(m.get("year") or ""),
            doi=str(m.get("doi") or ""), url=str(m.get("url") or ""),
            bucket=str(m.get("bucket") or ""),
            bucket_title=str(m.get("bucket_title") or pretty_bucket(str(m.get("bucket") or ""))),
            subtopic=str(m.get("subtopic") or ""), semester=str(m.get("semester") or ""),
            note_path=str(note.path or ""), has_note=1, has_summary=int(bool(note.summary.strip())),
            zotero_key=str(m.get("zotero_key") or ""))
        text = note.to_markdown()
        sig = sha(CHUNKER_VERSION + text)
        if b.part_sig(doc_id, "n") != sig:
            title_line = f"{title} {' '.join(authors)} {m.get('year') or ''}"
            b.replace_part(doc_id, "n", sig, note_parts(note), title_line, title)
            changed_notes += 1
        if m.get("zotero_key"):
            by_key[str(m["zotero_key"])] = doc_id
        if m.get("doi"):
            by_doi[norm_doi(str(m["doi"]))] = doc_id
        by_title.setdefault(norm_title(title), doc_id)
        n_notes += 1
    con.commit()
    log(f"Vault: {n_notes} notes ({changed_notes} new or changed) from {vault.root}")

    # ------------------------------------------------------------ Zotero
    zotero_ok = False
    if not args.no_zotero and (cfg.get("zotero") or {}).get("enabled", True):
        try:
            papers, zstats = zotero_local.load_library(cfg)
            zotero_ok = True
        except zotero_local.ZoteroUnavailable as e:
            log(f"Zotero: skipped. {e}")
            papers, zstats = [], {}
        if zotero_ok:
            if not zstats.get("data_dir_found"):
                log(f"Zotero: data folder not found at {zstats['data_dir']}. Set zotero.data_dir in "
                    "config.local.yaml (Zotero > Settings > Advanced > Files and Folders).")
            log(f"Zotero: {zstats['items']} items, {zstats['with_pdf']} with a PDF, "
                f"{zstats['excluded']} in excluded collections")
            report["zotero"] = zstats
            if args.limit:
                papers = papers[: args.limit]
            matched_docs: set[str] = set()
            done = 0
            for p in papers:
                doc_id = (by_key.get(p.key) or (by_doi.get(norm_doi(p.doi)) if p.doi else None)
                          or by_title.get(norm_title(p.title)))
                if doc_id:
                    report["matched_notes"] += 1
                    b.upsert_doc(doc_id, zotero_key=p.key, collections=json.dumps(p.collections),
                                 publication=p.publication)
                    matched_docs.add(doc_id)
                    row = con.execute("SELECT doi, url FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
                    if not row["doi"] and p.doi:
                        b.upsert_doc(doc_id, doi=p.doi)
                elif zotero_local.excluded(p):
                    report["excluded"] += 1
                    continue
                else:
                    doc_id = f"z:{p.key}"
                    b.upsert_doc(doc_id, zotero_key=p.key, title=p.title or "Untitled",
                                 authors=json.dumps(p.authors), author_short=short_authors(p.authors),
                                 year=p.year, doi=p.doi, url=p.url, publication=p.publication,
                                 collections=json.dumps(p.collections), has_note=0)
                    matched_docs.add(doc_id)
                index_fulltext(b, con, s, doc_id, p, report)
                done += 1
                if done % 25 == 0:
                    con.commit()
                    log(f"  … {done} papers read")
            con.commit()
            # Notes whose Zotero item is gone: drop their paper text.
            for (doc_id,) in con.execute("SELECT doc_id FROM docs WHERE has_note=1").fetchall():
                if doc_id not in matched_docs and not args.limit:
                    b.delete_part(doc_id, "f")
                    b.delete_part(doc_id, "a")
                    con.execute("UPDATE docs SET has_fulltext=0 WHERE doc_id=?", (doc_id,))

    # ------------------------------------------------------------ remove what's gone
    removed = 0
    for (doc_id,) in con.execute("SELECT doc_id FROM docs").fetchall():
        if doc_id in b.touched:
            continue
        if doc_id.startswith("z:") and (not zotero_ok or args.limit):
            continue  # Zotero closed (or a test run): keep what we had
        b.delete_doc(doc_id)
        removed += 1
    con.commit()
    if removed:
        log(f"Removed {removed} papers no longer in the vault or Zotero")

    # ------------------------------------------------------------ embeddings
    if not args.no_embed:
        emb = FakeEmbedder() if args.fake_embed else Embedder(s)
        pending = con.execute("SELECT COUNT(*) FROM chunks WHERE vec IS NULL").fetchone()[0]
        if pending:
            log(f"Embedding {pending} passages with {emb.name} (this is the slow part; safe to stop and re-run)")
            start = time.time()

            def prog(done: int, total: int) -> None:
                if done == total or done % 640 == 0:
                    rate = done / max(time.time() - start, 1e-6)
                    left = (total - done) / rate if rate else 0
                    log(f"  … {done}/{total} ({rate:.0f}/s, about {left/60:.0f} min left)")
            try:
                b.embed_missing(emb, progress=prog)
            except RuntimeError as e:
                log(f"Embedding stopped: {e}")
                log("Keyword search works already. Re-run this script once that's fixed to finish.")

    set_meta(con, "built_at", datetime.now().isoformat(timespec="seconds"))
    con.commit()
    write_report(con, db.parent / "index_report.md", report)
    total = con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    novec = con.execute("SELECT COUNT(*) FROM chunks WHERE vec IS NULL").fetchone()[0]
    log(f"Done in {time.time() - t0:.0f}s: {total} papers, {chunks} passages"
        + (f" ({novec} still without vectors)" if novec else "") + f". Index: {db}")
    log(f"Report: {db.parent / 'index_report.md'}")
    return 0


def index_fulltext(b: Builder, con, s: dict, doc_id: str, p, report: dict) -> None:
    pdf = p.pdfs[0] if p.pdfs else None
    cache = p.ft_caches[0] if p.ft_caches else None
    src = pdf or cache
    sig = "|".join([CHUNKER_VERSION, str(s["drop_references"]), str(s["ocr"]), str(s["chunk_chars"]),
                    src.attachment_key if src else "", src.signature() if src else "none",
                    sha(p.abstract) if not src else ""])
    if b.part_sig(doc_id, "f") == sig or (not src and b.part_sig(doc_id, "a") == sig):
        return
    title_line = f"{p.title} {' '.join(p.authors)} {p.year}"
    pages, status, att = [], "no file", ""
    if pdf:
        pages, status = pdf_pages(pdf.path, ocr=bool(s["ocr"]), lang=str(s["ocr_language"]),
                                  max_pages=int(s["max_pages"]))
        att = pdf.attachment_key
        if status.startswith("scanned") or status.startswith("error"):
            if cache:
                pages, status, att = ftcache_pages(cache.path), "zotero full-text cache", cache.attachment_key
    elif cache:
        pages, status, att = ftcache_pages(cache.path), "zotero full-text cache", cache.attachment_key
    n_pages = len([pg for pg in pages if pg.no])
    if status.startswith("scanned") or status.startswith("error"):
        report["scanned" if status.startswith("scanned") else "errors"].append(
            {"paper": f"{short_authors(p.authors)} ({p.year}) {p.title}", "status": status,
             "file": str(pdf.path) if pdf else ""})
        pages = []
    if pages and s["drop_references"]:
        pages = drop_references(pages)
    chunks = chunk_pages(pages, int(s["chunk_chars"]), int(s["overlap_chars"])) if pages else []
    for c in chunks:
        c.update(kind="fulltext", section="", att_key=att)
        if not pages[0].no:          # ft-cache text has no pages
            c["page_start"] = c["page_end"] = 0
            c["page_label"] = ""
    if chunks:
        b.replace_part(doc_id, "f", sig, chunks, title_line, p.title)
        b.delete_part(doc_id, "a")
        b.upsert_doc(doc_id, has_fulltext=1, pages=n_pages, fulltext_status=status, pdf_key=att)
    else:
        b.delete_part(doc_id, "f")
        if not src:
            report["no_file"].append(f"{short_authors(p.authors)} ({p.year}) {p.title}")
        if p.abstract:
            b.replace_part(doc_id, "a", sig, [{"kind": "abstract", "section": "Abstract", "text": p.abstract}],
                           title_line, p.title)
        b.upsert_doc(doc_id, has_fulltext=0, pages=n_pages, fulltext_status=status, pdf_key=att)
        # remember we looked, so unchanged files aren't re-read every run
        con.execute("INSERT OR REPLACE INTO parts VALUES (?,?,?)", (doc_id, "f", sig))


def write_report(con, path: Path, report: dict) -> None:
    docs = con.execute("SELECT COUNT(*), SUM(has_note), SUM(has_fulltext) FROM docs").fetchone()
    lines = [
        f"# Library index report — {datetime.now():%Y-%m-%d %H:%M}", "",
        f"- Papers in the index: **{docs[0]}** ({docs[1] or 0} with your notes, {docs[2] or 0} with full text)",
        f"- Passages: {con.execute('SELECT COUNT(*) FROM chunks').fetchone()[0]}",
        f"- Zotero papers matched to a vault note: {report.get('matched_notes', 0)}",
        f"- Zotero papers left out (excluded collections): {report.get('excluded', 0)}",
        "",
    ]
    if report.get("scanned"):
        lines += ["## PDFs with no text layer (scanned)", "",
                  "These are indexed by title/abstract only. Turn on `library_index.ocr` "
                  "(needs Tesseract installed) to read them.", ""]
        lines += [f"- {r['paper']} — {r['status']}" for r in report["scanned"]] + [""]
    if report.get("errors"):
        lines += ["## PDFs that couldn't be opened", ""]
        lines += [f"- {r['paper']} — {r['status']} — `{r['file']}`" for r in report["errors"]] + [""]
    if report.get("no_file"):
        lines += [f"## Zotero items with no PDF ({len(report['no_file'])})", "",
                  "Indexed from the abstract when Zotero has one.", ""]
        lines += [f"- {x}" for x in report["no_file"][:300]] + [""]
    z = report.get("zotero")
    if z:
        lines += ["## Zotero collections seen", ""] + [f"- {c}" for c in z.get("collections", [])] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
