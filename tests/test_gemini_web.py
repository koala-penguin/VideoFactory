"""Unit tests for Gemini Web authentication checks and preflight readiness."""

from __future__ import annotations

import asyncio
from pathlib import Path

from videofactory.providers.gemini_web import (
    GeminiWebProvider,
    SIGNED_IN_MARKER,
    _has_google_auth_cookies,
)


def test_has_google_auth_cookies() -> None:
    # Anonymous/logged-out cookies alone must not count as signed in.
    assert _has_google_auth_cookies(
        [
            {"name": "NID", "value": "511=anon", "domain": ".google.com"},
            {"name": "SOCS", "value": "CAISHAgB", "domain": ".google.com"},
        ]
    ) is False

    # Non-Google domain or empty cookie values must fail.
    assert _has_google_auth_cookies(
        [{"name": "SID", "value": "abc", "domain": "example.com"}]
    ) is False
    assert _has_google_auth_cookies(
        [{"name": "__Secure-1PSID", "value": "   ", "domain": ".google.com"}]
    ) is False

    # Genuine Google session cookies pass for google.com / subdomains.
    for cookie_name in ("SID", "__Secure-1PSID", "__Secure-3PSID", "SAPISID"):
        assert _has_google_auth_cookies(
            [{"name": cookie_name, "value": "token-value", "domain": ".google.com"}]
        ) is True
        assert _has_google_auth_cookies(
            [{"name": cookie_name, "value": "token-value", "domain": "gemini.google.com"}]
        ) is True


def test_gemini_preflight_requires_verified_signin_marker(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "videofactory.providers.gemini_web.resolve_browser_executable",
        lambda _prefer="chrome": ("C:/Program Files/Google/Chrome/Application/chrome.exe", "chrome"),
    )
    prof = tmp_path / "gemini_web-default"
    cookies_file = prof / "Default" / "Network" / "Cookies"
    cookies_file.parent.mkdir(parents=True, exist_ok=True)
    cookies_file.write_bytes(b"SQLite format 3\x00")

    prov = GeminiWebProvider(profile_path=prof, work_dir=tmp_path / "out")

    # Anonymous Cookies file without verified sign-in marker is NOT ready.
    st_unverified = prov.preflight()
    assert st_unverified.ready is False
    assert "vf login gemini" in st_unverified.detail

    # Once login verification writes the marker, preflight reports ready.
    (prof / SIGNED_IN_MARKER).write_text('{"signed_in": true}', encoding="utf-8")
    st_ready = prov.preflight()
    assert st_ready.ready is True


def test_is_page_signed_in_distinguishes_logged_out_composer() -> None:
    class _FakePage:
        def __init__(self, url: str, eval_result: bool) -> None:
            self.url = url
            self._eval_result = eval_result

        async def evaluate(self, _script: str) -> bool:
            return self._eval_result

    class _FakeContext:
        def __init__(self, cookies: list[dict[str, str]]) -> None:
            self._cookies = cookies

        async def cookies(self, _urls: list[str] | None = None) -> list[dict[str, str]]:
            return self._cookies

    anon_cookies = [{"name": "NID", "value": "anon", "domain": ".google.com"}]
    auth_cookies = [{"name": "__Secure-1PSID", "value": "real-session", "domain": ".google.com"}]

    async def _run() -> None:
        # Bug repro: logged-out gemini.google.com/app has visible composer, no Google auth cookies.
        assert await GeminiWebProvider._is_page_signed_in(
            _FakeContext(anon_cookies),
            _FakePage("https://gemini.google.com/app?hl=en", True),
        ) is False

        # Still on accounts.google.com OAuth flow even with auth cookies -> False.
        assert await GeminiWebProvider._is_page_signed_in(
            _FakeContext(auth_cookies),
            _FakePage("https://accounts.google.com/v3/signin/identifier", True),
        ) is False

        # On gemini.google.com with auth cookies, but visible ServiceLogin sign-in button -> False.
        assert await GeminiWebProvider._is_page_signed_in(
            _FakeContext(auth_cookies),
            _FakePage("https://gemini.google.com/app?hl=en", False),
        ) is False

        # Auth cookies + gemini.google.com + visible composer + no Sign-in button -> True.
        assert await GeminiWebProvider._is_page_signed_in(
            _FakeContext(auth_cookies),
            _FakePage("https://gemini.google.com/app?hl=en", True),
        ) is True

    asyncio.run(_run())


def test_download_media_supports_blob_urls(tmp_path: Path) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\nfake-gemini-png-payload"
    import base64

    b64 = base64.b64encode(png_bytes).decode("ascii")

    class _FakeBlobPage:
        def __init__(self) -> None:
            self.seen_urls: list[str] = []

        async def evaluate(self, _script: str, arg: str) -> str:
            self.seen_urls.append(arg)
            return f"data:image/png;base64,{b64}"

    class _FakeRequest:
        async def get(self, url: str):
            raise AssertionError(f"context.request.get should not be called for {url}")

    class _FakeContext:
        request = _FakeRequest()

    prov = GeminiWebProvider(profile_path=tmp_path / "prof", work_dir=tmp_path / "out")
    fake_page = _FakeBlobPage()
    blob_url = "blob:https://gemini.google.com/d735d71d-dabe-4f0d-aa9a-84679d47f578"
    saved = asyncio.run(
        prov._download_media(
            _FakeContext(),
            [{"kind": "image", "src": blob_url}],
            "step1_hero",
            page=fake_page,
        )
    )
    assert fake_page.seen_urls == [blob_url]
    assert len(saved) == 1
    assert saved[0].suffix == ".png"
    assert saved[0].read_bytes() == png_bytes
