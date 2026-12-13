# Pensieve library: ask Claude about your papers and notes

A private index of your **vault notes** and the **full text of your Zotero papers**,
which Claude Desktop can search through a local connector. Claude finds passages,
quotes them with page numbers, tells you when a point comes from your own notes
rather than the paper, and can open your note on any paper.

Everything is built and stored on your computer. Meaning search uses a free local
model run by Ollama. The only text that leaves your machine is what Claude reads
during a chat, as part of that conversation.

## What you need

- **Zotero 7**, open, with *Settings → Advanced → Allow other applications on this
  computer to communicate with Zotero* ticked.
- **Ollama**, running, with the embedding model: `ollama pull nomic-embed-text`
- **Claude Desktop**.
- The Pensieve venv with the connector package: `pip install "mcp>=1.10"`
  (it's in `requirements.txt`).

## One-time setup

**1. Settings.** In `config.local.yaml`, add what differs from the defaults in
`config.yaml`, for example:

```yaml
zotero:
  data_dir: 'C:\Users\you\Zotero'        # only if it's not in the default place
library_index:
  exclude_collections: ["Environmental"] # collections to leave out, by name
```

A paper is only left out when *every* collection it's in is excluded, and papers
you've written a vault note on are always kept.

**2. Build the index.** Double-click `Update Library Index.bat`, or run:

```
python scripts/build_library_index.py
```

The first run reads every PDF and then embeds the passages on your CPU, which can
take a while for a big library. You can stop it at any point: the next run carries
on where it left off. After that, runs only process new or changed papers and
notes. It writes `data/_local/library/index_report.md`, listing scanned PDFs with no
text, files it couldn't open, and items with no PDF.

**3. Connect Claude Desktop.** In Claude Desktop, open *Settings → Developer → Edit
Config*. That opens `claude_desktop_config.json`. Add a `pensieve` entry under
`mcpServers`, using full paths to your venv's Python and to the script:

```json
{
  "mcpServers": {
    "pensieve": {
      "command": "C:\\Users\\you\\Documents\\pensieve\\venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\you\\Documents\\pensieve\\scripts\\pensieve_mcp.py"]
    }
  }
}
```

In JSON, every backslash in a Windows path must be doubled. If the file already has
other servers, add `pensieve` next to them. Then quit Claude Desktop fully (from the
tray icon) and open it again. **pensieve** should appear in the connectors and
tools menu.

## Using it

Ask Claude in Claude Desktop things like:

- "Using my Pensieve library, what do the papers I've read say about algorithmic
  amplification of partisan content? Cite pages."
- "What did I write about Nussbaum 2004?"
- "Which papers in my Deliberation subtopic use experiments?"
- "Find the passage in Chen et al. 2021 where they describe the drifter bots."

Claude has these tools:

| Tool | What it does |
|---|---|
| `search_library` | Keyword and meaning search over your notes and paper text. Can be limited to your notes, the papers, one paper, a topic, an author or years. |
| `read_passage` | A passage plus the ones around it. |
| `get_paper` | Your full note on a paper, or the Zotero details and abstract if you have no note. |
| `list_papers` | Papers by topic, author, Zotero collection, year or title. |
| `library_overview` | Counts, your topics, and when the index was last built. |

Search results for paper text include a `zotero://open-pdf/...` link that opens the
PDF at that page.

**Keeping it current:** run `Update Library Index.bat` after adding papers or
writing notes. The connector picks up the new index without a restart.

**Try it without Claude Desktop:**

```
python scripts/pensieve_mcp.py --overview
python scripts/pensieve_mcp.py --ask "echo chambers on social media"
```

## Troubleshooting

- **"keyword matches only"** in results: Ollama isn't running or the model isn't
  pulled. Keyword search still works. Start Ollama, and if the build said vectors
  were missing, run the update again.
- **"Zotero: skipped"**: Zotero isn't open, or the *Allow other applications*
  setting is off. The build then indexes only your notes and keeps the papers it
  had before.
- **"data folder not found"**: set `zotero.data_dir` to the folder shown in
  *Zotero → Settings → Advanced → Files and Folders*.
- **Scanned PDFs**: these have no text to read. Install
  [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) and set
  `library_index.ocr: true` to read them (slow), or leave them indexed by title
  and abstract only.
- **The connector doesn't appear in Claude Desktop**: check the paths in the
  config (doubled backslashes), then see *Settings → Developer* for its log.
- **Changing `embed_model`**: the next build re-embeds everything with the new
  model.
