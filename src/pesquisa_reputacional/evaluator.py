"""Estratégias modulares de avaliação e triagem dos registros coletados."""

from __future__ import annotations

import re
import unicodedata
from typing import Protocol

from .model import NewsRecord

_NON_ALNUM_PATTERN = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_PATTERN = re.compile(r"\s+")


class RecordEvaluator(Protocol):
    """Contrato Strategy para avaliar e ordenar registros sem descartar auditoria."""

    def evaluate(self, records: list[NewsRecord]) -> list[NewsRecord]:
        """Avalia os registros coletados e retorna a lista classificada e ordenada."""


def _normalize_text(value: str) -> str:
    """Remove acentos, pontuação e diferenças de caixa para comparação textual."""
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    cleaned = _NON_ALNUM_PATTERN.sub(" ", without_accents.casefold())
    return _WHITESPACE_PATTERN.sub(" ", cleaned).strip()


def _relevance_rank(record: NewsRecord) -> int:
    """Define a ordem de prioridade: alta primeiro, revisar depois e auditoria por último."""
    if record.relevance == "alta":
        return 0
    if record.relevance == "revisar":
        return 1
    return 2


class BrandMentionEvaluator:
    """Avaliador padrão que sinaliza se a marca aparece no título ou no resumo."""

    def evaluate(self, records: list[NewsRecord]) -> list[NewsRecord]:
        """Classifica registros bem-sucedidos sem descartar notícias ou falhas."""
        evaluated: list[NewsRecord] = []
        for record in records:
            if record.status != "success":
                evaluated.append(record)
                continue

            norm_brand = _normalize_text(record.brand or "")
            norm_title = _normalize_text(record.title or "")
            norm_summary = _normalize_text(record.summary or "")

            mentioned = bool(norm_brand) and (
                f" {norm_brand} " in f" {norm_title} "
                or f" {norm_brand} " in f" {norm_summary} "
            )
            if mentioned:
                evaluated.append(
                    record.model_copy(update={
                        "relevance": "alta",
                        "review_note": "Marca mencionada no título ou resumo",
                    })
                )
            else:
                evaluated.append(
                    record.model_copy(update={
                        "relevance": "revisar",
                        "review_note": "Marca não identificada no título nem no resumo",
                    })
                )

        return sorted(
            evaluated,
            key=lambda row: (
                _relevance_rank(row),
                (row.brand or "").casefold(),
                (row.suffix or "").casefold(),
                row.title or "",
            ),
        )
