from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(slots=True)
class ModelUsage:
    calls: int = 0
    elapsed_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    num_ctx: int | None = None
    num_predict: int | None = None
    done_reason: str | None = None

    def record_completion(self, input_tokens: int | None, output_tokens: int | None, reason: str | None) -> None:
        if input_tokens is not None:
            self.input_tokens = (self.input_tokens or 0) + input_tokens
        if output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + output_tokens
        self.done_reason = reason if reason in {None, "stop", "length", "max_tokens", "load", "unload"} else "other"


current_model_usage: ContextVar[ModelUsage | None] = ContextVar("current_model_usage", default=None)


@contextmanager
def measure_model(usage: ModelUsage) -> Iterator[None]:
    token = current_model_usage.set(usage)
    try:
        yield
    finally:
        current_model_usage.reset(token)
