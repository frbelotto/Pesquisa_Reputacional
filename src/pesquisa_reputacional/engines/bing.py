"""Cliente e parser RSS para consultas de notícias no Bing News."""

from __future__ import annotations

import random
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Self
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2 as httpx

from ..config import BRAZIL_TZ
from ..model import NewsRecord

SOURCE_NAME = "bing"


def _bing_interval_code(days: int) -> str | None:
    """Mapeia a janela em dias para os códigos de intervalo aceitos pelo Bing News."""
    if days <= 1:
        return "7"
    if days <= 7:
        return "8"
    if days <= 30:
        return "9"
    return None


def _unwrap_article_url(raw_url: str) -> str:
    """Extrai o link real da notícia quando o RSS envolve a URL no redirecionador do Bing."""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    hostname = (parsed.hostname or "").casefold()
    if hostname.endswith("bing.com"):
        target = parse_qs(parsed.query).get("url")
        if target and target[0].strip():
            return target[0].strip()
    return cleaned


def _extract_source(item: ET.Element) -> str | None:
    """Extrai o veículo da tag Source ignorando variações de namespace do Bing."""
    for child in item:
        if child.tag == "Source" or child.tag.endswith("}Source"):
            if child.text and (value := child.text.strip()):
                return value
    return None


def parse_pub_date(value: str | None) -> str | None:
    """Converte uma data RFC 2822 do feed RSS para formato ISO no horário de São Paulo."""
    if not value or not value.strip():
        return None
    try:
        parsed = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(BRAZIL_TZ)
    return parsed.date().isoformat()


def _is_blocked_payload(body: str, content_type: str) -> bool:
    """Identifica respostas HTML, CAPTCHA ou telas de bloqueio devolvidas com HTTP 200."""
    if "text/html" in content_type.casefold():
        return True
    sample = body[:2000].casefold()
    return any(marker in sample for marker in ("<html", "captcha", "challenge"))


def parse_rss_articles(
    xml_text: str,
    limit: int,
    reference: datetime,
    max_age_days: int | None = None,
) -> list[NewsRecord]:
    """Interpreta o feed RSS do Bing News, filtra pela janela de dias e remove duplicatas."""
    root = ET.fromstring(xml_text)
    if not (root.tag == "rss" or root.tag.endswith("}rss")):
        raise ET.ParseError("Resposta não é um feed RSS válido")

    cutoff_date = (
        (reference - timedelta(days=max_age_days)).date()
        if max_age_days is not None
        else None
    )
    results: list[NewsRecord] = []
    seen_links: set[str] = set()

    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        link = _unwrap_article_url(item.findtext("link") or "")
        if not title or not link or link in seen_links:
            continue
        seen_links.add(link)

        pub_text = (item.findtext("pubDate") or "").strip() or None
        pub_date = parse_pub_date(pub_text)
        if cutoff_date is not None and pub_date is not None:
            if date.fromisoformat(pub_date) < cutoff_date:
                continue

        summary = (item.findtext("description") or "").strip() or None
        origin = _extract_source(item)
        results.append(
            NewsRecord.model_validate({
                "title": title,
                "summary": summary,
                "origin": origin,
                "publication_text": pub_text,
                "publication_date": pub_date,
                "link": link,
            })
        )
        if len(results) >= limit:
            break
    return results


class BingNewsClient:
    """Pesquisa no Bing News via feed RSS e normaliza os resultados."""

    source_name = SOURCE_NAME

    def __init__(
        self,
        *,
        limit: int,
        days: int,
        delay: float,
        timeout: float,
        retries: int,
    ) -> None:
        self.limit = limit
        self.days = days
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self._last_request: float | None = None
        self._http_client: httpx.Client | None = None

    def __enter__(self) -> Self:
        self._get_client()
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        """Encerra a sessão HTTP persistente caso esteja aberta."""
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def search(self, query: str) -> list[NewsRecord]:
        """Pesquisa no Bing News RSS e retorna artigos ou um registro auditável."""
        params = {
            "q": query,
            "setlang": "pt-BR",
            "cc": "BR",
            "form": "QBNH",
            "format": "rss",
        }
        if interval := _bing_interval_code(self.days):
            params["qft"] = f'interval="{interval}"'
        url = "https://www.bing.com/news/search?" + urlencode(params)
        response, error = self._request(url)
        collected = datetime.now(BRAZIL_TZ)
        if response is None:
            return [self._outcome("error", error=error)]
        if response.status_code != 200:
            status = "blocked" if response.status_code in {401, 403, 429} else "error"
            return [self._outcome(status, response.status_code, f"HTTP {response.status_code}")]

        content_type = response.headers.get("content-type", "")
        try:
            articles = parse_rss_articles(
                response.text, self.limit, collected, max_age_days=self.days
            )
        except ET.ParseError as exc:
            if _is_blocked_payload(response.text, content_type):
                return [
                    self._outcome(
                        "blocked",
                        response.status_code,
                        "Resposta HTML ou desafio de bloqueio no lugar do feed RSS",
                    )
                ]
            return [
                self._outcome(
                    "error",
                    response.status_code,
                    f"Feed RSS inválido: {exc}",
                )
            ]

        if not articles:
            return [self._outcome("no_results", response.status_code)]
        return [
            self._outcome("success", response.status_code, article=article)
            for article in articles
        ]

    def _request(self, url: str) -> tuple[httpx.Response | None, str | None]:
        """Acessa uma URL reutilizando a sessão HTTP com retries em falhas transitórias."""
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.5",
        }
        last_error: str | None = None
        client = self._get_client()
        for attempt in range(self.retries + 1):
            self._wait()
            try:
                response = client.get(url, headers=headers)
                if response.status_code in {500, 502, 503, 504} and attempt < self.retries:
                    time.sleep(2**attempt + random.random())
                    continue
                return response, None
            except httpx.HTTPError as exc:
                last_error = str(exc)
                if attempt < self.retries:
                    time.sleep(2**attempt + random.random())
        return None, last_error or "Unknown HTTP error"

    def _get_client(self) -> httpx.Client:
        """Retorna a instância persistente de cliente HTTP, criando-a sob demanda."""
        if self._http_client is None:
            self._http_client = self._client()
        return self._http_client

    def _client(self) -> httpx.Client:
        """Cria um cliente HTTP para requisições diretas."""
        return httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False)

    def _wait(self) -> None:
        """Aplica o atraso configurado entre as requisições."""
        if self._last_request is not None and self.delay > 0:
            remaining = self.delay - (time.monotonic() - self._last_request)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request = time.monotonic()

    @staticmethod
    def _outcome(
        status: str,
        http_status: int | None = None,
        error: str | None = None,
        article: NewsRecord | None = None,
    ) -> NewsRecord:
        """Cria um resultado normalizado para pesquisas bem-sucedidas, vazias ou com falha."""
        if article is None:
            return NewsRecord.model_validate({
                "http_status": http_status,
                "status": status,
                "error": error,
            })
        return article.model_copy(update={
            "http_status": http_status,
            "status": status,
            "error": error,
        })
