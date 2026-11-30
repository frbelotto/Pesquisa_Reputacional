"""Funções auxiliares para requisições e leitura do HTML do Bing News."""

from __future__ import annotations

import random
import re
import threading
import time
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlencode, urlparse

import httpx2 as httpx
from bs4 import BeautifulSoup, Tag

from ..model import NewsRecord

SOURCE_NAME = "bing"
RELATIVE_DATE_PATTERN = re.compile(
    r"(?P<number>\d+)\s*(?P<unit>"
    r"a(?:no)?(?:s|\(s\))?\.??|"
    r"m(?:ê|e)s(?:es|\(es\))?\.??|"
    r"semana(?:s|\(s\))?\.??|"
    r"d(?:ia)?(?:s|\(s\))?\.??|"
    r"h(?:ora(?:s|\(s\))?|\(s\))?\.??|"
    r"min(?:uto)?(?:s|\(s\))?\.??"
    r")(?!\w)",
    re.IGNORECASE,
)
ISO_DATE_PATTERN = re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\b")
BR_DATE_PATTERN = re.compile(r"\b(?P<day>\d{1,2})/(?P<month>\d{1,2})/(?P<year>\d{4})\b")
PT_WRITTEN_DATE_PATTERN = re.compile(
    r"\b(?P<day>\d{1,2})\s+(?:de\s+)?(?P<month>[a-zç]+)\.?\s+(?:de\s+)?(?P<year>\d{4})\b",
    re.IGNORECASE,
)
PT_MONTHS = {
    "jan": 1,
    "janeiro": 1,
    "fev": 2,
    "fevereiro": 2,
    "mar": 3,
    "marco": 3,
    "março": 3,
    "abr": 4,
    "abril": 4,
    "mai": 5,
    "maio": 5,
    "jun": 6,
    "junho": 6,
    "jul": 7,
    "julho": 7,
    "ago": 8,
    "agosto": 8,
    "set": 9,
    "setembro": 9,
    "out": 10,
    "outubro": 10,
    "nov": 11,
    "novembro": 11,
    "dez": 12,
    "dezembro": 12,
}


def text(card: Tag, selectors: tuple[str, ...]) -> str | None:
    """Retorna o primeiro texto não vazio que corresponda aos seletores."""
    for selector in selectors:
        node = card.select_one(selector)
        if node and (value := node.get_text(" ", strip=True)):
            return value
    return None


def _parse_absolute_date(value: str) -> str | None:
    """Interpreta datas absolutas em ISO, DD/MM/YYYY e português por extenso."""
    if match := ISO_DATE_PATTERN.search(value):
        try:
            return date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            ).isoformat()
        except ValueError:
            return None

    if match := BR_DATE_PATTERN.search(value):
        try:
            return date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            ).isoformat()
        except ValueError:
            return None

    if match := PT_WRITTEN_DATE_PATTERN.search(value):
        month = PT_MONTHS.get(match.group("month").casefold())
        if month is not None:
            try:
                return date(
                    int(match.group("year")),
                    month,
                    int(match.group("day")),
                ).isoformat()
            except ValueError:
                return None

    return None


def parse_date(value: str | None, reference: datetime) -> str | None:
    """Interpreta datas relativas e datas padrão usadas pelo Bing."""
    if not value:
        return None
    lowered = value.casefold()
    if "hoje" in lowered or "agora" in lowered:
        return reference.date().isoformat()
    if "ontem" in lowered:
        return (reference - timedelta(days=1)).date().isoformat()
    if absolute := _parse_absolute_date(value):
        return absolute
    match = RELATIVE_DATE_PATTERN.search(lowered)
    if match:
        number = int(match.group("number"))
        unit = match.group("unit").casefold()
        if unit.startswith("a"):
            days = number * 365
        elif unit.startswith(("mê", "me")):
            days = number * 30
        elif unit.startswith("semana"):
            days = number * 7
        elif unit.startswith("h"):
            return (reference - timedelta(hours=number)).date().isoformat()
        elif unit.startswith("min"):
            return (reference - timedelta(minutes=number)).date().isoformat()
        else:
            days = number
        return (reference - timedelta(days=days)).date().isoformat()
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def _bing_interval_code(days: int) -> str | None:
    """Mapeia a janela em dias para os códigos de intervalo aceitos pelo Bing News."""
    if days <= 1:
        return "7"
    if days <= 7:
        return "8"
    if days <= 30:
        return "9"
    return None


class BingNewsClient:
    """Pesquisa no Bing News e normaliza os resultados."""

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
        self._lock = threading.Lock()
        self._last_request = 0.0

    def search(self, query: str) -> list[NewsRecord]:
        """Pesquisa no Bing News e retorna artigos ou um resultado auditável."""
        params = {
            "q": query,
            "setlang": "pt-BR",
            "cc": "BR",
            "form": "QBNH",
        }
        if interval := _bing_interval_code(self.days):
            params["qft"] = f'interval="{interval}"'
        url = "https://www.bing.com/news/search?" + urlencode(params)
        response, error = self._request(url)
        collected = datetime.now().astimezone()
        if response is None:
            return [self._outcome("error", error=error)]
        if response.status_code != 200:
            status = "blocked" if response.status_code in {401, 403, 429} else "error"
            return [self._outcome(status, response.status_code, f"HTTP {response.status_code}")]
        articles = parse_articles(
            response.text, self.limit, collected, max_age_days=self.days
        )
        if not articles:
            return [self._outcome("no_results", response.status_code)]
        return [
            self._outcome("success", response.status_code, article=article)
            for article in articles
        ]

    def _request(self, url: str) -> tuple[httpx.Response | None, str | None]:
        """Acessa uma URL com tentativas adicionais em caso de falha transitória."""
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.5",
        }
        last_error: str | None = None
        for attempt in range(self.retries + 1):
            self._wait()
            try:
                with self._client() as client:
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

    def _client(self) -> httpx.Client:
        """Cria um cliente HTTP para requisições diretas."""
        return httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False)

    def _wait(self) -> None:
        """Aplica o atraso configurado entre as requisições."""
        with self._lock:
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


def _top_level_cards(cards: list[Tag]) -> list[Tag]:
    """Remove elementos aninhados que já estão contidos em outro card selecionado."""
    card_ids = {id(card) for card in cards}
    return [
        card
        for card in cards
        if not any(id(parent) in card_ids for parent in card.parents)
    ]


def _extract_publication_text(card: Tag, reference: datetime) -> str | None:
    """Extrai o texto de data do card, validando spans internos da fonte."""
    dedicated = text(card, ("time", "span[class*='time']", "div[class*='time']", "span.algoSlug"))
    if dedicated:
        return dedicated
    for selector in ("div.source span", "div[class*='provider'] span"):
        for node in card.select(selector):
            candidate = node.get_text(" ", strip=True)
            if candidate and parse_date(candidate, reference) is not None:
                return candidate
    return None


def parse_articles(
    html: str,
    limit: int,
    reference: datetime,
    max_age_days: int | None = None,
) -> list[NewsRecord]:
    """Interpreta layouts comuns de cards do Bing News e remove URLs duplicadas."""
    soup = BeautifulSoup(html, "html.parser")
    cards = _top_level_cards(soup.select("div.news-card, div.t_s, article, a.title"))
    cutoff_date = (
        (reference - timedelta(days=max_age_days)).date()
        if max_age_days is not None
        else None
    )
    results: list[NewsRecord] = []
    seen: set[str] = set()
    for card in cards:
        anchor = _article_anchor(card)
        if not anchor or not anchor.get("href"):
            continue
        title = text(card, ("a.title", "a[class*='title']")) or (anchor.get_text(" ", strip=True) if card.name == "a" else None)
        if not title:
            continue
        url = urljoin("https://www.bing.com", str(anchor["href"]))
        if url in seen:
            continue
        seen.add(url)
        origin = text(card, (
            "div.source",
            "span.source",
            "div[class*='provider']",
        ))
        published_text = _extract_publication_text(card, reference)
        if not published_text and origin:
            date_match = RELATIVE_DATE_PATTERN.search(origin)
            if date_match:
                published_text = date_match.group(0)
                origin = origin[:date_match.start()].strip(" -|\u00a0") or None
        publication_date = parse_date(published_text, reference)
        if cutoff_date is not None and publication_date is not None:
            if date.fromisoformat(publication_date) < cutoff_date:
                continue
        results.append(NewsRecord.model_validate({
            "title": title,
            "summary": text(card, ("div.snippet", "p.snippet", "div[class*='snippet']")),
            "origin": origin,
            "publication_text": published_text,
            "publication_date": publication_date,
            "link": url,
        }))
        if len(results) >= limit:
            break
    return results


def _article_anchor(card: Tag) -> Tag | None:
    """Encontra o link externo da notícia priorizando o título do card."""
    title_anchors = (
        [card]
        if card.name == "a"
        else card.select("a.title[href], a[class*='title'][href]")
    )
    external_title = [
        anchor
        for anchor in title_anchors
        if not _is_bing_search_url(str(anchor["href"]))
    ]
    if external_title:
        return external_title[0]

    anchors = [card] if card.name == "a" else card.select("a[href]")
    external = [
        anchor for anchor in anchors if not _is_bing_search_url(str(anchor["href"]))
    ]
    if external:
        return external[0]

    if title_anchors:
        return title_anchors[0]
    return None


def _is_bing_search_url(url: str) -> bool:
    """Indica se uma URL aponta para um resultado de busca do Bing News."""
    parsed = urlparse(urljoin("https://www.bing.com", url))
    hostname = (parsed.hostname or "").casefold()
    return hostname.endswith("bing.com") and parsed.path.rstrip("/") == "/news/search"
