from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(slots=True)
class ModelUsage:
    calls: int = 0
    elapsed_ms: int = 0


current_model_usage: ContextVar[ModelUsage | None] = ContextVar("current_model_usage", default=None)


@contextmanager
def measure_model(usage: ModelUsage) -> Iterator[None]:
    token = current_model_usage.set(usage)
    try:
        yield
    finally:
        current_model_usage.reset(token)
