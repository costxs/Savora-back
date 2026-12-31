"""Envio de email.

Configure UMA das opções no ambiente (Render > Environment):
- BREVO_API_KEY: API HTTP do Brevo. Funciona com um remetente verificado (até um Gmail), sem domínio próprio.
- RESEND_API_KEY: API HTTP do Resend. Precisa de domínio próprio verificado para enviar a qualquer pessoa.
  (O Render bloqueia SMTP no plano grátis, por isso as APIs HTTP são as recomendadas.)
- SMTP_HOST, SMTP_PORT (465 ou 587), SMTP_USER, SMTP_PASSWORD: qualquer servidor SMTP.
MAIL_FROM define o remetente, ex.: "Savora <nao-responda@seudominio.com.br>".
Com o Brevo basta o nome (MAIL_FROM=Savora): o email vem do remetente verificado na conta.
MAIL_OUTBOX_FILE grava os emails num arquivo em vez de enviar. Só para testes locais.
"""

import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import parseaddr

log = logging.getLogger("pdv.mail")


def configured() -> bool:
    return any(os.environ.get(k) for k in ("BREVO_API_KEY", "RESEND_API_KEY", "SMTP_HOST", "MAIL_OUTBOX_FILE"))


def _mask(email: str) -> str:
    name, _, domain = email.partition("@")
    return f"{name[:2]}***@{domain}"


def _post_json(url: str, body: dict, headers: dict) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "savora-backend", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
    except urllib.error.HTTPError as error:
        # O corpo da resposta diz o motivo (remetente não verificado, chave inválida...). Não contém a chave.
        detail = error.read()[:300].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {error.code}: {detail}") from None


_brevo_verified: str | None = None


def _brevo_sender(key: str) -> str:
    """Primeiro remetente ativo da conta Brevo (guardado em memória): basta MAIL_FROM=Savora."""
    global _brevo_verified
    if _brevo_verified is None:
        request = urllib.request.Request("https://api.brevo.com/v3/senders",
                                         headers={"api-key": key, "Accept": "application/json", "User-Agent": "savora-backend"})
        with urllib.request.urlopen(request, timeout=15) as response:
            senders = json.load(response).get("senders", [])
        active = [s["email"] for s in senders if s.get("active")]
        if not active:
            raise RuntimeError("nenhum remetente verificado no Brevo")
        _brevo_verified = active[0]
    return _brevo_verified


def send(to: str, subject: str, text: str, html: str) -> None:
    """Roda em segundo plano: a resposta da API não espera o envio, nem revela se a conta existe."""
    sender = os.environ.get("MAIL_FROM", "Savora <onboarding@resend.dev>")
    try:
        if outbox := os.environ.get("MAIL_OUTBOX_FILE"):
            with open(outbox, "a", encoding="utf-8") as f:
                f.write(json.dumps({"to": to, "subject": subject, "text": text}, ensure_ascii=False) + "\n")
        elif key := os.environ.get("BREVO_API_KEY"):
            name, address = parseaddr(sender)
            if "@" not in address:  # só o nome (ex.: MAIL_FROM=Savora): usa o email verificado no Brevo
                name, address = name or address or "Savora", _brevo_sender(key)
            body = {"sender": {"name": name or "Savora", "email": address}, "to": [{"email": to}],
                    "subject": subject, "textContent": text, "htmlContent": html}
            _post_json("https://api.brevo.com/v3/smtp/email", body, {"api-key": key})
        elif key := os.environ.get("RESEND_API_KEY"):
            body = {"from": sender, "to": [to], "subject": subject, "text": text, "html": html}
            _post_json("https://api.resend.com/emails", body, {"Authorization": f"Bearer {key}"})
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
    except Exception as error:
        log.error("Falha ao enviar email para %s: %s", _mask(to), error)
