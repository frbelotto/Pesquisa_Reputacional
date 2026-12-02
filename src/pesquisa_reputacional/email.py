"""Envio por e-mail dos relatórios de pesquisa por produto."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from pathlib import Path

from .config import Config

LOGGER = logging.getLogger(__name__)


def _parse_addresses(raw: str | None) -> list[str]:
    """Separa endereços por vírgula ou ponto e vírgula, removendo vazios e duplicatas."""
    if not raw:
        return []
    addresses: list[str] = []
    seen: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            addresses.append(cleaned)
    return addresses


def _merge_recipients(*groups: list[str]) -> list[str]:
    """Combina listas de destinatários sem duplicatas (case-insensitive)."""
    recipients: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for address in group:
            key = address.casefold()
            if key not in seen:
                seen.add(key)
                recipients.append(address)
    return recipients


def _build_body(responsible_name: str, signature: str) -> str:
    """Monta o corpo do e-mail com assinatura opcional configurada."""
    cleaned_signature = signature.strip()
    closing = f"Atenciosamente,\n{cleaned_signature}\n" if cleaned_signature else "Atenciosamente,\n"
    return (
        f"Prezados,\n\n"
        f"Segue a apuração mensal de marcas sob responsabilidade de {responsible_name},\n"
        f"referente ao período analisado.\n\n"
        f"Solicitamos que avalie se alguma das notícias identificadas tem relevância para\n"
        f"seu negócio.\n\n"
        f"{closing}"
    )


def send_report(
    report_path: Path,
    product: str,
    responsible_name: str,
    responsible_email: str,
    config: Config,
) -> None:
    """Envia o relatório de um produto ao respectivo responsável."""
    if not config.email_sender or not config.smtp_host or config.smtp_port is None:
        raise ValueError(
            "Configuração SMTP incompleta para envio de e-mail "
            "(verifique EMAIL_SENDER, SMTP_HOST e SMTP_PORT)."
        )

    to_addresses = _parse_addresses(responsible_email)
    if not to_addresses:
        raise ValueError(f"No valid recipient email configured for product: {product}")
    cc_addresses = _parse_addresses(config.email_cc)

    message = EmailMessage()
    message["Subject"] = f"Apuração mensal de marcas - {product}"
    message["From"] = config.email_sender
    message["To"] = ", ".join(to_addresses)
    if cc_addresses:
        message["Cc"] = ", ".join(cc_addresses)
    message.set_content(_build_body(responsible_name, config.email_signature))
    message.add_attachment(
        report_path.read_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=report_path.name,
    )

    recipients = _merge_recipients(to_addresses, cc_addresses)
    try:
        with smtplib.SMTP(host=config.smtp_host, port=config.smtp_port) as smtp:
            smtp.send_message(message, from_addr=config.email_sender, to_addrs=recipients)
    except (smtplib.SMTPException, OSError) as exc:
        LOGGER.error(
            "Falha ao enviar e-mail do produto %s via %s:%d: %s",
            product,
            config.smtp_host,
            config.smtp_port,
            exc,
        )
        raise

    LOGGER.info(
        "E-mail do produto %s enviado para %s (cópia: %s)",
        product,
        ", ".join(to_addresses),
        ", ".join(cc_addresses) if cc_addresses else "nenhuma",
    )
