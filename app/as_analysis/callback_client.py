"""Send Market callbacks over the configured Supabase connection."""

import asyncio
import logging
from typing import Literal

import httpx
from pydantic import SecretStr

logger = logging.getLogger(__name__)
SECRET_HEADER = "X-WMENC-AI-SECRET"
Delivery = Literal["accepted", "rejected", "retryable"]


class CallbackClient:
    def __init__(self, http: httpx.AsyncClient, url: str, secret: SecretStr) -> None:
        self.http = http
        self.url = url
        self.secret = secret

    async def send(self, payload: dict) -> Delivery:
        expected = "completed" if payload["status"] == "completed" else "failed"
        for attempt in range(1, 4):
            try:
                async with asyncio.timeout(15):
                    response = await self.http.post(
                        self.url, json=payload, headers={SECRET_HEADER: self.secret.get_secret_value()},
                    )
                if response.is_success:
                    reply = response.json()
                    if isinstance(reply, dict) and reply.get(expected) is True:
                        return "accepted"
                    if isinstance(reply, dict) and reply.get("failed") is True:
                        logger.warning("A/S completion rejected by the Edge safety policy")
                        return "rejected"
                elif 300 <= response.status_code < 500 and response.status_code not in {408, 409, 429}:
                    logger.warning("A/S callback rejected http_status=%d", response.status_code)
                    return "rejected"
                if not response.is_success:
                    logger.warning("A/S callback attempt=%d http_status=%d", attempt, response.status_code)
            except (httpx.RequestError, TimeoutError, ValueError, RecursionError) as error:
                logger.warning("A/S callback attempt=%d transport_result=%s", attempt, type(error).__name__)
            if attempt < 3:
                await asyncio.sleep(2 * attempt)
        return "retryable"
