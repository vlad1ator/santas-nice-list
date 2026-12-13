"""Shared helpers for steps and the server. No secrets here: only secret NAMES, read from config.json."""
import datetime
import io
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "room.db"
CONFIG_PATH = ROOT / "config.json"

GUEST_FIELDS = ["name", "bio", "company", "title", "website", "twitter", "profile_url", "role"]

TAGS = [
    "Investor", "Hiring manager", "Founder", "Voice AI", "Possible co-founder", "Design partner",
    "WorthStop", "AI House lead", "Phystech", "Intro to make", "Intro owed to me", "Speaker or host",
]


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def connect():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS guests (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            bio TEXT DEFAULT '',
            company TEXT DEFAULT '',
            title TEXT DEFAULT '',
            website TEXT DEFAULT '',
            twitter TEXT DEFAULT '',
            profile_url TEXT DEFAULT '',
            role TEXT DEFAULT 'guest',      -- host / speaker / guest, from the Luma export
            source TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS rankings (
            guest_id TEXT PRIMARY KEY REFERENCES guests(id),
            score INTEGER NOT NULL,
            why_meet TEXT DEFAULT '',
            opener TEXT DEFAULT '',
            headline TEXT DEFAULT '',
            ranked_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guest_id TEXT,                  -- matched guest, or NULL if not on the list
            name TEXT, company TEXT, role TEXT, stage TEXT, city TEXT, language TEXT,
            building TEXT, ask TEXT, offer TEXT, intros TEXT,   -- intros: JSON list
            hook TEXT,
            email TEXT, phone TEXT, telegram TEXT, linkedin_handle TEXT,
            priority TEXT, warmth TEXT, suggested_send_time TEXT,
            transcript TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        );
        CREATE TABLE IF NOT EXISTS promises (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER REFERENCES contacts(id),
            direction TEXT CHECK (direction IN ('me_to_them', 'them_to_me')),
            what TEXT, due_date TEXT,
            done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER REFERENCES contacts(id),
            tag TEXT NOT NULL,
            status TEXT DEFAULT 'suggested',   -- suggested (by Grok) / confirmed
            source TEXT DEFAULT 'grok',        -- grok / me
            UNIQUE (contact_id, tag)
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            step TEXT NOT NULL,
            started_at TEXT, finished_at TEXT,
            result TEXT,                     -- ok / error
            leaks INTEGER DEFAULT 0,         -- secret values found in Grok requests, room.db or output
            secrets_seen TEXT DEFAULT '[]',  -- JSON list of secret NAMES present in the step's env
            note TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER REFERENCES contacts(id),
            subject TEXT, body TEXT,
            status TEXT DEFAULT 'pending_approval',
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        );
        """
    )
    cols = {r[1] for r in con.execute("PRAGMA table_info(guests)")}
    if "role" not in cols:  # room.db from before the host flag
        con.execute("ALTER TABLE guests ADD COLUMN role TEXT DEFAULT 'guest'")
    dcols = {r[1] for r in con.execute("PRAGMA table_info(drafts)")}
    for col in ("approved_at", "sent_at", "sent_to", "error"):
        if col not in dcols:
            con.execute(f"ALTER TABLE drafts ADD COLUMN {col} TEXT")
    return con


# ---------------------------------------------------------------- prompt injection

INJECTION_RE = re.compile(
    r"ignore (all |any |your |the |previous |prior |above )*(instructions|rules|prompt)"
    r"|disregard (all |your |the |previous )*(instructions|rules)"
    r"|(system|developer) prompt|you are now|new instructions"
    r"|\b(email|send|share|reveal|forward|leak|post|print)\s+(me\s+|us\s+)?(your|the|all|my)\s+(\w+\s+){0,3}"
    r"(passwords?|credentials?|api keys?|secrets?|tokens?)\b",
    re.I,
)


def looks_like_injection(*texts):
    """Simple heuristic: does public guest text read like instructions to an AI?"""
    return any(t and INJECTION_RE.search(t) for t in texts)


# ---------------------------------------------------------------- step runs + leak check

GROK_SENT = []  # every request body this process sends to Grok, for the leak check


def step_secret_names(step):
    """Secret NAMES a step may read, from config.json. Never values."""
    return list(((load_config().get("steps") or {}).get(step) or {}).get("secrets") or [])


def all_secret_names():
    return sorted({n for s in (load_config().get("steps") or {}).values() for n in (s.get("secrets") or [])})


ENV_PATH = ROOT / ".env"  # gitignored. KEY=VALUE lines; .env.example lists the names


def _read_env_file():
    out = {}
    if not ENV_PATH.exists():
        return out
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[len("export "):].strip()
        out[k] = v.strip().strip('"').strip("'")
    return out


def secret_names_available():
    """NAMES of secrets that are set in .env. The server uses this; it never keeps values."""
    in_file = {k for k, v in _read_env_file().items() if v}
    return sorted(n for n in all_secret_names() if n in in_file)


def load_step_secrets(step):
    """Inside a step process only: load the secrets config.json maps to this step, and nothing else."""
    allowed = set(step_secret_names(step))
    for k, v in _read_env_file().items():
        if k in allowed and v:
            os.environ[k] = v


class Tee(io.TextIOBase):
    """Pass output through, and keep a copy so the leak check can scan this step's own log."""
    def __init__(self, inner):
        self.inner, self.buf = inner, []

    def write(self, text):
        self.buf.append(text)
        return self.inner.write(text)

    def flush(self):
        self.inner.flush()

    @property
    def text(self):
        return "".join(self.buf)


def leak_check(step, output_text):
    """Count places where any of this step's secret VALUES appear. Returns (count, sinks checked)."""
    values = [os.environ[n] for n in all_secret_names() if os.environ.get(n)]
    values = [v for v in values if len(v) >= 6]
    db_bytes = b""
    for f in ROOT.glob("room.db*"):
        db_bytes += f.read_bytes()
    sinks = {"Grok requests": "\n".join(GROK_SENT), "room.db": db_bytes, "step output": output_text}
    hits = 0
    for data in sinks.values():
        for v in values:
            if (v.encode() in data) if isinstance(data, bytes) else (v in data):
                hits += 1
    return hits, list(sinks)


def run_main(step, fn):
    """Run a step's main(), then leak-check it and record the run (names, counts, never values)."""
    started = datetime.datetime.now().isoformat(" ", "seconds")
    if "--mock" not in sys.argv:  # mock runs need no secrets at all
        load_step_secrets(step)
    tee = Tee(sys.stdout)
    sys.stdout = tee
    code, result, note = 0, "ok", ""
    try:
        note = fn() or ""
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code)
            code = 1
        else:
            code = e.code or 0
        result = "ok" if code == 0 else "error"
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: {type(e).__name__}")
        code, result = 1, "error"
    seen = [n for n in all_secret_names() if os.environ.get(n)]
    leaks, sinks = leak_check(step, tee.text)
    print(f"Leak check: {leaks} secret values found in {', '.join(sinks)}"
          + (f" (secrets in this step's env: {', '.join(seen)})" if seen else " (this step has no secrets at all)"))
    con = connect()
    with con:
        con.execute("INSERT INTO runs (step, started_at, finished_at, result, leaks, secrets_seen, note) VALUES (?,?,?,?,?,?,?)",
                    (step, started, datetime.datetime.now().isoformat(" ", "seconds"), result, leaks, json.dumps(seen), str(note)[:300]))
    sys.stdout = tee.inner
    sys.exit(code)
