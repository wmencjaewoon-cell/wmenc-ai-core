import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from time import monotonic
from typing import TypeVar

import anyio
import httpx
from pydantic import BaseModel, Field, StrictBool, ValidationError

from app.config import Settings
from app.errors import ApiError
from app.model_scheduler import ModelScheduler
from app.model_usage import ModelUsage, current_model_usage
from app.prompts import WEB_SEARCH_DECISION_PROMPT, WM_AI_SYSTEM_PROMPT
from app.schemas import ChatCompletion, ChatRequest, InstalledModel
from app.system_context import SystemContext


class _Version(BaseModel):
    version: str = Field(min_length=1)


class _InstalledModels(BaseModel):
    models: list[InstalledModel]


class OllamaCompletion(ChatCompletion):
    prompt_eval_count: int | None = Field(default=None, ge=0)
    eval_count: int | None = Field(default=None, ge=0)


class _ChatChunk(OllamaCompletion):
    done: StrictBool


class _SearchDecision(BaseModel):
    search: StrictBool


Schema = TypeVar("Schema", bound=BaseModel)


def _invalid_response() -> ApiError:
    return ApiError(502, "ollama_invalid_response", "Ollama 응답 형식이 올바르지 않습니다.")


@contextmanager
def _handle_ollama_errors(*, chat: bool = False) -> Iterator[None]:
    try:
        yield
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ApiError(504, "ollama_timeout", "Ollama 응답 대기 시간이 초과됐습니다.") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if chat and status == 404:
            raise ApiError(
                404, "model_not_found", "Ollama에서 설정한 모델을 찾을 수 없습니다."
            ) from exc
        if status in {429, 503}:
            raise ApiError(
                503, "ollama_unavailable", "Ollama가 현재 요청을 처리할 수 없습니다."
            ) from exc
        raise ApiError(502, "ollama_error", f"Ollama가 HTTP {status} 오류를 반환했습니다.") from exc
    except httpx.ConnectError as exc:
        raise ApiError(503, "ollama_unavailable", "Ollama 서버에 연결할 수 없습니다.") from exc
    except httpx.RequestError as exc:
        raise ApiError(502, "ollama_error", "Ollama와 통신하는 중 연결에 문제가 발생했습니다.") from exc
    except (ValidationError, json.JSONDecodeError, UnicodeError) as exc:
        raise _invalid_response() from exc


def _parse_chunk(raw: bytes | str) -> _ChatChunk:
    data = json.loads(raw)
    if isinstance(data, dict) and "error" in data:
        raise ApiError(502, "ollama_error", "Ollama가 대화를 생성하는 중 오류를 반환했습니다.")
    return _ChatChunk.model_validate(data)


class OllamaChat:
    def __init__(
        self, response: httpx.Response, deadline: float, stream: bool, release: Callable[[], None], usage: ModelUsage | None,
    ) -> None:
        self._response = response
        self._deadline = deadline
        self.stream = stream
        self._release = release
        self._closed = False
        self._usage = usage

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            with anyio.CancelScope(shield=True):
                await self._response.aclose()
        finally:
            self._release()

    async def complete(self) -> OllamaCompletion:
        with _handle_ollama_errors():
            async with asyncio.timeout_at(self._deadline):
                raw = await self._response.aread()
            result = _parse_chunk(raw)
        if not result.done:
            raise _invalid_response()
        if self._usage is not None:
            self._usage.record_completion(result.prompt_eval_count, result.eval_count, result.done_reason)
        return OllamaCompletion(
            model=result.model, message=result.message, done_reason=result.done_reason,
            prompt_eval_count=result.prompt_eval_count, eval_count=result.eval_count,
        )

    async def chunks(self) -> AsyncIterator[_ChatChunk]:
        lines = self._response.aiter_lines()
        with _handle_ollama_errors():
            while True:
                async with asyncio.timeout_at(self._deadline):
                    line = await anext(lines, None)
                if line is None:
                    raise _invalid_response()
                if not line.strip():
                    continue
                chunk = _parse_chunk(line)
                if chunk.done and self._usage is not None:
                    self._usage.record_completion(chunk.prompt_eval_count, chunk.eval_count, chunk.done_reason)
                yield chunk
                if chunk.done:
                    return


class OllamaClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.scheduler = ModelScheduler()
        self._chat_slots = anyio.Semaphore(settings.max_concurrent_chats)
        self._http = httpx.AsyncClient(
            base_url=str(settings.ollama_base_url),
            timeout=httpx.Timeout(
                settings.ollama_chat_timeout, connect=settings.ollama_connect_timeout
            ),
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, schema: type[Schema]) -> Schema:
        with _handle_ollama_errors():
            async with asyncio.timeout(self.settings.ollama_metadata_timeout):
                response = await self._http.get(path)
            response.raise_for_status()
            return schema.model_validate_json(response.content)

    async def version(self) -> str:
        return (await self._get("api/version", _Version)).version

    async def models(self) -> list[InstalledModel]:
        return (await self._get("api/tags", _InstalledModels)).models

    @asynccontextmanager
    async def open_chat(
        self,
        chat: ChatRequest,
        *,
        system_prompt: str = WM_AI_SYSTEM_PROMPT,
        evidence: str = "",
        temperature: float | None = None,
        num_predict: int | None = None,
        output_format: dict | None = None,
        repeat_penalty: float | None = None,
        images: tuple[str, ...] = (),
        queue_timeout: float | None = None,
        think: bool | None = None,
        num_ctx: int | None = None,
        system_context: SystemContext | None = None,
    ) -> AsyncIterator[OllamaChat]:
        messages: list[dict[str, object]] = [{"role": "system", "content": system_prompt}]
        messages.extend(message.model_dump() for message in chat.messages)
        if evidence:
            messages[-1]["content"] = chat.messages[-1].content + "\n\n" + evidence
        if images:
            messages[-1]["images"] = list(images)
        async with self._open_generation(
            messages, stream=chat.stream and output_format is None, temperature=temperature,
            num_predict=num_predict, output_format=output_format, repeat_penalty=repeat_penalty,
            queue_timeout=queue_timeout, think=think, num_ctx=num_ctx, system_context=system_context,
        ) as result:
            yield result

    async def structured(
        self, chat: ChatRequest, *, system_prompt: str, output_format: dict, num_predict: int,
        images: tuple[str, ...] = (), temperature: float = 0.0, repeat_penalty: float | None = None,
        queue_timeout: float | None = None, think: bool | None = None,
        num_ctx: int | None = None, system_context: SystemContext | None = None,
    ) -> OllamaCompletion:
        async with self.open_chat(
            chat, system_prompt=system_prompt, output_format=output_format, num_predict=num_predict,
            images=images, temperature=temperature, repeat_penalty=repeat_penalty,
            queue_timeout=queue_timeout, think=think, num_ctx=num_ctx, system_context=system_context,
        ) as generation:
            return await generation.complete()

    async def needs_web_search(self, question: str, *, system_context: SystemContext | None = None) -> bool:
        messages = [
            {"role": "system", "content": WEB_SEARCH_DECISION_PROMPT},
            {"role": "user", "content": question},
        ]
        async with self._open_generation(
            messages, stream=False, temperature=0.0, output_format=_SearchDecision.model_json_schema(),
            num_predict=64, timeout=min(self.settings.ollama_chat_timeout, 12), system_context=system_context,
        ) as result:
            completion = await result.complete()
        with _handle_ollama_errors():
            return _SearchDecision.model_validate_json(completion.message.content).search

    @asynccontextmanager
    async def _open_generation(
        self,
        messages: list[dict[str, object]],
        *,
        stream: bool,
        temperature: float | None = None,
        output_format: dict | None = None,
        num_predict: int | None = None,
        timeout: float | None = None,
        repeat_penalty: float | None = None,
        queue_timeout: float | None = None,
        think: bool | None = None,
        num_ctx: int | None = None,
        system_context: SystemContext | None = None,
    ) -> AsyncIterator[OllamaChat]:
        context = system_context or SystemContext.capture(self.settings.system_timezone)
        messages[0]["content"] = f"{messages[0]['content']}\n\n{context.system_prompt()}"
        foreground = await self.scheduler.enter()
        try:
            if queue_timeout is None:
                self._chat_slots.acquire_nowait()
            else:
                async with asyncio.timeout(queue_timeout):
                    await self._chat_slots.acquire()
        except BaseException as exc:
            if foreground:
                self.scheduler.leave()
            if isinstance(exc, (anyio.WouldBlock, TimeoutError)):
                raise ApiError(429, "chat_busy", "대화 생성 중입니다. 잠시 후 다시 요청하세요.") from exc
            raise

        response = None
        generation = None
        usage = current_model_usage.get()
        started = None

        def release() -> None:
            if usage is not None and started is not None:
                usage.elapsed_ms += round((monotonic() - started) * 1000)
            self._chat_slots.release()
            if foreground:
                self.scheduler.leave()

        try:
            options: dict[str, int | float] = {"num_ctx": num_ctx or self.settings.ollama_num_ctx}
            if temperature is not None:
                options["temperature"] = temperature
            if num_predict is not None:
                options["num_predict"] = num_predict
                if output_format is None:
                    options["repeat_penalty"] = 1.12
            if repeat_penalty is not None:
                options["repeat_penalty"] = repeat_penalty
            payload: dict[str, object] = {
                "model": self.settings.ollama_model,
                "messages": messages,
                "stream": stream,
                "options": options,
            }
            timeout = timeout or self.settings.ollama_chat_timeout
            if output_format is not None:
                payload["format"] = output_format
            # Reasoning consumes num_predict before the final message. Keep the
            # entire budget for JSON, including short search-routing decisions.
            if think is None:
                think = self.settings.ollama_think if output_format is None else False
            payload["think"] = think
            request = self._http.build_request("POST", "api/chat", json=payload)
            deadline = asyncio.get_running_loop().time() + timeout
            if usage is not None:
                usage.calls += 1
                usage.num_ctx = num_ctx or self.settings.ollama_num_ctx
                usage.num_predict = num_predict
                started = monotonic()
            with _handle_ollama_errors(chat=True):
                async with asyncio.timeout_at(deadline):
                    response = await self._http.send(request, stream=True)
                response.raise_for_status()

            generation = OllamaChat(response, deadline, stream, release, usage)
            yield generation
        finally:
            if generation is not None:
                await generation.aclose()
            else:
                try:
                    if response is not None:
                        with anyio.CancelScope(shield=True):
                            await response.aclose()
                finally:
                    release()
