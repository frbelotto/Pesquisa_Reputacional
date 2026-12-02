"""Fluxo da aplicação para pesquisa reputacional no Bing News."""

from __future__ import annotations

import logging
import smtplib
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from tqdm.auto import tqdm

from .config import BRAZIL_TZ, Config, ConfigError, load_config
from .email import send_report
from .engines.bing import BingNewsClient
from .evaluator import BrandMentionEvaluator, RecordEvaluator
from .model import NewsRecord
from .reports import save_product_results

LOGGER = logging.getLogger(__name__)

MARCA_COLUMN = "MARCA"
PRODUTO_COLUMN = "PRODUTO"
RESPONSIBLE_COLUMN = "RESPONSAVEL"
EMAIL_COLUMN = "EMAIL"
REPUTATION_TERMS = (
    "acusada",
    "corrupção",
    "denuncia",
    "investigada",
    "condenada",
    "assédio",
    "fraude",
    "Recuperação Judicial",
)


def _normalize_brand(brand: str) -> str:
    """Normaliza o nome da marca removendo separadores, aspas e espaços extras."""
    cleaned = brand.replace(",", " ").replace(";", " ").replace('"', " ")
    return " ".join(cleaned.split())


def _read_workbook_rows(
    path: Path, required_columns: tuple[str, ...], not_found_label: str, missing_msg: str
) -> list[dict[str, Any]]:
    """Lê as linhas de uma planilha Excel validando a presença das colunas obrigatórias."""
    if not path.is_file():
        raise FileNotFoundError(f"{not_found_label}: {path}")

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        header_row = next(rows_iter, None)
        headers = [
            str(col).strip() if col is not None else ""
            for col in (header_row or ())
        ]
        missing = [column for column in required_columns if column not in headers]
        if missing:
            raise ValueError(f"{missing_msg}: {', '.join(missing)}")

        indices = {column: headers.index(column) for column in required_columns}
        records: list[dict[str, Any]] = []
        for row in rows_iter:
            records.append({
                column: row[idx] if idx < len(row) else None
                for column, idx in indices.items()
            })
        return records
    finally:
        workbook.close()


def read_brand_products(path: Path) -> dict[str, list[str]]:
    """Lê as marcas e seus produtos separados por vírgula na planilha de entrada."""
    rows = _read_workbook_rows(
        path,
        (MARCA_COLUMN, PRODUTO_COLUMN),
        "Input workbook not found",
        "The workbook must contain columns",
    )
    result: dict[str, list[str]] = {}
    for row in rows:
        brand_value = row[MARCA_COLUMN]
        products_value = row[PRODUTO_COLUMN]
        if brand_value is None or products_value is None:
            continue
        brand = " ".join(str(brand_value).split()).upper()
        products = [
            " ".join(product.split()).upper()
            for product in str(products_value).replace(";", ",").split(",")
            if product.strip()
        ]
        if not brand or not products:
            continue
        result.setdefault(brand, [])
        result[brand].extend(product for product in products if product not in result[brand])
    return result


def read_responsibles(path: Path) -> dict[str, tuple[str, str]]:
    """Lê a planilha que relaciona produtos e responsáveis."""
    rows = _read_workbook_rows(
        path,
        (PRODUTO_COLUMN, RESPONSIBLE_COLUMN, EMAIL_COLUMN),
        "Responsible workbook not found",
        "The responsible workbook must contain columns",
    )
    result: dict[str, tuple[str, str]] = {}
    for row in rows:
        product = row[PRODUTO_COLUMN]
        name = row[RESPONSIBLE_COLUMN]
        email = row[EMAIL_COLUMN]
        if product is None or name is None or email is None:
            continue
        normalized_product = " ".join(str(product).split()).upper()
        normalized_name = " ".join(str(name).split())
        normalized_email = str(email).strip()
        if not normalized_product or not normalized_name or not normalized_email:
            continue
        result[normalized_product] = (normalized_name, normalized_email)
    return result


def make_queries(brands: list[str]) -> list[tuple[str, str, str]]:
    """Cria uma consulta para cada marca e termo fixo de reputação."""
    return [
        (brand, term, f'"{_normalize_brand(brand)}" "{term}"')
        for brand in brands
        for term in REPUTATION_TERMS
    ]


def collect(
    queries: list[tuple[str, str, str]], client: BingNewsClient
) -> list[NewsRecord]:
    """Executa as consultas em sequência e adiciona os metadados da coleta."""
    records: list[NewsRecord] = []
    with tqdm(total=len(queries), desc="Consultas", unit="consulta") as progress:
        for brand, term, query in queries:
            collected_at = datetime.now(BRAZIL_TZ).isoformat()
            records.extend(
                article.model_copy(update={
                    "source": client.source_name,
                    "brand": brand,
                    "suffix": term,
                    "query": query,
                    "collected_at": collected_at,
                })
                for article in client.search(query)
            )
            progress.update(1)
    return sorted(
        records,
        key=lambda row: (
            str(row.brand).casefold(),
            str(row.suffix).casefold(),
            str(row.title or ""),
        ),
    )


def _setup_logging() -> None:
    """Configura o registro de eventos com data, nível e mensagem."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )


def _create_client(config: Config) -> BingNewsClient:
    """Cria o único cliente suportado para o Bing News."""
    return BingNewsClient(
        limit=config.result_limit,
        days=config.days,
        delay=config.delay_seconds,
        timeout=config.timeout_seconds,
        retries=config.retries,
    )


def main(
    config: Config | None = None,
    evaluator: RecordEvaluator | None = None,
) -> None:
    """Executa o fluxo completo de pesquisa no Bing e envio de e-mail."""
    _setup_logging()
    if config is None:
        try:
            config = load_config()
        except ConfigError as exc:
            raise SystemExit(f"Erro de configuração:\n{exc}") from None
    if not config.email_enabled:
        LOGGER.warning(
            "Envio de e-mail desativado (EMAIL_ENABLED=false). "
            "Os relatórios serão apenas salvos localmente."
        )
    brand_products = read_brand_products(config.input_path)
    responsibles = read_responsibles(config.responsible_path)
    active_products = {
        product for products in brand_products.values() for product in products
    }
    missing_products = sorted(active_products - responsibles.keys())
    if missing_products:
        raise ValueError(
            "No responsible configured for product(s): " + ", ".join(missing_products)
        )

    queries = make_queries(sorted(brand_products))
    with _create_client(config) as client:
        records = collect(queries, client)
    records = (evaluator or BrandMentionEvaluator()).evaluate(records)

    records_with_products = [
        record.model_copy(update={"product": product})
        for record in records
        for product in brand_products.get(record.brand or "", [])
    ]

    saved_reports: list[tuple[str, Path]] = []
    for product in sorted(active_products):
        product_records = [
            record for record in records_with_products if record.product == product
        ]
        product_report = save_product_results(product_records, config.output_dir, product)
        saved_reports.append((product, product_report))
        LOGGER.info("Relatório do produto %s salvo em: %s", product, product_report)

    emails_sent = 0
    email_failures: list[tuple[str, str]] = []
    for product, product_report in saved_reports:
        if config.email_enabled:
            responsible_name, responsible_email = responsibles[product]
            try:
                send_report(
                    product_report, product, responsible_name, responsible_email, config
                )
                emails_sent += 1
            except (smtplib.SMTPException, OSError, ValueError) as exc:
                email_failures.append((product, str(exc)))
                LOGGER.error(
                    "Falha no envio do produto %s (%s); prosseguindo com os demais.",
                    product,
                    exc,
                )
        else:
            LOGGER.warning(
                "Envio de e-mail ignorado para o produto %s (EMAIL_ENABLED=false).",
                product,
            )

    LOGGER.info(
        "Execução concluída: %d consulta(s), %d registro(s), %d relatório(s) salvo(s), %d e-mail(s) enviado(s), %d falha(s) de envio.",
        len(queries),
        len(records),
        len(saved_reports),
        emails_sent,
        len(email_failures),
    )
    if email_failures:
        details = "; ".join(f"{prod}: {err}" for prod, err in email_failures)
        raise RuntimeError(f"Falha ao enviar e-mail para produto(s): {details}")
