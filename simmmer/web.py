"""Shared by every web page: static files, their version, and the security headers."""
from __future__ import annotations

import hashlib
import mimetypes
from importlib import resources
from pathlib import Path

import jinja2
from fastapi.staticfiles import StaticFiles

mimetypes.add_type("text/javascript", ".js")     # some Windows machines map .js to text/plain
mimetypes.add_type("image/webp", ".webp")        # and do not know .webp

STATIC = Path(str(resources.files("simmmer").joinpath("static")))
VERSION = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(STATIC.rglob("*")) if p.is_file())).hexdigest()[:10]

# Every script is our own; the only outside files are the fonts.
CSP = ("default-src 'self'; "
       "script-src 'self'; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"}


class Static(StaticFiles):
    """Every page asks for files with ``?v=VERSION``, so browsers may keep them for good."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200 and f"v={VERSION}" in scope.get("query_string", b"").decode("latin-1"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def environment(*folder: str) -> jinja2.Environment:
    """Templates from ``simmmer/templates/<folder>``; ``head.html`` and ``logo.html`` are shared by all."""
    root = resources.files("simmmer").joinpath("templates")

    def load(name: str) -> str:
        base = root if name in ("head.html", "logo.html") else root.joinpath(*folder)
        return base.joinpath(name).read_text("utf-8")

    env = jinja2.Environment(autoescape=True, loader=jinja2.FunctionLoader(load))
    env.globals["v"] = VERSION
    return env
