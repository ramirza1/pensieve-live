# 🧠 Pensieve

A hybrid semantic search tool for academic papers and research notes, powered by ChromaDB and OpenAI embeddings.

Just like Dumbledore stored memories in the Pensieve, this tool helps you retrieve knowledge from your notes and readings - making your research instantly searchable and intelligently summarized.

[![Streamlit App](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://pensieve-live.streamlit.app)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

## Attribution

If you use or adapt this project, please credit Rehan Mirza as the original author.
Academic citation is appreciated but not required beyond the MIT License.

---

## ✨ Features

- **Hybrid Search:** Find relevant content using semantic similarity, keyword matching (BM25), and metadata boosting — author name searches and specific concepts rank higher
- **Auto-Summarization**: LLM-generated summaries for each paper and note section
- **AI Query Snippets**: On-demand, query-focused insights that explain how each result relates to your search
- **Incremental Indexing**: Only processes new or changed files—fast updates
- **Note Generator form**: Local web form that writes one Obsidian-ready markdown note per paper, with Zotero pre-fill and optional auto-push to GitHub
- **Ask Claude about your library**: A private local index of your notes and Zotero papers' full text, searchable from Claude Desktop with page-cited passages (see [LIBRARY_README.md](LIBRARY_README.md))
- **Anki decks per module**: OpenAI drafts Q&A and cloze cards for a course or exam reading list (from a Zotero collection or a folder of PDFs) into a private `Study/` folder; you tick the keepers and sync with Obsidian_to_Anki (see [CARDS_README.md](CARDS_README.md))
- **Dual Deployment**: Run locally or deploy to the cloud via Backblaze B2 + Streamlit Cloud

---

## 🚀 Quick Start (Local Mode)

Get up and running in 5 minutes:

```bash
# 1. Clone the repository
git clone https://github.com/ramirza1/pensieve-project-template.git
cd pensieve-project-template

# 2. Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: .\venv\Scripts\Activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Set up your environment
cp .env.example .env
# Edit .env and add your OPENAI_API_KEY (remove or comment out the B2 lines)
```

Your `.env` file should look like this for local use:
```env
OPENAI_API_KEY=sk-your-openai-api-key

# Comment out B2 settings for local-only use:
# B2_KEY_ID=your-b2-key-id
# B2_APP_KEY=your-b2-application-key
# B2_BUCKET_NAME=your-bucket-name
```

> ⚠️ **Important:** Make sure the B2 lines are commented out (with `#`) or removed for local-only use. Otherwise the app will try to download from cloud storage.

```bash
# 5. Index your content (creates the local database)
python scripts/update_and_deploy.py --skip-upload

# 6. Run the app
streamlit run app/streamlit_app.py
```

The app will open at `http://localhost:8501`.

> **Note:** Costs depend on the number of documents processed, document length, and chunking settings. Please monitor your OpenAI usage carefully.

---

## 📁 Organizing Your Content

### 🌐 Search site

The vault can be published as a fast static search site on GitHub Pages, rebuilt automatically
whenever the vault changes. It has keyword and meaning search, filters, and optional AI insights
through a small Cloudflare Worker with a daily spending cap. See [`SITE_README.md`](SITE_README.md).

### 📝 Note Generator + Obsidian vault

The **Note Generator** is a small local web form for entering notes on papers. Each paper becomes
one markdown note in an **Obsidian vault**:

```
<vault>/Papers/<bucket>/<subtopic>/<Author Year - Title>.md
```

The note has the paper's details as properties, plus `## Summary`, `## Notes` and `## Cards`
sections. The form can also:

- **pre-fill a paper from Zotero** (Zotero 7+, through its local API)
- **commit and push the vault to GitHub** on every save (`vault.git_autopush`), so notes go live
  without a separate upload step
- keep regenerating the legacy per-subtopic `.docx` files (`form.write_docx`) while the
  `.docx`-based search pipeline is still in use

**Run it:**

```bash
python scripts/note_form.py
```

…or double-click **`Note Generator.bat`**. Your browser opens at `http://127.0.0.1:8765`.

**Moving existing notes into the vault (once):**

```bash
python scripts/migrate_to_vault.py           # dry run
python scripts/migrate_to_vault.py --write
```

Set `vault.path` (in `config.local.yaml`) first.

**Bringing over AI summaries from the old pipeline (once):** if you used the earlier
`summarize_notes.py` / `summarize_papers.py`, their summaries can be copied into each note's
`## Summary` (PDF summaries preferred; PDFs with no notes get a note of their own):

```bash
python scripts/import_summaries.py --from data/processed            # dry run
python scripts/import_summaries.py --from data/processed --write
``` Buckets and subtopics come from `taxonomy.csv`. For setup
(vault, git, Zotero) and the note format, see [`NOTE_GENERATOR_README.md`](NOTE_GENERATOR_README.md).

### Notes (`data/inbox/notes/`)

Save your research notes as `.docx` files with this heading structure (or let the Note Generator
produce them for you):
```
data/inbox/notes/
├── Example Notes/
│   └── Sample_Research_Notes.docx    ← Check this for formatting examples!
├── Your Topic Area/
│   └── Your_Notes.docx
└── README.md                          ← Detailed formatting guide
```

**Within each notes file:**

| Heading Level | Purpose | Example |
|---------------|---------|---------|
| **Heading 2** | Topic/Theme | `## Causal Inference` |
| **Heading 3** | Paper reference | `### Paper Title (Authors, Year)` |
| Body text | Your notes | Bullet points, summaries, quotes |

**Example:**
```
## Research Methods                              ← Heading 2

### Experimental Design (Shadish et al., 2002)   ← Heading 3
- Key points about threats to validity
- Notes on randomization

### Causal Inference (Pearl, 2009)               ← Heading 3
- DAGs and counterfactuals
- Do-calculus basics
```

> **Heading 3 format:** `Title (Authors, Year)` extracts cleanest — the parenthesised
> `(Authors, Year)` lets the indexer separate the title, authors, and year reliably. A
> semicolon style like `Title; Authors; Year` is still indexed, but the year is the only field
> reliably split out, so the parenthesised form is recommended (and is what the Note Generator
> produces).

### Papers (`data/inbox/papers/`)

Drop PDF files into this folder:
```
data/inbox/papers/
├── Pearl_2009_Causality.pdf
├── Vaswani_2017_Attention.pdf
└── subfolder/
    └── More_Papers.pdf
```

The system automatically extracts metadata (title, authors, year) from PDFs via Crossref lookup.

> 📖 See `data/inbox/notes/README.md` and `data/inbox/papers/README.md` for detailed formatting guides.

---

## ⚙️ Configuration

All settings are in `config.yaml`:
```yaml
# Embedding model (OpenAI)
embedding_model: text-embedding-3-small

# Paths (relative to project root)
paths:
  notes_inbox: data/inbox/notes
  papers_inbox: data/inbox/papers
  processed: data/processed

# Retrieval settings
retrieval:
  top_k: 5

# App settings
app:
  query_snippet_model: gpt-4.1-mini
  github_url: https://github.com/yourusername/pensieve
  allow_debug: false  # Set to true to show debug toggle

# OpenAI settings (used by indexing scripts)
openai:
  summarization_model: gpt-4.1-mini
```

---

## 🔧 Running the Pipeline

After adding or updating files in `data/inbox/notes/` or `data/inbox/papers/`, run the indexing pipeline:

### Basic Commands

```bash
# Full pipeline (index + summarize) - most common command
python scripts/update_and_deploy.py --skip-upload

# Only process notes
python scripts/update_and_deploy.py --notes-only --skip-upload

# Only process papers
python scripts/update_and_deploy.py --papers-only --skip-upload
```

### Additional Options

```bash
# Preview what would happen without making changes
python scripts/update_and_deploy.py --dry-run

# Force full reprocess (ignore cache)
python scripts/update_and_deploy.py --force --skip-upload

# Clean up orphaned entries (after deleting source files)
python scripts/update_and_deploy.py --cleanup --skip-upload
```

### Command Reference

| Flag | Description |
|------|-------------|
| `--skip-upload` | Index locally only (no cloud upload) — **use this for local mode** |
| `--notes-only` | Only process notes (skip papers) |
| `--papers-only` | Only process papers (skip notes) |
| `--force` | Force full reprocess (ignore cache) |
| `--cleanup` | Remove orphaned database entries |
| `--dry-run` | Preview changes without executing |
| `--skip-index` | Skip indexing (only summarize) |
| `--skip-summarize` | Skip summarization (only index) |

---

## 🔍 Using the App

### Search

1. Enter a topic or question in the search bar
   - Example: `"causal inference"`, `"attention mechanism"`, `"experimental design"`
2. Toggle **📝 Notes** and/or **📄 Papers** to filter results
3. Adjust **Number of results** (1-25) as needed

### Understanding Results

| Field | Notes | Papers |
|-------|-------|--------|
| **Theme** | Your Heading 2 topic | — |
| **Title** | From Heading 3 | Extracted from PDF |
| **Authors** | From Heading 3 | Extracted from PDF |
| **Year** | From Heading 3 | Extracted from PDF |
| **Summary** | Auto-generated | Auto-generated |

### AI Query Snippets

Toggle **✨ AI snippets** to enable query-focused insights:

- Click **"Generate / refresh"** on any result
- Get a direct answer explaining relevance to your query
- See 3-6 specific bullet points of insights
- Confidence rating (High/Medium/Low)

### Controls

- **🌗** Toggle light/dark mode
- **🐛** Toggle debug mode (shows chunk IDs, distances, metadata) — *only visible if `app.allow_debug: true` in config.yaml*

---

## ☁️ Cloud Deployment (Optional)

Want to access your Pensieve from anywhere? You can deploy the app using **Backblaze B2** for cloud storage and **Streamlit Cloud** for hosting.

This setup allows you to:
- Build and update your ChromaDB locally
- Upload the database to Backblaze B2
- Have Streamlit Cloud download and serve the database on app startup

---
  
### Prerequisites

- **Backblaze B2 account** (free tier available)
- **Streamlit Cloud account** (free)
- A working local Pensieve setup (local mode tested)

---

## 1️⃣ Set up Backblaze B2 (one-time setup)

### Step 1: Create a Backblaze B2 account

Sign up at:  
https://www.backblaze.com/b2/cloud-storage.html

Once logged in, navigate to **B2 Cloud Storage** in the dashboard.

---

### Step 2: Create a private bucket

1. Go to **Buckets → Create a Bucket**
2. Choose a globally unique bucket name, for example:
```
   pensieve-chroma-db-test
```
3. Set:
   - **Files in bucket**: Private  
   - **Default encryption**: Enabled (recommended)  
   - **Object Lock**: Disabled  

> ⚠️ Object Lock should be **disabled** — Pensieve updates and overwrites files during reindexing.

Click **Create a Bucket**.

---

### Step 3: Create a restricted Application Key

Go to **Application Keys → Add a New Application Key** and configure it as follows:

- **Key name**
```
  pensieve-streamlit
```

- **Allow access to bucket**
```
  pensieve-chroma-db-test
```

- **Type of access**
  - ✅ Read Files  
  - ✅ Write Files  
  - ❌ Leave all other permissions unchecked

- **File name prefix**
```
  chroma_db/
```

- **Expiration**
```
  Never
```

Create the key and **copy the credentials immediately**:
- `keyID` → `B2_KEY_ID`
- `applicationKey` → `B2_APP_KEY`

> 🔐 Do **not** use the Master Application Key. Always use a restricted, bucket-scoped key.

---

## 2️⃣ Configure Pensieve for cloud upload (local)

### Add B2 credentials to `.env`

In your project root, update `.env`:
```env
OPENAI_API_KEY=sk-your-openai-key

B2_KEY_ID=your-b2-key-id
B2_APP_KEY=your-b2-application-key
B2_BUCKET_NAME=pensieve-chroma-db-test
B2_PREFIX=chroma_db/
```

### Run the full pipeline (with upload)

This builds the ChromaDB locally and uploads it to Backblaze B2:
```bash
python scripts/update_and_deploy.py
```

You should see logs confirming:
- Local indexing
- Successful upload to B2

---

## 3️⃣ Deploy to Streamlit Cloud

### Step 1: Push your repository to GitHub

Ensure your latest changes (including `requirements.txt`) are pushed.

### Step 2: Create a Streamlit app

Go to https://share.streamlit.io

Connect your GitHub repository

Select:
- **Main file**: `app/streamlit_app.py`
- **Branch**: `main` (or your preferred branch)

### Step 3: Add secrets in Streamlit Cloud

In **App → Settings → Secrets**, add:
```toml
OPENAI_API_KEY = "sk-your-openai-key"

B2_KEY_ID = "your-b2-key-id"
B2_APP_KEY = "your-b2-application-key"
B2_BUCKET_NAME = "pensieve-chroma-db-test"
B2_PREFIX = "chroma_db/"

# Optional: force a fresh download on app start
# FORCE_B2_DOWNLOAD = "true"
```

Restart the app.

On startup, Streamlit Cloud will:
- Download the ChromaDB from Backblaze B2
- Serve the app using the cloud-hosted database

---

## 🧠 Architecture Overview
```
┌─────────────────────────────────────────────────────────────────┐
│                     YOUR LOCAL MACHINE                          │
├─────────────────────────────────────────────────────────────────┤
│  Note Generator form ──► data/inbox/notes/*.docx ──┐            │
│  data/inbox/papers/*.pdf  ─────────────────────────┼──► Index   │
│                                                     │     │      │
│                                                     │     ▼      │
│                                                     │  ChromaDB  │
│                                                     │     │      │
│                                                     │     ▼      │
│                                                     │ LLM Summaries
│                                                     │     │      │
│                                                     │     ▼      │
│                                                     └──► Upload to B2
└─────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────┐
│                     BACKBLAZE B2                                │
│              (Cloud Storage for ChromaDB)                       │
└─────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────┐
│                   STREAMLIT CLOUD                               │
│          Downloads DB from B2 → Serves App                      │
└─────────────────────────────────────────────────────────────────┘
```

## 🛠️ Tech Stack

| Component | Technology |
|-----------|------------|
| **Frontend** | Streamlit |
| **Vector Database** | ChromaDB |
| **Embeddings** | OpenAI `text-embedding-3-small` |
| **Summarization** | OpenAI `gpt-4.1-mini` |
| **Note Generator** | Python stdlib HTTP server + `python-docx` |
| **Cloud Storage** | Backblaze B2 (optional) |
| **Hosting** | Streamlit Cloud (optional) |

---

## 📋 Requirements

- **Python 3.10+**
- **OpenAI API key** ([Get one here](https://platform.openai.com/api-keys))
- **~$0.01-0.05 per paper** for embeddings and summaries (varies by length)

---

## 🗂️ Project Structure
```
pensieve-project-template/
├── app/
│   └── streamlit_app.py          # Main Streamlit application
├── src/
│   ├── index_notes.py            # Notes indexing logic
│   ├── index_papers.py           # Papers indexing logic
│   ├── summarize_notes.py        # Notes summarization
│   ├── summarize_papers.py       # Papers summarization
│   ├── chunking.py               # Text chunking utilities
│   ├── registry.py               # File tracking
│   └── orphan_cleanup.py         # Database cleanup
├── scripts/
│   ├── update_and_deploy.py      # Main pipeline script
│   ├── note_form.py              # Optional: local form to generate note docs
│   └── NOTE_GENERATOR.md         # Note Generator guide
├── data/
│   ├── inbox/
│   │   ├── notes/                # Your .docx notes go here
│   │   └── papers/               # Your .pdf papers go here
│   ├── processed/                # Cache files (auto-generated)
│   ├── _form_entries/            # Note Generator JSON source of truth (auto-generated)
│   └── _local/                   # Local ChromaDB (auto-generated)
├── assets/
│   └── pensieve.jpg              # App logo
├── Note Generator.bat            # Optional: double-click launcher for the note form
├── taxonomy.csv                  # Define your buckets and subtopics here
├── config.yaml                   # Configuration
├── requirements.txt              # Python dependencies
├── .env.example                  # Environment template
└── README.md                     # You are here!
```

---

## 💡 Tips

- **Use the Note Generator**: Easiest way to keep formatting consistent — it produces correctly-structured docs for you
- **Consistent formatting**: Use Heading 2/3 consistently in your notes
- **Paper titles in H3**: Format as `Title (Authors, Year)` for best metadata extraction
- **Folder organization**: Group related notes/papers into folders—they appear in search results
- **Regular updates**: Run the pipeline after adding new content
- **Start with examples**: Check `data/inbox/notes/Example Notes/` for a working template

---

## 🤝 Contributing

Contributions are welcome! Feel free to:

- 🐛 Report bugs
- 💡 Suggest features
- 🔧 Submit pull requests

---

## 📄 License

This project is licensed under the MIT License—see the [LICENSE](LICENSE) file for details.

---

## 🙏 Acknowledgments

- Inspired by the Pensieve from Harry Potter
- Built with [Streamlit](https://streamlit.io), [ChromaDB](https://www.trychroma.com/), and [OpenAI](https://openai.com)

---