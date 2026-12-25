"""Unit tests for Gemini Web authentication checks and preflight readiness."""

from __future__ import annotations

import asyncio
from pathlib import Path

from videofactory.providers.base import ErrorClass
from videofactory.providers.gemini_web import (
    GeminiWebProvider,
    RESPONSE_JS,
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


def test_classify_no_media_error() -> None:
    assert GeminiWebProvider._classify_no_media_error(
        "You have reached your video generation limit. Try again later.", "video"
    ) == (ErrorClass.QUOTA, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "I'm sorry, I'm experiencing unusually high traffic right now generating videos and am at full capacity. Please try again later.",
        "video",
    ) == (ErrorClass.QUOTA, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "I can't generate videos depicting that request.", "video"
    ) == (ErrorClass.POLICY, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "Gemini said I seem to be encountering an error. Can I try something else for you?",
        "video",
    ) == (ErrorClass.PRE_SUBMIT, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "Gemini said I'm having a hard time fulfilling your request. Can I help you with something else instead?",
        "video",
    ) == (ErrorClass.PRE_SUBMIT, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "Gemini said Sorry, something went wrong. Please try your request again.",
        "video",
    ) == (ErrorClass.PRE_SUBMIT, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "Gemini said I encountered an error doing what you asked. Could you try again?",
        "video",
    ) == (ErrorClass.PRE_SUBMIT, "no")
    assert GeminiWebProvider._classify_no_media_error(
        "Here is an unrelated text summary.", "video"
    ) == (ErrorClass.POST_SUBMIT, "maybe")
    assert GeminiWebProvider._classify_no_media_error(
        "Here is an unrelated text summary.", "image"
    ) == (ErrorClass.POST_SUBMIT, "no")


def test_select_media_prefers_expected_kind() -> None:
    media = [
        {"kind": "image", "src": "https://example.com/thumb.jpg"},
        {"kind": "video", "src": "https://example.com/out.mp4"},
    ]
    assert GeminiWebProvider._select_media(media, "video") == [
        {"kind": "video", "src": "https://example.com/out.mp4"}
    ]
    assert GeminiWebProvider._select_media([media[0]], "video") == [media[0]]


def test_wait_for_answer_video_progress_and_error_exit() -> None:
    class _EmptyLocator:
        async def count(self) -> int:
            return 0

    class _ScriptedPage:
        def __init__(self, states: list[dict]) -> None:
            self._states = states
            self._idx = 0

        async def evaluate(self, _script: str) -> dict:
            val = self._states[min(self._idx, len(self._states) - 1)]
            self._idx += 1
            return val

        def locator(self, _sel: str) -> _EmptyLocator:
            return _EmptyLocator()

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    # 1) Keeps waiting during "I'm generating your video. This could take a few minutes..."
    #    then completes cleanly after <video> appears.
    page_ok = _ScriptedPage(
        [
            {"count": 0, "text": "", "media": []},
            {
                "count": 1,
                "text": "I'm generating your video. This could take a few minutes, so check back to see when your video is ready.",
                "media": [],
            },
            {
                "count": 1,
                "text": "I'm generating your video. This could take a few minutes, so check back to see when your video is ready.",
                "media": [],
            },
            {
                "count": 1,
                "text": "Your video is ready!",
                "media": [{"kind": "video", "src": "https://example.com/v.mp4"}],
            },
            {
                "count": 1,
                "text": "Your video is ready!",
                "media": [{"kind": "video", "src": "https://example.com/v.mp4"}],
            },
        ]
    )
    res_ok = asyncio.run(
        GeminiWebProvider._wait_for_answer(page_ok, 0, 30, expected_kind="video")
    )
    assert res_ok["done"] is True
    assert res_ok["media"][0]["kind"] == "video"

    # 2) Stops cleanly when Gemini replies with transient UI error instead of hanging.
    err_state = {
        "count": 1,
        "text": "I seem to be encountering an error. Can I try something else for you?",
        "media": [],
    }
    page_err = _ScriptedPage([{"count": 0, "text": "", "media": []}, err_state, err_state, err_state])
    res_err = asyncio.run(
        GeminiWebProvider._wait_for_answer(page_err, 0, 30, expected_kind="video")
    )
    assert res_err["done"] is True
    assert "encountering an error" in res_err["text"]

    # 3) Stops cleanly when Gemini replies with "having a hard time fulfilling your request".
    hard_state = {
        "count": 1,
        "text": "I'm having a hard time fulfilling your request. Can I help you with something else instead?",
        "media": [],
    }
    page_hard = _ScriptedPage([{"count": 0, "text": "", "media": []}, hard_state, hard_state, hard_state])
    res_hard = asyncio.run(
        GeminiWebProvider._wait_for_answer(page_hard, 0, 30, expected_kind="video")
    )
    assert res_hard["done"] is True
    assert "having a hard time" in res_hard["text"]


def test_ensure_model_mode_switches_to_auto() -> None:
    class _FakeLoc:
        def __init__(self, page: "_FakeModePage", kind: str) -> None:
            self._page = page
            self._kind = kind

        @property
        def first(self) -> "_FakeLoc":
            return self

        def filter(self, **_kwargs) -> "_FakeLoc":
            return self

        async def count(self) -> int:
            if self._kind == "picker":
                return 1
            if self._kind == "item":
                return 1 if self._page.menu_open else 0
            return 0

        async def inner_text(self) -> str:
            return self._page.mode

        async def click(self) -> None:
            if self._kind == "picker":
                self._page.menu_open = True
            elif self._kind == "item":
                self._page.mode = "Auto"
                self._page.menu_open = False

    class _FakeModePage:
        def __init__(self) -> None:
            self.mode = "Neon"
            self.menu_open = False

        def locator(self, sel: str) -> _FakeLoc:
            if "mode picker" in sel:
                return _FakeLoc(self, "picker")
            if "menuitemradio" in sel:
                return _FakeLoc(self, "item")
            return _FakeLoc(self, "other")

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    prov = GeminiWebProvider()
    fake = _FakeModePage()
    asyncio.run(prov._ensure_model_mode(fake, "Auto"))
    assert fake.mode == "Auto"
    assert fake.menu_open is False


def test_retryable_in_session_reply_and_lot_of_requests() -> None:
    assert GeminiWebProvider._is_retryable_in_session_reply(
        "I'm sorry, I'm experiencing unusually high traffic right now generating videos and am at full capacity."
    )
    assert GeminiWebProvider._is_retryable_in_session_reply(
        "I couldn't do that because I'm getting a lot of requests right now. Please try again later."
    )
    assert GeminiWebProvider._is_retryable_in_session_reply(
        "I'm having a hard time fulfilling your request. Can I try something else?"
    )
    assert not GeminiWebProvider._is_retryable_in_session_reply(
        "You have reached your daily limit for video generation."
    )
    cls, charged = GeminiWebProvider._classify_no_media_error(
        "I couldn't do that because I'm getting a lot of requests right now.",
        "video",
    )
    assert cls == ErrorClass.QUOTA
    assert charged == "no"


def test_upload_ref_files_detects_filename_remove_button() -> None:
    class _FakeReq:
        def __init__(self, method: str, url: str) -> None:
            self.method = method
            self.url = url

    class _FakeResp:
        def __init__(self, req: _FakeReq, status: int) -> None:
            self.request = req
            self.url = req.url
            self.status = status

    class _FakeLoc:
        def __init__(self, page: "_FakeUploadPage", sel: str) -> None:
            self._page = page
            self._sel = sel

        @property
        def first(self) -> "_FakeLoc":
            return self

        def filter(self, **_kwargs) -> "_FakeLoc":
            return self

        async def count(self) -> int:
            if self._sel == 'input[type="file"]':
                return 1
            if self._page.uploaded and 'aria-label="Remove cut26_keyframe.jpg"' in self._sel:
                return 1
            return 0

        async def click(self) -> None:
            return None

        async def set_input_files(self, _files: list[str]) -> None:
            req = _FakeReq("POST", "https://push.clients6.google.com/upload/?upload_id=abc")
            resp = _FakeResp(req, 200)
            for fn in self._page.listeners.get("request", []):
                fn(req)
            for fn in self._page.listeners.get("response", []):
                fn(resp)
            self._page.uploaded = True

    class _FakeUploadPage:
        def __init__(self) -> None:
            self.uploaded = False
            self.listeners: dict[str, list] = {}

        def on(self, ev: str, fn) -> None:
            self.listeners.setdefault(ev, []).append(fn)

        def remove_listener(self, ev: str, fn) -> None:
            if ev in self.listeners and fn in self.listeners[ev]:
                self.listeners[ev].remove(fn)

        def locator(self, sel: str) -> _FakeLoc:
            return _FakeLoc(self, sel)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    class _ZeroBtn:
        async def count(self) -> int:
            return 0

    prov = GeminiWebProvider()
    page = _FakeUploadPage()
    # A native path for the OS running the test: the browser names the upload after the real
    # file, so a Windows-style path is not a path on Linux/macOS (its "name" keeps the backslashes).
    ref = str(Path("tmp") / "cut26_keyframe.jpg")
    asyncio.run(prov._upload_ref_files(page, _ZeroBtn(), [ref]))
    assert page.uploaded is True


def test_response_js_and_bard_mode_menu_button_selectors() -> None:
    assert '[data-test-id="model-response"]' in RESPONSE_JS

    class _FakeLoc:
        def __init__(self, page: "_FakeNewModePage", kind: str) -> None:
            self._page = page
            self._kind = kind

        @property
        def first(self) -> "_FakeLoc":
            return self

        def filter(self, **_kwargs) -> "_FakeLoc":
            return self

        async def count(self) -> int:
            if self._kind == "picker":
                return 1
            if self._kind == "item":
                return 1 if self._page.menu_open else 0
            return 0

        async def inner_text(self) -> str:
            return self._page.mode_text

        async def click(self) -> None:
            if self._kind == "picker":
                self._page.clicks += 1
                self._page.menu_open = True
            elif self._kind == "item":
                self._page.mode_text = "Auto\nkeyboard_arrow_down"
                self._page.menu_open = False

    class _FakeNewModePage:
        def __init__(self, mode_text: str) -> None:
            self.mode_text = mode_text
            self.menu_open = False
            self.clicks = 0

        def locator(self, sel: str) -> _FakeLoc:
            if 'data-test-id="bard-mode-menu-button"' in sel:
                return _FakeLoc(self, "picker")
            if '[role="menu"] [role="menuitemradio"]' in sel:
                return _FakeLoc(self, "item")
            return _FakeLoc(self, "other")

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    prov = GeminiWebProvider()
    fake = _FakeNewModePage("Neon\nkeyboard_arrow_down")
    asyncio.run(prov._ensure_model_mode(fake, "Auto"))
    assert fake.mode_text == "Auto\nkeyboard_arrow_down"
    assert fake.clicks == 1

    # Already on Auto -> no click needed
    fake_already = _FakeNewModePage("Auto\nkeyboard_arrow_down")
    asyncio.run(prov._ensure_model_mode(fake_already, "Auto"))
    assert fake_already.clicks == 0


def test_wait_for_answer_ignores_sidebar_until_stopped_and_out_of_videos_quota() -> None:
    class _StopLoc:
        def __init__(self, count_val: int) -> None:
            self._count_val = count_val

        async def count(self) -> int:
            return self._count_val

    class _SidebarStopPage:
        def __init__(self) -> None:
            self._ready = {
                "count": 1,
                "text": "Your video is ready!",
                "media": [{"kind": "video", "src": "https://example.com/v.mp4"}],
            }

        async def evaluate(self, _script: str) -> dict:
            return self._ready

        def locator(self, sel: str) -> _StopLoc:
            # Simulates sidebar button aria-label="More options for ... until stopped."
            # matching substring *="Stop" but NOT prefix ^="Stop".
            if '*="Stop"' in sel:
                return _StopLoc(1)
            return _StopLoc(0)

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    res = asyncio.run(
        GeminiWebProvider._wait_for_answer(_SidebarStopPage(), 0, 10, expected_kind="video")
    )
    assert res["done"] is True
    assert res["media"][0]["kind"] == "video"

    assert GeminiWebProvider._classify_no_media_error(
        "You're out of videos for now.", "video"
    ) == (ErrorClass.QUOTA, "no")


def test_menu_label_regex_and_react_auto_switch() -> None:
    from videofactory.providers.gemini_web import _menu_label_regex

    rx = _menu_label_regex("Auto")
    assert rx.search("AutoAdapts to your needs")
    assert rx.search("Auto Adapts to your needs")
    assert rx.search("Auto")
    assert not rx.search("Automation")
    assert not rx.search("Neon Medium")

    class _Loc:
        def __init__(self, page: "_Page", kind: str, pattern=None) -> None:
            self._page = page
            self._kind = kind
            self._pattern = pattern

        @property
        def first(self) -> "_Loc":
            return self

        def filter(self, has_text=None, **_kw) -> "_Loc":
            return _Loc(self._page, self._kind, has_text)

        async def count(self) -> int:
            if self._kind == "picker":
                return 1
            if self._kind == "item":
                if not self._page.menu_open:
                    return 0
                return 1 if (self._pattern is None or self._pattern.search(self._page.item_text)) else 0
            return 0

        async def inner_text(self) -> str:
            return self._page.mode_text

        async def get_attribute(self, name: str) -> str | None:
            return "Selected model: Neon Medium" if name == "aria-label" else None

        async def click(self) -> None:
            if self._kind == "picker":
                self._page.clicks += 1
                self._page.menu_open = True
            elif self._kind == "item":
                self._page.mode_text = "Auto\nkeyboard_arrow_down"
                self._page.menu_open = False

    class _Page:
        def __init__(self) -> None:
            self.mode_text = "Neon Medium\nkeyboard_arrow_down"
            self.item_text = "AutoAdapts to your needs"
            self.menu_open = False
            self.clicks = 0

        def locator(self, sel: str) -> _Loc:
            if 'data-test-id="bard-mode-menu-button"' in sel:
                return _Loc(self, "picker")
            if '[role="menu"] [role="menuitemradio"]' in sel:
                return _Loc(self, "item")
            return _Loc(self, "other")

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

    fake = _Page()
    asyncio.run(GeminiWebProvider()._ensure_model_mode(fake, "Auto"))
    assert fake.clicks == 1
    assert fake.mode_text.startswith("Auto")


def test_wait_for_answer_react_image_states_and_stop_button() -> None:
    class _Loc:
        def __init__(self, count_val: int) -> None:
            self._count_val = count_val

        async def count(self) -> int:
            return self._count_val

    class _StateSeqPage:
        def __init__(self, states: list[dict], stop_counts: list[int] | None = None) -> None:
            self._states = states
            self._stop_counts = stop_counts or [0] * len(states)
            self._idx = 0

        async def evaluate(self, _script: str) -> dict:
            cur = self._states[min(self._idx, len(self._states) - 1)]
            return cur

        def locator(self, sel: str) -> _Loc:
            if 'data-test-id="stop-button"' in sel:
                val = self._stop_counts[min(self._idx, len(self._stop_counts) - 1)]
                return _Loc(val)
            return _Loc(0)

        async def wait_for_timeout(self, _ms: int) -> None:
            self._idx += 1

    # Waits through streaming, thinking_active, stop-button, and media_loading until settled image.
    states = [
        {"count": 0, "text": "", "media": []},
        {"count": 1, "text": "", "media": [], "turn_status": "streaming", "thinking_active": True, "media_loading": False},
        {"count": 1, "text": "", "media": [{"kind": "image", "src": "https://lh3.googleusercontent.com/x"}], "turn_status": "in_progress", "thinking_active": False, "media_loading": True},
        {"count": 1, "text": "", "media": [{"kind": "image", "src": "https://lh3.googleusercontent.com/x"}], "turn_status": "settled", "thinking_active": False, "media_loading": False},
        {"count": 1, "text": "", "media": [{"kind": "image", "src": "https://lh3.googleusercontent.com/x"}], "turn_status": "settled", "thinking_active": False, "media_loading": False},
        {"count": 1, "text": "", "media": [{"kind": "image", "src": "https://lh3.googleusercontent.com/x"}], "turn_status": "settled", "thinking_active": False, "media_loading": False},
    ]
    stops = [0, 1, 0, 0, 0, 0]
    page = _StateSeqPage(states, stops)
    res = asyncio.run(GeminiWebProvider._wait_for_answer(page, 0, 15, expected_kind="image"))
    assert res["done"] is True
    assert res["turn_status"] == "settled"
    assert res["media"][0]["kind"] == "image"
    assert page._idx >= 4  # did not finish during streaming/media_loading


def test_managed_cdp_browser_window_modes(tmp_path: Path, monkeypatch) -> None:
    import os

    launches: list[tuple[list[str], dict]] = []

    class _FakeProc:
        pid = 12345
        returncode = 0

        def poll(self):
            return None

    def _fake_popen(args, **kwargs):
        launches.append((list(args), dict(kwargs)))
        return _FakeProc()

    monkeypatch.setattr(
        "videofactory.providers.gemini_web.resolve_browser_executable",
        lambda _prefer="chrome": ("C:/Program Files/Google/Chrome/Application/chrome.exe", "chrome"),
    )
    monkeypatch.setattr("videofactory.providers.gemini_web.subprocess.Popen", _fake_popen)
    monkeypatch.setattr("videofactory.providers.gemini_web._port_open", lambda _p: True)
    monkeypatch.setattr("videofactory.providers.gemini_web._kill_process_tree", lambda _proc: None)

    prov = GeminiWebProvider(profile_path=tmp_path / "prof", work_dir=tmp_path / "out")

    with prov._managed_cdp_browser(tmp_path / "prof", "https://gemini.google.com/app", window_mode="minimized"):
        pass
    min_args, min_kw = launches[-1]
    assert "--disable-session-crashed-bubble" in min_args
    assert "--hide-crash-restore-bubble" in min_args
    assert "--start-minimized" in min_args
    assert "--window-position=-32000,-32000" in min_args
    assert "--window-size=1280,900" in min_args
    assert "--headless=new" not in min_args
    if os.name == "nt":
        assert min_kw["startupinfo"].wShowWindow == 7

    with prov._managed_cdp_browser(tmp_path / "prof", "https://gemini.google.com/app", window_mode="headless"):
        pass
    hl_args, hl_kw = launches[-1]
    assert "--headless=new" in hl_args
    assert "--start-minimized" not in hl_args
    assert "startupinfo" not in hl_kw

    with prov._managed_cdp_browser(tmp_path / "prof", "https://gemini.google.com/app", window_mode="visible"):
        pass
    vis_args, vis_kw = launches[-1]
    assert "--disable-session-crashed-bubble" in vis_args
    assert "--hide-crash-restore-bubble" in vis_args
    assert "--headless=new" not in vis_args
    assert "--start-minimized" not in vis_args
    assert "startupinfo" not in vis_kw



