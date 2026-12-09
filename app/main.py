from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from app.api import router
from app.config import load_settings
from app.errors import ApiError
from app.ollama import OllamaClient
from app.product_search import ProductSearchService, SearXNGProductProvider
from app.schemas import ErrorResponse
from app.searxng import SearXNGClient
from app.supabase import SupabaseClient
from app.user_api import router as user_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    async with (
        aclosing(OllamaClient(settings)) as ollama,
        aclosing(SearXNGClient(settings)) as searxng,
        aclosing(ProductSearchService(settings, SearXNGProductProvider(searxng))) as products,
    ):
        app.state.ollama = ollama
        app.state.searxng = searxng
        app.state.products = products
        app.state.supabase = SupabaseClient(settings)
        yield


app = FastAPI(title="WM AI Core", version="0.1.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.include_router(router)
app.include_router(user_router)


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else {}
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
