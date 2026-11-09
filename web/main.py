"""AgentShelf web app: the workshop page plus a small JSON API.

    uvicorn web.main:app --reload        then open http://127.0.0.1:8000
"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from shelf.catalog import Build, catalog, quote, readiness, validate

HERE = Path(__file__).resolve().parent


class KnowledgeIn(BaseModel):
    type: str = Field(max_length=32)
    label: str = Field(default="", max_length=60)
    text: str = Field(default="", max_length=4000)


class BuildIn(BaseModel):
    name: str = Field(default="", max_length=40)
    base: str | None = None
    personality: str | None = None
    skills: list[str] = Field(default_factory=list, max_length=20)
    knowledge: list[KnowledgeIn] = Field(default_factory=list, max_length=20)
    guardrails: list[str] = Field(default_factory=list, max_length=20)
    integrations: list[str] = Field(default_factory=list, max_length=20)


def create_app() -> FastAPI:
    app = FastAPI(title="AgentShelf", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        return resp

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {})

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/api/catalog")
    def get_catalog():
        return catalog()

    @app.post("/api/quote")
    def post_quote(body: BuildIn):
        """Validate and price a build. The browser shows the same math; this is the source of truth."""
        build = Build(**{**body.model_dump(), "knowledge": [k.model_dump() for k in body.knowledge]})
        return {"problems": validate(build), "quote": quote(build), "readiness": readiness(build)}

    return app


app = create_app()
