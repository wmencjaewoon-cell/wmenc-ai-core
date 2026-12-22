import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app.api import router
from app.as_analysis.analysis_job import AnalysisJobs
from app.as_analysis.analysis_pipeline import AnalysisPipeline
from app.as_analysis.api import router as as_router
from app.as_analysis.callback_client import CallbackClient
from app.as_analysis.market import MEDIA_PREFIX, MarketProject, MediaStorage
from app.as_analysis.reviewed_guides import ReviewedGuides
from app.config import load_settings
from app.errors import ApiError
from app.kakao import KakaoLocalClient
from app.nearby import NearbySearch
from app.ollama import OllamaClient
from app.operations import RequestMetadataMiddleware
from app.product_search import ProductSearchService, SearXNGProductProvider
from app.provider_http import without_private_urls
from app.schemas import ErrorResponse
from app.searxng import SearXNGClient
from app.supabase import SupabaseClient
from app.threads.api import router as threads_router
from app.threads.jobs import Service as ThreadsService
from app.tool_execution import ToolServices
from app.user_api import router as user_router
from app.web_api import router as web_router
from app.web_limits import WebRequestLimiter
from app.weather import KMAWeather


def _without_signed_media(record: logging.LogRecord) -> bool:
    return not isinstance(record.args, tuple) or not any(
        isinstance(arg, httpx.URL) and arg.path.startswith(MEDIA_PREFIX) for arg in record.args
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    async with (
        aclosing(OllamaClient(settings)) as ollama,
        aclosing(SearXNGClient(settings)) as searxng,
        aclosing(ProductSearchService(settings, SearXNGProductProvider(searxng))) as products,
        AsyncExitStack() as stack,
    ):
        http_logger = logging.getLogger("httpx")
        http_logger.addFilter(without_private_urls)
        stack.callback(http_logger.removeFilter, without_private_urls)
        kakao = await stack.enter_async_context(aclosing(KakaoLocalClient(settings)))
        weather = await stack.enter_async_context(aclosing(KMAWeather(settings, kakao)))
        pipeline = AnalysisPipeline(ollama, ReviewedGuides.load(settings.as_reviewed_guides_file))
        project = MarketProject.from_settings(settings)
        storage = callback = None
        if project.origin and settings.as_backend_secret:
            http_logger.addFilter(_without_signed_media)
            stack.callback(http_logger.removeFilter, _without_signed_media)
            http = await stack.enter_async_context(httpx.AsyncClient(
                base_url=project.origin, timeout=httpx.Timeout(60, connect=5), follow_redirects=False, trust_env=False,
            ))
            storage = MediaStorage(http)
            if project.callback_url and settings.as_callback_secret:
                callback = CallbackClient(http, project.callback_url, settings.as_callback_secret)
        jobs = await stack.enter_async_context(aclosing(AnalysisJobs(
            pipeline, project, storage, callback, settings.as_pending_jobs,
        )))
        app.state.ollama = ollama
        app.state.settings = settings
        app.state.web_limits = WebRequestLimiter(
            max_concurrent=settings.web_max_concurrent_requests_per_user,
            max_requests=settings.web_rate_limit_requests,
            window_seconds=settings.web_rate_limit_window_seconds,
        )
        app.state.searxng = searxng
        app.state.products = products
        app.state.tools = ToolServices(NearbySearch(kakao, settings.nearby_radius_m, ollama), weather)
        app.state.supabase = SupabaseClient(settings)
        app.state.analysis = pipeline
        app.state.analysis_jobs = jobs
        app.state.threads = None
        if settings.threads:
            app.state.threads = await stack.enter_async_context(aclosing(
                ThreadsService(settings.threads, ollama, jobs)
            ))
        yield


app = FastAPI(title="WM AI Core", version="0.1.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.add_middleware(RequestMetadataMiddleware)
app.include_router(router)
app.include_router(user_router)
app.include_router(as_router)
app.include_router(web_router)
app.include_router(threads_router)


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    headers = dict(exc.headers)
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if exc.status_code in {401, 403} or "authorization" in request.headers or request.url.path == "/api/v1/user/context":
        headers.update({"Cache-Control": "no-store", "Vary": "Authorization"})
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(error=exc.detail).model_dump(),
        headers=headers,
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Validation failures can contain submitted tokens or location values in the raw input.
    return JSONResponse(status_code=422, content={"detail": [
        {"type": error["type"], "msg": error["msg"],
         "loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]}
        for error in exc.errors()
    ]}, headers={"Cache-Control": "no-store"})
