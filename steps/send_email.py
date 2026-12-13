"""Send ONE approved follow-up draft from Gmail.

Needs GMAIL_ADDRESS and GMAIL_APP_PASSWORD, which only exist when run under 1Password:
    op run --environment <room-send ID> -- python3 steps/send_email.py --draft-id N

- No AI in this step. Nothing goes to Grok.
- Only sends a draft whose status is "approved" (set by the server when you click Approve & send).
- DEMO_SAFE (config.json, default true): the email goes to your own GMAIL_ADDRESS instead,
  with "[for: <intended recipient>]" in the subject. Your address is never printed or stored.
- Prints only "Sent to <recipient>". Credentials are never printed, stored or returned.
"""
import argparse
import datetime
import os
import smtplib
import sys
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect, load_config, run_main  # noqa: E402


def scrub(text, *secrets):
    text = str(text)
    for s in secrets:
        if s:
            text = text.replace(s, "<concealed>")
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft-id", type=int, required=True)
    draft_id = ap.parse_args().draft_id

    con = connect()
    row = con.execute(
        "SELECT d.*, c.name AS contact_name, c.email AS contact_email FROM drafts d JOIN contacts c ON c.id = d.contact_id WHERE d.id = ?",
        (draft_id,)).fetchone()
    if not row:
        sys.exit(f"ERROR: no draft #{draft_id}")
    if row["status"] != "approved":
        sys.exit(f"ERROR: draft #{draft_id} is '{row['status']}', not approved. Nothing sent.")
    to_email = (row["contact_email"] or "").strip()
    if not to_email:
        sys.exit(f"ERROR: no email address for {row['contact_name']}. Nothing sent.")

    sender = os.environ.get("GMAIL_ADDRESS")
    password = os.environ.get("GMAIL_APP_PASSWORD")
    if not sender or not password:
        sys.exit("ERROR: Gmail credentials not set. Run under: op run --environment <room-send ID> -- ...")
    print("GMAIL_ADDRESS and GMAIL_APP_PASSWORD present (injected by 1Password, values not shown)")

    demo_safe = bool(load_config().get("demo_safe", True))
    intended = f"{row['contact_name']} <{to_email}>"
    msg = EmailMessage()
    msg["From"] = sender
    if demo_safe:
        msg["To"] = sender
        msg["Subject"] = f"{row['subject']} [for: {intended}]"
        shown_to, stored_to = f"you (DEMO_SAFE copy, for: {intended})", f"me (DEMO_SAFE, for: {intended})"
    else:
        msg["To"] = to_email
        msg["Subject"] = row["subject"]
        shown_to = stored_to = intended
    msg.set_content(row["body"])

    now = datetime.datetime.now().isoformat(" ", "seconds")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
            smtp.login(sender, password)
            smtp.send_message(msg)
    except Exception as e:  # noqa: BLE001
        err = scrub(f"{type(e).__name__}: {e}", sender, password)[:200]
        with con:
            con.execute("UPDATE drafts SET status = 'failed', error = ? WHERE id = ?", (err, draft_id))
        sys.exit(f"ERROR: send failed ({err})")

    with con:
        con.execute("UPDATE drafts SET status = 'sent', sent_at = ?, sent_to = ?, error = NULL WHERE id = ?",
                    (now, stored_to, draft_id))
    print(f"Sent to {shown_to}")
    return f"draft #{draft_id} sent" + (" (DEMO_SAFE)" if demo_safe else "")


if __name__ == "__main__":
    run_main("send_email", main)
