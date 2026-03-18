# Job Application Pipeline

Automated job application tool for PM/APM roles in India. Scrapes jobs from multiple portals, optimizes your resume for each JD using free NLP + LLM, and tracks all applications in one dashboard.

## Features

- **Resume Optimizer** — Paste a JD, get keyword gap analysis + ATS score, generate a tailored LaTeX resume
- **Job Aggregator** — Scrape PM/APM jobs from LinkedIn, Naukri, Indeed, Google Jobs, Wellfound, Instahyre
- **Application Tracker** — Track status from Applied → Interview → Offer
- **Stats Dashboard** — Conversion funnel, source effectiveness, response rate
- **Quick Apply Queue** — One-click open job listings, mark as applied

## Quick Start (Local)

```bash
# 1. Clone and enter the project
cd "Resume project"

# 2. Run setup (creates venv, installs deps, downloads spaCy model)
bash setup.sh

# 3. Add your API keys (both free)
# Edit .env and set:
#   GROQ_API_KEY=...    (free: https://console.groq.com)
#   GEMINI_API_KEY=...  (free: https://aistudio.google.com/apikey)

# 4. Start the server
python -m backend.main

# 5. Open http://localhost:8000
```

### Windows (without bash)

```cmd
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python -m spacy download en_core_web_sm
playwright install chromium
copy .env.example .env
REM Edit .env and add your API keys
python -m backend.main
```

## Deploy with Docker

```bash
# 1. Copy and fill in your API keys
cp .env.example .env
# Edit .env with your GROQ_API_KEY and GEMINI_API_KEY

# 2. Build and run
docker compose up --build

# 3. Open http://localhost:8000
```

## Deploy to Railway (Cloud)

1. Push this repo to GitHub
2. Go to [railway.app](https://railway.app) → New Project → Deploy from GitHub
3. Add environment variables in Railway dashboard:
   - `GROQ_API_KEY` — your Groq key
   - `GEMINI_API_KEY` — your Gemini key
   - `APP_SECRET` — any random string (access password)
4. Add a Volume, mount path: `/app/data`
5. Deploy — Railway gives you a public URL
6. Share `https://yourapp.up.railway.app?token=<APP_SECRET>` with your friend

### Access Control

Set `APP_SECRET` in your environment to require a token for access:
- First visit: `https://yourapp.up.railway.app?token=mysecret`
- The token is saved as a cookie — no need to add it again for 30 days
- Without `APP_SECRET`, the app is open (fine for local use)

## Architecture

```
Single-process FastAPI server serving both API and frontend.
No npm, no build step. Just Python.

Frontend: React 18 (CDN) → calls backend API (same-origin)
Backend:  FastAPI → SQLite + spaCy/KeyBERT + Groq/Gemini LLM
Scraping: requests + Playwright (Chromium) + Google fallback
Resume:   LaTeX manipulation → pdflatex or remote compilation
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/optimize` | Keyword gap analysis + ATS score |
| POST | `/api/generate` | Generate tailored LaTeX resume |
| GET | `/api/download/{filename}` | Download generated resume |
| GET | `/api/master-cv` | Get master CV text |
| POST | `/api/scrape` | Trigger job scraping |
| GET | `/api/scrape/status/{id}` | Check scrape progress |
| GET | `/api/jobs` | List jobs (filterable, with `max_age_days` param) |
| PATCH | `/api/jobs/{id}` | Update job status |
| DELETE | `/api/jobs/old` | Purge old jobs |
| GET/POST | `/api/applications` | List/create applications |
| PATCH/DELETE | `/api/applications/{id}` | Update/delete application |
| GET | `/api/stats` | Dashboard statistics |

## Configuration (.env)

| Variable | Required | Description |
|----------|----------|-------------|
| `GROQ_API_KEY` | **Yes** | Free from [console.groq.com](https://console.groq.com) |
| `GEMINI_API_KEY` | **Yes** | Free from [aistudio.google.com](https://aistudio.google.com/apikey) |
| `LLM_PROVIDER` | No | `groq` (default), `gemini`, `ollama`, `claude` |
| `LATEX_LLM_PROVIDER` | No | `gemini` (default), `groq`, `claude`, `ollama` |
| `SERPAPI_KEY` | No | For Google Jobs (100 free/month from [serpapi.com](https://serpapi.com)) |
| `CLAUDE_API_KEY` | No | Premium LLM option (paid) |
| `APP_SECRET` | No | Access token for public deployments |

## Job Scraper Status

| Source | Method | Status |
|--------|--------|--------|
| LinkedIn | requests (no browser needed) | Reliable |
| Instahyre | Playwright (headless Chrome) | Reliable |
| Naukri | Google search fallback | Rate-limited by Google |
| Indeed | Google search fallback | Rate-limited by Google |
| Wellfound | Google search fallback | Rate-limited by Google |
| Google Jobs | SerpAPI (if key set) | Reliable with API key |

> Naukri, Indeed, and Wellfound use enterprise WAFs that block automated scraping. The app falls back to Google search for these sites, which works in normal use but gets rate-limited under rapid testing.

## Cost

- **Keyword extraction**: Free (spaCy + KeyBERT run locally)
- **Resume generation**: Free (Groq free tier: 14,400 req/day, Gemini free tier)
- **Job scraping**: Free (direct HTTP + Playwright)
- **Hosting (Railway)**: ~$5-8/month
- **Total for 100+ applications**: $0 (local) or ~$5/mo (cloud)

## PDF Generation

For local PDF output, install a LaTeX distribution:
- **Windows**: [MiKTeX](https://miktex.org/download)
- **Mac**: `brew install --cask mactex`
- **Linux**: `sudo apt install texlive-full`

Without pdflatex, the app uses remote compilation via [latex.ytotech.com](https://latex.ytotech.com) or generates `.tex` files you can compile with [Overleaf](https://overleaf.com).
