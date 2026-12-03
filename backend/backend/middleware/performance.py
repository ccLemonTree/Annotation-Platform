"""Request timing and logging without buffering ASGI response bodies."""
import logging
from time import perf_counter

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class PerformanceMonitorMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.slow_request_threshold = 1.0

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        start = perf_counter()
        method, path = scope["method"], scope["path"]

        async def timed_send(message):
            if message["type"] == "http.response.start":
                elapsed = perf_counter() - start
                MutableHeaders(scope=message)["X-Process-Time"] = str(round(elapsed, 3))
                if elapsed > self.slow_request_threshold:
                    logger.warning("Slow request: %s %s - Time: %.3fs - Status: %s", method, path, elapsed, message["status"])
                logger.debug("%s %s - Status: %s - Time: %.3fs", method, path, message["status"], elapsed)
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        except Exception as error:
            logger.error("Request failed: %s %s - Error: %s - Time: %.3fs", method, path, error, perf_counter() - start)
            raise


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        client = scope.get("client")
        ip = client[0] if client else "unknown"
        method, path = scope["method"], scope["path"]
        logger.info("Request started: %s %s - Client: %s", method, path, ip)

        async def logged_send(message):
            if message["type"] == "http.response.start":
                logger.info("Request completed: %s %s - Status: %s - Client: %s", method, path, message["status"], ip)
            await send(message)

        await self.app(scope, receive, logged_send)


class ErrorHandlingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        except Exception as error:
            logger.exception("Unhandled exception in %s %s: %s", scope["method"], scope["path"], error)
            raise
