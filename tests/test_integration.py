"""Testes integrados ponta a ponta do fluxo main() com planilhas e mocks."""

import smtplib
from pathlib import Path
from unittest.mock import patch

import httpx2 as httpx
import pytest
from openpyxl import Workbook, load_workbook

from pesquisa_reputacional.app import main
from pesquisa_reputacional.config import Config
from pesquisa_reputacional.engines.bing import BingNewsClient


def _write_xlsx(path: Path, headers: list[str], rows: list[list[object]]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    wb.save(path)


def _sample_rss(title: str, link: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<rss version="2.0" xmlns:News="https://www.bing.com/news/search?q=teste">'
        "<channel>"
        "<item>"
        f"<title>{title}</title>"
        f"<link>{link}</link>"
        "<description>Resumo da matéria</description>"
        "<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>"
        "<News:Source>Portal Teste</News:Source>"
        "</item>"
        "</channel>"
        "</rss>"
    )


def test_main_end_to_end_saves_evaluated_excel_without_sending_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marcas = tmp_path / "marcas.xlsx"
    responsaveis = tmp_path / "responsaveis.xlsx"
    resultados = tmp_path / "Resultados"
    _write_xlsx(marcas, ["MARCA", "PRODUTO"], [["MARCA ALFA", "PRODUTO A"]])
    _write_xlsx(
        responsaveis,
        ["PRODUTO", "RESPONSAVEL", "EMAIL"],
        [["PRODUTO A", "Ana", "ana@example.com"]],
    )

    rss_xml = _sample_rss("MARCA ALFA aparece em investigação", "https://example.com/1")
    monkeypatch.setattr(
        BingNewsClient,
        "_request",
        lambda self, url: (httpx.Response(200, text=rss_xml), None),
    )

    cfg = Config(
        _env_file=None,
        input_path=marcas,
        responsible_path=responsaveis,
        output_dir=resultados,
        delay_seconds=0,
        email_enabled=False,
    )

    main(config=cfg)

    files = list(resultados.glob("pesquisa_bing_PRODUTO_A_*.xlsx"))
    assert len(files) == 1

    wb = load_workbook(files[0], read_only=True, data_only=True)
    try:
        rows = list(wb.active.iter_rows(values_only=True))
    finally:
        wb.close()

    headers = list(rows[0])
    assert headers[-2:] == ["relevância", "observação"]
    assert len(rows) == 9  # 1 header + 8 queries
    assert rows[1][headers.index("origem")] == "Portal Teste"
    assert rows[1][headers.index("relevância")] == "alta"


def test_main_saves_all_reports_before_partial_smtp_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marcas = tmp_path / "marcas.xlsx"
    responsaveis = tmp_path / "responsaveis.xlsx"
    resultados = tmp_path / "Resultados"
    _write_xlsx(marcas, ["MARCA", "PRODUTO"], [["MARCA ALFA", "PROD A, PROD B"]])
    _write_xlsx(
        responsaveis,
        ["PRODUTO", "RESPONSAVEL", "EMAIL"],
        [
            ["PROD A", "Ana", "ana@example.com"],
            ["PROD B", "Bruno", "bruno@example.com"],
        ],
    )

    rss_xml = _sample_rss("Notícia genérica", "https://example.com/2")
    monkeypatch.setattr(
        BingNewsClient,
        "_request",
        lambda self, url: (httpx.Response(200, text=rss_xml), None),
    )

    cfg = Config(
        _env_file=None,
        input_path=marcas,
        responsible_path=responsaveis,
        output_dir=resultados,
        delay_seconds=0,
        email_enabled=True,
        email_sender="sender@example.com",
        smtp_host="smtp.example.com",
        smtp_port=2525,
    )

    sent_products: list[str] = []

    def fake_send_report(
        report_path: Path,
        product: str,
        responsible_name: str,
        responsible_email: str,
        config: Config,
    ) -> None:
        if product == "PROD A":
            raise smtplib.SMTPException("SMTP timeout")
        sent_products.append(product)

    with patch("pesquisa_reputacional.app.send_report", side_effect=fake_send_report):
        with pytest.raises(RuntimeError, match="PROD A: SMTP timeout"):
            main(config=cfg)

    assert len(list(resultados.glob("pesquisa_bing_PROD_A_*.xlsx"))) == 1
    assert len(list(resultados.glob("pesquisa_bing_PROD_B_*.xlsx"))) == 1
    assert sent_products == ["PROD B"]
