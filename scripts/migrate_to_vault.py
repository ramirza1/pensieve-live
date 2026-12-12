"""
Migrate existing Pensieve notes into the Obsidian vault (one markdown note per paper).

Sources
-------
1. Form entries   data/_form_entries/*.json   (written by the Note Generator form)
2. Legacy notes   data/inbox/notes/**/*.docx  (hand-written Word docs)
   Word docs that the form generated from (1) are skipped, so nothing is imported twice.

Nothing in data/ is changed or deleted. The script only writes into the vault.

Usage
-----
    python scripts/migrate_to_vault.py                 # dry run: report only
    python scripts/migrate_to_vault.py --write         # write notes into the vault
    python scripts/migrate_to_vault.py --write --vault "C:\\Users\\me\\Documents\\pensieve-vault"

The vault path defaults to `vault.path` in config.yaml (or data/vault if unset).
A report is saved to data/_local/migration_report.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import yaml
from docx import Document
from docx.oxml.ns import qn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from vault import (  # noqa: E402
    PaperNote, Section, Vault, bullet, semester_from_slug, split_authors, vault_from_config,
)

YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
URL_RE = re.compile(r"^https?://\S+$", re.I)
DOI_RE = re.compile(r"^(?:doi:?\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/\S+)$", re.I)
_ILLEGAL = re.compile(r'[\\/:*?"<>|]')
TERMS = ["Fall", "Spring", "Summer"]


# ------------------------------------------------------------- config / taxonomy

def load_config() -> dict:
    p = ROOT / "config.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}


def load_bucket_titles() -> dict[str, str]:
    p = ROOT / "taxonomy.csv"
    titles: dict[str, str] = {}
    if p.exists():
        with open(p, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                b = (row.get("bucket_folder") or "").strip()
                if b:
                    titles.setdefault(b, (row.get("bucket_title") or "").strip())
    return titles


# Same naming rules as scripts/note_form.py, used to spot form-generated .docx files.
def _safe_name(name: str) -> str:
    return _ILLEGAL.sub("-", name).strip().rstrip(".") or "untitled"


def _semester_slug(sem: str) -> str:
    parts = sem.strip().split()
    term = next((p for p in parts if p.capitalize() in TERMS), "")
    year = next((p for p in parts if re.fullmatch(r"\d{4}", p)), "")
    if term and year:
        return f"{year}_{term.lower()}"
    s = _ILLEGAL.sub("-", sem.strip().lower())
    return re.sub(r"\s+", "_", s) or "semester"


# ------------------------------------------------------------- form JSON

def notes_from_form_entries(entries_dir: Path, titles: dict[str, str]):
    """Yield (note, source_label) for every entry in every JSON file. Also return generated doc paths."""
    generated_docs: set[Path] = set()
    notes: list[tuple[PaperNote, str]] = []
    if not entries_dir.exists():
        return notes, generated_docs

    for jf in sorted(entries_dir.glob("*.json")):
        try:
            entries = json.loads(jf.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            print(f"  ! Could not read {jf.name}: {e}")
            continue
        for e in entries:
            bucket = e.get("bucket", "")
            subtopic = (e.get("subtopic") or "").strip()
            semester = (e.get("semester") or "").strip()
            generated_docs.add(Path(bucket) / _safe_name(subtopic) / f"{_semester_slug(semester)}.docx")
            meta = {
                "title": e.get("title", ""),
                "authors": e.get("authors_full", ""),
                "author_short": e.get("author_short", ""),
                "year": e.get("year", ""),
                "bucket": bucket,
                "bucket_title": titles.get(bucket, ""),
                "subtopic": subtopic,
                "semester": semester,
                "doi": e.get("doi", ""),
                "url": e.get("url", ""),
                "zotero_key": e.get("zotero_key", ""),
                "source": "form",
            }
            saved = str(e.get("_saved_at") or "")[:10]
            if saved:
                meta["added"] = saved
            sections = [
                Section.from_points(s.get("name", ""), s.get("points", []))
                for s in e.get("sections", [])
            ]
            notes.append((PaperNote(meta=meta, sections=[s for s in sections if s.lines]), jf.name))
    return notes, generated_docs


# ------------------------------------------------------------- legacy docx

def parse_paper_heading(h: str) -> tuple[str, str, str]:
    """
    Split a Heading 3 into (title, authors, year). Handles the formats in use:
        Title (Author, 2021)          <- form / most notes
        Title; Author(s); 2021        <- README convention
        "Title", Author, 2021
    """
    s = h.strip()
    m = re.match(r"^(.*)\(([^()]*\b(?:19|20)\d{2}\b[^()]*)\)\s*$", s)
    if m:
        inside = m.group(2)
        year = YEAR_RE.search(inside).group(0)
        return m.group(1).strip(" ,;"), inside.replace(year, "").strip(" ,;"), year
    if ";" in s:
        parts = [p.strip() for p in s.split(";") if p.strip()]
        year = next((p for p in parts if YEAR_RE.fullmatch(p)), "")
        if year:
            rest = [p for p in parts if p != year]
            return (rest[0] if rest else s), "; ".join(rest[1:]), year
        years = [m.group(0) for m in YEAR_RE.finditer(s)]
        return parts[0], (parts[1] if len(parts) > 1 else ""), (years[-1] if years else "")
    m = re.match(r'^[“"](.+?)[”"],?\s*(.*)$', s)
    if m:
        tail = m.group(2)
        ym = YEAR_RE.search(tail)
        year = ym.group(0) if ym else ""
        return m.group(1).strip(), tail.replace(year, "").strip(" ,;"), year
    ym = YEAR_RE.search(s)
    return s, "", ym.group(0) if ym else ""


def _heading_level(style: str) -> int | None:
    m = re.match(r"^Heading\s+(\d)$", style or "", re.I)
    return int(m.group(1)) if m else None


def _list_level(p) -> int | None:
    """Indent level if the paragraph is a list item, else None."""
    ppr = p._p.pPr
    if ppr is not None and ppr.numPr is not None:
        ilvl = ppr.numPr.find(qn("w:ilvl"))
        return int(ilvl.get(qn("w:val"))) if ilvl is not None else 0
    if "list" in (p.style.name or "").lower():
        return 0
    return None


def _is_bold_line(p) -> bool:
    runs = [r for r in p.runs if r.text.strip()]
    return bool(runs) and all(r.bold for r in runs) and len(p.text.strip()) < 120


def notes_from_docx(path: Path, notes_root: Path, titles: dict[str, str]):
    """
    Returns (notes, orphans). Each Heading 3 becomes one paper note. Text that sits
    under a Heading 2 but before any Heading 3 is returned as `orphans`.
    """
    rel = path.relative_to(notes_root)
    folders = list(rel.parts[:-1])
    bucket = folders[0] if folders else "Unsorted"
    subtopic_from_path = folders[1] if len(folders) > 1 else ""
    semester = semester_from_slug(path.stem)

    doc = Document(str(path))
    notes: list[PaperNote] = []
    orphans: list[str] = []
    theme = ""
    note: PaperNote | None = None
    section: Section | None = None

    for p in doc.paragraphs:
        text = (p.text or "").strip()
        style = p.style.name if p.style is not None else ""
        level = _heading_level(style)

        if level is not None and text:
            if level <= 2:
                theme, note, section = text, None, None
            elif level == 3:
                title, authors, year = parse_paper_heading(text)
                note = PaperNote(meta={
                    "title": title, "year": year,
                    "authors": [a.strip() for a in re.split(
                                    r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*|;\s*",
                                    re.sub(r"\s*et al\.?", "", authors)) if a.strip()],
                    "author_short": authors,   # headings use the short form ("Chen et al.")
                    "bucket": bucket, "bucket_title": titles.get(bucket, ""),
                    "subtopic": subtopic_from_path or theme,
                    "semester": semester,
                    "source": "docx",
                    "source_file": str(rel).replace("\\", "/"),
                })
                section = None
                notes.append(note)
            else:   # Heading 4+ inside a paper -> a section
                if note is not None:
                    section = Section(text)
                    note.sections.append(section)
            continue

        if not text:
            continue
        if note is None:
            orphans.append(f"[{theme or 'no heading'}] {text}")
            continue

        # Metadata lines the form (and many hand notes) put under the heading
        if section is None:
            if URL_RE.match(text) and not note.meta.get("url"):
                note.meta["url"] = text
                continue
            dm = DOI_RE.match(text)
            if dm and not note.meta.get("doi"):
                note.meta["doi"] = dm.group(1)
                continue
            am = re.match(r"^Authors?:\s*(.+)$", text, re.I)
            if am:
                note.meta["authors"] = am.group(1).strip()
                continue

        lvl = _list_level(p)
        if lvl is None and _is_bold_line(p):
            section = Section(text.rstrip(":"))
            note.sections.append(section)
            continue
        if section is None:
            section = Section("")
            note.sections.append(section)
        section.lines.append(bullet(text, lvl) if lvl is not None else text)

    for n in notes:
        n.sections = [s for s in n.sections if s.lines or s.name]
    return notes, orphans


# ------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="Actually write notes (default is a dry run).")
    ap.add_argument("--vault", default="", help="Vault folder (overrides config.yaml vault.path).")
    ap.add_argument("--notes-dir", default="", help="Legacy notes folder (default: paths.notes_dir).")
    ap.add_argument("--entries-dir", default="", help="Form entries folder (default: data/_form_entries).")
    args = ap.parse_args()

    cfg = load_config()
    vault = Vault(Path(args.vault)) if args.vault else vault_from_config(cfg, ROOT)
    notes_root = Path(args.notes_dir) if args.notes_dir else ROOT / cfg.get("paths", {}).get("notes_dir", "data/inbox/notes")
    entries_dir = Path(args.entries_dir) if args.entries_dir else ROOT / "data" / "_form_entries"
    titles = load_bucket_titles()

    print("=" * 64)
    print(f"  Pensieve -> vault migration   ({'WRITE' if args.write else 'DRY RUN'})")
    print("=" * 64)
    print(f"  Vault        : {vault.root}")
    print(f"  Form entries : {entries_dir}")
    print(f"  Legacy notes : {notes_root}\n")

    form_notes, generated = notes_from_form_entries(entries_dir, titles)
    print(f"  Form entries found        : {len(form_notes)}")

    docx_notes: list[tuple[PaperNote, str]] = []
    orphans: dict[str, list[str]] = {}
    skipped_generated: list[str] = []
    failed: list[str] = []
    if notes_root.exists():
        for f in sorted(notes_root.rglob("*.docx")):
            if f.name.startswith("~$"):
                continue
            rel = f.relative_to(notes_root)
            if rel in generated:
                skipped_generated.append(str(rel))
                continue
            try:
                ns, orph = notes_from_docx(f, notes_root, titles)
            except Exception as e:  # noqa: BLE001
                failed.append(f"{rel}: {e}")
                continue
            docx_notes += [(n, str(rel)) for n in ns]
            if orph:
                orphans[str(rel)] = orph
    print(f"  Papers in legacy .docx    : {len(docx_notes)}")
    print(f"  Form-generated .docx skipped (already in JSON): {len(skipped_generated)}")

    # Group by paper so duplicates across sources merge into one note
    groups: dict[str, list[tuple[PaperNote, str]]] = defaultdict(list)
    for n, src in form_notes + docx_notes:
        groups[n.pensieve_id].append((n, src))

    actions = Counter()
    rows = []
    for pid, items in groups.items():
        base, src = items[0]
        for other, _ in items[1:]:
            base.merge_from(other)
        if len(items) > 1:
            base.meta["source"] = "+".join(dict.fromkeys(n.meta.get("source", "") for n, _ in items))
            base.meta["source_file"] = sorted({s for _, s in items})
        flags = []
        if not base.meta.get("year"):
            flags.append("no year")
        if not base.sections:
            flags.append("no notes")
        if len(items) > 1:
            flags.append(f"merged {len(items)} sources")
        target = vault.folder_for(base.meta)
        if args.write:
            path, action = vault.save(base)
            actions[action] += 1
            target = path
        rows.append((base.meta.get("title", ""), str(target.relative_to(vault.root)) if target.is_relative_to(vault.root) else str(target), ", ".join(src for _, src in items), "; ".join(flags)))

    # Orphan text is kept, not dropped
    if args.write and orphans:
        unsorted = vault.root / "_Unsorted"
        unsorted.mkdir(parents=True, exist_ok=True)
        for rel, lines in orphans.items():
            name = rel.replace("\\", "/").replace("/", " - ").removesuffix(".docx") + ".md"
            body = "\n".join(f"- {ln}" for ln in lines)
            (unsorted / name).write_text(
                f"# Unsorted text from {rel}\n\nText that sat under a theme heading but not under a paper heading.\n\n{body}\n",
                encoding="utf-8",
            )

    print(f"  Unique papers             : {len(groups)}")
    if args.write:
        print(f"  Notes created / merged    : {actions['created']} / {actions['merged']}")
    print(f"  Files with unsorted text  : {len(orphans)}")
    if failed:
        print(f"  Files that failed         : {len(failed)}")
        for f in failed:
            print(f"    - {f}")

    # Report
    report = ROOT / "data" / "_local" / "migration_report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Migration report ({'written' if args.write else 'dry run'})", "",
        f"- Vault: `{vault.root}`",
        f"- Form entries: {len(form_notes)} · Legacy papers: {len(docx_notes)} · Unique papers: {len(groups)}",
        f"- Form-generated .docx skipped: {len(skipped_generated)}",
        f"- Files with unsorted text: {len(orphans)} · Failed files: {len(failed)}", "",
        "| Title | Vault location | Source | Flags |", "|---|---|---|---|",
    ]
    for t, loc, src, fl in sorted(rows, key=lambda r: r[1]):
        lines.append(f"| {t.replace('|', '/')} | {loc} | {src} | {fl} |")
    if orphans:
        lines += ["", "## Unsorted text (written to `_Unsorted/` in the vault)", ""]
        for rel, ls in orphans.items():
            lines.append(f"- `{rel}`: {len(ls)} paragraph(s)")
    if failed:
        lines += ["", "## Failed files", ""] + [f"- {f}" for f in failed]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n  Report: {report}")
    if not args.write:
        print("  Dry run only. Re-run with --write to create the notes.")


if __name__ == "__main__":
    main()
