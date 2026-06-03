# 📝 Note Generator

A small local web form for adding research-paper notes to Pensieve without hand-formatting Word docs.

It produces `.docx` files in exactly the Heading 2 / Heading 3 structure the indexer expects, so notes
you enter through the form are searchable just like hand-written ones.

---

## Quick start

```bash
python scripts/note_form.py
```

…or double-click **`Note Generator.bat`** in the project root. Your browser opens at
`http://127.0.0.1:8765`. Leave the terminal window open while using it; press **Ctrl+C** (or close it)
to stop.

> **Dependency:** `python-docx` (already in `requirements.txt`). If you see
> `ModuleNotFoundError: No module named 'docx'`, run `pip install python-docx` — note the package is
> `python-docx`, imported as `docx`. Don't install the unrelated `docx` package.

---

## What the form captures

| Field | Notes |
|-------|-------|
| **Bucket** | Top-level folder. Presets come from `taxonomy.csv` in the project root. |
| **Subtopic** | Pick a preset, or choose “+ Add new subtopic…” to type a new one (becomes a folder + the Heading 2). |
| **Semester** | Term (Fall / Spring / Summer) + Year. Combined into the filename as `<year>_<term>`. |
| **Paper title** | Required. |
| **Short author** | Optional, used in the Heading 3, e.g. `Chen et al.` |
| **Year** | Required, 4 digits. |
| **Full authors** | Optional, semicolon-separated, written on an `Authors:` line. |
| **URL / DOI** | Optional. URL must start with `http(s)://`. |
| **Notes** | One or more sections (bold header) each with one or more bullet points. At least one point required. |

Validation blocks saving until the required fields are present and well-formed; offending fields are
outlined.

---

## What it writes

On **Save**, the form does two things:

1. **Source of truth** — appends the entry to a JSON file at:
   ```
   data/_form_entries/<bucket>__<subtopic>__<year>_<term>.json
   ```
2. **Generated doc** — (re)builds that subtopic/semester Word doc from the JSON, at:
   ```
   data/inbox/notes/<BUCKET>/<SUBTOPIC>/<YEAR>_<TERM>.docx
   ```

Example: bucket `01_Example_Bucket`, subtopic `Example Subtopic A`, Fall 2026 →
```
data/inbox/notes/01_Example_Bucket/Example Subtopic A/2026_fall.docx
```

The doc structure matches the indexer’s expectations:

```
## Example Subtopic A                       ← Heading 2 (subtopic / theme)

### Paper title (Chen et al., 2021)         ← Heading 3 (Title (Authors, Year))
https://example.com/paper
DOI: 10.xxxx/xxxxx
**Authors:** Wen Chen; Diogo Pacheco
**Abstract**
- a note point
- another point
```

---

## How it fits the pipeline

The indexer (`src/index_notes.py`) scans `data/inbox/notes/` **recursively** and reads the theme/paper
from the **headings inside each doc**, not from the folder path. So:

- Form-generated docs and hand-written docs are indexed identically.
- You can use both methods side by side.
- Each doc is tracked by its own path, so methods never collide.

After adding notes, run the usual pipeline:

```bash
python scripts/update_and_deploy.py --skip-upload   # local
# or, with cloud upload configured:
python scripts/update_and_deploy.py
```

---

## Customising the taxonomy

Edit **`taxonomy.csv`** in the project root — no Python needed. Each row defines one subtopic;
repeat the bucket columns for each subtopic it contains:

```csv
bucket_folder,bucket_title,subtopic
01_My_Research_Area,My Research Area,Subtopic A
01_My_Research_Area,My Research Area,Subtopic B
02_Another_Area,Another Area,Subtopic C
02_Another_Area,Another Area,Subtopic D
```

| Column | Description |
|--------|-------------|
| `bucket_folder` | On-disk folder name (e.g. `01_Platform_Design`) |
| `bucket_title` | Display name shown in the form dropdown |
| `subtopic` | Preset subtopic name — also the subfolder name and Heading 2 text |

The CSV is loaded fresh each time the form server starts. Subtopics are also free-text in the form
(via "+ Add new subtopic…"), so the CSV is just for convenient presets — you don't need to restart
the server to use a new subtopic, but do add it to the CSV if you want it to appear as a dropdown
option next time.

Other tunables near the top of `scripts/note_form.py`: `TERMS`, `YEAR_MIN`, `YEAR_MAX`,
`DEFAULT_SECTIONS`, and `PORT`.

---

## Notes & design choices

- **The JSON is the source of truth.** To fix a typo, edit the relevant file in `data/_form_entries/`
  and re-save through the form; the doc regenerates from it. The docs are disposable outputs.
- **Filename safety.** Characters Windows forbids in paths (e.g. `/` in a subtopic) are replaced with `-`
  in the folder name, while the Heading 2 inside the doc keeps the original text.
- **Repo root detection.** The script walks up from its own location looking for `data/inbox/notes`. If
  that fails, set `PENSIEVE_ROOT` near the top of `note_form.py` to an absolute path.

---

## Optional: quick-launch on Windows

- **Taskbar/Start:** right-click `Note Generator.bat` → *Create shortcut*, then pin the shortcut to the
  taskbar or Start.
- **Windows search:** drop a shortcut into
  `%AppData%\Microsoft\Windows\Start Menu\Programs` and rename it (e.g. “Pensieve Note Form”) so it
  appears when you press the Windows key and type.
- **Browser bookmark:** bookmark `http://127.0.0.1:8765`, but remember the server must be running first
  (via the script or `.bat`).