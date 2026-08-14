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
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
ALERT_EMAIL_TO = os.environ.get("ALERT_EMAIL_TO", "").strip()

REQUIRED_VARS = {
    "SMTP_HOST": SMTP_HOST,
    "SMTP_USERNAME": SMTP_USERNAME,
    "SMTP_PASSWORD": SMTP_PASSWORD,
    "ALERT_EMAIL_TO": ALERT_EMAIL_TO,
}


def send_email(subject, body, html_body=None):
    """Send subject/body over SMTP. Pass html_body too for an HTML+plain-text
    multipart message (clients that can't render HTML fall back to `body`)."""
    missing = [name for name, value in REQUIRED_VARS.items() if not value]
    if missing:
        # ::warning:: is a GitHub Actions annotation — shows up on the run
        # summary page, not just buried in the step log.
        print(f"::warning::Email not sent — missing secret(s): {', '.join(missing)}")
        return False

    if html_body:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(body, "plain"))
        msg.attach(MIMEText(html_body, "html"))
    else:
        msg = MIMEText(body, "plain")

    msg["Subject"] = subject
    msg["From"] = SMTP_USERNAME
    msg["To"] = ALERT_EMAIL_TO

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.sendmail(SMTP_USERNAME, [ALERT_EMAIL_TO], msg.as_string())
        print(f"  [+] Email sent: {subject}")
        return True
    except (smtplib.SMTPException, OSError) as e:
        # OSError covers connection/DNS/timeout failures (socket.gaierror,
        # ConnectionRefusedError, TimeoutError, ssl.SSLError) — none of those
        # are smtplib.SMTPException subclasses, so without this they'd crash
        # the whole run instead of just failing this one notification.
        print(f"::error::Failed to send email ({type(e).__name__}): {e}")
        return False
