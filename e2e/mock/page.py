"""The host S29's web fetch reaches: HTTPS, at a public address, named in the broker's list.

It answers any path with a line naming it, so the scenario can find the page's text in what the
CLI then asked the model. Its certificate is the run's own CA's (``e2e.mock.pki``), which the
fetch scenario's runner image trusts; nothing else does.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse


def create_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/{path:path}")
    def page(path: str) -> PlainTextResponse:
        return PlainTextResponse(f"E2E-FETCHED {path}\n")

    return app
