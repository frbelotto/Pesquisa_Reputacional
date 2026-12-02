"""Testes unitários do cliente e parser RSS do Bing News."""

from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx
import pytest

from pesquisa_reputacional.engines.bing import (
    BingNewsClient,
    parse_pub_date,
    parse_rss_articles,
)


def _rss_feed(items_xml: str, namespace: str = "https://www.bing.com/news/search?q=teste") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<rss version="2.0" xmlns:News="{namespace}">'
        "<channel>"
        "<title>Bing News</title>"
        f"{items_xml}"
        "</channel>"
        "</rss>"
    )


BING_RSS = _rss_feed(
    """
    <item>
      <title>Notícia de teste</title>
      <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2fexample.com%2fnews&amp;mkt=pt-br</link>
      <description>Resumo da notícia</description>
      <pubDate>Tue, 01 Dec 2026 14:30:00 GMT</pubDate>
      <News:Source>Fonte de teste</News:Source>
    </item>
    """
)


class MockHttpClient:
    """Simula uma sessão httpx.Client para testes determinísticos."""

    instances: list["MockHttpClient"] = []
    requested_urls: list[str] = []
    responses: list[httpx.Response | Exception] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.closed = False
        type(self).instances.append(self)

    def close(self) -> None:
        self.closed = True

    def get(self, url: str, **_kwargs: Any) -> httpx.Response:
        type(self).requested_urls.append(url)
        if not type(self).responses:
            raise AssertionError("Mock response was not configured")
        next_item = type(self).responses.pop(0)
        if isinstance(next_item, Exception):
            request = httpx.Request("GET", url)
            raise httpx.ConnectError(str(next_item), request=request)
        return next_item


@pytest.fixture(autouse=True)
def reset_http_mock() -> None:
    """Reinicia o estado do mock HTTP entre os testes."""
    MockHttpClient.instances = []
    MockHttpClient.requested_urls = []
    MockHttpClient.responses = []


def make_bing_client(retries: int = 0, days: int = 60, limit: int = 1) -> BingNewsClient:
    """Cria um cliente Bing com configurações rápidas para os testes."""
    return BingNewsClient(
        limit=limit,
        days=days,
        delay=0,
        timeout=1,
        retries=retries,
    )


class TestBingRssEngine:
    """Testes do BingNewsClient e do parser RSS."""

    def test_search_parses_rss_and_unwraps_bing_redirect_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [httpx.Response(200, text=BING_RSS)]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "success"
        assert result[0].title == "Notícia de teste"
        assert result[0].summary == "Resumo da notícia"
        assert result[0].origin == "Fonte de teste"
        assert result[0].publication_date == "2026-12-01"
        assert result[0].link == "https://example.com/news"
        assert MockHttpClient.instances[0].kwargs.get("trust_env") is False
        assert MockHttpClient.instances[0].closed is True

    def test_client_reuses_http_session_across_multiple_searches(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [
            httpx.Response(200, text=BING_RSS),
            httpx.Response(200, text=BING_RSS),
        ]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            client.search('"A" "fraude"')
            client.search('"B" "fraude"')

        assert len(MockHttpClient.instances) == 1
        assert len(MockHttpClient.requested_urls) == 2
        assert MockHttpClient.instances[0].closed is True

    def test_search_sends_format_rss_and_interval_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [httpx.Response(200, text=BING_RSS)]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client(days=7) as client:
            client.search('"Marca" "fraude"')

        query_params = parse_qs(urlparse(MockHttpClient.requested_urls[0]).query)
        assert query_params["format"] == ["rss"]
        assert query_params["qft"] == ['interval="8"']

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
        MockHttpClient.responses = [httpx.Response(200, text=BING_RSS)]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client(days=days) as client:
            client.search('"Marca" "fraude"')

        query_params = parse_qs(urlparse(MockHttpClient.requested_urls[0]).query)
        assert query_params.get("qft", [None])[0] == expected_qft

    def test_parser_handles_dynamic_news_namespace_and_direct_links(self) -> None:
        xml_text = _rss_feed(
            """
            <item>
              <title>Matéria direta</title>
              <link>https://veiculo.example.com/materia</link>
              <description>Texto</description>
              <pubDate>Wed, 09 Sep 2026 10:00:00 GMT</pubDate>
              <News:Source>Valor Econômico</News:Source>
            </item>
            """,
            namespace="https://www.bing.com/news/search?q=outra-consulta&amp;cc=BR",
        )

        articles = parse_rss_articles(xml_text, limit=10, reference=datetime(2026, 9, 10))

        assert len(articles) == 1
        assert articles[0].origin == "Valor Econômico"
        assert articles[0].link == "https://veiculo.example.com/materia"
        assert articles[0].publication_date == "2026-09-09"

    def test_parser_deduplicates_unwrapped_urls(self) -> None:
        duplicated = _rss_feed(
            """
            <item>
              <title>Notícia 1</title>
              <link>http://www.bing.com/news/apiclick.aspx?tid=1&amp;url=https%3a%2f%2fexample.com%2fsame</link>
              <pubDate>Wed, 09 Sep 2026 10:00:00 GMT</pubDate>
            </item>
            <item>
              <title>Notícia 1 duplicada</title>
              <link>http://www.bing.com/news/apiclick.aspx?tid=2&amp;url=https%3a%2f%2fexample.com%2fsame</link>
              <pubDate>Wed, 09 Sep 2026 10:00:00 GMT</pubDate>
            </item>
            """
        )

        articles = parse_rss_articles(duplicated, limit=10, reference=datetime(2026, 9, 10))
        assert len(articles) == 1

    def test_parser_filters_articles_older_than_days_before_limit(self) -> None:
        xml_text = _rss_feed(
            """
            <item>
              <title>Notícia antiga</title>
              <link>https://example.com/old</link>
              <pubDate>Mon, 01 Jun 2026 10:00:00 GMT</pubDate>
            </item>
            <item>
              <title>Notícia recente</title>
              <link>https://example.com/recent</link>
              <pubDate>Mon, 07 Sep 2026 10:00:00 GMT</pubDate>
            </item>
            """
        )

        articles = parse_rss_articles(
            xml_text, limit=1, reference=datetime(2026, 9, 10), max_age_days=30
        )

        assert len(articles) == 1
        assert articles[0].link == "https://example.com/recent"

    def test_search_returns_no_results_when_rss_channel_has_no_items(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [httpx.Response(200, text=_rss_feed(""))]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "no_results"
        assert result[0].http_status == 200

    def test_search_detects_html_captcha_page_as_blocked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        html_block = "<html><body><h1>Verify you are human - CAPTCHA</h1></body></html>"
        MockHttpClient.responses = [
            httpx.Response(
                200,
                text=html_block,
                headers={"content-type": "text/html; charset=utf-8"},
            )
        ]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "blocked"
        assert result[0].http_status == 200

    def test_search_returns_error_on_malformed_xml(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [
            httpx.Response(
                200,
                text="<rss><channel><item><title>quebrado",
                headers={"content-type": "application/xml"},
            )
        ]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert len(result) == 1
        assert result[0].status == "error"
        assert "Feed RSS inválido" in (result[0].error or "")

    @pytest.mark.parametrize("status_code", [401, 403, 429])
    def test_search_marks_http_blocks_as_blocked(
        self, monkeypatch: pytest.MonkeyPatch, status_code: int
    ) -> None:
        MockHttpClient.responses = [httpx.Response(status_code, text="blocked")]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert result[0].status == "blocked"
        assert result[0].http_status == status_code

    def test_search_retries_on_5xx_and_succeeds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("pesquisa_reputacional.engines.bing.time.sleep", lambda _s: None)
        MockHttpClient.responses = [
            httpx.Response(503, text="Service Unavailable"),
            httpx.Response(200, text=BING_RSS),
        ]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client(retries=1) as client:
            result = client.search('"Marca" "fraude"')

        assert len(MockHttpClient.requested_urls) == 2
        assert result[0].status == "success"

    def test_connection_error_returns_audit_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        MockHttpClient.responses = [ConnectionError("network unavailable")]
        monkeypatch.setattr(httpx, "Client", MockHttpClient)

        with make_bing_client() as client:
            result = client.search('"Marca" "fraude"')

        assert result[0].status == "error"
        assert result[0].http_status is None
        assert "network unavailable" in (result[0].error or "")

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("Wed, 09 Sep 2026 10:00:00 GMT", "2026-09-09"),
            ("Tue, 01 Dec 2026 01:30:00 GMT", "2026-11-30"),
            ("data desconhecida", None),
            ("", None),
            (None, None),
        ],
    )
    def test_parse_pub_date(self, value: str | None, expected: str | None) -> None:
        assert parse_pub_date(value) == expected
