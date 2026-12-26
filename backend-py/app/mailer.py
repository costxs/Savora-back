"""Envio de email.

Configure UMA das opções no ambiente (Render > Environment):
- RESEND_API_KEY: usa a API HTTP do Resend (recomendado no Render, que bloqueia SMTP no plano grátis).
- SMTP_HOST, SMTP_PORT (465 ou 587), SMTP_USER, SMTP_PASSWORD: qualquer servidor SMTP.
MAIL_FROM define o remetente, ex.: "Savora <nao-responda@seudominio.com.br>".
MAIL_OUTBOX_FILE grava os emails num arquivo em vez de enviar. Só para testes locais.
"""

import json
import logging
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("pdv.mail")


def configured() -> bool:
    return any(os.environ.get(k) for k in ("RESEND_API_KEY", "SMTP_HOST", "MAIL_OUTBOX_FILE"))


def _mask(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def send(to: str, subject: str, text: str, html: str) -> None:
    """Roda em segundo plano: a resposta da API não espera o envio, nem revela se a conta existe."""
    sender = os.environ.get("MAIL_FROM", "Savora <onboarding@resend.dev>")
    try:
        if outbox := os.environ.get("MAIL_OUTBOX_FILE"):
            with open(outbox, "a", encoding="utf-8") as f:
                f.write(json.dumps({"to": to, "subject": subject, "text": text}, ensure_ascii=False) + "\n")
        elif key := os.environ.get("RESEND_API_KEY"):
            body = {"from": sender, "to": [to], "subject": subject, "text": text, "html": html}
            request = urllib.request.Request(
                "https://api.resend.com/emails",
                data=json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                         "User-Agent": "savora-backend"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        else:
            message = EmailMessage()
            message["From"], message["To"], message["Subject"] = sender, to, subject
            message.set_content(text)
            message.add_alternative(html, subtype="html")
            host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587"))
            context = ssl.create_default_context()
            if port == 465:
                server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
            else:
                server = smtplib.SMTP(host, port, timeout=15)
                server.starttls(context=context)
            with server:
                if user := os.environ.get("SMTP_USER"):
                    server.login(user, os.environ.get("SMTP_PASSWORD", ""))
                server.send_message(message)
        log.info("Email enviado para %s", _mask(to))
    except Exception:
        log.exception("Falha ao enviar email para %s", _mask(to))
