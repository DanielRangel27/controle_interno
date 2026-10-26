"""Shared helpers for process forms."""

from __future__ import annotations

import re

_DIGITS_RE = re.compile(r"\s*(\d+)")


def _normalizar_ano(texto: str) -> str:
    """Convert '24' -> '2024' and keep '2024'; return '' when not a valid year."""
    match = _DIGITS_RE.match(texto or "")
    if not match:
        return ""
    digits = match.group(1)
    if len(digits) == 2:
        return f"20{digits}"
    if len(digits) == 4:
        return digits
    return ""


def separar_numero_ano(data, numero_key: str, ano_key: str):
    """Split values typed as 'numero/ano' in the process number field.

    Everything after the first '/' is removed from the number. If the year
    field was left blank, it is filled with the year found after the slash.
    Returns a (possibly copied) data mapping; the original is never mutated.
    """
    numero = data.get(numero_key)
    if not numero or "/" not in numero:
        return data

    data = data.copy()
    base, _, sufixo = numero.partition("/")
    data[numero_key] = base.strip()

    if not str(data.get(ano_key) or "").strip():
        ano = _normalizar_ano(sufixo)
        if ano:
            data[ano_key] = ano
    return data
