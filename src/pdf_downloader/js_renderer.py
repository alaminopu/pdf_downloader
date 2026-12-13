"""Optional headless-browser HTML renderer for JavaScript-heavy pages (Playwright)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse


def ensure_playwright_available() -> Any:
    """Import and return ``playwright.async_api``, or raise a helpful ValueError."""
    try:
        from playwright import async_api  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ValueError(
            "JavaScript rendering (--js) requires the optional Playwright dependency.\n"
            "Install it with:\n"
            "  pip install 'pdf-downloader[js]'\n"
            "  playwright install chromium"
        ) from exc
    return async_api


class JsPageRenderer:
    """Async context manager wrapping a headless Chromium browser for page rendering."""

    def __init__(
        self,
        *,
        user_agent: str,
        scoped_headers: dict[str, str],
        trusted_origins: set[tuple[str, str]],
        cookies: Any,
        timeout: float,
        verify_ssl: bool,
    ) -> None:
        self._user_agent = user_agent
        self._scoped_headers = scoped_headers
        self._trusted_origins = trusted_origins
        self._cookies = cookies
        self._timeout_ms = int(timeout * 1000)
        self._verify_ssl = verify_ssl
        self._pw_cm: Any = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None

    async def __aenter__(self) -> JsPageRenderer:
        async_api = ensure_playwright_available()
        self._pw_cm = async_api.async_playwright()
        self._pw = await self._pw_cm.__aenter__()
        self._browser = await self._pw.chromium.launch(headless=True)
        self._context = await self._browser.new_context(
            user_agent=self._user_agent,
            ignore_https_errors=not self._verify_ssl,
        )

        # Scope cookies from the jar to their respective domains/security flags
        pw_cookies = []
        jar = getattr(self._cookies, "jar", None)
        if jar is not None:
            for c in jar:
                if not c.domain:
                    continue
                pw_cookies.append(
                    {
                        "name": c.name,
                        "value": c.value or "",
                        "domain": c.domain,
                        "path": c.path or "/",
                        "secure": bool(c.secure),
                    }
                )
        if pw_cookies:
            await self._context.add_cookies(pw_cookies)

        # Inject custom headers ONLY on trusted origins so credentials never leak to 3rd-party hosts
        if self._scoped_headers:
            trusted = self._trusted_origins
            scoped = self._scoped_headers

            async def _route_handler(route: Any) -> None:
                parsed = urlparse(route.request.url)
                origin = (parsed.scheme.lower(), parsed.netloc.lower())
                if origin in trusted:
                    merged = {**route.request.headers, **scoped}
                    await route.continue_(headers=merged)
                else:
                    await route.continue_()

            await self._context.route("**/*", _route_handler)

        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._context is not None:
            await self._context.close()
        if self._browser is not None:
            await self._browser.close()
        if self._pw_cm is not None:
            await self._pw_cm.__aexit__(exc_type, exc, tb)

    async def fetch_html(self, url: str) -> tuple[str, str]:
        """Render ``url`` in Chromium and return ``(final_url, html)``."""
        page = await self._context.new_page()
        try:
            try:
                await page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
            except Exception:
                # Chatty pages with live websockets/analytics may time out waiting for networkidle;
                # fall back to whatever DOM has already loaded if navigation succeeded.
                if page.url == "about:blank":
                    raise
            html = await page.content()
            return page.url, html
        finally:
            await page.close()
