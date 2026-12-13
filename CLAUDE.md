# Santa's Nice List: house rules

An agent that works an event: ranks who to meet from the Luma guest list, takes voice recaps, drafts follow-ups and sends them from Gmail only after approval. The core idea: the agent uses real accounts, but no AI (not Claude, not Grok) ever sees a secret value, and each step runs with only the secrets it needs.

## Secrets
- Secrets live in `.env` (gitignored; `.env.example` lists the names). Exactly three, no others:
  - `XAI_API_KEY` (used by `rank_guests` and `recap`)
  - `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD` (used only by `send_email`)
- Never ask for, write, print, or log secret values. Never hardcode values. Never read or edit `.env`.
- The web server holds NO secrets. It checks only which names are set in `.env`, and strips every secret
  name from the environment it hands to a step (`server.child_env`).
- Each step runs as a separate script spawned by the server with `subprocess`, and loads only the names
  `config.json` maps to it (`common.load_step_secrets`, called by `run_main`).
- Never send secret values to Grok. Only public data and masked results go to the model.

## Guest data
- No live Luma fetching, no Luma session or cookies. Guest lists come from files exported by
  `reference/luma-orbit.js` (CSV or JSON), or `samples/demo_guests.json`. `fetch_guests` needs no secrets.

## Stack
- Keep it demo-simple: Python 3 (3.9 compatible), FastAPI, SQLite (`room.db`), one static HTML page with vanilla JS. No build step, no frameworks.
- Dependencies live in `.venv` (`requirements.txt`). The server spawns steps with `sys.executable`, so steps use the same venv python.

## Grok pattern
OpenAI Python SDK, `base_url="https://api.x.ai/v1"`, model `grok-4.7` (from `config.json`), tool calling, `api_key` from the `XAI_API_KEY` env var.

## Layout
- `steps/fetch_guests.py`: no secrets. Loads the real Luma Orbit export (`guests.csv`, not committed) or the fake `samples/demo_guests.json` into `guests`.
- `steps/rank_guests.py`: reads `XAI_API_KEY`. Scores guests against `me.md` and writes `rankings`. Skips name-only guests; hosts always ranked.
- `steps/recap.py`: reads `XAI_API_KEY`. Recap text (passed as a file path in `recaps/`, not committed) + `me.md` + guest names/roles only go to Grok.
  Writes `contacts`, `promises`, `tags`, `drafts` (status `pending_approval`). Matched guests get the recap as bio, are re-scored, and show as "met today".
- `steps/send_email.py`: reads `GMAIL_ADDRESS` + `GMAIL_APP_PASSWORD`. Sends ONE draft, only if its status is `approved` (the server sets that when I click
  Approve & send). `demo_safe` in config.json (default true) sends to my own GMAIL_ADDRESS with "[for: …]" in the subject and never
  prints or stores that address. Prints only "Sent to …". No AI in this step.
- config.json `steps` maps every step to the secret NAMES it may read. The Access tab shows it.
- Every step runs through `common.run_main`: before exit it counts its own secret values found in Grok requests (`GROK_SENT`),
  room.db and its own output, and records a `runs` row (counts and names only). New steps must use run_main and log Grok requests.
- Guest text is untrusted data. `common.looks_like_injection` flags instruction-like bios; `samples/guests_grinch.json` is the demo.
- No WhatsApp integration of any kind. Recaps are pasted (from the Who Was That app) or spoken via the browser's Web Speech API.
- `samples/demo_guests.json` and `samples/recaps.md` are fictional: the stage backup. The real list is `real_guests.json` (Luma Orbit "Copy JSON", not committed).
- `server.py`: FastAPI, no secrets. Spawns steps and streams their output.
- `static/index.html`: the single page.
- `reference/luma-orbit.js`: the user's Luma scraper (browser-side; reference only).
