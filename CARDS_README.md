# Pensieve flashcards: Anki decks per module

Make an Anki deck for one module: a course, comps, a reading group. OpenAI drafts
Q&A and cloze cards from each reading's text plus your own note and summary. You
keep the ones you like, and the Obsidian_to_Anki plugin sends them to Anki.

Everything lives in your vault under **`Study/<Module>/`**: one file per reading,
linking to your paper note. `Study/` is private: the public search site and the
library index only read `Papers/`, so nothing in it is ever published. Your paper
notes are never changed.

```
Make Deck.bat  →  tick cards in Obsidian  →  Approve Cards.bat  →  sync with the plugin
```

## One-time setup

**1. OpenAI key.** Create a key on platform.openai.com, ideally in a project with a
monthly spending limit. In PowerShell, in this folder, save it to `.env` without it
showing on screen:

```powershell
$k = Read-Host "Paste your OpenAI key" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($k))
Set-Content -Path .env -Value "OPENAI_API_KEY=$plain" -Encoding utf8
```

`.env` is in `.gitignore`, so it is never committed. Cards for a 50-reading module
cost roughly 25–50 cents with the default model (`gpt-4.1-mini`); the script shows an
estimate and asks before spending anything.

**2. AnkiConnect** (lets other apps talk to Anki). In Anki: *Tools → Add-ons → Get
Add-ons*, code `2055492159`. Then *Tools → Add-ons → AnkiConnect → Config* and add
`"app://obsidian.md"` to `webCorsOriginList`, e.g.

```json
"webCorsOriginList": ["http://localhost", "app://obsidian.md"]
```

Restart Anki.

**3. Obsidian_to_Anki plugin.** In Obsidian: *Settings → Community plugins* → turn
off Restricted mode → *Browse* → **Obsidian_to_Anki** → Install → Enable. With Anki
open, click the plugin's icon in the left ribbon once so it learns your note types.
Then in its settings:

- **Scan Directory**: `Study` (so it only looks at your study decks)
- **Add File Link**: on (each card links back to its Obsidian file)

Deck names come from each file's `TARGET DECK` line (`Pensieve::<Module>`), so no
per-folder deck settings are needed.

## Making a deck

Double-click **Make Deck.bat**. It asks for:

- **a module name**, e.g. `Comps` or `EDUC 7847`. This becomes `Study/<Module>/` and
  the deck `Pensieve::<Module>`;
- **a Zotero collection** to take readings from (subcollections included), or Enter
  to use only PDFs you've put in `Study/<Module>/sources/` (slides, handouts,
  readings not in Zotero). It can use both.

It shows how many readings it found and the estimated cost, then asks before
drafting. Collection readings use the text in your library index, so run **Update
Library Index.bat** first if you've just added papers to the collection.

From PowerShell you can do the same in one line:

```powershell
.\venv\Scripts\python.exe scripts\make_deck.py --module "Comps" --collection "Comps reading list"
.\venv\Scripts\python.exe scripts\make_deck.py --list-collections
```

Useful options: `--limit 3` (try a few first), `--dry-run` (cost only), `--cards 12`,
`--more` (extra drafts for readings that already have cards), `--redo` (replace the
drafts; approved cards are kept).

## Choosing cards

Open `Study/<Module>/` in Obsidian. Each file has a **Draft cards** box. Expand it,
edit any wording you like, and tick (`[x]`) the cards to keep. Keep the `**Q:**`,
`**A:**` and `**Cloze:**` labels, and the `{{c1::...}}` markers in cloze cards.

Then double-click **Approve Cards.bat**. Ticked drafts become real cards; unticked
ones stay in the box for later (`--discard-unticked` deletes them instead).

## Syncing to Anki

With Anki open, click the Obsidian_to_Anki icon in Obsidian's ribbon. Cards appear
in the deck `Pensieve::<Module>`, tagged `pensieve` and the module name. The plugin
writes an `<!--ID: ...-->` line under each card it has sent; leave those in place.

- **Edit a card**: change it in Obsidian and sync again.
- **Delete a card**: put `DELETE` on the line above its `START` and sync (see the
  plugin's docs), then remove the block.

If `vault.git_autopush` is on, Make Deck and Approve Cards commit and push the
vault when they finish, so your decks are backed up to your private vault repo.

## Settings

Under `cards:` in `config.yaml` (override in `config.local.yaml`): `model`,
`per_reading`, `types` (`qa`, `cloze`), `max_source_chars`, `study_folder`,
`deck_root`.
