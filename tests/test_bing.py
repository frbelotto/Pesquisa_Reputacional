"""Testes unitários do cliente Bing News."""

from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx
import pytest

from pesquisa_reputacional.engines.bing import BingNewsClient, parse_articles, parse_date


BING_HTML = """
<div class="news-card">
  <a class="title" href="https://example.com/news">Notícia de teste</a>
  <div class="snippet">Resumo da notícia</div>
  <div class="source">Fonte de teste</div>
  <span class="time">21d</span>
</div>
"""


class MockHttpClient:
    """Gerenciador de contexto que simula requisições HTTP diretas."""

    instances: list["MockHttpClient"] = []
    requested_urls: list[str] = []
    response: httpx.Response | None = None
    error: Exception | None = None

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        type(self).instances.append(self)

    def __enter__(self) -> "MockHttpClient":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def get(self, url: str, **_kwargs: Any) -> httpx.Response:
        type(self).requested_urls.append(url)
        if self.error is not None:
            request = httpx.Request("GET", url)
            raise httpx.ConnectError(str(self.error), request=request)
        if self.response is None:
            raise AssertionError("Mock response was not configured")
        return self.response


@pytest.fixture(autouse=True)
def reset_http_mock() -> None:
    """Reinicia o estado do mock HTTP do Bing entre os testes."""
    MockHttpClient.instances = []
    MockHttpClient.requested_urls = []
    MockHttpClient.response = None
    MockHttpClient.error = None


def make_bing_client(retries: int = 0, days: int = 60, limit: int = 1) -> BingNewsClient:
    """Cria um cliente Bing com configurações rápidas para os testes."""
    return BingNewsClient(
        limit=limit,
        days=days,
        delay=0,
        timeout=1,
        retries=retries,
    )


class TestBingEngine:
    """Testes do BingNewsClient e do parser específico do Bing."""

    def test_search_uses_mocked_connection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Uma resposta simulada bem-sucedida vira um artigo normalizado."""
        MockHttpClient.response = httpx.Response(200, text=BING_HTML)
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        result = make_bing_client().search('"Marca" "fraude"')

        assert result[0].status == "success"
        assert result[0].title == "Notícia de teste"
        assert result[0].link == "https://example.com/news"
        assert len(MockHttpClient.instances) == 1
        assert MockHttpClient.instances[0].kwargs.get("trust_env") is False

    def test_connection_error_returns_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Um erro de conexão do Bing retorna um registro de erro auditável."""
        MockHttpClient.error = ConnectionError("network unavailable")
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        result = make_bing_client().search('"Marca" "fraude"')

        assert result[0].status == "error"
        assert result[0].http_status is None
        assert "network unavailable" in str(result[0].error)
        assert len(MockHttpClient.instances) == 1

    def test_parser_deduplicates_urls(self) -> None:
        """O parser do Bing retorna apenas um registro para links duplicados."""
        duplicated_html = BING_HTML + BING_HTML

        result = parse_articles(duplicated_html, 10, datetime(2026, 9, 10))

        assert len(result) == 1
        assert result[0].publication_date == "2026-08-20"

    def test_parser_prefers_article_url_over_bing_search_url(self) -> None:
        """O parser ignora links de busca do Bing dentro de um card de notícia."""
        html = """
        <div class="news-card">
            <a class="title" href="https://www.bing.com/news/search?q=site%3Aexample.com">
                Notícia de teste
            </a>
            <a href="https://example.com/article">Notícia de teste</a>
            <span class="time">hoje</span>
        </div>
        """

        result = parse_articles(html, 10, datetime(2026, 9, 10))

        assert result[0].link == "https://example.com/article"

    def test_parser_prioritizes_title_link_and_avoids_nested_card_duplication(self) -> None:
        """Prioriza o link de a.title e não duplica o card por causa do a.title interno."""
        html = """
        <div class="news-card">
            <a href="https://publisher.example.com">Veículo</a>
            <a class="title" href="https://example.com/article-title">Notícia principal</a>
            <div class="snippet">Resumo completo</div>
            <div class="source">InfoMoney</div>
            <span class="time">2d</span>
        </div>
        """

        result = parse_articles(html, 10, datetime(2026, 9, 10))

        assert len(result) == 1
        assert result[0].title == "Notícia principal"
        assert result[0].link == "https://example.com/article-title"
        assert result[0].summary == "Resumo completo"
        assert result[0].origin == "InfoMoney"

    def test_parser_ignores_nested_news_card_inside_article(self) -> None:
        """Não processa div.news-card aninhado dentro de article como segundo card."""
        html = """
        <article>
            <div class="news-card">
                <a class="title" href="https://example.com/article">Notícia única</a>
                <div class="snippet">Resumo</div>
            </div>
        </article>
        """

        result = parse_articles(html, 10, datetime(2026, 9, 10))

        assert len(result) == 1
        assert result[0].link == "https://example.com/article"

    def test_parser_returns_no_articles_for_empty_html(self) -> None:
        """O parser do Bing não retorna artigos para HTML vazio."""
        result = parse_articles("", 10, datetime(2026, 9, 10))

        assert result == []

    def test_parser_extracts_relative_date_from_origin(self) -> None:
        """Alguns layouts do Bing acrescentam a idade relativa ao nome do veículo."""
        html = """
        <div class="news-card">
          <a class="title" href="https://example.com/article">Notícia</a>
          <div class="source">InfoMoney 14a</div>
        </div>
        """

        result = parse_articles(html, 10, datetime(2026, 9, 10))

        assert result[0].origin == "InfoMoney"
        assert result[0].publication_text == "14a"
        assert result[0].publication_date == "2012-09-13"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("1mês(es)", "2026-08-11"),
            ("3dia(s)", "2026-09-07"),
            ("2 horas", "2026-09-09"),
            ("90 min", "2026-09-09"),
        ],
    )
    def test_parse_date_accepts_bing_relative_suffixes(
        self, value: str, expected: str
    ) -> None:
        reference = datetime(2026, 9, 10, 1, 0)
        assert parse_date(value, reference) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("hoje", "2026-09-10"),
            ("ontem", "2026-09-09"),
            ("3 dias", "2026-09-07"),
            ("Wed, 09 Sep 2026 10:00:00 GMT", "2026-09-09"),
            ("data desconhecida", None),
            (None, None),
        ],
    )
    def test_parse_date(self, value: str | None, expected: str | None) -> None:
        """O texto de data do Bing é normalizado para o relatório."""
        assert parse_date(value, datetime(2026, 9, 10)) == expected

    @pytest.mark.parametrize(
        ("days", "expected_qft"),
        [
            (1, 'interval="7"'),
            (7, 'interval="8"'),
            (30, 'interval="9"'),
            (60, None),
        ],
    )
    def test_search_maps_days_to_bing_interval_codes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        days: int,
        expected_qft: str | None,
    ) -> None:
        """Mapeia days para os códigos de intervalo válidos do Bing News."""
        MockHttpClient.response = httpx.Response(200, text=BING_HTML)
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        make_bing_client(days=days).search('"Marca" "fraude"')

        query_params = parse_qs(urlparse(MockHttpClient.requested_urls[0]).query)
        qft = query_params.get("qft", [None])[0]
        assert qft == expected_qft

    def test_search_filters_articles_older_than_days_before_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Descarta artigos mais antigos que days antes de aplicar o limite."""
        html = """
        <div class="news-card">
          <a class="title" href="https://example.com/old">Notícia antiga</a>
          <span class="time">14a</span>
        </div>
        <div class="news-card">
          <a class="title" href="https://example.com/recent">Notícia recente</a>
          <span class="time">5d</span>
        </div>
        """
        MockHttpClient.response = httpx.Response(200, text=html)
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        result = make_bing_client(days=30, limit=1).search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "success"
        assert result[0].link == "https://example.com/recent"

    def test_search_returns_no_results_when_all_articles_are_too_old(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Retorna no_results quando todos os artigos excedem a janela de days."""
        html = """
        <div class="news-card">
          <a class="title" href="https://example.com/old">Notícia antiga</a>
          <span class="time">60d</span>
        </div>
        """
        MockHttpClient.response = httpx.Response(200, text=html)
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        result = make_bing_client(days=30, limit=10).search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "no_results"

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("2 meses", "2026-07-12"),
            ("3 meses", "2026-06-12"),
            ("2 semana(s)", "2026-08-27"),
            ("1 hora(s)", "2026-09-10"),
            ("15/08/2026", "2026-08-15"),
            ("2026-08-15", "2026-08-15"),
            ("15 de ago. de 2026", "2026-08-15"),
            ("9 de setembro de 2026", "2026-09-09"),
        ],
    )
    def test_parse_date_accepts_plural_months_and_pt_br_absolute_dates(
        self, value: str, expected: str
    ) -> None:
        """Suporta meses no plural, abreviações com (s) e datas absolutas em PT-BR."""
        reference = datetime(2026, 9, 10, 12, 0)
        assert parse_date(value, reference) == expected

    def test_parser_extracts_date_from_second_span_in_source(self) -> None:
        """Ignora o span com o nome do veículo e extrai a data do span seguinte."""
        html = """
        <div class="news-card">
          <a class="title" href="https://example.com/article">Notícia</a>
          <div class="source"><span>InfoMoney</span><span>3 dias</span></div>
        </div>
        """

        result = parse_articles(html, 10, datetime(2026, 9, 10))

        assert result[0].publication_text == "3 dias"
        assert result[0].publication_date == "2026-09-07"
