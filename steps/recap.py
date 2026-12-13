"""Turn a spoken/pasted recap of a conversation into a contact, promises, tags and a follow-up draft.

Needs XAI_API_KEY, which only exists when run under 1Password:
    op run --environment <room-ai ID> -- python3 steps/recap.py <transcript.txt>

What goes to Grok: the transcript, me.md, and guest names + roles (public guest list). Nothing else.
The draft is saved with status "pending_approval": nothing is ever sent from here.
"""
import datetime
import difflib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import GROK_SENT, ROOT, TAGS, connect, load_config, run_main  # noqa: E402
from rank_guests import rank_batch_grok, scrub  # noqa: E402

S = {"type": ["string", "null"]}  # a string, or null when it wasn't said

SYSTEM = """You turn my quick recap of a conversation at an event into structured notes and a follow-up email.
Call save_recap exactly once.
Field meanings ("I" = me, the author of the recap; "they" = the person I met). Keep directions straight:
- why.building: what THEY are building. why.ask: what THEY asked of me or are looking for.
- why.offer: what I can do for THEM (help, expertise, something I can show or share). Never put their offers to me here.
- why.intros: introductions I could make FOR them (to people I know). An intro they offered me is NOT one of these:
  it is a them_to_me promise and the "Intro owed to me" tag.
- hook: one personal, non-business detail to open the email with, as plain text without quotes.
- next.suggested_send_time: your recommendation (e.g. "tonight", "tomorrow morning", "Monday 9am"), based on
  priority and any deadlines. This one is a suggestion, so always fill it.
Hard rules:
- Use null for anything that was not said (except suggested_send_time). Never invent names, companies, numbers, dates or contact details.
- reach (email, phone, telegram, linkedin_handle): only if literally said in the recap.
- language: "ru" if the person speaks Russian / the recap says so, "en" if English, null if unclear.
- promises: every commitment, with direction me_to_them (I promised) or them_to_me (they promised).
  due_date as YYYY-MM-DD only if a date or relative day was said (resolve it against TODAY), else null.
- matched_guest: if the person is clearly someone on GUEST LIST (allow for typos and speech-to-text errors,
  use company/context to disambiguate), give that exact name from the list. Otherwise null. Do not stretch.
- suggested_tags: only from the allowed list, only ones the recap supports.
- next.priority: P1 (follow up today), P2 (this week), P3 (someday). warmth: hot / warm / cool.
- draft: a follow-up email in MY voice (see MY PROFILE), in the person's language (Russian if language is ru).
  Subject line plus a body of 4-6 sentences. Open with the hook. Include every promised next step with its date.
  No fluff, no "great to meet you" filler, no made-up facts. Sign with my first name if MY PROFILE gives one."""

TOOL = {
    "type": "function",
    "function": {
        "name": "save_recap",
        "description": "Save structured notes and a follow-up draft for one person I met.",
        "parameters": {
            "type": "object",
            "properties": {
                "who": {"type": "object", "properties": {
                    "name": S, "company": S, "role": S, "stage": S, "city": S,
                    "language": {"type": ["string", "null"], "enum": ["en", "ru", None]},
                }, "required": ["name", "company", "role", "stage", "city", "language"]},
                "matched_guest": S,
                "why": {"type": "object", "properties": {
                    "building": S, "ask": S, "offer": S,
                    "intros": {"type": "array", "items": {"type": "string"}},
                }, "required": ["building", "ask", "offer", "intros"]},
                "promises": {"type": "array", "items": {"type": "object", "properties": {
                    "direction": {"type": "string", "enum": ["me_to_them", "them_to_me"]},
                    "what": {"type": "string"}, "due_date": S,
                }, "required": ["direction", "what", "due_date"]}},
                "hook": S,
                "reach": {"type": "object", "properties": {
                    "email": S, "phone": S, "telegram": S, "linkedin_handle": S,
                }, "required": ["email", "phone", "telegram", "linkedin_handle"]},
                "next": {"type": "object", "properties": {
                    "priority": {"type": "string", "enum": ["P1", "P2", "P3"]},
                    "warmth": {"type": "string", "enum": ["hot", "warm", "cool"]},
                    "suggested_send_time": S,
                }, "required": ["priority", "warmth", "suggested_send_time"]},
                "suggested_tags": {"type": "array", "items": {"type": "string", "enum": TAGS}},
                "draft": {"type": "object", "properties": {
                    "subject": {"type": "string"}, "body": {"type": "string"},
                }, "required": ["subject", "body"]},
            },
            "required": ["who", "matched_guest", "why", "promises", "hook", "reach", "next", "suggested_tags", "draft"],
        },
    },
}


def nz(v):
    """Normalize 'null'-ish model output to None."""
    if v is None:
        return None
    v = str(v)
    if re.search(r"\\u[0-9a-fA-F]{4}", v):  # model sometimes double-escapes non-ASCII (Cyrillic)
        v = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), v)
    v = v.strip().strip('"“”«»').strip()
    return None if v.lower() in ("", "null", "none", "n/a", "unknown") else v


def match_guest(said_name, grok_pick, guests):
    """Grok's pick must exist on the list and resemble the name said; else fall back to local fuzzy match."""
    by_name = {}
    for g in guests:
        by_name.setdefault(g["name"].lower(), g)
    said = (said_name or "").lower()
    if not said:
        return None, "no name in the recap"

    def plausible(full):
        tokens = [t for t in re.split(r"[\s\-]+", said) if len(t) >= 3]
        return any(t in full for t in tokens) or difflib.SequenceMatcher(None, said, full).ratio() >= 0.75

    if grok_pick and grok_pick.lower() in by_name and plausible(grok_pick.lower()):
        return by_name[grok_pick.lower()], f"Grok matched \"{grok_pick}\""
    close = difflib.get_close_matches(said, list(by_name), n=1, cutoff=0.85)
    if close:
        return by_name[close[0]], f"fuzzy match \"{by_name[close[0]]['name']}\""
    return None, "not on the guest list"


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: recap.py <transcript.txt>")
    transcript = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
    if not transcript:
        sys.exit("ERROR: empty recap")

    key = os.environ.get("XAI_API_KEY")
    if not key:
        sys.exit("ERROR: XAI_API_KEY is not set. Run this under: op run --environment <room-ai ID> -- ...")
    print("XAI_API_KEY present (injected by 1Password, value not shown)")

    cfg = load_config()
    model = cfg.get("model", "grok-4.7")
    me = (ROOT / "me.md").read_text().strip()
    con = connect()
    guests = [dict(r) for r in con.execute("SELECT * FROM guests ORDER BY name")]
    guest_list = "\n".join(f"{g['name']} ({g['role']})" for g in guests)  # names and roles only
    today = datetime.date.today()

    from openai import OpenAI
    client = OpenAI(api_key=key, base_url="https://api.x.ai/v1", timeout=120)
    print(f"Reading the recap with {model} ({len(transcript)} chars, {len(guests)} guest names for matching)")
    msgs = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": (
            f"TODAY: {today.isoformat()} ({today.strftime('%A')})\n\nMY PROFILE:\n{me}\n\n"
            f"ALLOWED TAGS: {', '.join(TAGS)}\n\nGUEST LIST (name and role only):\n{guest_list}\n\n"
            f"MY RECAP:\n{transcript}")},
    ]
    GROK_SENT.append(json.dumps(msgs, ensure_ascii=False))  # kept for the leak check
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=msgs,
            tools=[TOOL],
            tool_choice={"type": "function", "function": {"name": "save_recap"}},
        )
        msg = resp.choices[0].message
        raw = msg.tool_calls[0].function.arguments if msg.tool_calls else re.search(r"\{.*\}", msg.content or "", re.S).group(0)
        r = json.loads(raw)
    except Exception as e:  # noqa: BLE001
        sys.exit("ERROR: Grok call failed: " + scrub(f"{type(e).__name__}: {e}", key)[:400])

    who, why, reach, nxt = (r.get(k) or {} for k in ("who", "why", "reach", "next"))
    name = nz(who.get("name"))
    print(f"Who: {name or '(no name said)'}" + (f", {nz(who.get('role'))}" if nz(who.get("role")) else "")
          + (f" @ {nz(who.get('company'))}" if nz(who.get("company")) else ""))

    guest, how = match_guest(name, nz(r.get("matched_guest")), guests)
    print(f"Guest list: {how}")
    if guest and not name:
        name = guest["name"]

    tags = [t for t in dict.fromkeys(r.get("suggested_tags") or []) if t in TAGS]
    if guest and guest.get("role") in ("host", "speaker") and "Speaker or host" not in tags:
        tags.append("Speaker or host")
    promises = [p for p in (r.get("promises") or []) if p.get("direction") in ("me_to_them", "them_to_me") and nz(p.get("what"))]
    draft = r.get("draft") or {}
    priority = nxt.get("priority") if nxt.get("priority") in ("P1", "P2", "P3") else "P2"
    warmth = nxt.get("warmth") if nxt.get("warmth") in ("hot", "warm", "cool") else "warm"
    language = nz(who.get("language"))
    language = language if language in ("en", "ru") else None

    with con:
        cur = con.execute(
            """INSERT INTO contacts (guest_id, name, company, role, stage, city, language, building, ask, offer, intros,
                   hook, email, phone, telegram, linkedin_handle, priority, warmth, suggested_send_time, transcript)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (guest["id"] if guest else None, name, nz(who.get("company")), nz(who.get("role")), nz(who.get("stage")),
             nz(who.get("city")), language, nz(why.get("building")), nz(why.get("ask")), nz(why.get("offer")),
             json.dumps([i for i in (why.get("intros") or []) if nz(i)], ensure_ascii=False), nz(r.get("hook")),
             nz(reach.get("email")), nz(reach.get("phone")), nz(reach.get("telegram")), nz(reach.get("linkedin_handle")),
             priority, warmth, nz(nxt.get("suggested_send_time")), transcript),
        )
        cid = cur.lastrowid
        con.executemany("INSERT INTO promises (contact_id, direction, what, due_date) VALUES (?,?,?,?)",
                        [(cid, p["direction"], nz(p["what"]), nz(p.get("due_date"))) for p in promises])
        con.executemany("INSERT OR IGNORE INTO tags (contact_id, tag, status, source) VALUES (?,?,'suggested','grok')",
                        [(cid, t) for t in tags])
        con.execute("INSERT INTO drafts (contact_id, subject, body, status) VALUES (?,?,?,'pending_approval')",
                    (cid, nz(draft.get("subject")) or "", nz(draft.get("body")) or ""))
    mine = sum(p["direction"] == "me_to_them" for p in promises)
    print(f"Saved contact #{cid}: {mine} promise(s) from me, {len(promises) - mine} from them, "
          f"{len(tags)} suggested tag(s), draft pending approval")

    if guest:  # the recap becomes their bio, then re-score so they rise in the ranked list
        bits = [f"Met today. {nz(why.get('building')) or ''}".strip(),
                f"Their ask: {nz(why.get('ask'))}" if nz(why.get("ask")) else "",
                f"I can offer: {nz(why.get('offer'))}" if nz(why.get("offer")) else ""]
        bio = " ".join(b for b in bits if b)
        with con:
            con.execute(
                "UPDATE guests SET bio = ?, company = COALESCE(NULLIF(company, ''), ?, ''), title = COALESCE(NULLIF(title, ''), ?, '') WHERE id = ?",
                (bio, nz(who.get("company")), nz(who.get("role")), guest["id"]))
        g = dict(con.execute("SELECT * FROM guests WHERE id = ?", (guest["id"],)).fetchone())
        try:
            row = next(x for x in rank_batch_grok(client, model, me, [g]) if x.get("id") == g["id"])
            with con:
                con.execute("INSERT OR REPLACE INTO rankings (guest_id, score, why_meet, opener, headline) VALUES (?,?,?,?,?)",
                            (g["id"], max(0, min(100, int(row.get("score", 0)))), row.get("why_meet", ""),
                             row.get("opener", ""), row.get("headline", "")))
            print(f"Re-scored {g['name']}: {row.get('score')} (marked met today)")
        except Exception as e:  # noqa: BLE001
            print("  re-score failed: " + scrub(f"{type(e).__name__}: {e}", key)[:200])

    print(f"::contact {cid}")


if __name__ == "__main__":
    run_main("recap", main)
