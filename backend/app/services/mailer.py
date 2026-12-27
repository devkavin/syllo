"""Sends plain-text email through any provider that offers SMTP."""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from backend.app.config import Settings

logger = logging.getLogger(__name__)


def send_email(settings: Settings, to: str, subject: str, text: str) -> None:
    """Runs after the response is sent, so a failure is logged rather than raised."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings.mail_from, to, subject
    message.set_content(text)
    tls = ssl.create_default_context()
    try:
        if settings.smtp_port == 465:
            client = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15, context=tls)
        else:
            client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15)
        with client:
            if settings.smtp_port != 465:
                client.starttls(context=tls)
            client.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        logger.error("Could not send email (%s)", type(exc).__name__)
