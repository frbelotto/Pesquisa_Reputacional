"""Ponto central da configuração da aplicação."""

from __future__ import annotations

import random
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve_brazil_tz() -> tzinfo:
    """Retorna o fuso horário de São Paulo com fallback seguro para UTC-3."""
    try:
        return ZoneInfo("America/Sao_Paulo")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-3))


BRAZIL_TZ: tzinfo = _resolve_brazil_tz()


class ConfigError(RuntimeError):
    """Erro amigável exibido quando o `.env` está ausente ou inválido."""


class Config(BaseSettings):
    """Configurações da aplicação; segredos e endpoints vêm do `.env`."""

    model_config = SettingsConfigDict(
        frozen=True,
        validate_default=True,
        env_file=None,
        env_file_encoding="utf-8",
        # Rejeita cedo variáveis de ambiente com erro de digitação ou não documentadas.
        extra="forbid",
    )

    # Arquivos de entrada e saída. Os caminhos são relativos à pasta de execução.
    input_path: Path = Path("parceiros/marcas.xlsx")
    responsible_path: Path = Path("parceiros/responsaveis.xlsx")
    output_dir: Path = Path("Resultados")

    # Controles da pesquisa no Bing. O limite e o período têm padrões locais
    # por serem escolhas operacionais, não credenciais.
    result_limit: int = Field(default=10, ge=1)
    days: int = Field(default=30, ge=1)
    # Um novo atraso aleatório é escolhido a cada execução para evitar um padrão
    # fixo de requisições. Ele não é lido de uma configuração secreta.
    delay_seconds: float = Field(
        default_factory=lambda: random.uniform(0.5, 1.5),
        ge=0,
    )
    timeout_seconds: float = Field(default=20.0, gt=0)
    retries: int = Field(default=2, ge=0)

    # Valores de e-mail devem ser fornecidos pelo arquivo `.env` local quando
    # EMAIL_ENABLED=true. Use EMAIL_ENABLED=false para gerar relatórios sem SMTP.
    email_enabled: bool = True
    email_sender: str | None = Field(default=None, validation_alias="EMAIL_SENDER")
    email_cc: str = Field(default="", validation_alias="EMAIL_CC")
    email_signature: str = Field(default="", validation_alias="EMAIL_SIGNATURE")
    smtp_host: str | None = Field(default=None, validation_alias="SMTP_HOST")
    smtp_port: int | None = Field(
        default=None, validation_alias="SMTP_PORT", ge=1, le=65535
    )

    @field_validator("email_sender", "smtp_host", "smtp_port", mode="before")
    @classmethod
    def _empty_string_to_none(cls, value: Any) -> Any:
        """Converte strings vazias do `.env` para None em campos opcionais quando SMTP está desativado."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _require_smtp_when_email_enabled(self) -> Self:
        """Exige configurações de remetente e SMTP apenas quando o envio de e-mail está ativo."""
        if not self.email_enabled:
            return self
        missing: list[str] = []
        if not (self.email_sender and self.email_sender.strip()):
            missing.append("EMAIL_SENDER")
        if not (self.smtp_host and self.smtp_host.strip()):
            missing.append("SMTP_HOST")
        if self.smtp_port is None:
            missing.append("SMTP_PORT")
        if missing:
            raise ValueError(
                f"Variáveis obrigatórias com EMAIL_ENABLED=true ausentes: {', '.join(missing)}"
            )
        return self


def _env_search_paths() -> list[Path]:
    """Retorna os caminhos padrão onde o arquivo `.env` é procurado."""
    candidates = [PROJECT_ROOT / ".env", PROJECT_ROOT.parent / ".env", Path.cwd() / ".env"]
    unique: list[Path] = []
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _find_env_file() -> Path | None:
    """Encontra o primeiro arquivo `.env` existente nos caminhos padrão."""
    for candidate in _env_search_paths():
        if candidate.is_file():
            return candidate
    return None


def _format_validation_error(exc: ValidationError, env_file: Path | None) -> str:
    """Converte erros de validação do Pydantic em uma mensagem clara em português."""
    missing: list[str] = []
    extra: list[str] = []
    invalid: list[str] = []

    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "configuração"
        err_type = err.get("type", "")
        msg = str(err.get("msg", "valor inválido"))
        if err_type == "missing":
            missing.append(loc)
        elif err_type == "extra_forbidden":
            extra.append(loc)
        elif "ausentes:" in msg:
            missing.append(msg.split("ausentes:", 1)[1].strip())
        else:
            invalid.append(f"{loc} ({msg})")

    lines = ["Falha ao carregar a configuração da aplicação."]
    if env_file is None or not env_file.is_file():
        checked = (
            str(env_file)
            if env_file is not None
            else ", ".join(str(path) for path in _env_search_paths())
        )
        lines.append(f"- Arquivo .env não encontrado (verificado em: {checked}).")
    else:
        lines.append(f"- Arquivo .env lido: {env_file}")

    if missing:
        lines.append(f"- Variáveis obrigatórias ausentes: {', '.join(missing)}.")
    if extra:
        lines.append(
            f"- Variáveis não reconhecidas no .env: {', '.join(extra)} "
            "(remova ou corrija o nome)."
        )
    if invalid:
        lines.append(f"- Variáveis com valor inválido: {'; '.join(invalid)}.")

    lines.append("Crie ou ajuste o arquivo .env usando .env.example como modelo.")
    return "\n".join(lines)


def load_config(env_file: Path | None = None, **overrides: Any) -> Config:
    """Carrega e valida a configuração com mensagem amigável em caso de falha."""
    resolved_env = env_file if env_file is not None else _find_env_file()
    try:
        return Config(_env_file=resolved_env, **overrides)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(exc, resolved_env)) from exc
