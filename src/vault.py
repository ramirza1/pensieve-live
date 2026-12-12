"""
Pensieve vault: one markdown note per paper, readable by Obsidian.

Note layout
-----------
    ---
    type: paper
    pensieve_id: chen-2021-neutral-bots-probe-political-bias
    title: Neutral bots probe political bias on social media
    authors: [Wen Chen, Diogo Pacheco]
    author_short: Chen et al.
    year: 2021
    bucket: 01_Platform_Design
    bucket_title: Platform Design
    subtopic: Algorithmic Feed and Ranking Logic
    semester: Fall 2026
    doi: 10.1038/...
    url: https://...
    zotero_key: ABCD1234
    added: 2026-12-12
    source: form
    tags: [pensieve/paper]
    ---
    # Neutral bots probe political bias on social media

    **Chen et al. (2021)** · [DOI](https://doi.org/...) · [Zotero](zotero://select/library/items/ABCD1234)

    ## Summary
    (written later by an LLM; safe to edit)

    ## Notes
    ### Methods
    - point
    - another point

    ## Cards
    (flashcards; drafted later, synced to Anki)

Everything under `## Notes` is yours. `## Summary` and `## Cards` are the only
sections Pensieve itself writes to.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

PAPERS_FOLDER_DEFAULT = "Papers"

# Field order in the frontmatter (anything else is appended after these).
META_ORDER = [
    "type", "pensieve_id", "title", "authors", "author_short", "year",
    "bucket", "bucket_title", "subtopic", "semester",
    "doi", "url", "zotero_key", "added", "source", "tags",
]

RESERVED_SECTIONS = ("Summary", "Notes", "Cards")

# Characters Windows or Obsidian links can't handle in file names.
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|#^\[\]]')
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
_SEMESTER_SLUG = re.compile(r"^(\d{4})_(fall|spring|summer)$", re.I)


# ---------------------------------------------------------------- helpers

def safe_filename(name: str, max_len: int = 120) -> str:
    s = _BAD_FILENAME.sub("-", name)
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    return (s[:max_len].rstrip(" .-") or "untitled")


def _ascii_slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s.lower()).strip("-")
    return s


def split_authors(authors: str | list | None) -> list[str]:
    if not authors:
        return []
    if isinstance(authors, list):
        return [str(a).strip() for a in authors if str(a).strip()]
    parts = re.split(r";|\s+and\s+|&", authors)
    return [p.strip(" ,") for p in parts if p.strip(" ,")]


def first_author_surname(meta: dict) -> str:
    """Best guess at the first author's surname, for ids and file names."""
    short = str(meta.get("author_short") or "").strip()
    if short:
        word = re.split(r"\s+(?:et al\.?|and|&)\s*|,|\s+", short)[0]
        if word:
            return word
    authors = split_authors(meta.get("authors"))
    if authors:
        first = authors[0]
        if "," in first:               # "Chen, Wen"
            return first.split(",")[0].strip()
        return first.split()[-1]       # "Wen Chen"
    return ""


def semester_from_slug(slug: str) -> str:
    """'2026_fall' -> 'Fall 2026'; anything else -> ''."""
    m = _SEMESTER_SLUG.match(slug.strip())
    return f"{m.group(2).capitalize()} {m.group(1)}" if m else ""


def make_pensieve_id(meta: dict) -> str:
    surname = _ascii_slug(first_author_surname(meta)) or "anon"
    year = str(meta.get("year") or "nd")
    title_words = _ascii_slug(str(meta.get("title") or "")).split("-")[:6]
    return "-".join([surname, year, *[w for w in title_words if w]])


def note_filename(meta: dict) -> str:
    surname = first_author_surname(meta) or "Anon"
    year = str(meta.get("year") or "n.d.")
    title = str(meta.get("title") or "Untitled")
    return safe_filename(f"{surname} {year} - {title}", max_len=90) + ".md"


# ---------------------------------------------------------------- model

@dataclass
class Section:
    name: str
    lines: list[str] = field(default_factory=list)   # markdown lines: "- point" or prose

    @classmethod
    def from_points(cls, name: str, points: list[str]) -> "Section":
        return cls(name=name.strip(), lines=[bullet(p) for p in points if p.strip()])


def bullet(text: str, level: int = 0) -> str:
    """Turn a (possibly multi-line) point into a markdown bullet."""
    indent = "  " * level
    rows = [r.rstrip() for r in text.strip().splitlines()]
    out = f"{indent}- {rows[0]}"
    for r in rows[1:]:
        out += f"\n{indent}  {r}" if r else "\n"
    return out


@dataclass
class PaperNote:
    meta: dict[str, Any]
    sections: list[Section] = field(default_factory=list)
    summary: str = ""
    cards: str = ""
    path: Path | None = None

    @property
    def pensieve_id(self) -> str:
        return str(self.meta.get("pensieve_id") or make_pensieve_id(self.meta))

    # -------------------------------------------------- render
    def to_markdown(self) -> str:
        meta = normalise_meta(self.meta)
        ordered = {k: meta[k] for k in META_ORDER if k in meta and meta[k] not in ("", None, [])}
        ordered.update({k: v for k, v in meta.items() if k not in ordered and v not in ("", None, [])})
        fm = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, width=1000).strip()

        title = meta.get("title") or "Untitled"
        out = [f"---\n{fm}\n---", f"# {title}", ""]
        byline = _byline(meta)
        if byline:
            out += [byline, ""]

        out += ["## Summary", ""]
        if self.summary.strip():
            out += [self.summary.strip(), ""]

        out += ["## Notes", ""]
        for s in self.sections:
            if not s.lines and not s.name:
                continue
            if s.name:
                out += [f"### {s.name}", ""]
            out += _join_lines(s.lines) + [""]

        out += ["## Cards", ""]
        if self.cards.strip():
            out += [self.cards.strip(), ""]
        return "\n".join(out).rstrip() + "\n"

    # -------------------------------------------------- merge
    def merge_from(self, other: "PaperNote") -> None:
        """Fill missing metadata and append sections from another note of the same paper."""
        for k, v in other.meta.items():
            if v not in ("", None, []) and self.meta.get(k) in ("", None, []):
                self.meta[k] = v
        existing = {(s.name, tuple(s.lines)) for s in self.sections}
        for s in other.sections:
            if (s.name, tuple(s.lines)) not in existing:
                if not s.name and self.sections:
                    # Without a heading it would read as part of the previous section
                    s = Section("Additional notes", s.lines)
                self.sections.append(s)
        if not self.summary.strip():
            self.summary = other.summary
        if not self.cards.strip():
            self.cards = other.cards


def _byline(meta: dict) -> str:
    bits = []
    who = meta.get("author_short") or ", ".join(split_authors(meta.get("authors"))[:3])
    if who:
        bits.append(f"**{who} ({meta.get('year') or 'n.d.'})**")
    elif meta.get("year"):
        bits.append(f"**{meta['year']}**")
    doi = str(meta.get("doi") or "")
    if doi:
        bits.append(f"[DOI](https://doi.org/{doi})")
    if meta.get("url"):
        bits.append(f"[Link]({meta['url']})")
    if meta.get("zotero_key"):
        bits.append(f"[Zotero](zotero://select/library/items/{meta['zotero_key']})")
    return " · ".join(bits)


def _join_lines(lines: list[str]) -> list[str]:
    """Bullets sit together; prose paragraphs get a blank line around them."""
    out: list[str] = []
    prev_bullet = None
    for ln in lines:
        is_bullet = ln.lstrip().startswith("- ")
        if out and not (is_bullet and prev_bullet):
            out.append("")
        out.append(ln)
        prev_bullet = is_bullet
    return out


def normalise_meta(meta: dict) -> dict:
    m = dict(meta)
    m.setdefault("type", "paper")
    m["authors"] = split_authors(m.get("authors"))
    year = str(m.get("year") or "").strip()
    m["year"] = int(year) if year.isdigit() else (year or None)
    doi = str(m.get("doi") or "").strip()
    doi = re.sub(r"^(doi:\s*|https?://(dx\.)?doi\.org/)", "", doi, flags=re.I)
    m["doi"] = doi
    if not m.get("pensieve_id"):
        m["pensieve_id"] = make_pensieve_id(m)
    m.setdefault("added", date.today().isoformat())
    tags = m.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    if "pensieve/paper" not in tags:
        tags = ["pensieve/paper", *tags]
    m["tags"] = tags
    return m


# ---------------------------------------------------------------- parse

def parse_note(text: str, path: Path | None = None) -> PaperNote:
    meta: dict[str, Any] = {}
    body = text
    m = _FRONTMATTER.match(text)
    if m:
        meta = yaml.safe_load(m.group(1)) or {}
        body = text[m.end():]

    top: dict[str, list[str]] = {}
    current = None
    for line in body.splitlines():
        h2 = re.match(r"^##\s+(.+?)\s*$", line)
        if h2 and not line.startswith("###"):
            current = h2.group(1).strip()
            top.setdefault(current, [])
            continue
        if current is not None:
            top[current].append(line)

    sections: list[Section] = []
    cur: Section | None = None
    for line in top.get("Notes", []):
        h3 = re.match(r"^###\s+(.+?)\s*$", line)
        if h3:
            cur = Section(h3.group(1).strip())
            sections.append(cur)
            continue
        if cur is None:
            cur = Section("")
            sections.append(cur)
        cur.lines.append(line)
    for s in sections:
        s.lines = _collapse(s.lines)

    return PaperNote(
        meta=meta,
        sections=[s for s in sections if s.name or s.lines],
        summary="\n".join(top.get("Summary", [])).strip(),
        cards="\n".join(top.get("Cards", [])).strip(),
        path=path,
    )


def _collapse(raw: list[str]) -> list[str]:
    """Group raw markdown lines back into items (bullets with continuations, paragraphs)."""
    items: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            items.append("\n".join(buf).rstrip())
            buf.clear()

    for ln in raw:
        if not ln.strip():
            flush()
            continue
        if ln.lstrip().startswith("- "):
            flush()
            buf.append(ln.rstrip())
        else:
            buf.append(ln.rstrip())
    flush()
    return items


def read_note(path: Path) -> PaperNote:
    return parse_note(path.read_text(encoding="utf-8"), path)


# ---------------------------------------------------------------- vault io

class Vault:
    def __init__(self, root: Path, papers_folder: str = PAPERS_FOLDER_DEFAULT):
        self.root = Path(root)
        self.papers = self.root / papers_folder

    def folder_for(self, meta: dict) -> Path:
        bucket = safe_filename(str(meta.get("bucket") or "Unsorted"))
        sub = str(meta.get("subtopic") or "").strip()
        return self.papers / bucket / safe_filename(sub) if sub else self.papers / bucket

    def iter_notes(self):
        if not self.papers.exists():
            return
        for p in sorted(self.papers.rglob("*.md")):
            try:
                note = read_note(p)
            except Exception:  # noqa: BLE001 - a broken note shouldn't stop a scan
                continue
            if note.meta.get("type") == "paper":
                yield note

    def find(self, pensieve_id: str) -> PaperNote | None:
        for n in self.iter_notes():
            if n.meta.get("pensieve_id") == pensieve_id:
                return n
        return None

    def save(self, note: PaperNote, merge: bool = True) -> tuple[Path, str]:
        """
        Write a note. If a note with the same pensieve_id already exists anywhere in
        the vault, merge into it (new sections appended) rather than duplicating.
        Returns (path, action) where action is 'created' or 'merged'.
        """
        note.meta = normalise_meta(note.meta)
        existing = self.find(note.pensieve_id) if merge else None
        if existing is not None and existing.path is not None:
            existing.merge_from(note)
            existing.path.write_text(existing.to_markdown(), encoding="utf-8")
            return existing.path, "merged"

        folder = self.folder_for(note.meta)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / note_filename(note.meta)
        n = 2
        while path.exists():
            path = folder / (path.stem.rsplit(" (", 1)[0] + f" ({n}).md")
            n += 1
        path.write_text(note.to_markdown(), encoding="utf-8")
        note.path = path
        return path, "created"

    def count(self, bucket: str, subtopic: str, semester: str | None = None) -> int:
        folder = self.folder_for({"bucket": bucket, "subtopic": subtopic})
        if not folder.exists():
            return 0
        total = 0
        for p in folder.glob("*.md"):
            try:
                meta = read_note(p).meta
            except Exception:  # noqa: BLE001
                continue
            if semester is None or meta.get("semester") == semester:
                total += 1
        return total


# ---------------------------------------------------------------- config

def vault_from_config(cfg: dict, project_root: Path) -> Vault:
    vcfg = (cfg or {}).get("vault", {}) or {}
    raw = str(vcfg.get("path") or "").strip()
    root = Path(raw).expanduser() if raw else project_root / "data" / "vault"
    if not root.is_absolute():
        root = project_root / root
    return Vault(root, vcfg.get("papers_folder") or PAPERS_FOLDER_DEFAULT)
