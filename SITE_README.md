# 🌐 Pensieve search site

A static search page for your vault, hosted free on GitHub Pages. There's no server to
fall asleep and no database to download: the page loads the index once and searches it
in the browser.

```
vault repo ──push──▶ GitHub Action ──builds──▶ gh-pages branch ──▶ GitHub Pages
 (notes)             (build_site.py)            (index + page)       your URL
                                                                       │
                                     Cloudflare Worker relay ◀─────────┘
                                     (your OpenAI key; meaning search + AI insights,
                                      with a daily spending cap)
```

- **Keyword search** (BM25) works with no setup at all.
- **Meaning search** finds "motivated reasoning" notes even when they say "confirmation bias".
  It uses OpenAI embeddings (`text-embedding-3-small`, 512 dims): passages are embedded at build
  time, and each search query through the relay. Cost is a fraction of a cent per rebuild and
  per day of searching.
- **AI insights** ("what does this paper say about my query?") use the relay too, with a daily
  dollar cap. Insights are cached for 30 days, so repeat requests are free.
- If the relay is missing, down or over budget, the site quietly falls back to keyword search.

What's published: each note's properties, `## Summary` and `## Notes`. Add `publish: false` to a
note's properties to leave it out. Full paper text is never published.

---

## Try it locally

```bash
python scripts/build_site.py --out _site --embed none     # keyword-only, no API key needed
python -m http.server 8000 --directory _site              # open http://localhost:8000
```

With `OPENAI_API_KEY` set, `--embed openai` (the default when the key exists) adds meaning search.
Searching then also needs `site.relay_url`.

## Site settings (`config.local.yaml`)

```yaml
site:
  title: "Pensieve"
  tagline: "A memory basin for **papers** and **notes**."
  description: "A searchable archive of the papers I've read and my notes on them."
  github_url: "https://github.com/you/pensieve"
  home_url: "https://your-site.example"
  footer: "Made by Your Name"
  relay_url: "https://pensieve-relay.your-account.workers.dev"
  cname: "pensieve.your-site.example"      # optional custom domain
```

The picture is `assets/pensieve.jpg`.

---

## Publishing setup (once)

You need three repos, or two if one repo holds both your code and your site:
- **vault repo** (can be private): your notes
- **code repo**: your copy of Pensieve, with your `config.local.yaml`
- **site repo** (public): its `gh-pages` branch is what GitHub Pages serves

### 1. The relay (Cloudflare Worker, free plan)

1. Create a free account at dash.cloudflare.com.
2. Go to **Storage & Databases → KV → Create** and name the namespace `pensieve`.
3. Go to **Compute (Workers) → Create → Start with Hello World**, name it `pensieve-relay` and deploy.
   Then **Edit code**, replace everything with `relay/worker.js` from this repo, and click **Deploy**.
4. In the Worker's **Settings → Bindings → Add → KV namespace**, bind variable name `PENSIEVE_KV`
   to the `pensieve` namespace.
5. In the Worker's **Settings → Variables and Secrets**, add:
   - `OPENAI_API_KEY`: type **Secret**, your OpenAI key
   - `ALLOWED_ORIGINS`: your site's origins, comma-separated, e.g.
     `https://pensieve.your-site.example,https://you.github.io`
   - `DAILY_BUDGET_USD`: e.g. `1`
6. Copy the Worker's URL (`https://pensieve-relay.<account>.workers.dev`) into `site.relay_url`.
   Check it with `<url>/health`.

**Hard spending stop:** create a separate OpenAI project for the site (platform.openai.com),
make the key there, and set a monthly budget under *Limits*. The relay's daily cap is a soft guard;
the project budget is the hard one.

### 2. Tokens and secrets (GitHub)

1. Create a **fine-grained personal access token**: GitHub → Settings → Developer settings →
   Fine-grained tokens → Generate. Give it repository access to **only the site repo**, with
   permission **Contents: Read and write**.
2. In the **vault repo**, go to Settings → Secrets and variables → Actions and add:
   - Secrets: `SITE_DEPLOY_TOKEN` (the token above) and `OPENAI_API_KEY`
   - Variables: `PENSIEVE_CODE_REPO` (e.g. `you/pensieve`), `PENSIEVE_CODE_REF` (branch, e.g. `main`),
     and `PENSIEVE_SITE_REPO` (omit it if it's the same as the code repo)

### 3. The workflow

Copy `deploy/publish-site.yml` into the vault repo as `.github/workflows/publish-site.yml`, then
commit and push. The first run creates the `gh-pages` branch. Re-run it any time from the vault
repo's **Actions** tab (*Publish Pensieve site → Run workflow*).

### 4. GitHub Pages

1. In the site repo, go to **Settings → Pages**, set Source to **Deploy from a branch**, and choose
   `gh-pages` and `/ (root)`.
2. For a custom domain, add a DNS **CNAME** record pointing your subdomain (e.g. `pensieve`) at
   `<you>.github.io`, set `site.cname`, and tick **Enforce HTTPS** once the certificate is ready.

From then on, every push to the vault, including each note-form save with auto-push on, republishes
the site within a minute or two.
