"""Testes unitários do fluxo simplificado do Bing."""

from pathlib import Path
from unittest.mock import patch

import polars as pl
import pytest

from pesquisa_reputacional.app import (
    collect,
    main,
    make_queries,
    read_brand_products,
    read_responsibles,
)
from pesquisa_reputacional.config import Config, ConfigError, load_config
from pesquisa_reputacional.email import send_report
from pesquisa_reputacional.model import NewsRecord
from pesquisa_reputacional.reports import save_product_results


class FakeBing:
    source_name = "bing"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def search(self, query: str) -> list[NewsRecord]:
        self.calls.append(query)
        return [NewsRecord.model_validate({
            "title": query,
            "http_status": 200,
            "status": "success",
        })]


def test_make_queries_uses_fixed_reputation_terms() -> None:
    queries = make_queries(["MARCA A"])

    assert len(queries) == 8
    assert queries[0] == ('MARCA A', "acusada", '"MARCA A" "acusada"')
    assert queries[-1] == (
        "MARCA A",
        "Recuperação Judicial",
        '"MARCA A" "Recuperação Judicial"',
    )


def test_make_queries_normalizes_brand_spaces_and_punctuation() -> None:
    assert make_queries(["  Marca,  Exemplo; S.A.  "])[0] == (
        "  Marca,  Exemplo; S.A.  ",
        "acusada",
        '"Marca Exemplo S.A." "acusada"',
    )


def test_read_brand_products_splits_and_normalizes_values(tmp_path: Path) -> None:
    input_path = tmp_path / "marcas.xlsx"
    pl.DataFrame({
        "MARCA": [" Casas Bahia ", "Amazon.com.br"],
        "PRODUTO": ["E2E, AFILIADOS", "afiliados"],
    }).write_excel(input_path)

    assert read_brand_products(input_path) == {
        "AMAZON.COM.BR": ["AFILIADOS"],
        "CASAS BAHIA": ["E2E", "AFILIADOS"],
    }


def test_read_responsibles_reads_product_mapping(tmp_path: Path) -> None:
    input_path = tmp_path / "responsaveis.xlsx"
    pl.DataFrame({
        "PRODUTO": [" afiliados "],
        "RESPONSAVEL": ["Ana Silva"],
        "EMAIL": ["ana@example.com"],
    }).write_excel(input_path)

    assert read_responsibles(input_path) == {
        "AFILIADOS": ("Ana Silva", "ana@example.com")
    }


def test_read_responsibles_skips_blank_cells(tmp_path: Path) -> None:
    input_path = tmp_path / "responsaveis.xlsx"
    pl.DataFrame({
        "PRODUTO": ["   ", "E2E", "AFILIADOS"],
        "RESPONSAVEL": ["Ana", "   ", "Bruno"],
        "EMAIL": ["ana@example.com", "e2e@example.com", "  "],
    }).write_excel(input_path)

    assert read_responsibles(input_path) == {}


def test_collect_runs_queries_sequentially_and_adds_metadata() -> None:
    queries = [("A", "fraude", '"A" "fraude"'), ("B", "fraude", '"B" "fraude"')]
    client = FakeBing()

    records = collect(queries, client)

    assert client.calls == ['"A" "fraude"', '"B" "fraude"']
    assert [(record.brand, record.source, record.suffix) for record in records] == [
        ("A", "bing", "fraude"),
        ("B", "bing", "fraude"),
    ]
    assert all(record.collected_at for record in records)


def test_collect_empty_queries_returns_empty_list() -> None:
    client = FakeBing()

    assert collect([], client) == []
    assert client.calls == []


def test_save_product_results_writes_expected_columns(tmp_path: Path) -> None:
    record = NewsRecord.model_validate({
        "source": "bing",
        "brand": "MARCA A",
        "product": "AFILIADOS",
        "suffix": "fraude",
        "query": '"MARCA A" "fraude"',
        "title": "Notícia",
        "status": "success",
    })

    output = save_product_results([record], tmp_path, "AFILIADOS")
    frame = pl.read_excel(output)

    assert output.name.startswith("pesquisa_bing_AFILIADOS_")
    assert frame.columns == [
        "fonte", "marca", "produto", "sufixo", "consulta", "título", "resumo",
        "origem", "data_publicação", "data_texto", "link", "data_coleta",
        "status_http", "status", "erro",
    ]


def _make_config(**overrides: object) -> Config:
    defaults: dict[str, object] = {
        "email_sender": "sender@example.com",
        "email_cc": "belotto@bb.com.br",
        "smtp_host": "smtp.example.com",
        "smtp_port": 2525,
    }
    defaults.update(overrides)
    return Config(_env_file=None, **defaults)


def test_send_report_uses_responsible_and_fixed_copy(tmp_path: Path) -> None:
    report = tmp_path / "relatorio.xlsx"
    report.write_bytes(b"excel content")
    config = _make_config()

    with patch("pesquisa_reputacional.email.smtplib.SMTP") as smtp_class:
        send_report(report, "AFILIADOS", "Ana Silva", "ana@example.com", config)

    smtp = smtp_class.return_value.__enter__.return_value
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == "ana@example.com"
    assert message["Cc"] == "belotto@bb.com.br"
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "ana@example.com",
        "belotto@bb.com.br",
    ]
    assert [part.get_filename() for part in message.iter_attachments()] == ["relatorio.xlsx"]


def test_send_report_omits_cc_when_empty(tmp_path: Path) -> None:
    report = tmp_path / "relatorio.xlsx"
    report.write_bytes(b"excel content")
    config = _make_config(email_cc="")

    with patch("pesquisa_reputacional.email.smtplib.SMTP") as smtp_class:
        send_report(report, "AFILIADOS", "Ana Silva", "ana@example.com", config)

    smtp = smtp_class.return_value.__enter__.return_value
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == "ana@example.com"
    assert message["Cc"] is None
    assert smtp.send_message.call_args.kwargs["to_addrs"] == ["ana@example.com"]


def test_send_report_splits_multiple_recipients_and_deduplicates(tmp_path: Path) -> None:
    report = tmp_path / "relatorio.xlsx"
    report.write_bytes(b"excel content")
    config = _make_config(email_cc="cc1@example.com, ANA@example.com; cc2@example.com")

    with patch("pesquisa_reputacional.email.smtplib.SMTP") as smtp_class:
        send_report(
            report,
            "AFILIADOS",
            "Ana Silva",
            "ana@example.com; bruno@example.com, ",
            config,
        )

    smtp = smtp_class.return_value.__enter__.return_value
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == "ana@example.com, bruno@example.com"
    assert message["Cc"] == "cc1@example.com, ANA@example.com, cc2@example.com"
    assert smtp.send_message.call_args.kwargs["to_addrs"] == [
        "ana@example.com",
        "bruno@example.com",
        "cc1@example.com",
        "cc2@example.com",
    ]


def test_send_report_rejects_empty_recipient(tmp_path: Path) -> None:
    report = tmp_path / "relatorio.xlsx"
    report.write_bytes(b"excel content")
    config = _make_config()

    with pytest.raises(ValueError, match="No valid recipient email"):
        send_report(report, "AFILIADOS", "Ana Silva", " , ; ", config)


@pytest.mark.parametrize(
    "field,value",
    [
        ("result_limit", 0),
        ("days", 0),
        ("delay_seconds", -1),
        ("timeout_seconds", 0),
        ("retries", -1),
        ("smtp_port", 0),
    ],
)
def test_config_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        _make_config(**{field: value})


def test_load_config_reports_missing_env_file_and_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("EMAIL_SENDER", "EMAIL_CC", "SMTP_HOST", "SMTP_PORT", "EMAIL_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    missing_env = tmp_path / ".env"

    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=missing_env)

    message = str(exc_info.value)
    assert "Arquivo .env não encontrado" in message
    assert "EMAIL_SENDER" in message
    assert "SMTP_HOST" in message
    assert ".env.example" in message


def test_load_config_reports_unknown_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("EMAIL_SENDER", "EMAIL_CC", "SMTP_HOST", "SMTP_PORT", "EMAIL_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EMAIL_SENDER=sender@example.com\n"
        "EMAIL_CC=cc@example.com\n"
        "SMTP_HOST=smtp.example.com\n"
        "SMTP_PORT=2525\n"
        "NEWS_PROXY=http://old-proxy:8080\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError) as exc_info:
        load_config(env_file=env_file)

    message = str(exc_info.value)
    assert "Variáveis não reconhecidas" in message
    assert "news_proxy" in message.casefold()


def test_main_exits_with_friendly_message_when_config_fails() -> None:
    with patch(
        "pesquisa_reputacional.app.load_config",
        side_effect=ConfigError("Arquivo .env não encontrado."),
    ):
        with pytest.raises(SystemExit) as exc_info:
            main()

    assert "Erro de configuração:" in str(exc_info.value)
    assert "Arquivo .env não encontrado." in str(exc_info.value)
