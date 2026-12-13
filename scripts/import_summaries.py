"""
Bring the AI summaries made by the old pipeline into the vault.

The old pipeline (summarize_notes.py / summarize_papers.py) saved one JSON file per
note section and per PDF under data/processed/note_summaries and paper_summaries.
This script matches them to vault notes and writes them into each note's `## Summary`:

  - a PDF summary (summary of the paper itself) is preferred;
  - otherwise the summary of your notes on that paper is used;
  - concepts / keywords go into a `concepts:` property.

PDFs that match no vault note get a new note of their own (no notes yet, just the
summary), so they stay searchable. Their bucket/subtopic comes from the PDF's folder; a
top folder that isn't a bucket is matched to the one subtopic containing all its words,
or set explicitly with `migration.folder_map` in config. Junk embedded PDF titles
("Microsoft Word - …", "doi:…", book titles on chapter PDFs) fall back to the filename. Notes whose Summary you've already written or
edited are left alone unless you pass --overwrite.

Usage
-----
    python scripts/import_summaries.py                       # dry run, report only
    python scripts/import_summaries.py --write
    python scripts/import_summaries.py --from "D:\\old\\data\\processed" --from "data\\processed"

--from can be given several times (e.g. an older copy of the project); when the same
item is summarised in more than one place, the newest summary wins. Defaults to
paths.processed_dir from your config. A report is written to data/_local/summary_import_report.md.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from config import load_config, resolve_path  # noqa: E402
from vault import PaperNote, Vault, vault_from_config  # noqa: E402
import migrate_to_vault as mig  # noqa: E402  (taxonomy + name mapping helpers)

YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


# ------------------------------------------------------------------ reading caches

def _load_dir(folder: Path, key_field: str) -> dict[str, dict]:
    """Read every cache JSON in a folder -> {key: summary (with _saved_at)}."""
    out: dict[str, dict] = {}
    if not folder.exists():
        return out
    for f in folder.glob("*.json"):
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        s = (payload or {}).get("summary") or {}
        if not isinstance(s, dict) or s.get("_parse_error"):
            continue
        key = str(s.get(key_field) or f.stem)
        s["_saved_at"] = payload.get("saved_at", 0)
        s["_cache_file"] = f.name
        out[key] = s
    return out


def load_caches(dirs: list[Path]) -> tuple[dict[str, dict], dict[str, dict]]:
    notes: dict[str, dict] = {}
    papers: dict[str, dict] = {}
    for d in dirs:
        for target, sub, key in ((notes, "note_summaries", "doc_id"), (papers, "paper_summaries", "source_file")):
            for k, s in _load_dir(d / sub, key).items():
                if k not in target or s["_saved_at"] >= target[k]["_saved_at"]:
                    target[k] = s
    return notes, papers


# ------------------------------------------------------------------ formatting

def _bullets(items) -> list[str]:
    if not isinstance(items, list):
        return []
    return [f"- {str(x).strip()}" for x in items if str(x).strip()]


def format_summary(s: dict, kind: str) -> str:
    parts = []
    abstract = (s.get("summary_abstract") or "").strip()
    if abstract:
        parts.append(abstract)
    fields = (
        [("key_contributions", "Key contributions"), ("methods", "Methods"),
         ("findings", "Findings"), ("main_findings", "Findings"), ("limitations", "Limitations")]
        if kind == "paper" else
        [("key_points", "Key points")]
    )
    seen = set()
    for key, label in fields:
        b = _bullets(s.get(key))
        if b and label not in seen:
            seen.add(label)
            parts.append(f"**{label}**\n" + "\n".join(b))
    return "\n\n".join(parts).strip()


def concepts_of(s: dict) -> list[str]:
    vals = []
    for k in ("concepts", "keywords"):
        v = s.get(k)
        if isinstance(v, list):
            vals += [str(x).strip() for x in v if str(x).strip()]
    return vals


# ------------------------------------------------------------------ matching

def title_key(t: str) -> str:
    return mig.norm_key(mig.clean_title(t or ""))


_APA = re.compile(r"^(?P<a>[^()]{3,200}?)\s*\((?P<y>(?:19|20)\d{2})[a-z]?\)[.,]?\s*(?P<t>.+?)(?:[.?!]\s|$)")


def title_from_citation(t: str) -> tuple[str, str]:
    """Pull (title, year) out of a citation-style heading; returns ('', '') if it isn't one."""
    s = re.sub(r"^\s*\d+\.\s*", "", t or "").strip()          # "4. Kuhn, D. ..."
    title, _, year = mig.parse_paper_heading(s)
    if year and title.rstrip(". ") != s.rstrip(". ") and len(title) > 10:
        return title.strip(" .\"“”"), year
    m = _APA.match(s)
    if m:
        return m.group("t").strip(" .\"“”"), m.group("y")
    return "", ""


class Matcher:
    def __init__(self, notes: list[PaperNote]):
        self.notes = notes
        self.by_doi = {}
        self.by_title: dict[str, list[PaperNote]] = {}
        for n in notes:
            doi = str(n.meta.get("doi") or "").lower().strip()
            if doi:
                self.by_doi[doi] = n
            self.by_title.setdefault(title_key(n.meta.get("title", "")), []).append(n)
        self.keys = [k for k in self.by_title if len(k) >= 12]

    def match(self, title: str, year: str = "", doi: str = "") -> tuple[PaperNote | None, str]:
        doi = (doi or "").lower().strip()
        doi = re.sub(r"^(doi:\s*|https?://(dx\.)?doi\.org/)", "", doi)
        if doi and doi in self.by_doi:
            return self.by_doi[doi], "doi"
        k = title_key(title)
        if len(k) < 12:
            return None, ""
        cands = self.by_title.get(k)
        how = "title"
        if not cands:
            # a title that is the start of the other (subtitle dropped on one side)
            pref = [t for t in self.keys if (t.startswith(k) or k.startswith(t)) and min(len(t), len(k)) >= 25]
            if len(pref) == 1:
                cands, how = self.by_title[pref[0]], "title prefix"
            else:
                close = difflib.get_close_matches(k, self.keys, n=1, cutoff=0.9)
                if close:
                    cands, how = self.by_title[close[0]], "fuzzy title"
        if not cands:
            return None, ""
        if len(cands) > 1 and year:
            same_year = [c for c in cands if str(c.meta.get("year") or "") == str(year)]
            cands = same_year or cands
        return cands[0], how


def place_pdf(rel: str, mapper, taxonomy: dict, folder_map: dict) -> tuple[str, str]:
    """
    Bucket + subtopic for a PDF from its folder path. A top folder that isn't a bucket is
    matched to a subtopic: via migration.folder_map, or when all its words appear in exactly
    one subtopic name ("Political Cognition" -> "Political Cognition and Belief Formation").
    """
    folders = rel.split("/")[:-1]
    if not folders:
        return "Unsorted", ""
    top = folders[0]
    mapped = folder_map.get(mig.norm_key(top))
    if mapped:
        b, _, sub = mapped.partition("/")
        return mapper.bucket(b.strip()), sub.strip()
    bucket = mapper.bucket(top)
    if bucket in taxonomy:
        return bucket, (mapper.subtopic(bucket, folders[1]) if len(folders) > 1 else "")
    words = set(re.findall(r"[a-z0-9]+", top.lower())) - {"and", "the", "of"}
    hits = [(b, s) for b, m in taxonomy.items() for s in m["subtopics"]
            if words and words <= set(re.findall(r"[a-z0-9]+", s.lower()))]
    if len(hits) == 1:
        return hits[0]
    return bucket, (folders[1] if len(folders) > 1 else "")


def author_names(authors: str) -> list[str]:
    """Split a PDF's author string into names: 'A B, C D' / 'B, A; D, C' / 'A B and C D'."""
    s = re.sub(r"\s+", " ", authors or "").strip(" ,;.")
    if not s:
        return []
    parts = [p.strip() for p in re.split(r";|\s+and\s+|\s*&\s*", s) if p.strip()]
    if len(parts) == 1 and "," in s:
        pieces = [p.strip() for p in s.split(",") if p.strip()]
        # "Matteo Bonotti, Steven T. Zech" (full names) vs "Bonotti, Matteo" (surname first)
        if all(len(p.split()) >= 2 for p in pieces):
            parts = pieces
    return parts


def surname(name: str) -> str:
    name = re.sub(r"\b(Jr|Sr|II|III|PhD)\.?$", "", name.strip()).strip(" ,")
    if "," in name:
        return name.split(",")[0].strip()
    return name.split()[-1] if name.split() else name


def short_authors(names: list[str]) -> str:
    sur = [surname(n) for n in names if surname(n)]
    if not sur:
        return ""
    return sur[0] if len(sur) == 1 else (f"{sur[0]} and {sur[1]}" if len(sur) == 2 else f"{sur[0]} et al.")


def pdf_title_from_filename(source_file: str) -> tuple[str, str]:
    """'Folder/Reddit Rules and Rulers_Leibmann et al.pdf' -> ('Reddit Rules and Rulers', 'Leibmann et al.')"""
    stem = Path(source_file).stem
    if "_" in stem:
        t, a = stem.rsplit("_", 1)
        return t.replace("_", " ").strip(), a.strip()
    return stem.replace("_", " ").strip(), ""


_JUNK_TITLE = re.compile(
    r"^(microsoft word|untitled|document|backup|doi:|\d+$)|\.(docx?|pdf|vp|indd|tex|qxd)\b|"
    r"\bhandbook of\b|^the .* handbook\b", re.I)
_SITE_SUFFIX = re.compile(r"\s+[/|–-]\s+[^/|–-]{3,60}$")       # "Title / Knight First Amendment Institute"
_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to", "with", "vs"}


def is_junk_title(t: str) -> bool:
    t = t.strip()
    return (not t or len(t) < 8 or " " not in t or bool(_JUNK_TITLE.search(t)))


def tidy_title(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    m = _SITE_SUFFIX.search(t)
    if m and re.search(r"\b(institute|endowment|center|centre|foundation|blog|news|journal|press|university|review)\b", m.group(0), re.I):
        t = t[:m.start()].strip()
    if t.isupper() and len(t) > 12:           # "AN IMPRESSION-DRIVEN MODEL" -> "An Impression-Driven Model"
        words = t.lower().split(" ")
        t = " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))
        t = re.sub(r"-(\w)", lambda m: "-" + m.group(1).upper(), t)
    return t


def best_pdf_title(s: dict) -> tuple[str, list[str], str]:
    """(title, author names, short author) for a PDF summary."""
    t = (s.get("title") or "").strip()
    a = (s.get("authors") or "").strip()
    ft, fa = pdf_title_from_filename(s.get("source_file") or "")
    if is_junk_title(t):
        t = ft
    if a:
        names = author_names(a)
        return tidy_title(t), names, short_authors(names)
    # filename authors are already a short form ("Bonotti and Zech", "Chen et al.")
    return tidy_title(t), [], fa


# ------------------------------------------------------------------ main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="Write summaries into the vault (default: dry run).")
    ap.add_argument("--from", dest="sources", action="append", default=[],
                    help="A processed/ folder holding note_summaries and paper_summaries (repeatable).")
    ap.add_argument("--vault", default="", help="Vault folder (overrides config).")
    ap.add_argument("--overwrite", action="store_true", help="Replace summaries already in notes.")
    ap.add_argument("--no-new-notes", action="store_true", help="Don't create notes for unmatched PDFs.")
    ap.add_argument("--redo-pdf-notes", action="store_true",
                    help="First remove notes this script created for PDFs (source: pdf) that have no notes "
                         "of your own, then create them again. Use after an importer update.")
    args = ap.parse_args()

    cfg = load_config(ROOT)
    vault = Vault(Path(args.vault)) if args.vault else vault_from_config(cfg, ROOT)
    dirs = [Path(s) for s in args.sources] or [
        resolve_path(ROOT, (cfg.get("paths", {}) or {}).get("processed_dir"), "data/processed")]

    mig.TAXONOMY_CSV = resolve_path(ROOT, (cfg.get("paths", {}) or {}).get("taxonomy"), "taxonomy.csv")
    taxonomy = mig.load_taxonomy()
    mcfg = cfg.get("migration", {}) or {}
    mapper = mig.Mapper(taxonomy, mcfg)
    folder_map = {mig.norm_key(k): str(v) for k, v in (mcfg.get("folder_map") or {}).items()}
    subtopic_keys = {mig.norm_key(s) for m in taxonomy.values() for s in m["subtopics"]}
    titles = {b: m["title"] for b, m in taxonomy.items()}

    note_caches, paper_caches = load_caches(dirs)
    notes = list(vault.iter_notes())
    redo = [n for n in notes if args.redo_pdf_notes and n.meta.get("source") == "pdf"
            and not any(ln.strip() for sec in n.sections for ln in sec.lines)]
    if redo:
        if args.write:
            for n in redo:
                n.path.unlink()
        redo_ids = {id(n) for n in redo}
        notes = [n for n in notes if id(n) not in redo_ids]
    matcher = Matcher(notes)

    print("=" * 64)
    print(f"  Import old summaries into the vault   ({'WRITE' if args.write else 'DRY RUN'})")
    print("=" * 64)
    print(f"  Vault          : {vault.root}  ({len(notes)} notes)")
    for d in dirs:
        print(f"  Summaries from : {d}")
    print(f"  Note summaries : {len(note_caches)}   Paper (PDF) summaries: {len(paper_caches)}\n")

    # What each vault note will get: pensieve_id -> (summary_md, source, concepts)
    plan: dict[str, dict] = {}
    rows, unmatched_notes, new_notes = [], [], []
    how_counts = Counter()

    for s in paper_caches.values():
        if not (s.get("summary_abstract") or "").strip():
            continue
        title, _names, _short = best_pdf_title(s)
        n, how = matcher.match(title, str(s.get("year") or ""), str(s.get("doi") or ""))
        if n is None:
            new_notes.append(s)
            continue
        how_counts[f"PDF by {how}"] += 1
        plan[n.pensieve_id] = {"note": n, "md": format_summary(s, "paper"), "source": "paper",
                               "concepts": concepts_of(s), "from": s.get("source_file", "")}

    for s in sorted(note_caches.values(), key=lambda x: x.get("_saved_at", 0), reverse=True):   # newest first
        if not (s.get("summary_abstract") or "").strip():
            continue
        title = s.get("paper_title") or s.get("doc_anchor") or ""
        n, how = matcher.match(title, str(s.get("paper_year") or ""))
        if n is None:
            ct, cy = title_from_citation(title)
            if ct:
                n, how = matcher.match(ct, cy)
                how = how and how + " (from citation)"
        if n is None:
            unmatched_notes.append(title)
            continue
        how_counts[f"notes by {how}"] += 1
        entry = plan.get(n.pensieve_id)
        if entry is None:
            plan[n.pensieve_id] = {"note": n, "md": format_summary(s, "notes"), "source": "notes",
                                   "concepts": concepts_of(s), "from": s.get("source_file", "")}
        else:   # a PDF summary or a newer notes summary already won; just add concepts
            entry["concepts"] += concepts_of(s)

    written = skipped_existing = 0
    for pid, e in plan.items():
        n: PaperNote = e["note"]
        has_summary = bool(n.summary.strip())
        action = "skip (already has a summary)" if has_summary and not args.overwrite else "add"
        if action == "add" and args.write:
            n.summary = e["md"]
            n.meta["summary_source"] = e["source"]
            if e["concepts"]:
                merged = list(dict.fromkeys([*(n.meta.get("concepts") or []), *e["concepts"]]))[:15]
                n.meta["concepts"] = merged
            n.path.write_text(n.to_markdown(), encoding="utf-8")
            written += 1
        if action != "add":
            skipped_existing += 1
        rows.append((n.meta.get("title", ""), e["source"], action))

    created = []
    if not args.no_new_notes:
        for s in new_notes:
            title, names, short = best_pdf_title(s)
            rel = str(s.get("source_file") or "").replace("\\", "/")
            bucket, sub = place_pdf(rel, mapper, taxonomy, folder_map)
            year = str(s.get("year") or "")
            if not YEAR_RE.fullmatch(year):
                m = YEAR_RE.search(year)
                year = m.group(0) if m else ""
            note = PaperNote(meta={
                "title": mig.clean_title(title),
                "authors": names or ([short] if short else []),
                "author_short": short,
                "year": year,
                "bucket": bucket, "bucket_title": titles.get(bucket, ""),
                "subtopic": sub,
                "doi": s.get("doi") or "",
                "source": "pdf",
                "pdf_file": rel,
                "summary_source": "paper",
                "concepts": concepts_of(s)[:15],
            }, summary=format_summary(s, "paper"))
            loc = vault.folder_for(note.meta)
            if args.write:
                path, act = vault.save(note)
                loc = path
            flags = ["junk PDF title → filename" if is_junk_title(s.get("title") or "") else "",
                     "" if sub else "no subtopic: set it in Obsidian"]
            created.append((note.meta["title"], str(loc.relative_to(vault.root)) if loc.is_relative_to(vault.root) else str(loc),
                            Path(rel).name, "; ".join(f for f in flags if f)))

    if args.redo_pdf_notes:
        print(f"  PDF-only notes {'removed' if args.write else 'to remove'} and recreated : {len(redo)}")
    print(f"  Matched to vault notes : {len(plan)}  ({', '.join(f'{k}: {v}' for k, v in sorted(how_counts.items()))})")
    print(f"  Summaries {'written' if args.write else 'to write'} : {written if args.write else len(plan) - skipped_existing}"
          f"   (already had one, left alone: {skipped_existing})")
    print(f"  New notes for PDFs with no notes : {len(created) if not args.no_new_notes else 0}"
          + ("" if not args.no_new_notes else "  (--no-new-notes)"))
    print(f"  Note summaries with no matching vault note : {len(unmatched_notes)}")
    n_sus = sum(1 for n in notes if mig.norm_key(n.meta.get("title", "")) in subtopic_keys)
    if n_sus:
        print(f"  Notes titled like a subtopic (check them)   : {n_sus}  (listed in the report)")

    report = ROOT / "data" / "_local" / "summary_import_report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Summary import ({'written' if args.write else 'dry run'})", "",
             f"- Vault: `{vault.root}` ({len(notes)} notes)",
             f"- Note summaries: {len(note_caches)} · PDF summaries: {len(paper_caches)}",
             f"- Matched: {len(plan)} · New PDF notes: {len(created)} · Unmatched note summaries: {len(unmatched_notes)}", "",
             "## Notes getting a summary", "", "| Title | Summary from | Action |", "|---|---|---|"]
    lines += [f"| {t.replace('|', '/')} | {src} | {a} |" for t, src, a in sorted(rows)]
    lines += ["", "## New notes for PDFs without notes", "", "| Title | Vault location | PDF file | Note |", "|---|---|---|---|"]
    lines += [f"| {t.replace('|', '/')} | {loc} | {f.replace('|', '/')} | {fl} |" for t, loc, f, fl in sorted(created)]
    suspects = [n for n in notes if mig.norm_key(n.meta.get("title", "")) in subtopic_keys]
    if suspects:
        lines += ["", "## Notes to check", "",
                  "These notes are titled like a subtopic, so they're probably a heading that was imported as a paper. "
                  "If so, delete them in Obsidian (and move any papers that belong under that subtopic).", ""]
        lines += [f"- `{n.path.relative_to(vault.root) if n.path else n.meta.get('title')}`" for n in suspects]
    if unmatched_notes:
        lines += ["", "## Note summaries that matched no vault note", ""]
        lines += [f"- {t}" for t in sorted(set(unmatched_notes))]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n  Report: {report}")
    if not args.write:
        print("  Dry run only. Re-run with --write to update the vault.")


if __name__ == "__main__":
    main()
