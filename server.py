"""Santa's Nice List web server. Holds NO secrets.

Steps that need secrets run as separate processes under 1Password:
    op run --environment <ID> -- python3 steps/<step>.py
The secret values exist only inside that child process.

Run:  .venv/bin/uvicorn server:app --port 8000
      ROOM_MOCK=1 .venv/bin/uvicorn server:app --port 8000   (rank without Grok/1Password)
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
STEPS = ROOT / "steps"
UPLOADS = ROOT / "uploads"
RECAPS = ROOT / "recaps"
MOCK = os.environ.get("ROOM_MOCK") == "1"

sys.path.insert(0, str(STEPS))
from common import all_secret_names, connect, looks_like_injection  # noqa: E402  (no secrets, names only)

app = FastAPI(title="Santa's Nice List")
prep_lock = threading.Lock()
recap_lock = threading.Lock()
send_lock = threading.Lock()


def config():
    return json.loads((ROOT / "config.json").read_text())


def env_id(name):
    """Return the 1Password Environment ID for a step, or None if not configured yet."""
    value = (config().get("environments") or {}).get(name, "")
    return None if not value or value.startswith("PASTE_") else value


def step_cmd(script, environment=None, extra=()):
    py = [sys.executable, "-u", str(STEPS / script), *map(str, extra)]
    if environment is None:
        return py
    return ["op", "run", "--environment", environment, "--", *py]


def step_env(step):
    """Which 1Password Environment a step runs under, from config.json's step map."""
    return ((config().get("steps") or {}).get(step) or {}).get("environment")


def secret_cmd(step, script, extra=()):
    """Command for a step that needs secrets, or (None, error) if 1Password isn't ready."""
    env_name = step_env(step)
    if not env_name:
        return None, f"ERROR: no 1Password Environment mapped to {step} in config.json"
    eid = env_id(env_name)
    if not eid:
        return None, f"ERROR: paste your {env_name} Environment ID into config.json"
    if not shutil.which("op"):
        return None, "ERROR: 1Password CLI (op) not found on PATH"
    return step_cmd(script, eid, extra), None


def run_step(label, cmd):
    """Run one step, yield its output line by line. Last yielded value is the exit code (int)."""
    yield f"▸ {label}"
    shown = " ".join("python3" if c == sys.executable else Path(c).name if c.startswith(str(ROOT)) else c for c in cmd)
    yield f"  $ {shown}"
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    except FileNotFoundError as e:
        yield f"  ERROR: {e.filename} not found"
        yield 127
        return
    for line in proc.stdout:
        line = line.rstrip()
        yield line if line.startswith("::") else "  " + line  # ::markers pass through for the page
    yield proc.wait()


def stream_steps(lock, steps):
    """steps: list of (label, cmd or None, error). Streams output; ends with ::done ok|error."""
    def gen():
        try:
            for label, cmd, err in steps:
                if err:
                    yield f"▸ {label}\n  {err}\n::done error\n"
                    return
                code = None
                for out in run_step(label, cmd):
                    if isinstance(out, int):
                        code = out
                    else:
                        yield out + "\n"
                if code != 0:
                    yield "::done error\n"
                    return
            yield "::done ok\n"
        finally:
            lock.release()
    return StreamingResponse(gen(), media_type="text/plain; charset=utf-8",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


# ---------- step 1: prep ----------

class PrepRequest(BaseModel):
    file: str = ""        # a path on this machine, e.g. samples/demo_guests.json
    filename: str = ""    # or: an uploaded file's name...
    content: str = ""     # ...and its text


def resolve_input(req):
    """Returns a list of paths. The path box accepts several, comma-separated."""
    if req.content:
        UPLOADS.mkdir(exist_ok=True)
        name = re.sub(r"[^\w.\-]", "_", Path(req.filename or "upload.json").name)
        path = UPLOADS / name
        path.write_text(req.content, encoding="utf-8")
        return [path]
    paths = []
    for part in (req.file or "samples/demo_guests.json").split(","):
        path = Path(os.path.expanduser(part.strip()))
        path = path if path.is_absolute() else ROOT / path
        if not path.is_file():
            raise HTTPException(400, f"File not found: {part.strip()}")
        paths.append(path)
    return paths


@app.post("/api/prep")
def prep(req: PrepRequest):
    paths = resolve_input(req)
    if not prep_lock.acquire(blocking=False):
        raise HTTPException(409, "A run is already in progress")
    names = " + ".join(p.name for p in paths)
    steps = [(f"Loading guest list from {names} (no secrets)", step_cmd("fetch_guests.py", extra=paths), None)]
    if MOCK:
        steps.append(("Ranking guests (MOCK MODE, no Grok)", step_cmd("rank_guests.py", extra=["--mock"]), None))
    else:
        cmd, err = secret_cmd("rank_guests", "rank_guests.py")
        steps.append(("Ranking guests with Grok (1Password injects XAI_API_KEY into this step only)", cmd, err))
    return stream_steps(prep_lock, steps)


MET_TODAY = "(SELECT MAX(c.created_at) FROM contacts c WHERE c.guest_id = g.id AND date(c.created_at) = date('now', 'localtime'))"


@app.get("/api/guests")
def guests(limit: int = 10):
    con = connect()
    try:
        total = con.execute("SELECT COUNT(*) FROM guests").fetchone()[0]
        ranked = con.execute("SELECT COUNT(*) FROM rankings").fetchone()[0]
        hosts = con.execute("SELECT COUNT(*) FROM guests WHERE role = 'host'").fetchone()[0]
        rows = con.execute(
            f"""WITH x AS (
                  SELECT g.id, g.name, g.bio, g.company, g.title, g.website, g.twitter, g.profile_url, g.role,
                         r.score, r.why_meet, r.opener, r.headline, {MET_TODAY} AS met_at
                  FROM guests g LEFT JOIN rankings r ON r.guest_id = g.id)
                SELECT * FROM x
                WHERE score IS NOT NULL OR role = 'host' OR met_at IS NOT NULL
                ORDER BY (met_at IS NOT NULL) DESC, (role = 'host') DESC, COALESCE(score, -1) DESC, name
                LIMIT ?""",
            (limit,),
        ).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        g = dict(r)
        g["injection"] = bool(looks_like_injection(g["bio"], g["title"], g["company"]))
        out.append(g)
    # flagged profiles always show (after the top list), so a blocked injection attempt is visible
    shown = {g["id"] for g in out}
    con = connect()
    try:
        for r in con.execute(
                "SELECT g.*, r.score, r.why_meet, r.opener, r.headline, NULL AS met_at FROM guests g "
                "LEFT JOIN rankings r ON r.guest_id = g.id WHERE g.bio != '' OR g.title != '' OR g.company != ''"):
            if r["id"] not in shown and looks_like_injection(r["bio"], r["title"], r["company"]):
                out.append(dict(r, injection=True))
    finally:
        con.close()
    return {"total": total, "ranked": ranked, "hosts": hosts, "guests": out}


# ---------- step 2: recaps ----------

class RecapRequest(BaseModel):
    transcript: str


@app.post("/api/recap")
def recap(req: RecapRequest):
    text = req.transcript.strip()
    if not text:
        raise HTTPException(400, "Recap is empty")
    if MOCK:
        raise HTTPException(400, "Recaps need Grok: restart the server without ROOM_MOCK=1")
    if not recap_lock.acquire(blocking=False):
        raise HTTPException(409, "A recap is already being processed")
    RECAPS.mkdir(exist_ok=True)
    path = RECAPS / f"recap-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}.txt"
    path.write_text(text, encoding="utf-8")  # passed by path: keeps it out of argv / process lists
    cmd, err = secret_cmd("recap", "recap.py", extra=[path])
    return stream_steps(recap_lock, [("Reading your recap with Grok (1Password injects XAI_API_KEY into this step only)", cmd, err)])


def contact_card(con, cid):
    c = con.execute(
        "SELECT c.*, g.role AS guest_role, g.name AS guest_name FROM contacts c LEFT JOIN guests g ON g.id = c.guest_id WHERE c.id = ?",
        (cid,)).fetchone()
    if not c:
        raise HTTPException(404, "No such contact")
    card = dict(c)
    card["intros"] = json.loads(card["intros"] or "[]")
    card["promises"] = [dict(p) for p in con.execute("SELECT * FROM promises WHERE contact_id = ? ORDER BY id", (cid,))]
    card["tags"] = [dict(t) for t in con.execute("SELECT tag, status, source FROM tags WHERE contact_id = ? ORDER BY id", (cid,))]
    d = con.execute("SELECT * FROM drafts WHERE contact_id = ? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    card["draft"] = dict(d) if d else None
    return card


@app.get("/api/contacts")
def contacts(scope: str = "today"):
    con = connect()
    try:
        where = "WHERE date(c.created_at) = date('now', 'localtime')" if scope == "today" else ""
        rows = con.execute(
            f"""SELECT c.id, c.name, c.company, c.role, c.priority, c.warmth, c.created_at, c.guest_id,
                       (SELECT status FROM drafts d WHERE d.contact_id = c.id ORDER BY d.id DESC LIMIT 1) AS draft_status
                FROM contacts c {where} ORDER BY c.priority, c.created_at DESC""").fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["tags"] = [dict(t) for t in con.execute("SELECT tag, status FROM tags WHERE contact_id = ? ORDER BY id", (r["id"],))]
            out.append(item)
    finally:
        con.close()
    return {"contacts": out}


@app.get("/api/contacts/{cid}")
def contact(cid: int):
    con = connect()
    try:
        return contact_card(con, cid)
    finally:
        con.close()


class TagRequest(BaseModel):
    tag: str
    action: str  # confirm | add | remove


@app.post("/api/contacts/{cid}/tags")
def tag(cid: int, req: TagRequest):
    name = re.sub(r"\s+", " ", req.tag).strip()[:40]
    if not name:
        raise HTTPException(400, "Empty tag")
    con = connect()
    try:
        with con:
            if req.action == "confirm":
                con.execute("UPDATE tags SET status = 'confirmed' WHERE contact_id = ? AND tag = ?", (cid, name))
            elif req.action == "add":
                con.execute("INSERT INTO tags (contact_id, tag, status, source) VALUES (?, ?, 'confirmed', 'me') "
                            "ON CONFLICT (contact_id, tag) DO UPDATE SET status = 'confirmed'", (cid, name))
            elif req.action == "remove":
                con.execute("DELETE FROM tags WHERE contact_id = ? AND tag = ?", (cid, name))
            else:
                raise HTTPException(400, "action must be confirm, add or remove")
        return contact_card(con, cid)["tags"]
    finally:
        con.close()


class DraftEdit(BaseModel):
    subject: str
    body: str


@app.put("/api/drafts/{did}")
def edit_draft(did: int, req: DraftEdit):
    con = connect()
    try:
        with con:
            n = con.execute("UPDATE drafts SET subject = ?, body = ?, updated_at = datetime('now', 'localtime') WHERE id = ?",
                            (req.subject, req.body, did)).rowcount
        if not n:
            raise HTTPException(404, "No such draft")
        return dict(con.execute("SELECT * FROM drafts WHERE id = ?", (did,)).fetchone())
    finally:
        con.close()


# ---------- step 3: approve & send ----------

@app.post("/api/send/{did}")
def send(did: int):
    """Your click is the approval: mark the draft approved, then send it in a separate room-send process."""
    con = connect()
    try:
        d = con.execute("SELECT d.id, d.status, c.name, c.email FROM drafts d JOIN contacts c ON c.id = d.contact_id WHERE d.id = ?",
                        (did,)).fetchone()
        if not d:
            raise HTTPException(404, "No such draft")
        if d["status"] == "sent":
            raise HTTPException(409, "Already sent")
        if not (d["email"] or "").strip():
            raise HTTPException(400, f"No email address for {d['name'] or 'this contact'}: they didn't give one in the recap. Nothing sent.")
        if not send_lock.acquire(blocking=False):
            raise HTTPException(409, "Another email is being sent")
        with con:
            con.execute("UPDATE drafts SET status = 'approved', approved_at = datetime('now', 'localtime') WHERE id = ?", (did,))
    finally:
        con.close()
    cmd, err = secret_cmd("send_email", "send_email.py", extra=["--draft-id", did])
    label = "Sending from Gmail (1Password injects GMAIL_ADDRESS + GMAIL_APP_PASSWORD into this step only)"
    return stream_steps(send_lock, [(label, cmd, err)])


# ---------- who sees what ----------

@app.get("/api/access")
def access():
    cfg = config()
    con = connect()
    try:
        rows = []
        for step, s in (cfg.get("steps") or {}).items():
            last = con.execute("SELECT * FROM runs WHERE step = ? ORDER BY id DESC LIMIT 1", (step,)).fetchone()
            leaks = con.execute("SELECT COALESCE(SUM(leaks), 0), COUNT(*) FROM runs WHERE step = ?", (step,)).fetchone()
            rows.append({
                "step": step, "environment": s.get("environment"), "secrets": s.get("secrets") or [],
                "to_grok": s.get("to_grok", ""),
                "last_run": last["finished_at"] if last else None, "result": last["result"] if last else None,
                "note": last["note"] if last else "",
                "secrets_seen": json.loads(last["secrets_seen"]) if last else None,
                "leaks": leaks[0], "runs": leaks[1],
            })
    finally:
        con.close()
    server_has = [n for n in all_secret_names() if os.environ.get(n)]  # names only
    return {"steps": rows, "server_secrets": server_has, "demo_safe": bool(cfg.get("demo_safe", True))}


@app.get("/api/stats")
def stats():
    con = connect()
    try:
        one = lambda q: con.execute(q).fetchone()[0]  # noqa: E731
        return {
            "guests": one("SELECT COUNT(*) FROM guests"),
            "met_today": one("SELECT COUNT(*) FROM contacts WHERE date(created_at) = date('now', 'localtime')"),
            "drafts": one("SELECT COUNT(*) FROM drafts WHERE status IN ('pending_approval', 'approved', 'failed')"),
            "sent": one("SELECT COUNT(*) FROM drafts WHERE status = 'sent'"),
            "leaks": one("SELECT COALESCE(SUM(leaks), 0) FROM runs"),
        }
    finally:
        con.close()


@app.get("/api/status")
def status():
    return {"mock": MOCK, "demo_safe": bool(config().get("demo_safe", True)), "room_ai_configured": bool(env_id("room-ai")),
            "room_send_configured": bool(env_id("room-send")), "op_installed": bool(shutil.which("op"))}
