import os
import threading
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import config, db, statement_ai
from app.assets import Assets
from app.money import format_cents, plain_amount


class HashedStaticFiles(StaticFiles):
    """Long-lived caching for ?v=<hash> URLs; revalidate anything else."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if b"v=" in scope.get("query_string", b""):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def is_cross_site(request: Request) -> bool:
    """CSRF guard: true when a browser says this request came from another site.

    Auth lives in Cloudflare Access, so the app must not trust a request just
    because it carries the Access cookie. Clients that send neither header
    (curl, tests) aren't browsers and can't be driven by a malicious page.
    """
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is not None:
        return urlsplit(origin).netloc != request.headers.get("host")
    return False


def _pretty_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}, {d.year}"


def _day_date(iso: str) -> str:
    """'Fri, Nov 6': the masthead's date."""
    d = date.fromisoformat(iso)
    return f"{d:%a}, {d:%b} {d.day}"


def _short_date(iso: str) -> str:
    """'Nov 9': a date in a list that's all one statement period."""
    d = date.fromisoformat(iso)
    return f"{d:%b} {d.day}"


def create_app(db_path: Path | str | None = None) -> FastAPI:
    path = db_path or config.db_path()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = db.connect(path)
        db.migrate(conn)
        app.state.conn = conn
        app.state.db_lock = threading.Lock()  # held per request by deps.get_conn
        yield
        conn.close()

    app = FastAPI(title="Reconcile", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    assets = Assets(config.STATIC_DIR)
    templates = Jinja2Templates(directory=config.TEMPLATES_DIR)
    templates.env.globals.update(static_url=assets.url, asset_version=assets.version)
    templates.env.filters.update(money=format_cents, plain_amount=plain_amount, pretty_date=_pretty_date,
                                 day_date=_day_date, short_date=_short_date)
    app.state.assets = assets
    app.state.templates = templates
    # Reading statements with Claude: offered only when the server has an API key (from
    # the environment; on the server, docker compose loads it from .env). Tests swap in a
    # fake reader.
    app.state.ai_enabled = bool(os.environ.get("ANTHROPIC_API_KEY"))
    app.state.read_statement = statement_ai.read_statement

    @app.middleware("http")
    async def reject_cross_site_writes(request: Request, call_next):
        if request.method not in SAFE_METHODS and is_cross_site(request):
            return PlainTextResponse("Cross-site request blocked", status_code=403)
        return await call_next(request)

    @app.exception_handler(OverflowError)
    async def number_too_large(request: Request, exc: OverflowError):
        # An id, cursor or row count past SQLite's 64-bit integers.
        return PlainTextResponse("Number too large", status_code=400)

    app.mount("/static", HashedStaticFiles(directory=config.STATIC_DIR), name="static")

    from app.routes import bills, export, joint, overview, plan, pwa, reconcile, register, spending, transactions

    for module in (overview, register, transactions, reconcile, spending, bills, joint, plan, export, pwa):
        app.include_router(module.router)
    return app


app = create_app()
