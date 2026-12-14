"""
Turn ticked draft cards into real Obsidian_to_Anki cards.

    python scripts/approve_cards.py                      # every module in Study/
    python scripts/approve_cards.py --module "Comps"     # one module
    python scripts/approve_cards.py --discard-unticked   # also delete drafts you didn't tick

In Obsidian, tick ( [x] ) the draft cards you want to keep; edit their wording
freely first. This moves the ticked ones into START...END blocks that the
Obsidian_to_Anki plugin syncs. Unticked drafts stay in the draft box for later,
unless you pass --discard-unticked.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import yaml  # noqa: E402

from cards import (  # noqa: E402
    draft_callout, ensure_target_deck, get_cards_text, set_cards_text, split_cards_text, tag_slug,
)
from config import load_config  # noqa: E402
from library_index import short_authors  # noqa: E402
from vault import safe_filename, vault_from_config  # noqa: E402
from vault_git import commit_and_push  # noqa: E402


def frontmatter(text: str) -> dict:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            try:
                return yaml.safe_load(parts[1]) or {}
            except yaml.YAMLError:
                return {}
    return {}


def approve_file(path: Path, deck_root: str, discard: bool) -> tuple[int, int]:
    text = path.read_text(encoding="utf-8")
    body = get_cards_text(text)
    before, drafts, after = split_cards_text(body)
    ticked = [c for c in drafts if c.ticked]
    rest = [] if discard else [c for c in drafts if not c.ticked]
    if not ticked and not (discard and drafts):
        return 0, len(drafts)
    meta = frontmatter(text)
    module = str(meta.get("module") or path.parent.name)
    deck = str(meta.get("deck") or f"{deck_root}::{module}")
    authors = meta.get("authors") or []
    who = short_authors(authors if isinstance(authors, list) else [str(authors)])
    cite = f"{who} ({meta.get('year') or 'n.d.'})" if who else ""
    tags = ["pensieve", tag_slug(module)]
    if who:
        tags.append(tag_slug(f"{who.replace(' et al.', '')}_{meta.get('year') or ''}"))

    live = ensure_target_deck(before, deck)
    while live and not live[-1].strip():
        live.pop()
    blocks = [c.live_block(tags, cite) for c in ticked]
    new_body = "\n".join(live) + ("\n\n" + "\n\n".join(blocks) if blocks else "")
    if rest:
        new_body += "\n\n" + draft_callout(rest)
    if after:
        new_body += "\n\n" + "\n".join(after).strip()
    path.write_text(set_cards_text(text, new_body), encoding="utf-8", newline="\n")
    return len(ticked), len(rest)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--module", help="only this module (a folder in Study/)")
    ap.add_argument("--discard-unticked", action="store_true", help="delete drafts you didn't tick")
    args = ap.parse_args()

    cfg = load_config(ROOT)
    s = (cfg.get("cards") or {})
    vault = vault_from_config(cfg, ROOT)
    study = vault.root / str(s.get("study_folder") or "Study")
    folder = study / safe_filename(args.module) if args.module else study
    if not folder.exists():
        print(f"Nothing to approve: {folder} doesn't exist.")
        return 1

    files = approved = waiting = 0
    for p in sorted(folder.rglob("*.md")):
        if "sources" in p.relative_to(study).parts:
            continue
        a, w = approve_file(p, str(s.get("deck_root") or "Pensieve"), args.discard_unticked)
        if a:
            files += 1
            approved += a
            print(f"  +{a}  {p.relative_to(vault.root)}")
        waiting += w
    print(f"\nApproved {approved} cards in {files} files."
          + (f" {waiting} drafts still waiting for a tick." if waiting else ""))
    if approved:
        print("Next: in Obsidian, click the Obsidian_to_Anki icon (Anki must be open) to sync.")
        autopush = bool((cfg.get("vault") or {}).get("git_autopush"))
        print(commit_and_push(vault.root, f"Approve {approved} cards", autopush))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
