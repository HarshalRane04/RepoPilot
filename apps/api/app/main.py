import logging
import traceback
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.services.model_gateway import ModelProviderError, RunStopped
from app.services.runtime_secrets import effective_settings
from app.services.workspace_cleanup import WorkspaceCleanupService
from app.telemetry.logging import configure_logging

MAX_REQUEST_BODY_BYTES = 1_000_000


def create_app() -> FastAPI:
    configure_logging()
    config = effective_settings(settings)
    web = urlsplit(config.web_app_url)
    allowed_origins = {f"{web.scheme}://{web.netloc}"}
    local_session = config.environment == "local" and config.dev_header_auth_enabled
    if config.environment == "local" and web.hostname in {"localhost", "127.0.0.1"}:
        # Same configured port, whether the developer opened a URL using the name or address.
        port = f":{web.port}" if web.port else ""
        allowed_origins.update(f"{web.scheme}://{host}{port}" for host in ("localhost", "127.0.0.1"))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        WorkspaceCleanupService(max_age_seconds=settings.workspace_cleanup_max_age_seconds).cleanup_stale_workspaces()
        yield

    app = FastAPI(
        title="RepoPilot AI API",
        version="0.1.0",
        description="Self-hosted task planning, isolated implementation and patch review.",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        # A malformed field can contain an entire private source file or credential.
        errors = [{"loc": err["loc"], "msg": err["msg"], "type": err["type"]} for err in exc.errors()[:10]]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(ModelProviderError)
    async def provider_error(_request: Request, exc: ModelProviderError):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(RunStopped)
    async def run_stopped(_request: Request, exc: RunStopped):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.middleware("http")
    async def request_body_limit(request: Request, call_next):
        # CORS controls response access. Also reject state changes from other
        # browser origins, including form posts that need no preflight.
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            same_origin = str(request.base_url).rstrip("/")
            if (
                (origin is not None and origin not in allowed_origins and origin != same_origin)
                or (not origin and request.headers.get("sec-fetch-site") in {"cross-site", "same-site"})
            ):
                return JSONResponse({"detail": "Use the configured RepoPilot web origin."}, status_code=403)

        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_length = int(content_length)
            except ValueError:
                return JSONResponse({"detail": "Invalid content length."}, status_code=400)
            if declared_length > MAX_REQUEST_BODY_BYTES:
                return JSONResponse({"detail": "Request body too large."}, status_code=413)

        received = 0
        original_receive = request.receive

        async def limited_receive():
            nonlocal received
            message = await original_receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_REQUEST_BODY_BYTES:
                    raise RequestBodyTooLarge
            return message

        try:
            limited_request = Request(request.scope, limited_receive)
            return await call_next(limited_request)
        except RequestBodyTooLarge:
            return JSONResponse({"detail": "Request body too large."}, status_code=413)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            # Keep the error inside CORS so a browser can tell it apart from
            # a disconnected server. Validation errors can embed private code.
            reference = uuid4().hex[:12]
            frames = traceback.extract_tb(exc.__traceback__)
            locations = [
                f"{frame.filename.rsplit('/', 1)[-1]}:{frame.lineno} {frame.name}"
                for frame in frames if "/app/" in frame.filename
            ]
            logging.getLogger(__name__).error(
                "Request failed [%s] %s %s", reference, type(exc).__name__, " -> ".join(locations[-10:])
            )
            response = JSONResponse({
                "detail": f"RepoPilot encountered an internal error. Refresh to check the result. Reference {reference}.",
            }, status_code=500)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Retry-After"],
    )
    if local_session:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "api"])
    app.include_router(api_router)

    if settings.enable_otel:
        FastAPIInstrumentor.instrument_app(app)

    return app


class RequestBodyTooLarge(Exception):
    pass


app = create_app()
