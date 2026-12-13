"""
Pensieve connector for Claude Desktop (a local MCP server over stdio).

It lets Claude search your private library index (vault notes + Zotero full text),
read passages with page numbers, open your notes, and list papers by topic. Nothing
leaves your computer except the passages Claude chooses to read in your chat.

Set up (see LIBRARY_README.md):
    1. python scripts/build_library_index.py
    2. Claude Desktop > Settings > Developer > Edit Config, add:
         "pensieve": {"command": "<venv python.exe>", "args": ["<this file>"]}
    3. Restart Claude Desktop.

Try it without Claude Desktop:
    python scripts/pensieve_mcp.py --ask "how do bots affect polarisation?"
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from config import load_config  # noqa: E402
from library_index import Library, cite, index_path, settings  # noqa: E402

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="pensieve: %(message)s")
log = logging.getLogger("pensieve")

INSTRUCTIONS = """\
Pensieve is the user's private research library: their own reading notes (an Obsidian
vault, one note per paper, organised by bucket and subtopic) plus the full text of the
papers in their Zotero library.

How to use it:
- Start with search_library. Results say whether a passage is the user's own notes,
  their summary, an abstract, or the paper's text (with page numbers).
- Use read_passage to widen a promising passage, and get_paper to read the user's full
  note on a paper. list_papers and library_overview show what is in a topic.
- Answer from what you retrieve. Cite as (Author Year, p. N) for paper text, and say
  when a point comes from the user's notes rather than the paper itself.
- If the library doesn't cover something, say so rather than filling the gap from memory.
"""

_lib: Library | None = None


def lib() -> Library:
    global _lib
    if _lib is None:
        cfg = load_config(ROOT)
        db = index_path(cfg, ROOT)
        if not db.exists():
            raise RuntimeError(
                f"No library index yet at {db}. Run: python scripts/build_library_index.py")
        _lib = Library(db, settings(cfg))
        log.info("loaded %s papers, %s passages", len(_lib.docs), len(_lib.ids))
    return _lib


# ---------------------------------------------------------------- formatting

def fmt_passage(p: dict, n: int | None = None) -> str:
    head = f"[{n}] " if n is not None else ""
    where = p["kind"] + (f", p. {p['page']}" if p.get("page") else "") + \
        (f", section: {p['section']}" if p.get("section") and p["kind"] != "paper text" else "")
    lines = [f"{head}{p['paper']}", f"    ({where}) passage_id: {p['passage_id']}"]
    if p.get("topic"):
        lines.append(f"    topic: {p['topic']}")
    if p.get("open_in_zotero"):
        lines.append(f"    open: {p['open_in_zotero']}")
    lines.append("    " + p["text"].replace("\n", "\n    "))
    return "\n".join(lines)


def fmt_doc_line(d: dict) -> str:
    bits = [cite(d)]
    if d.get("bucket"):
        bits.append(" / ".join(x for x in [d.get("bucket_title"), d.get("subtopic")] if x))
    flags = []
    if d.get("has_note"):
        flags.append("your note" + (" + summary" if d.get("has_summary") else ""))
    if d.get("has_fulltext"):
        flags.append(f"full text{f', {d['pages']} pp.' if d.get('pages') else ''}")
    if flags:
        bits.append(", ".join(flags))
    return " — ".join(bits) + f"  [id: {d['doc_id']}]"


# ---------------------------------------------------------------- tools

def search_library(query: str, where: str = "all", paper: str = "", bucket: str = "", subtopic: str = "",
                   author: str = "", year_from: int | None = None, year_to: int | None = None,
                   k: int = 8) -> str:
    """Search the user's library (their notes and the full text of their Zotero papers).

    Args:
        query: what to look for, in natural language or keywords.
        where: "all", "notes" (the user's own notes and summaries only) or "papers"
            (paper full text and abstracts only).
        paper: restrict to one paper: its id, Zotero key, DOI or title.
        bucket, subtopic: restrict to a topic (partial names are fine).
        author: restrict to papers with this author (surname is enough).
        year_from, year_to: restrict by publication year.
        k: how many passages to return (1-20).
    """
    L = lib()
    kinds = {"notes": ["summary", "notes"], "papers": ["fulltext", "abstract"]}.get(where.lower())
    filters = {"bucket": bucket, "subtopic": subtopic, "author": author,
               "year_from": year_from, "year_to": year_to}
    if paper:
        d = L.find_doc(paper)
        if not d:
            return f"No paper matching '{paper}'. Try list_papers(title_contains=...)."
        filters["doc_id"] = d["doc_id"]
    results, info = L.search(query, k=max(1, min(int(k), 20)), kinds=kinds,
                             per_doc=8 if paper else 3, **filters)
    head = []
    if not info["meaning_search"]:
        head.append("(keyword matches only" + (f": {info['note']}" if info.get("note") else "") + ")")
    if not results:
        return "\n".join(head + ["No matching passages."])
    return "\n\n".join(head + [fmt_passage(p, i + 1) for i, p in enumerate(results)])


def read_passage(passage_id: str, neighbours: int = 1) -> str:
    """Read a passage with the passages just before and after it, for more context.

    Args:
        passage_id: the passage_id from a search result.
        neighbours: how many passages either side to include (0-3).
    """
    rows = lib().get_passage(passage_id, max(0, min(int(neighbours), 3)))
    if not rows:
        return f"No passage {passage_id}."
    return "\n\n".join(fmt_passage(p) for p in rows)


def get_paper(paper: str) -> str:
    """The user's full note on a paper (summary, notes, cards) and its details.
    For papers with no note, gives the Zotero details and abstract.

    Args:
        paper: the paper's id, Zotero key, DOI, or (part of) its title.
    """
    L = lib()
    d = L.find_doc(paper)
    if not d:
        return f"No paper matching '{paper}'. Try list_papers(title_contains=...) or search_library."
    out = [fmt_doc_line(d)]
    for label, key in [("Authors", "authors"), ("Published in", "publication"), ("DOI", "doi"), ("URL", "url")]:
        v = d.get(key)
        if v:
            out.append(f"{label}: {', '.join(v) if isinstance(v, list) else v}")
    if d.get("collections"):
        out.append("Zotero collections: " + "; ".join(d["collections"]))
    if d.get("zotero_key"):
        out.append(f"Zotero: zotero://select/library/items/{d['zotero_key']}")
    if d.get("fulltext_status") and not d.get("has_fulltext"):
        out.append(f"Full text: not indexed ({d['fulltext_status']})")
    note = Path(d["note_path"]) if d.get("note_path") else None
    if note and note.exists():
        text = note.read_text(encoding="utf-8")
        if text.startswith("---"):
            text = text.split("---", 2)[-1].lstrip()
        out += ["", "--- the user's note ---", text.strip()]
    else:
        abstract = L.con.execute("SELECT text FROM chunks WHERE doc_id=? AND kind='abstract'",
                                 (d["doc_id"],)).fetchone()
        if abstract:
            out += ["", "Abstract: " + abstract[0]]
        out += ["", "The user has no note on this paper yet."]
    if d.get("has_fulltext"):
        out.append(f"Search inside it with search_library(query, paper=\"{d['doc_id']}\").")
    return "\n".join(out)


def list_papers(bucket: str = "", subtopic: str = "", author: str = "", collection: str = "",
                title_contains: str = "", year_from: int | None = None, year_to: int | None = None,
                has_notes: bool | None = None, sort: str = "year", limit: int = 50) -> str:
    """List papers in the library, filtered by topic, author, Zotero collection, year or title.

    Args:
        bucket, subtopic: the user's topic folders (partial names are fine).
        author: surname or name.
        collection: Zotero collection name (partial is fine).
        title_contains: words in the title.
        year_from, year_to: publication year range.
        has_notes: True for papers the user has written notes on, False for Zotero-only papers.
        sort: "year" (newest first) or "title".
        limit: at most this many (1-200).
    """
    rows, total = lib().list_docs(limit=max(1, min(int(limit), 200)), has_note=has_notes,
                                  title_contains=title_contains, sort=sort, bucket=bucket,
                                  subtopic=subtopic, author=author, collection=collection,
                                  year_from=year_from, year_to=year_to)
    if not rows:
        return "No papers match."
    head = f"{total} papers" + (f" (showing {len(rows)})" if total > len(rows) else "")
    return head + "\n" + "\n".join("- " + fmt_doc_line(d) for d in rows)


def library_overview() -> str:
    """What's in the library: counts, the user's topics (buckets and subtopics), and index status."""
    o = lib().overview()
    out = [f"{o['papers']} papers: {o['with_your_notes']} with the user's notes, "
           f"{o['zotero_only']} Zotero-only; {o['with_full_text']} with full text indexed.",
           f"{o['passages']} passages; embedding model {o['embedding_model'] or 'none'}; "
           f"last built {o['last_built'] or 'never'}."]
    if o["passages_without_vectors"]:
        out.append(f"{o['passages_without_vectors']} passages have no vectors yet (keyword search only for those).")
    out.append("\nTopics (bucket: subtopic counts):")
    for b in sorted(o["topics"]):
        subs = ", ".join(f"{s} ({n})" for s, n in sorted(o["topics"][b].items()))
        out.append(f"- {b}: {subs}")
    return "\n".join(out)


TOOLS = [search_library, read_passage, get_paper, list_papers, library_overview]


def make_server():
    try:
        from mcp.server.mcpserver import MCPServer as Server   # mcp 2.x
    except ImportError:
        from mcp.server.fastmcp import FastMCP as Server       # mcp 1.x
    server = Server("pensieve", instructions=INSTRUCTIONS)
    for fn in TOOLS:
        server.tool()(fn)
    return server


def main() -> None:
    ap = argparse.ArgumentParser(description="Pensieve MCP server (Claude Desktop connector)")
    ap.add_argument("--ask", help="run one search and print it, instead of serving")
    ap.add_argument("--overview", action="store_true", help="print the library overview and exit")
    args = ap.parse_args()
    if args.ask:
        print(search_library(args.ask))
        return
    if args.overview:
        print(library_overview())
        return
    make_server().run()


if __name__ == "__main__":
    main()
