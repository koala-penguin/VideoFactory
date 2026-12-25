"""Security and guardrail tests for ChatGPT Web CHAT-only mode."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from videofactory.browser_guard import ChatGPTGuard, GuardrailViolation
from videofactory.state import StateStore


def test_chat_url_allowlist() -> None:
    ChatGPTGuard.assert_chat_url("https://chatgpt.com/")
    ChatGPTGuard.assert_chat_url("https://chatgpt.com/?temporary-chat=true")
    ChatGPTGuard.assert_chat_url("https://chatgpt.com/c/6745abc-1234")
    ChatGPTGuard.assert_chat_url("https://chatgpt.com/c/local-chatgpt%3Ae7cbc300-9b28-4c2b-bee7-288c58b26969")

    for bad in (
        "https://chatgpt.com/codex",
        "https://chatgpt.com/codex/tasks/123",
        "https://chatgpt.com/work",
        "https://chatgpt.com/g/g-12345-custom",
        "https://platform.openai.com/api",
    ):
        with pytest.raises(GuardrailViolation):
            ChatGPTGuard.assert_chat_url(bad)


def test_network_kill_switch_trips_persistent_breaker(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    audit_log = tmp_path / "audit.log"
    guard = ChatGPTGuard(state_store=db, audit_log_path=audit_log)

    # Allowed ChatGPT Chat URLs
    assert guard.handle_url("https://chatgpt.com/backend-api/f/conversation")[0] is True
    assert guard.handle_url("https://files.oaiusercontent.com/file-123.png")[0] is True
    assert guard.handle_url("wss://ws.chatgpt.com/ws/v1")[0] is True

    # Unknown third-party host aborted without breaking valid session
    allowed, _reason = guard.handle_url("https://evil.example.com/track")
    assert allowed is False
    assert not db.is_circuit_broken("chatgpt_web")[0]

    # Denylisted endpoint aborts AND trips persistent circuit breaker
    allowed_bad, reason_bad = guard.handle_url("https://chatgpt.com/backend-api/codex/tasks")
    assert allowed_bad is False
    assert "Denylisted" in reason_bad
    broken, breaker_reason = db.is_circuit_broken("chatgpt_web")
    assert broken is True
    assert "backend-api/codex" in (breaker_reason or "")
    with pytest.raises(GuardrailViolation):
        guard.check_circuit_breaker()

    log_txt = audit_log.read_text(encoding="utf-8")
    assert "ABORT" in log_txt
    assert guard.handle_url("https://chatgpt.com/")[0] is False

    # Resetting DB breaker clears stale in-memory abort_reason on the same guard instance
    assert db.reset_circuit_breaker("chatgpt_web") is True
    guard.check_circuit_breaker()
    db.close()


def test_userinfo_host_spoof_percent_encoding_and_wham_blocked() -> None:
    assert ChatGPTGuard.evaluate_request_url("https://chatgpt.com:x@evil.example/api")[0] is False

    for bad_url in (
        "https://chatgpt.com/backend-api/wham/tasks",
        "https://chatgpt.com/backend-api/%63odex/tasks",
        "wss://chatgpt.com/codex/stream",
        "https://chatgpt.com/#frag/codex",
    ):
        allowed, trip, _ = ChatGPTGuard.evaluate_request_url(bad_url)
        assert allowed is False
        if "frag" not in bad_url:
            assert trip is True


def test_async_playwright_context_guards(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    guard = ChatGPTGuard(state_store=db, audit_log_path=tmp_path / "audit.log")

    class _FakeContext:
        def __init__(self) -> None:
            self.pages: list = []
            self.route_cb = None
            self.ws_cb = None
            self.handlers: dict[str, list] = {}

        async def route(self, _pat: str, cb) -> None:
            self.route_cb = cb

        async def route_web_socket(self, _pat: str, cb) -> None:
            self.ws_cb = cb

        def on(self, event: str, cb) -> None:
            self.handlers.setdefault(event, []).append(cb)

    class _FakeWS:
        def __init__(self, url: str) -> None:
            self.url = url
            self.connected = False
            self.closed = False

        def connect_to_server(self) -> None:
            self.connected = True

        async def close(self, **_kw) -> None:
            self.closed = True

    class _FakeRoute:
        def __init__(self, url: str, headers: dict[str, str] | None = None, *, nav: bool = False, redirect_loc: str | None = None) -> None:
            self.aborted = False
            self.continued = False
            self.fulfilled = False
            self._redirect_loc = redirect_loc
            self.request = SimpleNamespace(
                url=url,
                _headers=headers or {},
                all_headers=self._all_headers,
                is_navigation_request=lambda: nav,
            )

        async def _all_headers(self) -> dict[str, str]:
            return self.request._headers

        async def abort(self, _err: str = "failed") -> None:
            self.aborted = True

        async def continue_(self) -> None:
            self.continued = True

        async def fetch(self, **_kw):
            if self._redirect_loc:
                return SimpleNamespace(status=302, headers={"location": self._redirect_loc})
            return SimpleNamespace(status=200, headers={})

        async def fulfill(self, **_kw) -> None:
            self.fulfilled = True

    async def _run() -> None:
        ctx = _FakeContext()
        await guard.attach_to_context(ctx)
        assert ctx.ws_cb is not None and ctx.route_cb is not None

        # Allowed WebSocket calls connect_to_server()
        ws_ok = _FakeWS("wss://ws.chatgpt.com/ws/chat")
        await ctx.ws_cb(ws_ok)
        assert ws_ok.connected is True and ws_ok.closed is False

        # Benign non-allowlisted WebSocket closes WITHOUT tripping breaker
        ws_unknown = _FakeWS("wss://metrics.example.com/ws")
        await ctx.ws_cb(ws_unknown)
        assert ws_unknown.closed is True
        assert db.is_circuit_broken("chatgpt_web")[0] is False

        # 3xx redirect to /codex is blocked BEFORE fulfill and trips breaker
        r_redir = _FakeRoute("https://chatgpt.com/", nav=True, redirect_loc="/codex")
        await ctx.route_cb(r_redir)
        assert r_redir.aborted is True and r_redir.fulfilled is False
        assert db.is_circuit_broken("chatgpt_web")[0] is True

        # Reset and test ChatGPT-Account-Id workspace header block
        db.reset_circuit_breaker("chatgpt_web")
        r_hdr = _FakeRoute(
            "https://chatgpt.com/backend-api/f/conversation",
            headers={"ChatGPT-Account-Id": "org-work-999"},
        )
        await ctx.route_cb(r_hdr)
        assert r_hdr.aborted is True
        assert db.is_circuit_broken("chatgpt_web")[0] is True

    asyncio.run(_run())
    db.close()


def test_chatgpt_provider_has_no_openai_sdk_imports_or_forbidden_tokens() -> None:
    src_root = Path(__file__).resolve().parent.parent / "src" / "videofactory"
    chatgpt_file = src_root / "providers" / "chatgpt_web.py"
    source = chatgpt_file.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "openai" not in alias.name.lower()
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert "openai" not in node.module.lower()

    token = "cod" + "ex"
    assert token not in source.lower()
    guard_file = src_root / "browser_guard.py"
    assert token in guard_file.read_text(encoding="utf-8").lower()


def test_launch_options_and_sso_login_hosts(tmp_path: Path) -> None:
    opts = ChatGPTGuard.launch_options()
    args = opts.get("args", [])
    assert args, "launch_options must specify Chromium flags"
    assert all(isinstance(arg, str) and arg.startswith("--") for arg in args)
    assert "about:blank" not in args

    db = StateStore(tmp_path / "state.sqlite")
    audit_log = tmp_path / "audit.log"

    # During interactive login (allow_sso=True), SSO hosts and CDNs are permitted
    # while blocked ChatGPT routes remain hard-denied.
    login_guard = ChatGPTGuard(state_store=db, audit_log_path=audit_log, allow_sso=True)
    for ok_url in (
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://ssl.gstatic.com/accounts/static/widget.js",
        "https://login.live.com/oauth20_authorize.srf",
        "https://auth.openai.com/authorize",
        "https://challenges.cloudflare.com/turnstile/v0/api.js",
    ):
        allowed, reason = login_guard.handle_url(ok_url)
        assert allowed, f"Expected SSO login URL allowed, got blocked ({reason}): {ok_url}"

    # Strict runtime mode (allow_sso=False) keeps external SSO hosts blocked.
    strict_guard = ChatGPTGuard(state_store=db, audit_log_path=audit_log, allow_sso=False)
    allowed_sso_strict, _ = strict_guard.handle_url("https://accounts.google.com/o/oauth2/v2/auth")
    assert not allowed_sso_strict

    # Denylist takes precedence even when allow_sso=True.
    for blocked_url in (
        "https://chatgpt.com/codex",
        "https://chatgpt.com/backend-api/codex/tasks",
    ):
        allowed_bad, reason_bad = login_guard.handle_url(blocked_url)
        assert not allowed_bad
        assert "Denylisted" in reason_bad
        assert db.is_circuit_broken("chatgpt_web")[0] is True
        db.reset_circuit_breaker("chatgpt_web")

    db.close()


def test_passive_homepage_probes_blocked_without_tripping_breaker(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    audit_log = tmp_path / "audit.log"
    guard = ChatGPTGuard(state_store=db, audit_log_path=audit_log, allow_sso=False)

    for passive_url in (
        "https://chatgpt.com/backend-api/wham/accounts/check",
        "https://chatgpt.com/backend-api/wham/usage",
        "https://chatgpt.com/backend-api/codex/sites/access",
        "https://chatgpt.com/backend-api/codex/notification/subscriptions",
    ):
        allowed, trip, reason = ChatGPTGuard.evaluate_request_url(passive_url, method="GET")
        assert allowed is False
        assert trip is False
        assert "passive" in reason.lower()

        ok, _ = guard.handle_url(passive_url, method="GET")
        assert ok is False
        assert db.is_circuit_broken("chatgpt_web")[0] is False

    # Passive notification subscription syncs may use POST on homepage load: blocked without tripping.
    allowed_notif_post, trip_notif_post, reason_notif_post = ChatGPTGuard.evaluate_request_url(
        "https://chatgpt.com/backend-api/codex/notification/subscriptions", method="POST"
    )
    assert allowed_notif_post is False
    assert trip_notif_post is False
    assert "passive" in reason_notif_post.lower()
    ok_notif_post, _ = guard.handle_url(
        "https://chatgpt.com/backend-api/codex/notification/subscriptions", method="POST"
    )
    assert ok_notif_post is False
    assert db.is_circuit_broken("chatgpt_web")[0] is False

    # Mutating POST or active task/fragment endpoints MUST still trip the breaker.
    for active_url, method in (
        ("https://chatgpt.com/backend-api/wham/accounts/check", "POST"),
        ("https://chatgpt.com/backend-api/codex/tasks", "POST"),
        ("https://chatgpt.com/backend-api/wham/tasks", "GET"),
        ("https://chatgpt.com/backend-api/codex/tasks", "GET"),
        ("https://chatgpt.com/backend-api/%63odex/tasks", "GET"),
        ("https://chatgpt.com/backend-api/wham/usage#/codex", "GET"),
    ):
        allowed, trip, _ = ChatGPTGuard.evaluate_request_url(active_url, method=method)
        assert allowed is False
        assert trip is True

    ok_post, _ = guard.handle_url("https://chatgpt.com/backend-api/wham/accounts/check", method="POST")
    assert ok_post is False
    assert db.is_circuit_broken("chatgpt_web")[0] is True
    db.reset_circuit_breaker("chatgpt_web")

    ok_codex_post, _ = guard.handle_url("https://chatgpt.com/backend-api/codex/tasks", method="POST")
    assert ok_codex_post is False
    assert db.is_circuit_broken("chatgpt_web")[0] is True
    db.close()


def test_account_id_uuid_pinning_and_runtime_enforcement(tmp_path: Path) -> None:
    from videofactory.browser_guard import load_pinned_account_id, save_pinned_account_id

    db = StateStore(tmp_path / "state.sqlite")
    audit_log = tmp_path / "audit.log"
    pinned_uuid = "47ddc6b0-b61a-4559-ac37-1ea077550153"
    other_uuid = "11111111-2222-3333-4444-555555555555"

    # Interactive login (allow_sso=True) accepts a personal UUID account header and records it.
    login_guard = ChatGPTGuard(state_store=db, audit_log_path=audit_log, allow_sso=True)
    ok_uuid, _ = login_guard.handle_url(
        "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27",
        headers={"ChatGPT-Account-Id": pinned_uuid},
    )
    assert ok_uuid is True
    assert login_guard.observed_account_id == pinned_uuid
    assert db.is_circuit_broken("chatgpt_web")[0] is False

    # Non-UUID org/workspace header still aborts and trips during login.
    ok_org, _ = login_guard.handle_url(
        "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27",
        headers={"ChatGPT-Account-Id": "org-work-999"},
    )
    assert ok_org is False
    assert db.is_circuit_broken("chatgpt_web")[0] is True
    db.reset_circuit_breaker("chatgpt_web")

    # Round-trip save/load of pinned account ID.
    prof = tmp_path / "chatgpt_web-default"
    assert load_pinned_account_id(prof) is None
    pin_file = save_pinned_account_id(prof, pinned_uuid)
    assert pin_file.is_file()
    assert load_pinned_account_id(prof) == pinned_uuid

    # Strict runtime mode (allow_sso=False) permits only the pinned UUID and blocks others.
    strict_guard = ChatGPTGuard(
        state_store=db,
        audit_log_path=audit_log,
        allow_sso=False,
        allowed_account_id=load_pinned_account_id(prof),
    )
    ok_pinned, _ = strict_guard.handle_url(
        "https://chatgpt.com/backend-api/f/conversation",
        headers={"ChatGPT-Account-Id": pinned_uuid},
    )
    assert ok_pinned is True
    assert db.is_circuit_broken("chatgpt_web")[0] is False

    ok_other, _ = strict_guard.handle_url(
        "https://chatgpt.com/backend-api/f/conversation",
        headers={"ChatGPT-Account-Id": other_uuid},
    )
    assert ok_other is False
    assert db.is_circuit_broken("chatgpt_web")[0] is True
    db.close()


def test_sentinel_openai_allowed_in_strict_mode(tmp_path: Path) -> None:
    db = StateStore(tmp_path / "state.sqlite")
    guard = ChatGPTGuard(state_store=db, audit_log_path=tmp_path / "audit.log", allow_sso=False)
    ok, reason = guard.handle_url("https://sentinel.openai.com/backend-api/sentinel/sdk.js")
    assert ok is True, reason
    assert db.is_circuit_broken("chatgpt_web")[0] is False
    db.close()


def test_find_upload_input_skips_disabled_capture_input() -> None:
    from videofactory.providers.base import ErrorClass, ProviderError
    from videofactory.providers.chatgpt_web import (
        CHATGPT_FILE_INPUT_SELECTOR,
        CHATGPT_MULTI_FILE_INPUT_SELECTOR,
        _find_upload_input,
    )

    class _FakeLoc:
        def __init__(self, selector: str, present: bool) -> None:
            self.selector = selector
            self._present = present

        @property
        def first(self) -> _FakeLoc:
            return self

        async def count(self) -> int:
            return 1 if self._present else 0

    class _FakePage:
        def __init__(self, available: set[str], *, enable_after: int = 0) -> None:
            self._available = available
            self._enable_after = enable_after
            self._waits = 0

        def locator(self, selector: str) -> _FakeLoc:
            active = self._waits >= self._enable_after
            return _FakeLoc(selector, active and selector in self._available)

        async def wait_for_timeout(self, _ms: int) -> None:
            self._waits += 1

    # Multiple refs require an enabled non-capture [multiple] input.
    page_multi = _FakePage({'input[type="file"]', CHATGPT_FILE_INPUT_SELECTOR, CHATGPT_MULTI_FILE_INPUT_SELECTOR})
    loc_multi = asyncio.run(_find_upload_input(page_multi, multi=True, timeout_s=0.0))
    assert loc_multi.selector == CHATGPT_MULTI_FILE_INPUT_SELECTOR

    # Waits through React hydration when file inputs start disabled.
    page_hydrating = _FakePage({CHATGPT_MULTI_FILE_INPUT_SELECTOR}, enable_after=2)
    loc_hydrated = asyncio.run(_find_upload_input(page_hydrating, multi=True, timeout_s=2.0))
    assert loc_hydrated.selector == CHATGPT_MULTI_FILE_INPUT_SELECTOR
    assert page_hydrating._waits == 2

    # Single ref falls back to enabled non-capture input when [multiple] is absent.
    page_single = _FakePage({'input[type="file"]', CHATGPT_FILE_INPUT_SELECTOR})
    loc_single = asyncio.run(_find_upload_input(page_single, multi=False, timeout_s=0.0))
    assert loc_single.selector == CHATGPT_FILE_INPUT_SELECTOR

    # Multi-ref raises clean PRE_SUBMIT ProviderError when only non-multiple or capture input exists.
    with pytest.raises(ProviderError) as exc:
        asyncio.run(_find_upload_input(page_single, multi=True, timeout_s=0.0))
    assert exc.value.error_class == ErrorClass.PRE_SUBMIT
    assert exc.value.charged == "no"


def test_chatgpt_talvt_selectors_and_guard_allowlist_preserved(tmp_path: Path) -> None:
    from videofactory.providers.chatgpt_web import (
        CHATGPT_ASSISTANT_TURN_SELECTOR,
        CHATGPT_COMPLETION_ACTION_SELECTOR,
        CHATGPT_STOP_BUTTON_SELECTOR,
        CHATGPT_TURN_SNAPSHOT_JS,
        CHATGPT_USER_TURN_SELECTOR,
        ChatGPTWebProvider,
    )

    assert "[data-chatgpt-assistant-response]" in CHATGPT_ASSISTANT_TURN_SELECTOR
    assert '[data-transcript-key^="user-message-"]' in CHATGPT_USER_TURN_SELECTOR
    assert '[data-user-message-bubble="true"]' in CHATGPT_USER_TURN_SELECTOR
    assert 'button[aria-label="Copy"]' in CHATGPT_COMPLETION_ACTION_SELECTOR
    assert 'button[aria-label="Stop streaming" i]' in CHATGPT_STOP_BUTTON_SELECTOR
    assert "data-talvt-turn-state" in CHATGPT_TURN_SNAPSHOT_JS
    assert "generated-image-gallery" in CHATGPT_TURN_SNAPSHOT_JS
    assert "media_loading" in CHATGPT_TURN_SNAPSHOT_JS

    # cdn.platform.openai.com stays blocked (not added to allowlist).
    db = StateStore(tmp_path / "state.sqlite")
    guard = ChatGPTGuard(state_store=db, audit_log_path=tmp_path / "audit.log")
    allowed, _ = guard.handle_url("https://cdn.platform.openai.com/deployments/dil/v15/runner.html")
    assert allowed is False
    assert db.is_circuit_broken("chatgpt_web")[0] is False
    db.close()

    # _snapshot_turn_state passes all configured selectors through page.evaluate.
    captured: list[tuple[str, dict]] = []

    class _FakePage:
        async def evaluate(self, js: str, cfg: dict) -> dict:
            captured.append((js, cfg))
            return {
                "turn_count": 1,
                "stop_count": 0,
                "has_actions": True,
                "media_loading": False,
                "images": ["blob:https://chatgpt.com/gen-1"],
                "user_srcs": ["blob:https://chatgpt.com/user-1"],
            }

    snap = asyncio.run(
        ChatGPTWebProvider._snapshot_turn_state(_FakePage(), {"blob:https://chatgpt.com/user-1"})
    )
    assert snap["images"] == ["blob:https://chatgpt.com/gen-1"]
    assert captured[0][0] == CHATGPT_TURN_SNAPSHOT_JS
    assert captured[0][1]["user_selector"] == CHATGPT_USER_TURN_SELECTOR
    assert captured[0][1]["assistant_selector"] == CHATGPT_ASSISTANT_TURN_SELECTOR


def test_window_mode_resolution_and_launch_options(monkeypatch: pytest.MonkeyPatch) -> None:
    from videofactory.browser_guard import resolve_window_mode

    monkeypatch.delenv("VF_WINDOW_MODE", raising=False)
    assert resolve_window_mode() == "minimized"

    monkeypatch.setenv("VF_WINDOW_MODE", "headless")
    assert resolve_window_mode() == "headless"
    assert resolve_window_mode("visible") == "visible"

    monkeypatch.setenv("VF_WINDOW_MODE", "VISIBLE")
    assert resolve_window_mode() == "visible"

    monkeypatch.setenv("VF_WINDOW_MODE", "bogus")
    assert resolve_window_mode() == "minimized"

    opts_min = ChatGPTGuard.launch_options("minimized")
    assert opts_min["headless"] is False
    assert "--disable-session-crashed-bubble" in opts_min["args"]
    assert "--hide-crash-restore-bubble" in opts_min["args"]
    assert "--start-minimized" in opts_min["args"]
    assert "--window-position=-32000,-32000" in opts_min["args"]
    assert "--window-size=1280,900" in opts_min["args"]
    assert "--disable-background-timer-throttling" in opts_min["args"]

    opts_hl = ChatGPTGuard.launch_options("headless")
    assert opts_hl["headless"] is True
    assert "--start-minimized" not in opts_hl["args"]

    opts_vis = ChatGPTGuard.launch_options("visible")
    assert opts_vis["headless"] is False
    assert "--disable-session-crashed-bubble" in opts_vis["args"]
    assert "--hide-crash-restore-bubble" in opts_vis["args"]
    assert "--start-minimized" not in opts_vis["args"]


def test_minimize_window_via_cdp() -> None:
    from videofactory.browser_guard import minimize_window_via_cdp

    calls: list[tuple[str, dict | None]] = []

    class _FakeCDP:
        def __init__(self) -> None:
            self.detached = False

        async def send(self, method: str, params: dict | None = None) -> dict:
            calls.append((method, params))
            if method == "Browser.getWindowForTarget":
                return {"windowId": 42, "bounds": {"windowState": "maximized"}}
            return {}

        async def detach(self) -> None:
            self.detached = True

    cdp_inst = _FakeCDP()

    class _FakeContext:
        async def new_cdp_session(self, _page) -> _FakeCDP:
            return cdp_inst

    ok = asyncio.run(minimize_window_via_cdp(_FakeContext(), object()))
    assert ok is True
    assert cdp_inst.detached is True
    assert calls == [
        ("Browser.getWindowForTarget", None),
        ("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "normal"}}),
        ("Browser.setWindowBounds", {"windowId": 42, "bounds": {"windowState": "minimized"}}),
    ]


