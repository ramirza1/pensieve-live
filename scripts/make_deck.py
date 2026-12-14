"""
Draft Anki flashcards for one module (a course, comps, a reading group...).

    python scripts/make_deck.py                                    # asks what to do
    python scripts/make_deck.py --module "Comps" --collection "Comps reading list"
    python scripts/make_deck.py --module "EDUC 7847"               # PDFs in Study/EDUC 7847/sources
    python scripts/make_deck.py --list-collections

Each reading gets a file in your vault at Study/<Module>/, with draft cards written
by the OpenAI API from the reading's text plus your own note and summary (when you
have one). Tick the drafts you want in Obsidian, run Approve Cards.bat, then sync
with the Obsidian_to_Anki plugin. Study/ is never published to the public site.

Readings come from a Zotero collection (text from your library index, so run
Update Library Index.bat first if the collection changed) and/or PDFs you drop
into Study/<Module>/sources. Needs OPENAI_API_KEY in the environment or in a .env
file in this folder. See CARDS_README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from cards import (  # noqa: E402
    Card, draft_callout, get_cards_text, has_live_cards, is_valid_cloze, one_line,
    set_cards_text, split_cards_text,
)
from config import load_config  # noqa: E402
from library_index import drop_references, index_path, pdf_pages, short_authors  # noqa: E402
from vault import read_note, safe_filename, vault_from_config  # noqa: E402
from vault_git import commit_and_push  # noqa: E402

DEFAULTS = {
    "model": "gpt-4.1-mini",
    "api_base": "https://api.openai.com/v1",
    "per_reading": 8,
    "max_source_chars": 100000,
    "study_folder": "Study",
    "deck_root": "Pensieve",
    "types": ["qa", "cloze"],
    "price_in_per_m": 0.40,      # USD per 1M input tokens, for the estimate only
    "price_out_per_m": 1.60,
}

SYSTEM = """You write Anki flashcards for a PhD student in the social sciences who is studying \
for a course or comprehensive exams. You get one reading: its details, the student's own notes \
and summary (if any), and the reading's text.

What to cover, in order of priority:
1. What the student's notes single out as important (their notes show what matters to them).
2. The central question or argument, and the main contribution.
3. Key findings, with their direction (and size, when the text gives it).
4. Design and method: data, sample, setting, identification strategy or measures.
5. Key concepts and definitions the reading introduces or relies on.
6. Important limitations, scope conditions or debates the reading engages.

Rules:
- Each card tests one idea, and makes sense on its own months later: name the reading \
(e.g. "In Chen et al. (2021), ...") unless the card is about a general concept.
- Use only what the notes or text say. Never add facts from elsewhere.
- Answers are short: at most about 25 words. No markdown, no line breaks.
- Q&A cards (type "qa"): "front" is the question, "back" the answer.
- Cloze cards (type "cloze"): "front" is one sentence with the key term(s) hidden as \
{{c1::term}} (use c2 only for a second, separate term); "back" is "". Hide meaningful \
terms (a finding, concept, method, number), never filler words.
- Skip bibliographic trivia (journal, page numbers, funding) and anything about the PDF itself."""


@dataclass
class Reading:
    key: str
    title: str
    authors: list[str]
    year: str
    source: str                    # "zotero" or "pdf"
    text: str = ""
    notes: str = ""
    note_link: str = ""            # vault-relative path of the paper note, without .md
    zotero_key: str = ""
    pensieve_id: str = ""
    file_link: str = ""            # vault-relative path of a dropped PDF
    out: Path | None = None
    existing: list[Card] = field(default_factory=list)

    @property
    def cite(self) -> str:
        who = short_authors(self.authors)
        return f"{who} ({self.year or 'n.d.'})" if who else (self.title[:60] + (f" ({self.year})" if self.year else ""))


# ------------------------------------------------------------------ settings

def card_settings(cfg: dict) -> dict:
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ((cfg or {}).get("cards") or {}).items() if v is not None})
    return s


def api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    env = ROOT / ".env"
    if not key and env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"^\s*OPENAI_API_KEY\s*=\s*(.+?)\s*$", line)
            if m:
                key = m.group(1).strip().strip('"').strip("'")
    return key


# ------------------------------------------------------------------ sources

def note_text(path: str) -> str:
    """The student's summary and notes from a vault note (not its cards)."""
    if not path or not Path(path).exists():
        return ""
    n = read_note(Path(path))
    parts = []
    if n.summary.strip():
        parts.append("Summary:\n" + n.summary.strip())
    for s in n.sections:
        body = "\n".join(s.lines).strip()
        if body:
            parts.append((f"{s.name}:\n" if s.name else "") + body)
    return "\n\n".join(parts)


def collection_matches(paths: list[str], name: str) -> bool:
    want = name.strip().casefold()
    for p in paths:
        parts = [x.strip().casefold() for x in p.split(" / ")]
        if want in parts or p.strip().casefold() == want:
            return True
    return False


def list_collections(db: Path) -> list[tuple[str, int]]:
    con = sqlite3.connect(str(db))
    counts: dict[str, int] = {}
    for (cols,) in con.execute("SELECT collections FROM docs"):
        for c in json.loads(cols or "[]"):
            counts[c] = counts.get(c, 0) + 1
    return sorted(counts.items(), key=lambda x: x[0].casefold())


def from_collection(db: Path, vault_root: Path, name: str, max_chars: int) -> list[Reading]:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    out = []
    for d in con.execute("SELECT * FROM docs ORDER BY year, title"):
        if not collection_matches(json.loads(d["collections"] or "[]"), name):
            continue
        rows = con.execute("SELECT kind, text FROM chunks WHERE doc_id=? AND kind IN ('fulltext','abstract') "
                           "ORDER BY part, seq", (d["doc_id"],)).fetchall()
        text = "\n\n".join(r["text"] for r in rows)[:max_chars]
        link = ""
        if d["note_path"]:
            try:
                link = Path(d["note_path"]).resolve().relative_to(vault_root.resolve()).with_suffix("").as_posix()
            except ValueError:
                link = ""
        out.append(Reading(
            key=d["zotero_key"] or d["doc_id"], title=d["title"] or "Untitled",
            authors=json.loads(d["authors"] or "[]"), year=d["year"] or "", source="zotero",
            text=text, notes=note_text(d["note_path"]), note_link=link,
            zotero_key=d["zotero_key"] or "", pensieve_id=d["pensieve_id"] or ""))
    return out


def from_folder(folder: Path, vault_root: Path, max_chars: int) -> list[Reading]:
    out = []
    if not folder.exists():
        return out
    for p in sorted(folder.rglob("*")):
        if p.suffix.lower() not in (".pdf", ".md", ".txt") or not p.is_file():
            continue
        title, authors, year = p.stem, [], ""
        if p.suffix.lower() == ".pdf":
            pages, status = pdf_pages(p)
            if status.startswith("error") or status.startswith("scanned"):
                print(f"  ! {p.name}: {status}, skipped")
                continue
            text = "\n\n".join(pg.text for pg in drop_references(pages))
            try:
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
                with fitz.open(str(p)) as doc:
                    md = doc.metadata or {}
                if (md.get("title") or "").strip() and len(md["title"].strip()) > 8:
                    title = md["title"].strip()
                if (md.get("author") or "").strip():
                    authors = [a.strip() for a in re.split(r";|,| and ", md["author"]) if a.strip()][:6]
            except Exception:  # noqa: BLE001
                pass
        else:
            text = p.read_text(encoding="utf-8", errors="ignore")
        out.append(Reading(key=p.name, title=title, authors=authors, year=year, source="pdf",
                           text=text[:max_chars],
                           file_link=p.resolve().relative_to(vault_root.resolve()).as_posix()))
    return out


# ------------------------------------------------------------------ OpenAI

SCHEMA = {
    "name": "flashcards",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["cards"],
        "properties": {"cards": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type", "front", "back"],
            "properties": {"type": {"type": "string", "enum": ["qa", "cloze"]},
                           "front": {"type": "string"}, "back": {"type": "string"}}}}},
    },
}


def user_prompt(r: Reading, n: int, types: list[str], avoid: list[str]) -> str:
    kinds = {"qa": "Q&A", "cloze": "cloze"}
    mix = " and ".join(kinds[t] for t in types if t in kinds) or "Q&A"
    parts = [
        f"Write {n} flashcards ({mix}" + (", a roughly even mix" if len(types) > 1 else "") + ").",
        f"Reading: {r.title}",
        f"Authors: {', '.join(r.authors) or 'unknown'}  Year: {r.year or 'unknown'}",
        f"Cite it as: {r.cite}",
    ]
    if avoid:
        parts.append("Cards that already exist (don't repeat them):\n- " + "\n- ".join(avoid[:40]))
    parts.append("STUDENT'S NOTES:\n" + (r.notes or "(none)"))
    parts.append("READING TEXT:\n" + (r.text or "(no text available; use the notes)"))
    return "\n\n".join(parts)


def call_openai(s: dict, key: str, system: str, user: str) -> tuple[list[dict], dict]:
    body = json.dumps({
        "model": s["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": SCHEMA},
        "temperature": 0.3,
    }).encode()
    req = urllib.request.Request(str(s["api_base"]).rstrip("/") + "/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    last = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode())
            content = data["choices"][0]["message"].get("content") or "{}"
            return json.loads(content).get("cards", []), data.get("usage", {})
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="ignore")[:300]
            if e.code in (401, 403):
                raise RuntimeError(f"OpenAI rejected the key ({e.code}). Check OPENAI_API_KEY.") from e
            if e.code == 400:
                raise RuntimeError(f"OpenAI error 400: {msg}") from e
            last = f"HTTP {e.code}: {msg}"
        except (urllib.error.URLError, OSError, json.JSONDecodeError, KeyError) as e:
            last = str(e)
        time.sleep(2 ** attempt)
    raise RuntimeError(f"OpenAI call failed after retries: {last}")


def clean_cards(raw: list[dict], types: list[str]) -> list[Card]:
    out, seen = [], set()
    for c in raw:
        kind = c.get("type")
        front, back = one_line(c.get("front", "")), one_line(c.get("back", ""))
        if kind not in types or not front:
            continue
        front = front.replace("**", "")
        back = back.replace("**", "")
        if kind == "cloze":
            if not is_valid_cloze(front):
                continue
            back = ""
        elif not back:
            continue
        k = front.casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(Card(kind, front, back))
    return out


# ------------------------------------------------------------------ files

def out_name(r: Reading) -> str:
    if r.source == "pdf":
        return safe_filename(Path(r.key).stem) + ".md"
    who = short_authors(r.authors).replace(" et al.", "").replace(" & ", " and ")
    return safe_filename(f"{who} {r.year} - {r.title}".strip(" -"), 110) + ".md"


def new_file(r: Reading, module: str, deck: str) -> str:
    import yaml
    meta = {"type": "study-cards", "module": module, "deck": deck, "title": r.title,
            "authors": r.authors, "year": r.year, "source": r.source}
    if r.zotero_key:
        meta["zotero_key"] = r.zotero_key
    if r.pensieve_id:
        meta["pensieve_id"] = r.pensieve_id
    meta["tags"] = ["pensieve/study"]
    fm = yaml.safe_dump({k: v for k, v in meta.items() if v not in ("", [], None)},
                        sort_keys=False, allow_unicode=True, width=1000).strip()
    links = [f"**{r.cite}**"]
    if r.note_link:
        links.append(f"[[{r.note_link}|Your note]]")
    if r.zotero_key:
        links.append(f"[Zotero](zotero://select/library/items/{r.zotero_key})")
    if r.file_link:
        links.append(f"[[{r.file_link}|PDF]]")
    return f"---\n{fm}\n---\n# {r.title}\n\n" + " · ".join(links) + f"\n\n## Cards\n\nTARGET DECK\n{deck}\n"


# ------------------------------------------------------------------ main

def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--module", help="module name; becomes Study/<Module> and the Anki deck")
    ap.add_argument("--collection", help="Zotero collection to take readings from (subcollections included)")
    ap.add_argument("--no-folder", action="store_true", help="ignore PDFs in Study/<Module>/sources")
    ap.add_argument("--cards", type=int, help="cards per reading (default from config)")
    ap.add_argument("--more", action="store_true", help="add more drafts to readings that already have cards")
    ap.add_argument("--redo", action="store_true", help="replace existing drafts (approved cards are kept)")
    ap.add_argument("--limit", type=int, help="only this many readings (to try it out)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be drafted and the cost, then stop")
    ap.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    ap.add_argument("--list-collections", action="store_true", help="list Zotero collections in the library index")
    args = ap.parse_args()

    cfg = load_config(ROOT)
    s = card_settings(cfg)
    vault = vault_from_config(cfg, ROOT)
    db = index_path(cfg, ROOT)

    if args.list_collections:
        if not db.exists():
            print("No library index yet: run Update Library Index.bat first.")
            return 1
        for name, n in list_collections(db):
            print(f"{n:5}  {name}")
        return 0

    interactive = not args.module
    module = args.module or ask("Module name (e.g. Comps, EDUC 7847): ")
    if not module:
        print("No module given.")
        return 1
    module_dir = vault.root / str(s["study_folder"]) / safe_filename(module)
    sources = module_dir / "sources"
    collection = args.collection
    if interactive and not collection:
        collection = ask("Zotero collection to use (Enter to skip and use only PDFs in "
                         f"{sources.relative_to(vault.root)}): ") or None
    deck = f"{s['deck_root']}::{module.replace('::', ' - ')}"

    readings: list[Reading] = []
    if collection:
        if not db.exists():
            print("No library index yet: run Update Library Index.bat first.")
            return 1
        found = from_collection(db, vault.root, collection, int(s["max_source_chars"]))
        if not found:
            names = [n for n, _ in list_collections(db)]
            close = [n for n in names if collection.casefold()[:5] in n.casefold()]
            print(f"No readings in a Zotero collection called '{collection}'."
                  + (f" Did you mean: {', '.join(close[:5])}?" if close else "")
                  + " Run with --list-collections to see them all.")
            return 1
        print(f"Zotero collection '{collection}': {len(found)} readings")
        readings += found
    if not args.no_folder:
        if not sources.exists():
            sources.mkdir(parents=True, exist_ok=True)
            if not readings:
                print(f"Created {sources}\nDrop the module's PDFs there (or give a Zotero collection) and run again.")
                return 0
        dropped = from_folder(sources, vault.root, int(s["max_source_chars"]))
        if dropped:
            print(f"Folder {sources.relative_to(vault.root)}: {len(dropped)} files")
        readings += dropped
    if not readings:
        print(f"Nothing to do: no readings found. Drop PDFs into {sources} or give --collection.")
        return 0

    # what needs drafting
    module_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for r in readings:
        r.out = module_dir / out_name(r)
        if r.out.exists():
            body = get_cards_text(r.out.read_text(encoding="utf-8"))
            _, drafts, _ = split_cards_text(body)
            if (drafts or has_live_cards(body)) and not (args.more or args.redo):
                continue
            r.existing = drafts
        todo.append(r)
    if args.limit:
        todo = todo[: args.limit]
    skipped = len(readings) - len(todo)
    if not todo:
        print(f"All {len(readings)} readings already have cards. Use --more for extra drafts or --redo to replace drafts.")
        return 0

    n_cards = int(args.cards or s["per_reading"])
    types = [t for t in s["types"] if t in ("qa", "cloze")] or ["qa"]
    tok_in = sum(len(SYSTEM) + len(r.text) + len(r.notes) + 600 for r in todo) / 4
    tok_out = len(todo) * n_cards * 70
    cost = tok_in / 1e6 * float(s["price_in_per_m"]) + tok_out / 1e6 * float(s["price_out_per_m"])
    no_text = sum(1 for r in todo if not r.text and not r.notes)
    print(f"\nModule '{module}' -> deck {deck}")
    print(f"Drafting about {n_cards} cards for {len(todo)} readings"
          + (f" ({skipped} already have cards)" if skipped else "")
          + f" with {s['model']}: roughly ${cost:.2f}.")
    if no_text:
        print(f"  {no_text} have no text or notes in the index and will be skipped.")
    if args.dry_run:
        for r in todo:
            print(f"  - {r.cite}: {r.title[:70]}  [{len(r.text)//1000}k chars text, "
                  f"{'notes' if r.notes else 'no notes'}]")
        return 0
    if not args.yes and ask("Go ahead? [y/N] ").lower() not in ("y", "yes"):
        print("Stopped.")
        return 0

    key = api_key()
    if not key:
        print("No OPENAI_API_KEY found. Put it in a .env file in this folder (see CARDS_README.md).")
        return 1

    done = made = 0
    spent_in = spent_out = 0
    for r in todo:
        if not r.text and not r.notes:
            continue
        avoid = [c.front for c in r.existing]
        if r.out.exists():
            avoid += re.findall(r"^START\n(?:Basic|Cloze)\n(.+)$", r.out.read_text(encoding="utf-8"), re.M)
        try:
            raw, usage = call_openai(s, key, SYSTEM, user_prompt(r, n_cards, types, avoid if args.more else []))
        except RuntimeError as e:
            print(f"  ! {r.cite}: {e}")
            if "rejected the key" in str(e):
                return 1
            continue
        spent_in += usage.get("prompt_tokens", 0)
        spent_out += usage.get("completion_tokens", 0)
        seen = {a.casefold() for a in avoid} if args.more else set()
        cards = [c for c in clean_cards(raw, types) if c.front.casefold() not in seen]
        text = r.out.read_text(encoding="utf-8") if r.out.exists() else new_file(r, module, deck)
        before, old, after = split_cards_text(get_cards_text(text))
        keep = old if args.more else []
        body = "\n".join(before).rstrip()
        body = (body + "\n\n" if body else "") + draft_callout(keep + cards)
        if after:
            body += "\n\n" + "\n".join(after).strip()
        r.out.write_text(set_cards_text(text, body), encoding="utf-8", newline="\n")
        done += 1
        made += len(cards)
        print(f"  {done}/{len(todo)}  {len(cards)} cards  {r.cite}")

    real = spent_in / 1e6 * float(s["price_in_per_m"]) + spent_out / 1e6 * float(s["price_out_per_m"])
    print(f"\nDrafted {made} cards for {done} readings in {module_dir} (about ${real:.2f}).")
    print("Next: open them in Obsidian, tick the cards to keep, then run Approve Cards.bat.")
    autopush = bool((cfg.get("vault") or {}).get("git_autopush"))
    print(commit_and_push(vault.root, f"Draft cards: {module} ({done} readings)", autopush))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
