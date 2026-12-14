# FontLens

Font identification site built from `Font_Detection_SaaS_PRD.md`. **Everything is free**: there are no plans or payments, only fair-use limits that stop abuse (30 detections a day without an account, 500 with one, 1,000 API calls a day). It has three parts:

- **Website** (`index.html`, `css/`, `js/`): hash-routed static pages with no build step. Besides identification, it has:
  - the font creator (`#/create`): make an installable font in the style of a sample, or from scratch;
  - free font tools (`#/tools`): a font generator for copy-paste styled text, a font pairing generator, a font browser and a type scale generator.
- **Backend** (`backend/`): a FastAPI app that serves the website and runs detection, the font creator, accounts, the public API, teams, batch jobs, the website inspector and the admin console.
- **Browser extension** (`extension/`): Chrome and Edge (Manifest V3). See "Browser extension" below.

The website also works on its own (static hosting). It detects that there's no backend and falls back to matching in the browser, with history kept in localStorage.

## Run

```
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r backend/requirements.txt
copy backend\.env.example backend\.env   # then edit; see "Configuration"
uvicorn app.main:app --app-dir backend --port 8000
```

Open http://localhost:8000. Interactive API docs are at http://localhost:8000/api/docs.

On first start the app creates the database (SQLite in `backend/storage/` by default), seeds the plans, and loads the font index. Without SMTP settings, emails such as verification, password reset and team invites are written to `backend/storage/outbox/*.eml` instead of being sent.

To serve the website without a backend: `python -m http.server 5173`.

### Tests

```
cd backend
python -m pytest -q
```

19 end-to-end API tests cover:

- auth, CSRF and password reset
- quotas and input validation
- detection with OCR, multi-line text and PDF
- history, share links, feedback and privacy purges
- API keys and usage metering
- SSRF blocking
- that every feature is free, with daily fair-use limits
- the font creator: sample to font, editing, drawing, access control, deletion
- workspaces and roles
- batch audits with CSV and PDF reports
- the admin console, account export and account deletion

## Deploy

**Website on Vercel (static).** `vercel.json` runs `node tools/build-static.mjs`, which copies `index.html`, `css/`, `js/` and `data/` into `dist/` and zips `extension/` into `dist/fontlens-extension.zip`. Without a backend, the site identifies fonts in the visitor's browser, and the font tools and the extension's page inspector work. Accounts, history sync, the font creator, the API and identification from the extension need the backend.

**Backend on Render (free) with a Postgres database.** The FastAPI app doesn't fit Vercel's functions (OCR, OpenCV and about 430 MB of font files), so it runs as a Docker web service on Render, from `render.yaml` and `deploy/render/Dockerfile`. Vercel forwards `/api` and `/v1` to it (the `rewrites` in `vercel.json`), so the site and API share one origin and cookies stay first-party.

- **Fonts.** Some of the font files may not be republished, so they live in a private Hugging Face dataset and are downloaded while the image builds. Upload them once with `python tools/deploy-hf.py fonts` after `hf auth login`.
- **Database.** Any Postgres works (for example Neon, which can be created from Vercel's Storage tab). With a server database, uploads, reports and created fonts are stored in it too (`FL_BLOB_STORE=auto`), because the free instance's disk is wiped on restart. If `FL_SECRET_KEY` isn't set, a signing key is generated once and kept in the database.
- **Setting up.** In Render choose New → Blueprint, pick this repository and fill in `FL_DATABASE_URL` and `HF_TOKEN` (a Hugging Face read token). Pushes to `main` that touch `backend/`, `data/` or the deploy files redeploy it.
- **Free plan limits.** 512 MB of memory (FontLens peaks around 250 MB) and a small share of a CPU, so identification is slower than on a laptop. The service sleeps after 15 minutes without visits; the site keeps working in the browser and switches over when the server wakes (about a minute). The website inspector uses its HTML-and-CSS mode, without a browser.
- **Email.** Set `FL_SMTP_HOST`, `FL_SMTP_USER`, `FL_SMTP_PASSWORD` and `FL_MAIL_FROM` in Render (any SMTP service, such as Brevo's free plan) so sign-up and password emails are sent.

`deploy/huggingface/` holds the same setup for a Hugging Face Docker Space (`python tools/deploy-hf.py space`), which needs Hugging Face PRO.

## Configuration

Settings come from environment variables with the `FL_` prefix, or from `backend/.env`. `backend/.env.example` lists them all. The important ones:

| Setting | Purpose |
|---|---|
| `FL_ENV=production`, `FL_SECRET_KEY` | Production mode: secure cookies, HSTS. With SQLite the app refuses to start without a key; with Postgres it generates one and keeps it in the database |
| `FL_PUBLIC_URL` | Used in emails, share links and OAuth redirects |
| `FL_DATABASE_URL` | e.g. `postgresql://…` (default: SQLite). `postgres://` URLs from Neon and others are accepted |
| `FL_ADMIN_EMAILS` | JSON list. These accounts get the Admin console |
| `FL_SMTP_*`, `FL_MAIL_FROM` | Outgoing email |
| `FL_GOOGLE_CLIENT_ID/SECRET` | "Continue with Google" |
| `FL_ANON_DAILY_QUOTA`, `FL_USER_DAILY_QUOTA`, `FL_API_DAILY_QUOTA` | Fair-use limits (defaults 30, 500, 1,000 a day) |
| `FL_TURNSTILE_SECRET` | CAPTCHA for anonymous users after repeated use |
| `FL_INSPECTOR_BROWSER` | `auto` uses an installed Edge or Chrome through Playwright to render pages. `off` reads HTML and CSS only |

## Structure

| Path | Purpose |
|---|---|
| `index.html` | All pages: home, detect, inspector, font creator, tools, history, API guide, extension, account, admin, shared result |
| `js/app.js` | UI: upload, paste, URL or PDF input, cropping, OCR, results, history, sharing, inspector |
| `js/creator.js` | Font creator: start from a sample or from scratch, style sliders, base font, letter grid, drawing editor, downloads |
| `js/account.js` | Sign-in dialog; account tabs (profile, API keys, collections, team, batch, your data); admin console |
| `js/tools.js` | Font tools page: font (fancy Unicode text) generator, font pairing generator, font browser/tester, type scale generator |
| `js/server.js` | Backend client. Detects whether a backend is present |
| `js/engine.js`, `js/fonts.js` | In-browser matcher (the fallback) and licence/CSS helpers |
| `backend/app/main.py` | App factory, security headers, static serving, background maintenance |
| `backend/app/engine/` | Python port of the matcher (NumPy stage 1, Pillow stage 2), RapidOCR text reading, font measuring, the catalogue |
| `backend/app/detection.py` | Image/PDF/URL input, region finding, storing results |
| `backend/app/engine/fontgen.py` | Font creator engine: splits the sample into letters, traces them, measures the style, reshapes the base font's letters to match, builds TTF and WOFF2 |
| `backend/app/routers/` | `auth`, `detect` (web app), `api_v1` (public API and keys), `fontgen` (font creator), `workspace` (teams, collections, inspector, batch, account data), `admin` |
| `backend/app/inspector.py` | Website font inspector: static CSS parsing plus an optional headless render. Guarded against SSRF, follows robots.txt |
| `backend/app/batch.py` | Batch jobs, brand audits, CSV/PDF reports, signed webhooks |
| `backend/app/maintenance.py` | Every 10 minutes: purges anonymous images after 24 h and anonymous created fonts after 7 days, cleans up expired tokens |
| `extension/` | The browser extension (served zipped at `/fontlens-extension.zip`) |
| `tools/` | Dataset builders (see below) |

## Font creator

Open `#/create`, or click **Create a font in this style** under any result.

1. The sample is straightened, split into lines, and each line into letters. Connected components are checked against where a reference font would put each letter, so touching letters are cut at the emptiest column.
2. Letters found in the sample are traced to outlines (OpenCV contours, then smooth quadratic curves that keep sharp corners).
3. Every other character of basic Latin (94 in all) comes from a **base font**: by default the closest open-licence (OFL, Apache, MIT…) Google or Fontsource match. It is reshaped to the sample's measured width, slant and x-height, and its strokes are grown or thinned until their ink matches the sample's letters.
4. Users can adjust width, weight, slant, x-height and spacing, change the base font, swap any traced letter for a generated one, and draw any letter on a canvas. They download TTF and WOFF2.

Font Squirrel and system fonts are never used as a base, because their licences don't allow shipping derived fonts. Each created font's name table says which base font it derives from, and under which licence.

Fonts made without an account are edited with a secret token kept in that browser, and deleted after 7 days. Signed-in users keep up to 100. Created fonts are included in the account export and removed when the account is deleted.

## Browser extension

`extension/` is a Manifest V3 extension for Chrome and Edge. The site's `#/extension` page has a download link and install steps (Load unpacked). It has:

- **Fonts on this page**: the popup lists the fonts a page actually renders (the first available font in each CSS stack), with weights, sizes, share of text and CSS.
- **Hover inspector** (Alt+Shift+I): font, weight, size, line height and colour of any text. Click to copy its CSS.
- **Identify from pixels** (Alt+Shift+F, or the right-click menu): drag around text anywhere, including images. The extension screenshots the visible tab, crops it, and sends it to `/api/detect`. Results appear in a panel with specimens, CSS, and a link to make a font in that style.
- **Right-click menus**: "What font is this?" on selected text (from the CSS, plus "Match the pixels"), and "Identify the font in this image".

It asks only for `activeTab`, `scripting`, `contextMenus` and `storage`, and talks only to the FontLens server set in its settings (default `http://localhost:8000`; other servers are requested as optional permissions). It uses the browser's FontLens sign-in, so detections go to the user's history and limits.

## Font dataset

2,527 families and about 3,600 styles. Near-identical families are grouped into one result card.

| Source | Families | Notes |
|---|---|---|
| Google Fonts | 1,838 | Every family with Latin support |
| Fontsource (non-Google) | 138 | OFL/open fonts. Browsers load them from the jsDelivr CDN |
| Font Squirrel | 551 | Fonts listed as free for commercial use. **Matched on the server only**: the files are never served, and results show a server-rendered specimen image |

The server also matches common system fonts installed on its machine (Arial, Verdana and so on), and any fonts admins upload through the Admin console.

To rebuild:

```
cd tools
npm install
python fetch_datasets.py        # Fontsource + Font Squirrel into tools/.cache/extra (about 20 min the first time)
node build-dataset.mjs          # measures everything, rewrites data/
```

The backend reads the same `data/` index and the cached font files in `tools/.cache/`. Without those files, the backend skips stage 2 for the affected families, which lowers accuracy.

## Accuracy

| Test | Right font first | In top 5 | Speed |
|---|---|---|---|
| Server: 25 random popular families | 23/25 | 25/25 | median 1.4 s |
| Server: Font Squirrel families, 64 px line | 4/4 | 4/4 | ~1.3 s |
| Browser fallback: Fontsource families | 6/6 | 6/6 | |
| Browser: large single line (72 px, ±6° tilt, noise), 40 families | 38/40 | 40/40 | median 0.9 s |
| Browser: small multi-line text (12–24 px) | 19/24 | 20/24 | p95 3.6 s |

These are synthetic tests (rendered text), so real photos will score lower. Automatic text reading (OCR) adds about 1.5–4 s on a laptop CPU.

## Known limits

- Rate limits and the batch queue are in-process: one server process only. Use Redis/Celery or similar to run several workers.
- The font creator's style transfer is approximate. Letters from the sample are traced faithfully, but generated letters are the base font reshaped (width, slant, x-height, weight), not redrawn by a model. Connected scripts segment less cleanly than print, so stray joining strokes can end up on a letter; users can redraw those. Kerning, accented letters and other scripts are not generated.
- The extension is tested in Edge through Playwright. It hasn't been published to the Chrome Web Store or Edge Add-ons. Area identification works best when the selection is one line of text on a plain background.
- The SSRF guard checks each redirect hop but not DNS rebinding between the check and the connection.
- The PRD's Figma plugin and learned embedding model are not built.
- Font Squirrel licences vary by family. FontLens shows Font Squirrel's "free for commercial use" label and links to each font's page.
