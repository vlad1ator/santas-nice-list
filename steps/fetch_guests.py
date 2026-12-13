"""Load a guest list into room.db. Needs NO secrets and makes no network calls.

Accepts:
  - samples/demo_guests.json                 {"guests": [ {...}, ... ]}
  - Luma Orbit "Export CSVs"            luma-people-*.csv (also luma-appearances-*.csv)
  - Luma Orbit "Copy JSON"              {"events": {...}, "people": {id: {...}}}
  - window.__lumaOrbit dump             {"event": {...}, "hosts": [...], "guests": [...]}
  - any CSV/JSON list with a name column

Keeps public fields only: name, bio, company, title, website, twitter, profile_url.
LinkedIn (and Instagram) are dropped on purpose.

Usage: python3 steps/fetch_guests.py [file ...]    (default: samples/demo_guests.json)
"""
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import GUEST_FIELDS, ROOT, connect, run_main  # noqa: E402

# source column -> our field. First match wins.
ALIASES = {
    "id": ["id", "person_id", "api_id", "username"],
    "name": ["name", "full_name"],
    "bio": ["bio", "bio_short", "about", "description"],
    "company": ["company", "organization", "org", "employer"],
    "title": ["title", "job_title", "role_title", "position"],
    "website": ["website", "url_website", "site"],
    "twitter": ["twitter", "x_twitter", "x", "twitter_handle"],
    "profile_url": ["profile_url", "luma_profile", "luma_url", "profile"],
}


def clean(v):
    return re.sub(r"\s+", " ", str(v)).strip() if v is not None else ""


def normalize(rec):
    out = {}
    lower = {str(k).lower(): v for k, v in rec.items()}
    for field, keys in ALIASES.items():
        out[field] = next((clean(lower[k]) for k in keys if clean(lower.get(k))), "")
    if not out["id"]:
        key = out["profile_url"] or out["name"].lower()
        out["id"] = "g_" + hashlib.sha1(key.encode()).hexdigest()[:10]
    out["role"] = detect_role(lower)
    return out


ROLE_RANK = {"host": 2, "speaker": 1, "guest": 0}


def detect_role(lower):
    """host / speaker / guest, from Luma Orbit's roles ({event: role} or "host; guest") or a role column."""
    roles = lower.get("roles")
    vals = list(roles.values()) if isinstance(roles, dict) else re.split(r"[;,|]", str(roles or ""))
    vals += [str(lower.get("role") or ""), str(lower.get("_role") or "")]
    vals = [v.strip().lower() for v in vals if v and v.strip()]
    if "host" in vals:
        return "host"
    if any("speaker" in v or "sponsor" in v for v in vals):
        return "speaker"
    return "guest"


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    cols = {c.lower() for c in (rows[0].keys() if rows else [])}
    if "name" not in cols:
        print(f"  skip {path.name}: no 'name' column (looks like luma-events.csv, not a people list)")
        return []
    return rows


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, list):
        return data
    rows = []
    if isinstance(data.get("hosts"), list):  # window.__lumaOrbit
        rows += [dict(h, _role="host") for h in data["hosts"] if isinstance(h, dict)]
    people = data.get("guests", data.get("people", []))
    if isinstance(people, dict):  # Luma Orbit "Copy JSON": {id: person}
        people = list(people.values())
    rows += people
    return rows


def load_file(path):
    path = Path(path)
    if not path.is_absolute():
        path = (Path.cwd() / path) if (Path.cwd() / path).exists() else ROOT / path
    if not path.exists():
        sys.exit(f"ERROR: file not found: {path}")
    rows = read_csv(path) if path.suffix.lower() == ".csv" else read_json(path)
    print(f"  read {len(rows)} rows from {path.name}")
    return [dict(normalize(r), source=path.name) for r in rows if isinstance(r, dict)]


def main(files):
    guests = {}
    for f in files:
        for g in load_file(f):
            if not g["name"]:
                continue
            prev = guests.get(g["id"])
            if prev:  # merge: keep any non-empty field we already had
                for k in GUEST_FIELDS:
                    if k != "role":
                        prev[k] = prev[k] or g[k]
                if ROLE_RANK[g["role"]] > ROLE_RANK[prev["role"]]:
                    prev["role"] = g["role"]
            else:
                guests[g["id"]] = g

    if not guests:
        sys.exit("ERROR: no guests found in that file (room.db left unchanged)")

    con = connect()
    with con:
        con.execute("DELETE FROM rankings")
        con.execute("DELETE FROM guests")
        con.executemany(
            "INSERT INTO guests (id, name, bio, company, title, website, twitter, profile_url, role, source) "
            "VALUES (:id, :name, :bio, :company, :title, :website, :twitter, :profile_url, :role, :source)",
            list(guests.values()),
        )
    with_bio = sum(1 for g in guests.values() if g["bio"] or g["title"] or g["company"])
    hosts = [g["name"] for g in guests.values() if g["role"] == "host"]
    speakers = sum(1 for g in guests.values() if g["role"] == "speaker")
    print(f"Loaded {len(guests)} guests into room.db ({with_bio} with bio/role, {len(guests) - with_bio} name only)")
    print(f"Hosts: {len(hosts)}" + (f" ({', '.join(hosts)})" if hosts else "") + (f"; speakers/sponsors: {speakers}" if speakers else ""))


if __name__ == "__main__":
    run_main("fetch_guests", lambda: main(sys.argv[1:] or ["samples/demo_guests.json"]))
