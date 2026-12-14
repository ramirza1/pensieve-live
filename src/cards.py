"""
Flashcards in vault notes, in the format the Obsidian_to_Anki plugin syncs.

A note's `## Cards` section holds two things:

    TARGET DECK
    Pensieve::Platform Design and Levers::Algorithmic Feed and Ranking Logic

    START
    Basic
    In Chen et al. (2021), how did the researchers probe feed bias?
    Back: With neutral "drifter" bots that followed random accounts.
    Tags: pensieve
    END
    <!--ID: 1700000000000-->          (added by the plugin after syncing)

    > [!todo]- Draft cards: tick the ones to keep, then run Approve Cards.bat
    > - [ ] **Q:** ... **A:** ...
    > - [ ] **Cloze:** Uncivil comments raised {{c1::enthusiasm}} among co-partisans.

Live cards are START...END blocks; the plugin sends them to Anki. Drafts sit in a
callout; every line there starts with "> ", so the plugin ignores them until they
are approved. These helpers edit only the `## Cards` section of the raw file, so
nothing else in a note is ever rewritten.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DRAFT_HEADER = "> [!todo]- Draft cards: tick the ones to keep, then run Approve Cards.bat"
_DRAFT_LINE = re.compile(r"^>\s*-\s*\[( |x|X)\]\s*(.*)$")
_QA = re.compile(r"^\*\*Q:\*\*\s*(.+?)\s*\*\*A:\*\*\s*(.+)$")
_CLOZE = re.compile(r"^\*\*Cloze:\*\*\s*(.+)$")
_CARDS_H2 = re.compile(r"^##[ \t]+Cards[ \t]*$", re.M)
_ANY_H2 = re.compile(r"^##\s+\S", re.M)


@dataclass
class Card:
    kind: str          # "qa" or "cloze"
    front: str         # question, or cloze text
    back: str = ""     # answer, or "Back Extra" for cloze (the citation)
    ticked: bool = False

    def draft_line(self) -> str:
        box = "x" if self.ticked else " "
        if self.kind == "cloze":
            return f"> - [{box}] **Cloze:** {self.front}"
        return f"> - [{box}] **Q:** {self.front} **A:** {self.back}"

    def live_block(self, tags: list[str], cite: str = "") -> str:
        t = " ".join(tags)
        if self.kind == "cloze":
            lines = ["START", "Cloze", self.front]
            extra = self.back or cite
            if extra:
                lines.append(f"Back Extra: {extra}")
        else:
            back = self.back + (f" — {cite}" if cite and cite not in self.back else "")
            lines = ["START", "Basic", self.front, f"Back: {back}"]
        if t:
            lines.append(f"Tags: {t}")
        lines.append("END")
        return "\n".join(lines)


def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def is_valid_cloze(text: str) -> bool:
    return bool(re.search(r"\{\{c\d+::.+?\}\}", text))


# ---------------------------------------------------------------- section io

def cards_section(text: str) -> tuple[int, int] | None:
    """(start, end) character span of the Cards section body, or None."""
    m = _CARDS_H2.search(text)
    if not m:
        return None
    start = m.end()
    nxt = _ANY_H2.search(text, start)
    return start, (nxt.start() if nxt else len(text))


def get_cards_text(text: str) -> str:
    span = cards_section(text)
    return text[span[0]:span[1]].strip("\n") if span else ""


def set_cards_text(text: str, body: str) -> str:
    body = body.strip("\n")
    span = cards_section(text)
    block = "\n\n" + body + "\n" if body else "\n"
    if span:
        start, end = span
        tail = text[end:]
        return text[:start] + block + ("\n" + tail if tail else "")
    return text.rstrip("\n") + "\n\n## Cards" + block


# ---------------------------------------------------------------- parsing

def split_cards_text(body: str) -> tuple[list[str], list[Card], list[str]]:
    """(lines before the draft callout, draft cards, lines after it)."""
    lines = body.splitlines()
    before, drafts, after = [], [], []
    i = 0
    while i < len(lines) and not lines[i].startswith("> [!todo]") :
        before.append(lines[i])
        i += 1
    if i < len(lines):
        i += 1  # header
        while i < len(lines) and lines[i].startswith(">"):
            m = _DRAFT_LINE.match(lines[i])
            if m:
                ticked = m.group(1).lower() == "x"
                rest = m.group(2).strip()
                qa, cz = _QA.match(rest), _CLOZE.match(rest)
                if qa:
                    drafts.append(Card("qa", qa.group(1).strip(), qa.group(2).strip(), ticked))
                elif cz:
                    drafts.append(Card("cloze", cz.group(1).strip(), "", ticked))
            i += 1
        after = lines[i:]
    return before, drafts, after


def has_live_cards(body: str) -> bool:
    return bool(re.search(r"^START\s*$", body, re.M))


def has_drafts(body: str) -> bool:
    return "> [!todo]" in body and bool(split_cards_text(body)[1])


def draft_callout(cards: list[Card]) -> str:
    return "\n".join([DRAFT_HEADER] + [c.draft_line() for c in cards])


def deck_name(meta: dict, root: str = "Pensieve") -> str:
    def clean(s: str) -> str:
        return re.sub(r"\s+", " ", str(s or "").replace("::", " - ")).strip()
    bucket = meta.get("bucket_title") or re.sub(r"^\d+_", "", str(meta.get("bucket") or "")).replace("_", " ")
    parts = [root, clean(bucket) or "Unsorted"]
    if meta.get("subtopic"):
        parts.append(clean(meta["subtopic"]))
    return "::".join(parts)


def ensure_target_deck(before: list[str], deck: str) -> list[str]:
    """Put a TARGET DECK line pair at the top of the live part (or fix its deck)."""
    out = list(before)
    for i, ln in enumerate(out):
        if ln.strip() == "TARGET DECK":
            if i + 1 < len(out):
                out[i + 1] = deck
            else:
                out.append(deck)
            return out
    while out and not out[0].strip():
        out.pop(0)
    return ["TARGET DECK", deck, ""] + out


def tag_slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(s or "")).strip("_")
