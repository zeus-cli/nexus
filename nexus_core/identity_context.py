"""Contexto autenticado propagado durante uma chamada de execução."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExecutionIdentity:
    principal_id: str
    device_id: str
    scopes: frozenset[str]
    autonomy_level: int


_IDENTITY: ContextVar[ExecutionIdentity | None] = ContextVar(
    "nexus_execution_identity", default=None
)


def current_execution_identity() -> ExecutionIdentity | None:
    return _IDENTITY.get()


@contextmanager
def bind_execution_identity(identity: ExecutionIdentity | None) -> Iterator[None]:
    token: Token[ExecutionIdentity | None] = _IDENTITY.set(identity)
    try:
        yield
    finally:
        _IDENTITY.reset(token)
