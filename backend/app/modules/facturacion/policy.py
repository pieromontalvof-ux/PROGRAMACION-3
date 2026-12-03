"""Bounded retries; all creation retries carry the same remote idempotency key."""
from app.core.config import Config


def next_retry(attempt, jitter):
    base = Config.FACT_API_REINTENTO_BASE_SEGUNDOS
    maximo = Config.FACT_API_REINTENTO_MAX_SEGUNDOS
    variacion = Config.FACT_API_REINTENTO_ALEATORIO_SEGUNDOS
    return min(maximo, base * 2 ** max(0, attempt - 1)) + min(variacion, max(0, jitter * variacion))


def outcome(status):
    if status in (401, 403):
        return 'BLOQUEADO'
    if status in (408, 425, 429) or status >= 500:
        return 'REINTENTO'
    return 'RECHAZADO'
