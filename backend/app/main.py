"""FastAPI application entry point."""

from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.dependencies import build_call_manager
from app.api.routes.calls import router as calls_router
from app.api.routes.health import router as health_router
from app.api.websocket import router as ws_router
from app.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    logger = get_logger(__name__)

    call_manager, event_hub, audio_coordinator = build_call_manager(resolved_settings)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        try:
            yield
        finally:
            coordinator = getattr(app_instance.state, "audio_coordinator", None)
            if coordinator is not None:
                await coordinator.shutdown_all()

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    application.state.settings = resolved_settings
    application.state.call_manager = call_manager
    application.state.event_hub = event_hub
    application.state.audio_coordinator = audio_coordinator

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def request_context_middleware(request: Request, call_next) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid4().hex
        request.state.request_id = request_id
        start_time = perf_counter()
        response = await call_next(request)
        duration_ms = (perf_counter() - start_time) * 1000.0
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "%s %s -> %s (%.2fms) [request_id=%s]",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
        )
        return response

    register_exception_handlers(application)

    # Expose both root liveness (/health) and versioned health (/api/v1/health).
    application.include_router(health_router)
    application.include_router(health_router, prefix="/api/v1")

    # Phase 1 call lifecycle REST + WebSocket application events.
    application.include_router(calls_router, prefix="/api/v1")
    application.include_router(ws_router, prefix="/api/v1")

    return application


app = create_app()
