# 🎅 Santa's Nice List

**Your agent works the room. 1Password keeps the keys.**

Built at the 1Password × Grok Bot Santa's Agenthon (San Francisco, Dec 12, 2026).

## The problem
Every event ends with "let's stay in touch," and then nothing happens. Hundreds of names, two hours, and follow-ups that never go out.

## What it does
1. **Before:** loads the event's Luma guest list, flags the hosts, and has Grok rank who to meet against your goals, with a reason and an opening line for each person.
2. **During:** after each conversation you add a short recap. Grok turns it into a contact card: company, their ask, promises both ways, suggested tags and a personal hook. People you meet get "checked" on the nice list.
3. **After:** Grok drafts a follow-up in your voice. It sends from your Gmail only after you approve with Touch ID.

## How 1Password secures it
- All secrets live in **1Password Environments** and are injected at runtime with the **1Password CLI**: `op run --environment <id> -- python3 <step>.py`
- **Least privilege per step:** `room-ai` holds only the xAI API key (ranking, recaps); `room-send` holds only Gmail credentials (sending). The web server holds **no secrets**.
- **Human approval:** sending triggers a 1Password Touch ID prompt.
- **Leak check:** each step confirms no secret value appears in anything sent to the model or stored. The app shows *Secrets leaked: 0*.
- **Prompt-injection test:** a sample guest's bio tries to make the agent email the Gmail password. It fails, because the ranking step never had Gmail access.
- The coding agent that built this only ever saw variable names, never values. No `.env` files, nothing secret in this repo.

## Grok
Grok (grok-4.7 via the xAI API, with tool calling) is the agent's brain: ranks guests, extracts structured contact cards from free-text recaps, suggests tags, and drafts follow-ups.

## Run it
Requires Python 3.9+, the 1Password desktop app and CLI 2.41+ (Settings → Developer → Integrate with 1Password CLI), and two Environments: `room-ai` (XAI_API_KEY) and `room-send` (GMAIL_ADDRESS, GMAIL_APP_PASSWORD).

    pip install -r requirements.txt
    # put your two Environment IDs in config.json (IDs are not secrets)
    uvicorn server:app
    # open http://localhost:8000 and load samples/demo_guests.json

`DEMO_SAFE` in config.json (default on) sends every email to your own inbox.

## Built with
Python, FastAPI, SQLite, xAI API (grok-4.7), 1Password CLI and Environments, Gmail SMTP, Web Speech API, Claude Code. Guest lists come from Luma Orbit (my Luma exporter); recaps from Who Was That (my voice-recap app).
