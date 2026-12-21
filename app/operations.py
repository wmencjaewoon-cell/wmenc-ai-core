import logging
from copy import copy
from time import gmtime, monotonic

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class OperationsFormatter(logging.Formatter):
    converter = gmtime

    def format(self, record: logging.LogRecord) -> str:
        if record.exc_info or record.exc_text or record.stack_info:
            # Tracebacks and exception messages may include signed URLs or submitted values.
            record = copy(record)
            error_type = record.exc_info[0] if record.exc_info else None
            record.msg = "exception_type=%s"
            record.args = (error_type.__name__ if error_type else "unknown",)
            record.exc_info = record.exc_text = record.stack_info = None
        return super().format(record)


class RequestMetadataMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not logger.isEnabledFor(logging.INFO):
            await self.app(scope, receive, send)
            return

        started = monotonic()
        status = None
        delivery = "interrupted"

        async def observe(message: Message) -> None:
            nonlocal status, delivery
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                delivery = "sent"

        try:
            await self.app(scope, receive, observe)
        except Exception:
            delivery = "error"
            raise
        finally:
            method = scope["method"]
            logger.info("request method=%s route=%s status=%s delivery=%s elapsed_ms=%d",
                        method if method in _METHODS else "other", getattr(scope.get("route"), "path", "unmatched"),
                        status, delivery, round((monotonic() - started) * 1000))
