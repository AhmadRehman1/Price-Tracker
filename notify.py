"""
Shared email alerting. Uses plain SMTP so it works with Gmail, Outlook,
or any other provider's app-password/SMTP login — no extra service needed.

Required environment variables (set as GitHub Actions secrets):
  SMTP_HOST      e.g. smtp.gmail.com
  SMTP_PORT      e.g. 587
  SMTP_USERNAME  the account you're sending from
  SMTP_PASSWORD  an app password (NOT your normal account password)
  ALERT_EMAIL_TO where alerts get sent (can be the same address)
"""

import os
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
ALERT_EMAIL_TO = os.environ.get("ALERT_EMAIL_TO", "").strip()
SENDER_NAME = "Hidden Gem Deals"

REQUIRED_VARS = {
    "SMTP_HOST": SMTP_HOST,
    "SMTP_USERNAME": SMTP_USERNAME,
    "SMTP_PASSWORD": SMTP_PASSWORD,
    "ALERT_EMAIL_TO": ALERT_EMAIL_TO,
}


def build_message(subject, body, html_body=None, images=None):
    """Plain text, plus optionally the HTML version and the photos it shows.
    `images` is {content id: jpeg bytes}, matching the HTML's cid: links."""
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())  # a line break here is an error
    msg["From"] = formataddr((SENDER_NAME, SMTP_USERNAME))
    msg["To"] = ALERT_EMAIL_TO
    msg["Date"] = formatdate()
    msg["Message-ID"] = make_msgid(domain="deal-finder")
    msg.set_content(body, cte="quoted-printable")
    if html_body:
        msg.add_alternative(html_body, subtype="html", cte="quoted-printable")
        html_part = msg.get_payload()[-1]
        for cid, data in (images or {}).items():
            html_part.add_related(data, "image", "jpeg", cid=f"<{cid}>", disposition="inline")
    return msg


def send_email(subject, body, html_body=None, images=None):
    """Send an email over SMTP. Returns whether it was sent."""
    missing = [name for name, value in REQUIRED_VARS.items() if not value]
    if missing:
        # ::warning:: is a GitHub Actions annotation — shows up on the run
        # summary page, not just buried in the step log.
        print(f"::warning::Email not sent — missing secret(s): {', '.join(missing)}")
        return False

    msg = build_message(subject, body, html_body, images)
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.send_message(msg, from_addr=SMTP_USERNAME, to_addrs=[ALERT_EMAIL_TO])
        print(f"  [+] Email sent: {subject}")
        return True
    except (smtplib.SMTPException, OSError) as e:
        # OSError covers connection/DNS/timeout failures (socket.gaierror,
        # ConnectionRefusedError, TimeoutError, ssl.SSLError) — none of those
        # are smtplib.SMTPException subclasses, so without this they'd crash
        # the whole run instead of just failing this one notification.
        print(f"::error::Failed to send email ({type(e).__name__}): {e}")
        return False
