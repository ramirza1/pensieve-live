"""
Pensieve Note Form
==================
A tiny local web app to add research-paper notes without hand-formatting Word docs.

WHAT IT DOES
------------
1. Opens a clean form in your browser.
2. You pick Bucket -> Subtopic (dependent dropdowns) -> Semester, then enter paper
   metadata and write notes in sections (Abstract, Background, Methods, Results, etc.).
3. On submit it:
     - appends the entry to a per-(subtopic, semester) JSON file (the SOURCE OF TRUTH), and
     - regenerates that subtopic/semester .docx in your EXACT format, written to
       data/inbox/notes/<BUCKET>/<SUBTOPIC>/<SEMESTER>.docx

DOC LAYOUT
----------
    data/inbox/notes/
      01_Platform_Design_and_Levers/
        Algorithmic Feed and Ranking Logic/
          semester_2.docx        <- generated
        Design Features and UI-UX/
          semester_2.docx
      ...

HOW TO RUN
----------
    python scripts/note_form.py    (or double-click "Note Generator_run as admin.bat" in repo root)

Then your browser opens at http://127.0.0.1:8765
Leave the window open while you use it; press Ctrl+C to stop.

CONFIG
------
PENSIEVE_ROOT auto-detects by walking up from this file looking for data/inbox/notes.
Override below if needed. Your existing docs are NEVER touched — only generated docs are written.
"""

from __future__ import annotations

import json
import re
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from docx import Document
from docx.oxml.ns import qn
from docx.oxml import OxmlElement


# ============ CONFIG ============
def _detect_root() -> Path:
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (parent / "data" / "inbox" / "notes").exists():
            return parent
    return Path(
        r"C:\Users\rmirza\Documents\OneDrive\Documents"
        r"\Work, Research, Articles and Blog Posts\PhD\Pensieve"
    )


PENSIEVE_ROOT = _detect_root()
NOTES_DIR = PENSIEVE_ROOT / "data" / "inbox" / "notes"
DATA_DIR = PENSIEVE_ROOT / "data" / "_form_entries"  # JSON source of truth
PORT = 8765

# Full taxonomy: bucket folder name -> (display title, [subtopics]).
# Subtopic strings are used BOTH as the on-disk folder name and the Heading 2 text.
def _load_taxonomy(csv_path: Path) -> dict[str, dict]:
    """
    Load bucket/subtopic taxonomy from taxonomy.csv in the project root.
    Format: bucket_folder, bucket_title, subtopic  (one row per subtopic).
    Edit taxonomy.csv to define your own buckets and subtopics.
    Subtopics are also free-text in the form, so this list is just convenient presets.
    """
    import csv
    if not csv_path.exists():
        raise FileNotFoundError(
            f"taxonomy.csv not found at {csv_path}\n"
            "Create it in the project root with columns: bucket_folder, bucket_title, subtopic\n"
            "See the example file included with the project."
        )
    taxonomy: dict[str, dict] = {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            bucket = row["bucket_folder"].strip()
            if not bucket:
                continue
            if bucket not in taxonomy:
                taxonomy[bucket] = {"title": row["bucket_title"].strip(), "subtopics": []}
            subtopic = row.get("subtopic", "").strip()
            if subtopic and subtopic not in taxonomy[bucket]["subtopics"]:
                taxonomy[bucket]["subtopics"].append(subtopic)
    if not taxonomy:
        raise ValueError("taxonomy.csv exists but contains no valid rows.")
    return taxonomy


TAXONOMY = _load_taxonomy(PENSIEVE_ROOT / "taxonomy.csv")


DEFAULT_SECTIONS = ["Abstract", "Background", "Research Questions", "Methods", "Results", "Discussion"]

# Semester = term + year. Filename is ordered year_term, e.g. 2026_fall.docx
TERMS = ["Fall", "Spring", "Summer"]
YEAR_MIN = 2025
YEAR_MAX = 2050
# ================================


# Windows-illegal filename chars: \ / : * ? " < > |  -> replace with "-" for folder/file names.
_ILLEGAL = re.compile(r'[\\/:*?"<>|]')


def safe_name(name: str) -> str:
    cleaned = _ILLEGAL.sub("-", name).strip().rstrip(".")
    return cleaned or "untitled"


def semester_slug(sem: str) -> str:
    """
    Accepts a semester string and returns a filename-safe slug.
    Preferred input is 'Term Year' (e.g. 'Fall 2026') -> '2026_fall'.
    Falls back gracefully for any other free text.
    """
    s = sem.strip()
    if not s:
        return "semester"
    parts = s.split()
    # If it looks like 'Term Year' or 'Year Term', normalise to year_term.
    term = next((p for p in parts if p.capitalize() in TERMS), "")
    year = next((p for p in parts if re.fullmatch(r"\d{4}", p)), "")
    if term and year:
        return f"{year}_{term.lower()}"
    # generic fallback
    s = s.lower()
    s = _ILLEGAL.sub("-", s)
    s = re.sub(r"\s+", "_", s)
    return s or "semester"


def entry_key(bucket: str, subtopic: str, semester: str) -> str:
    return f"{bucket}__{safe_name(subtopic)}__{semester_slug(semester)}"


def json_path(bucket: str, subtopic: str, semester: str) -> Path:
    return DATA_DIR / f"{entry_key(bucket, subtopic, semester)}.json"


def doc_path(bucket: str, subtopic: str, semester: str) -> Path:
    return NOTES_DIR / bucket / safe_name(subtopic) / f"{semester_slug(semester)}.docx"


def load_entries(bucket: str, subtopic: str, semester: str) -> list[dict]:
    p = json_path(bucket, subtopic, semester)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return []


def save_entries(bucket: str, subtopic: str, semester: str, entries: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    json_path(bucket, subtopic, semester).write_text(
        json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ---------- DOCX generation ----------

def _add_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph(style="List Paragraph")
    p.add_run(text)
    pPr = p._p.get_or_add_pPr()
    numPr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl"); ilvl.set(qn("w:val"), "0")
    numId = OxmlElement("w:numId"); numId.set(qn("w:val"), "1")
    numPr.append(ilvl); numPr.append(numId)
    pPr.append(numPr)


def _add_bold_line(doc: Document, text: str) -> None:
    p = doc.add_paragraph(style="Normal")
    p.add_run(text).bold = True


def build_docx(bucket: str, subtopic: str, semester: str, entries: list[dict]) -> Path:
    doc = Document()
    doc.add_paragraph(subtopic, style="Heading 2")

    for e in entries:
        title = e.get("title", "").strip()
        author_short = e.get("author_short", "").strip()
        year = str(e.get("year", "")).strip()
        if author_short and year:
            heading = f"{title} ({author_short}, {year})"
        elif year:
            heading = f"{title} ({year})"
        else:
            heading = title
        doc.add_paragraph(heading, style="Heading 3")

        url = e.get("url", "").strip()
        if url:
            doc.add_paragraph(url, style="Normal")
        doi = e.get("doi", "").strip()
        if doi:
            doc.add_paragraph(doi if doi.lower().startswith("doi") else f"DOI: {doi}", style="Normal")

        authors = e.get("authors_full", "").strip()
        if authors:
            p = doc.add_paragraph(style="Normal")
            p.add_run("Authors:").bold = True
            p.add_run(" " + authors)

        for section in e.get("sections", []):
            name = section.get("name", "").strip()
            points = [pt for pt in section.get("points", []) if pt.strip()]
            if not name and not points:
                continue
            if name:
                _add_bold_line(doc, name)
            for pt in points:
                _add_bullet(doc, pt.strip())
            doc.add_paragraph("", style="Normal")

    out = doc_path(bucket, subtopic, semester)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out


# ---------- Validation ----------

def validate(data: dict) -> tuple[bool, str]:
    bucket = data.get("bucket", "")
    subtopic = (data.get("subtopic", "") or "").strip()
    semester = (data.get("semester", "") or "").strip()
    title = data.get("title", "").strip()
    year = str(data.get("year", "")).strip()

    if bucket not in TAXONOMY:
        return False, "Pick a valid bucket."
    # Subtopic may be a known one OR a new free-text subtopic — just require something.
    if not subtopic:
        return False, "Pick or enter a subtopic."
    if not semester:
        return False, "Pick a term and year for the semester."
    if not title:
        return False, "Paper title is required."
    if not year:
        return False, "Year is required."
    if not re.fullmatch(r"(19|20)\d{2}", year):
        return False, "Year must be a 4-digit year (e.g. 2024)."
    url = data.get("url", "").strip()
    if url and not re.match(r"^https?://", url, re.I):
        return False, "URL must start with http:// or https://"
    has_point = any(
        pt.strip()
        for sec in data.get("sections", [])
        for pt in sec.get("points", [])
    )
    if not has_point:
        return False, "Add at least one note point."
    return True, ""


# ---------- HTML ----------

def render_form() -> str:
    bucket_opts = "".join(
        f'<option value="{b}">{b[:2]} &middot; {meta["title"]}</option>'
        for b, meta in TAXONOMY.items()
    )
    taxonomy_js = json.dumps({b: meta["subtopics"] for b, meta in TAXONOMY.items()})
    default_sections_js = json.dumps(DEFAULT_SECTIONS)
    term_opts = "".join(f'<option value="{t}">{t}</option>' for t in TERMS)
    year_opts = "".join(
        f'<option value="{y}">{y}</option>' for y in range(YEAR_MIN, YEAR_MAX + 1)
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pensieve &middot; Add Note</title>
<style>
  :root {{
    --bg:#0f1115; --panel:#181b22; --panel-2:#1f232c; --line:#2a2f3a;
    --text:#e6e8ec; --muted:#9aa3b2; --accent:#7c9cff; --accent-2:#5cd6a8;
    --danger:#ff6b6b; --radius:12px;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:linear-gradient(160deg,#0f1115,#12151c 60%,#0f1115);
    color:var(--text); font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
    min-height:100vh; padding:32px 16px 90px; }}
  .wrap {{ max-width:760px; margin:0 auto; }}
  header h1 {{ font-size:22px; margin:0 0 4px; letter-spacing:.2px; }}
  header p {{ color:var(--muted); margin:0 0 24px; font-size:13.5px; }}
  .brain {{ font-size:24px; margin-right:6px; }}
  .card {{ background:var(--panel); border:1px solid var(--line); border-radius:var(--radius);
    padding:22px; margin-bottom:18px; }}
  label {{ display:block; font-size:12.5px; color:var(--muted); margin:0 0 6px;
    text-transform:uppercase; letter-spacing:.6px; font-weight:600; }}
  .field {{ margin-bottom:16px; }} .field:last-child {{ margin-bottom:0; }}
  input, select, textarea {{ width:100%; background:var(--panel-2); border:1px solid var(--line);
    color:var(--text); border-radius:9px; padding:11px 12px; font:inherit; outline:none;
    transition:border-color .15s, box-shadow .15s; }}
  input:focus, select:focus, textarea:focus {{ border-color:var(--accent);
    box-shadow:0 0 0 3px rgba(124,156,255,.15); }}
  input.invalid, select.invalid {{ border-color:var(--danger); box-shadow:0 0 0 3px rgba(255,107,107,.12); }}
  textarea {{ resize:vertical; min-height:92px; }}
  .row {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; }}
  .row-3 {{ display:grid; grid-template-columns:1.4fr .8fr; gap:14px; }}
  .hint {{ font-size:12px; color:var(--muted); margin-top:5px; }}
  .hint code {{ background:var(--panel-2); padding:1px 6px; border-radius:4px; }}
  .req::after {{ content:" *"; color:var(--accent); }}
  .section {{ border:1px dashed var(--line); border-radius:10px; padding:14px; margin-bottom:14px;
    background:rgba(255,255,255,.015); }}
  .section-head {{ display:flex; gap:10px; align-items:center; margin-bottom:10px; }}
  .section-head input {{ font-weight:600; }}
  .btn {{ background:var(--accent); color:#0c0f17; border:none; border-radius:9px; padding:11px 18px;
    font:inherit; font-weight:700; cursor:pointer; transition:transform .05s, filter .15s; }}
  .btn:hover {{ filter:brightness(1.08); }} .btn:active {{ transform:translateY(1px); }}
  .btn.secondary {{ background:var(--panel-2); color:var(--text); border:1px solid var(--line); font-weight:600; }}
  .btn.ghost {{ background:transparent; color:var(--accent); border:1px dashed var(--line); font-weight:600; }}
  .btn.tiny {{ padding:6px 10px; font-size:12.5px; border-radius:7px; }}
  .btn.danger {{ background:transparent; color:var(--danger); border:1px solid rgba(255,107,107,.3); }}
  .actions {{ display:flex; gap:12px; align-items:center; margin-top:8px; flex-wrap:wrap; }}
  .points .point-row {{ display:flex; gap:8px; margin-bottom:8px; align-items:flex-start; }}
  .points textarea {{ min-height:44px; }}
  .toast {{ position:fixed; left:50%; bottom:28px; transform:translateX(-50%) translateY(20px);
    background:var(--accent-2); color:#06231a; padding:13px 20px; border-radius:10px; font-weight:700;
    opacity:0; pointer-events:none; transition:all .3s; box-shadow:0 8px 30px rgba(0,0,0,.4); max-width:90%; }}
  .toast.show {{ opacity:1; transform:translateX(-50%) translateY(0); }}
  .toast.err {{ background:var(--danger); color:#2a0606; }}
  .meta {{ font-size:12px; color:var(--muted); }}
  .pathline {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:11.5px;
    color:var(--muted); word-break:break-all; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1><span class="brain">&#129504;</span>Pensieve &middot; Add a Note</h1>
    <p>Bucket &rarr; subtopic &rarr; semester, then the paper. A correctly-formatted doc lands in the right folder.</p>
  </header>

  <div class="card">
    <div class="row">
      <div class="field">
        <label class="req">Bucket</label>
        <select id="bucket">{bucket_opts}</select>
      </div>
      <div class="field">
        <label class="req">Subtopic</label>
        <select id="subtopic"></select>
        <input id="subtopic_new" placeholder="New subtopic name" style="display:none; margin-top:8px;">
        <div class="hint">Pick one, or choose &ldquo;+ Add new subtopic&hellip;&rdquo; to type your own.</div>
      </div>
    </div>
    <div class="field">
      <label class="req">Semester</label>
      <div class="row">
        <select id="term">{term_opts}</select>
        <select id="year_sem">{year_opts}</select>
      </div>
      <div class="hint">Becomes the filename, e.g. <code>2026_fall.docx</code>. Reuse a term+year to add to that doc.</div>
    </div>
  </div>

  <div class="card">
    <div class="field">
      <label class="req">Paper title</label>
      <input id="title" placeholder="e.g. Neutral bots probe political bias on social media">
    </div>
    <div class="row-3">
      <div class="field">
        <label>Short author (for heading)</label>
        <input id="author_short" placeholder="e.g. Chen et al.">
      </div>
      <div class="field">
        <label class="req">Year</label>
        <input id="year" placeholder="2021" inputmode="numeric" maxlength="4">
      </div>
    </div>
    <div class="field">
      <label>Full authors (semicolon-separated)</label>
      <input id="authors_full" placeholder="Wen Chen; Diogo Pacheco; Kai-Cheng Yang; Filippo Menczer">
    </div>
    <div class="row">
      <div class="field">
        <label>URL (optional)</label>
        <input id="url" placeholder="https://...">
      </div>
      <div class="field">
        <label>DOI (optional)</label>
        <input id="doi" placeholder="10.1126/science.abp9364">
      </div>
    </div>
  </div>

  <div class="card">
    <label class="req">Notes &mdash; by section</label>
    <div class="hint" style="margin-bottom:14px;">Each section is a bold header; each point a bullet. At least one point required.</div>
    <div id="sections"></div>
    <button class="btn ghost" type="button" onclick="addSection('')">+ Add section</button>
  </div>

  <div class="actions">
    <button class="btn" type="button" onclick="submitNote()">Save note &amp; regenerate doc</button>
    <button class="btn secondary" type="button" onclick="resetPaper()">Clear paper fields</button>
    <span id="count" class="meta"></span>
  </div>
  <p class="pathline" id="targetpath"></p>
</div>

<div class="toast" id="toast"></div>

<script>
const TAXONOMY = {taxonomy_js};
const DEFAULT_SECTIONS = {default_sections_js};

function el(tag, props={{}}, ...kids) {{
  const n = document.createElement(tag);
  Object.entries(props).forEach(([k,v]) => {{
    if (k==='class') n.className=v; else if (k==='html') n.innerHTML=v; else n.setAttribute(k,v);
  }});
  kids.forEach(k => n.append(k));
  return n;
}}

function populateSubtopics() {{
  const bucket = document.getElementById('bucket').value;
  const sel = document.getElementById('subtopic');
  const known = (TAXONOMY[bucket]||[]).map(s =>
    '<option value="'+s.replace(/"/g,'&quot;')+'">'+s+'</option>').join('');
  sel.innerHTML = known + '<option value="__new__">+ Add new subtopic&hellip;</option>';
  toggleNewSubtopic();
}}

function toggleNewSubtopic() {{
  const sel = document.getElementById('subtopic');
  const box = document.getElementById('subtopic_new');
  const isNew = sel.value === '__new__';
  box.style.display = isNew ? 'block' : 'none';
  if (isNew) box.focus();
}}

function currentSubtopic() {{
  const sel = document.getElementById('subtopic');
  if (sel.value === '__new__') return document.getElementById('subtopic_new').value.trim();
  return sel.value;
}}

function currentSemester() {{
  const term = document.getElementById('term').value;
  const year = document.getElementById('year_sem').value;
  return (term && year) ? (term + ' ' + year) : '';
}}

function addSection(name, points=['']) {{
  const wrap = document.getElementById('sections');
  const sec = el('div', {{class:'section'}});
  const head = el('div', {{class:'section-head'}});
  const nameInput = el('input', {{placeholder:'Section name (e.g. Methods)', value:name||''}});
  nameInput.classList.add('sec-name');
  const del = el('button', {{class:'btn tiny danger', type:'button'}}); del.textContent='Remove section';
  del.onclick = () => sec.remove();
  head.append(nameInput, del);
  const ptsWrap = el('div', {{class:'points'}});
  sec.append(head, ptsWrap);
  const addPtBtn = el('button', {{class:'btn tiny ghost', type:'button'}}); addPtBtn.textContent='+ point';
  addPtBtn.onclick = () => addPoint(ptsWrap, '');
  sec.append(addPtBtn);
  wrap.append(sec);
  points.forEach(p => addPoint(ptsWrap, p));
}}

function addPoint(ptsWrap, text) {{
  const row = el('div', {{class:'point-row'}});
  const ta = el('textarea', {{placeholder:'One point / note...'}});
  ta.value = text || '';
  const rm = el('button', {{class:'btn tiny danger', type:'button'}}); rm.innerHTML='&times;';
  rm.onclick = () => row.remove();
  row.append(ta, rm);
  ptsWrap.append(row);
}}

function collect() {{
  const sections = [];
  document.querySelectorAll('#sections .section').forEach(sec => {{
    const name = sec.querySelector('.sec-name').value.trim();
    const points = [...sec.querySelectorAll('textarea')].map(t=>t.value.trim()).filter(Boolean);
    if (name || points.length) sections.push({{name, points}});
  }});
  return {{
    bucket: document.getElementById('bucket').value,
    subtopic: currentSubtopic(),
    semester: currentSemester(),
    title: document.getElementById('title').value.trim(),
    author_short: document.getElementById('author_short').value.trim(),
    year: document.getElementById('year').value.trim(),
    authors_full: document.getElementById('authors_full').value.trim(),
    url: document.getElementById('url').value.trim(),
    doi: document.getElementById('doi').value.trim(),
    sections
  }};
}}

function mark(id, ok) {{
  const e = document.getElementById(id);
  if (e) e.classList.toggle('invalid', !ok);
}}

function clientValidate(d) {{
  let firstErr = '';
  ['subtopic','subtopic_new','term','year_sem','title','year','url'].forEach(id => mark(id,true));
  if (!d.subtopic) {{
    mark('subtopic',false); mark('subtopic_new',false);
    firstErr = firstErr||'Pick or enter a subtopic.';
  }}
  if (!d.semester) {{ mark('term',false); mark('year_sem',false); firstErr = firstErr||'Pick a term and year.'; }}
  if (!d.title) {{ mark('title',false); firstErr = firstErr||'Paper title is required.'; }}
  if (!/^(19|20)\\d{{2}}$/.test(d.year)) {{ mark('year',false); firstErr = firstErr||'Year must be a 4-digit year.'; }}
  if (d.url && !/^https?:\\/\\//i.test(d.url)) {{ mark('url',false); firstErr = firstErr||'URL must start with http(s)://'; }}
  const hasPoint = d.sections.some(s => s.points.length);
  if (!hasPoint) firstErr = firstErr||'Add at least one note point.';
  return firstErr;
}}

function toast(msg, isErr) {{
  const t = document.getElementById('toast');
  t.innerHTML = msg; t.className = 'toast show' + (isErr?' err':'');
  setTimeout(() => t.className='toast', 3400);
}}

async function submitNote() {{
  const data = collect();
  const err = clientValidate(data);
  if (err) {{ toast(err, true); return; }}
  const res = await fetch('/save', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(data)}});
  const out = await res.json();
  if (out.ok) {{
    toast('Saved &middot; doc regenerated (' + out.count + ' papers in this doc)');
    document.getElementById('count').textContent = out.count + ' papers in this subtopic/semester.';
    document.getElementById('targetpath').textContent = 'Wrote: ' + out.doc_path;
    resetPaper();
    refreshContext();
  }} else {{
    toast(out.error || 'Something went wrong', true);
  }}
}}

function resetPaper() {{
  ['title','author_short','year','authors_full','url','doi'].forEach(id => {{
    const e=document.getElementById(id); e.value=''; e.classList.remove('invalid');
  }});
  document.getElementById('sections').innerHTML='';
  DEFAULT_SECTIONS.forEach(s => addSection(s));
}}

async function refreshContext() {{
  const d = {{bucket:document.getElementById('bucket').value,
             subtopic:currentSubtopic(),
             semester:currentSemester()}};
  const qs = new URLSearchParams(d).toString();
  const res = await fetch('/context?' + qs);
  const out = await res.json();
  document.getElementById('count').textContent =
    (out.count!=null ? out.count + ' papers in this subtopic/semester.' : '');
}}

document.getElementById('subtopic').addEventListener('change', () => {{ toggleNewSubtopic(); refreshContext(); }});
document.getElementById('subtopic_new').addEventListener('input', refreshContext);
document.getElementById('term').addEventListener('change', refreshContext);
document.getElementById('year_sem').addEventListener('change', refreshContext);
document.getElementById('bucket').addEventListener('change', () => {{ populateSubtopics(); refreshContext(); }});

populateSubtopics();
resetPaper();
refreshContext();
</script>
</body>
</html>"""


# ---------- server ----------

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send(200, render_form().encode("utf-8"))
        elif parsed.path == "/context":
            qs = parse_qs(parsed.query)
            bucket = (qs.get("bucket") or [""])[0]
            subtopic = (qs.get("subtopic") or [""])[0]
            semester = (qs.get("semester") or [""])[0]
            count = None
            if bucket and subtopic and semester:
                count = len(load_entries(bucket, subtopic, semester))
            self._send(200, json.dumps({"count": count}).encode(), "application/json")
        else:
            self._send(404, b"Not found")

    def do_POST(self):  # noqa: N802
        if urlparse(self.path).path != "/save":
            self._send(404, b"Not found")
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            ok, msg = validate(data)
            if not ok:
                self._send(200, json.dumps({"ok": False, "error": msg}).encode(), "application/json")
                return
            bucket, subtopic, semester = data["bucket"], data["subtopic"], data["semester"]
            data["_saved_at"] = datetime.now().isoformat(timespec="seconds")
            entries = load_entries(bucket, subtopic, semester)
            entries.append(data)
            save_entries(bucket, subtopic, semester, entries)
            out = build_docx(bucket, subtopic, semester, entries)
            self._send(200, json.dumps(
                {"ok": True, "count": len(entries), "doc_path": str(out)}
            ).encode(), "application/json")
        except Exception as e:  # noqa: BLE001
            self._send(200, json.dumps({"ok": False, "error": str(e)}).encode(), "application/json")

    def log_message(self, *args):
        pass


def main():
    print("=" * 60)
    print("  Pensieve Note Form")
    print("=" * 60)
    print(f"  Repo root : {PENSIEVE_ROOT}")
    print(f"  Notes dir : {NOTES_DIR}")
    print(f"  Entries   : {DATA_DIR}  (JSON source of truth)")
    if not NOTES_DIR.exists():
        print("  WARNING: notes dir not found. Edit PENSIEVE_ROOT in this file.")
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  Open: {url}")
    print("  Leave this window open. Press Ctrl+C to stop.\n")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")
        server.shutdown()


if __name__ == "__main__":
    main()
