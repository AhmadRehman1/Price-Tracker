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
from email.mime.text import MIMEText

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
ALERT_EMAIL_TO = os.environ.get("ALERT_EMAIL_TO", "").strip()


def send_email(subject, body):
    if not all([SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD, ALERT_EMAIL_TO]):
        print("  [!] Email not configured (missing SMTP_HOST/SMTP_USERNAME/"
              "SMTP_PASSWORD/ALERT_EMAIL_TO) — skipping notification.")
        return False

    msg = MIMEText(body)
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
    except smtplib.SMTPException as e:
        print(f"  [!] Failed to send email: {e}")
        return False
