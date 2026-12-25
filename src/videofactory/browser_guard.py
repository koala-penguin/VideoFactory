"""Browser profile isolation, single-process locking, and ChatGPT CHAT-only guardrails."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from .state import StateStore


class GuardrailViolation(RuntimeError):
    """Raised when a browser request or navigation violates CHAT-only safety rules."""


VALID_WINDOW_MODES: frozenset[str] = frozenset({"minimized", "headless", "visible"})


def resolve_window_mode(override: str | None = None, *, default: str = "minimized") -> str:
    """Resolve browser window mode from explicit override -> VF_WINDOW_MODE -> default."""
    for candidate in (override, os.environ.get("VF_WINDOW_MODE")):
        cleaned = str(candidate or "").strip().lower()
        if cleaned in VALID_WINDOW_MODES:
            return cleaned
    return default if default in VALID_WINDOW_MODES else "minimized"


async def minimize_window_via_cdp(context: Any, page: Any) -> bool:
    """Minimize the browser window owning `page` over CDP (normalizing maximized/fullscreen first)."""
    if context is None or page is None or not hasattr(context, "new_cdp_session"):
        return False
    cdp = None
    try:
        cdp = await context.new_cdp_session(page)
        win = await cdp.send("Browser.getWindowForTarget")
        if not isinstance(win, dict) or win.get("windowId") is None:
            return False
        wid = win["windowId"]
        state = str((win.get("bounds") or {}).get("windowState") or "").lower()
        if state in ("maximized", "fullscreen"):
            await cdp.send(
                "Browser.setWindowBounds",
                {"windowId": wid, "bounds": {"windowState": "normal"}},
            )
        if state != "minimized":
            await cdp.send(
                "Browser.setWindowBounds",
                {"windowId": wid, "bounds": {"windowState": "minimized"}},
            )
        return True
    except Exception:
        return False
    finally:
        if cdp is not None and hasattr(cdp, "detach"):
            try:
                await cdp.detach()
            except Exception:
                pass


UUID_ACCOUNT_ID_REGEX = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)

# Passive GET/HEAD feature/sidebar probes fired automatically on chatgpt.com homepage load:
# block cleanly without tripping the persistent circuit breaker.
PASSIVE_BLOCK_NO_TRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/backend-api/wham/(?:accounts/check|usage|eligibility|notifications?(?:/.*)?)$", re.I),
    re.compile(r"^/backend-api/codex/(?:sites/access|accounts/check|usage|eligibility|notifications?(?:/.*)?)$", re.I),
)

# Passive SPA notification sync endpoints that ChatGPT may hit with POST on homepage load:
# still hard-aborted (zero traffic leaves the browser), without tripping the permanent breaker.
PASSIVE_ANY_METHOD_NO_TRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/backend-api/(?:codex|wham)/notifications?(?:/subscriptions)?$", re.I),
)

# Strictly keep all blocked-product URL patterns isolated in this denylist.
DENYLIST_URL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/backend-api/codex(?:/|$|\?|#)", re.I),
    re.compile(r"/backend-api/wham(?:/|$|\?|#)", re.I),
    re.compile(r"chatgpt\.com/codex(?:/|$|\?|#)", re.I),
    re.compile(r"^(?:https?|wss?)://[^/]+/codex(?:/|$|\?|#)", re.I),
    re.compile(r"[#/]codex(?:/|$|\?|#)", re.I),
    re.compile(r"chatgpt\.com/work(?:/|$|\?|#)", re.I),
    re.compile(r"/backend-api/workspaces(?:/|$|\?|#)", re.I),
    re.compile(r"switch[-_]?workspace", re.I),
    re.compile(r"account[-_]?switch", re.I),
)

CHATGPT_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "chatgpt.com",
        "www.chatgpt.com",
        "ws.chatgpt.com",
        "cdn.oaistatic.com",
        "files.oaiusercontent.com",
        "oaiusercontent.com",
        "auth.openai.com",
        "auth0.openai.com",
        "ab.chatgpt.com",
        "sentinel.openai.com",
        "challenges.cloudflare.com",
        "static.cloudflareinsights.com",
    }
)

CHATGPT_SSO_LOGIN_HOSTS: frozenset[str] = frozenset(
    {
        "accounts.google.com",
        "login.microsoftonline.com",
        "login.live.com",
        "appleid.apple.com",
    }
)

CHATGPT_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (
    ".oaistatic.com",
    ".oaiusercontent.com",
)

CHATGPT_SSO_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (
    ".gstatic.com",
    ".googleapis.com",
    ".google.com",
    ".openai.com",
    ".msauth.net",
    ".msftauth.net",
    ".microsoft.com",
    ".apple.com",
    ".cdn-apple.com",
    ".cloudflare.com",
)

CHAT_PAGE_URL_REGEX = re.compile(
    r"^https://chatgpt\.com/(?:c/(?:local-chatgpt(?:%3A|:))?[A-Za-z0-9-]+)?(?:\?.*)?$",
    re.I,
)


def profile_dir(root: Path, service: str, account: str = "default") -> Path:
    safe_service = re.sub(r"[^a-zA-Z0-9_-]", "_", service)
    safe_account = re.sub(r"[^a-zA-Z0-9_-]", "_", account)
    path = Path(root) / f"{safe_service}-{safe_account}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_pinned_account_id(profile_path: Path) -> str | None:
    """Return pinned personal ChatGPT account UUID saved for this profile, if any."""
    pin_file = Path(profile_path) / "vf_account_pin.json"
    if not pin_file.is_file():
        return None
    try:
        data = json.loads(pin_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    acct = data.get("account_id") if isinstance(data, dict) else None
    if isinstance(acct, str) and acct.strip():
        return acct.strip().lower()
    return None


def save_pinned_account_id(profile_path: Path, account_id: str) -> Path:
    """Persist the personal ChatGPT account ID observed during interactive login."""
    prof = Path(profile_path)
    prof.mkdir(parents=True, exist_ok=True)
    pin_file = prof / "vf_account_pin.json"
    pin_file.write_text(
        json.dumps({"account_id": account_id.strip().lower()}, indent=2),
        encoding="utf-8",
    )
    return pin_file


async def read_blob_via_page(page: Any, blob_url: str) -> tuple[str, bytes]:
    """Read a browser-local blob: URL via DOM <canvas> first (works if revoked) or fetch()."""
    import base64

    if page is None:
        raise RuntimeError("Playwright page is required to read a blob: URL")
    data_url = await page.evaluate(
        """async (url) => {
            // 1) Prefer drawing the already-loaded <img> onto <canvas> (works even after URL.revokeObjectURL).
            const imgs = [...document.querySelectorAll('img')];
            const match = imgs.find((el) => el.currentSrc === url || el.src === url);
            if (match && match.complete && match.naturalWidth > 0 && match.naturalHeight > 0) {
                try {
                    const canvas = document.createElement('canvas');
                    canvas.width = match.naturalWidth;
                    canvas.height = match.naturalHeight;
                    const ctx = canvas.getContext('2d');
                    if (ctx) {
                        ctx.drawImage(match, 0, 0);
                        return canvas.toDataURL('image/png');
                    }
                } catch (_err) {
                    // Fall back to fetch() below if canvas export is unavailable/tainted.
                }
            }
            // 2) Fallback: fetch the live blob: URL and convert via FileReader.
            const resp = await fetch(url);
            if (!resp.ok) {
                throw new Error('Blob fetch failed: ' + resp.status);
            }
            const blob = await resp.blob();
            return await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onloadend = () => resolve(String(reader.result || ''));
                reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
                reader.readAsDataURL(blob);
            });
        }""",
        blob_url,
    )
    if not isinstance(data_url, str) or not data_url.startswith("data:") or "," not in data_url:
        raise RuntimeError(f"Unexpected blob DataURL response for {blob_url[:80]}")
    header, b64 = data_url.split(",", 1)
    mime = header.split(";")[0].replace("data:", "").strip()
    return mime, base64.b64decode(b64)


class ProfileLock:
    """Single-process advisory file lock per browser profile / run directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.directory / ".vf.lock"
        self._fh: Any = None
        self._win_handle: Any = None

    def acquire(self) -> None:
        self._fh = open(self.lock_path, "a+b")
        try:
            if os.name == "nt":
                try:
                    import pywintypes
                    import win32con
                    import win32file

                    handle = win32file._get_osfhandle(self._fh.fileno())
                    overlapped = pywintypes.OVERLAPPED()
                    try:
                        # pywin32 LockFileEx takes 5 positional args: (hFile, Flags, nNumberOfBytesToLockLow, High, Overlapped)
                        win32file.LockFileEx(
                            handle,
                            win32con.LOCKFILE_EXCLUSIVE_LOCK | win32con.LOCKFILE_FAIL_IMMEDIATELY,
                            1,
                            0,
                            overlapped,
                        )
                    except pywintypes.error as exc:
                        raise OSError(exc.winerror, exc.strerror) from exc
                    self._win_handle = handle
                    return
                except ImportError:
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._fh.close()
            self._fh = None
            raise RuntimeError(
                f"Lock '{self.directory}' is already held by another process."
            ) from exc

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                if self._win_handle is not None:
                    import pywintypes
                    import win32file

                    overlapped = pywintypes.OVERLAPPED()
                    win32file.UnlockFileEx(self._win_handle, 1, 0, overlapped)
                    self._win_handle = None
                else:
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> ProfileLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def find_chrome_executable() -> str | None:
    """Locate Google Chrome Stable on Windows/macOS/Linux if installed."""
    custom = os.environ.get("VF_CHROME_PATH")
    if custom and Path(custom).is_file():
        return custom
    candidates: list[Path | str | None] = []
    if os.name == "nt":
        for base in (
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        ):
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    else:
        candidates.append("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    for name in ("google-chrome", "google-chrome-stable", "chrome"):
        candidates.append(shutil.which(name))
    for item in candidates:
        if item and Path(item).is_file():
            return str(item)
    return None


def find_edge_executable() -> str | None:
    if os.name == "nt":
        for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES")):
            if base:
                p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                if p.is_file():
                    return str(p)
    return shutil.which("msedge")


def find_playwright_chromium() -> str | None:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
        if base.is_dir():
            for d in sorted(base.glob("chromium-*"), reverse=True):
                for sub in ("chrome-win64/chrome.exe", "chrome-win/chrome.exe"):
                    cand = d / sub
                    if cand.is_file():
                        return str(cand)
    return None


def resolve_browser_executable(prefer: str = "chrome") -> tuple[str | None, str]:
    """Return (executable_path, kind) where kind is chrome|edge|playwright_chromium|none."""
    chrome = find_chrome_executable()
    edge = find_edge_executable()
    pw = find_playwright_chromium()
    if prefer == "chrome" and chrome:
        return chrome, "chrome"
    if prefer == "edge" and edge:
        return edge, "edge"
    if chrome:
        return chrome, "chrome"
    if edge:
        return edge, "edge"
    if pw:
        return pw, "playwright_chromium"
    return None, "none"


class ChatGPTGuard:
    """Defense-in-depth guardrail ensuring ChatGPT Web stays strictly in CHAT mode."""

    backend_name = "chatgpt_web"

    def __init__(
        self,
        state_store: StateStore | None = None,
        audit_log_path: Path | None = None,
        *,
        allow_sso: bool = False,
        allowed_account_id: str | None = None,
    ) -> None:
        self.state_store = state_store
        self.audit_log_path = audit_log_path
        self.allow_sso = allow_sso
        self.allowed_account_id: str | None = (allowed_account_id or "").strip().lower() or None
        self.observed_account_id: str | None = None
        self.abort_reason: str | None = None
        self.abort_event: asyncio.Event | None = None

    @staticmethod
    def assert_chat_url(url: str) -> None:
        if url == "about:blank":
            return
        if not CHAT_PAGE_URL_REGEX.match(url):
            raise GuardrailViolation(
                f"ChatGPT navigation URL '{url}' is outside strict CHAT allowlist."
            )

    @staticmethod
    def is_host_allowed(host: str | None, *, allow_sso: bool = False) -> bool:
        if not host:
            return False
        h = host.lower()
        if h in CHATGPT_ALLOWED_HOSTS:
            return True
        if allow_sso and (
            h in CHATGPT_SSO_LOGIN_HOSTS
            or any(h.endswith(suffix) for suffix in CHATGPT_SSO_ALLOWED_HOST_SUFFIXES)
        ):
            return True
        return any(h.endswith(suffix) for suffix in CHATGPT_ALLOWED_HOST_SUFFIXES)

    @classmethod
    def evaluate_request_url(
        cls, url: str, *, allow_sso: bool = False, method: str = "GET"
    ) -> tuple[bool, bool, str]:
        """Return (allowed, trip_breaker, reason)."""
        parsed = urlparse(url)
        decoded_url = unquote(url)
        if (
            parsed.scheme == "https"
            and (parsed.hostname or "").lower() in ("chatgpt.com", "www.chatgpt.com")
        ):
            tail = f"?{parsed.query}#{parsed.fragment}"
            has_blocked_tail = (
                bool(parsed.query or parsed.fragment)
                and any(
                    pat.search(cand)
                    for cand in (tail, unquote(tail))
                    for pat in DENYLIST_URL_PATTERNS
                )
            )
            if not has_blocked_tail:
                raw_path = parsed.path
                dec_path = unquote(raw_path)
                for candidate_path in (raw_path, dec_path):
                    if any(pat.match(candidate_path) for pat in PASSIVE_ANY_METHOD_NO_TRIP_PATTERNS):
                        return (
                            False,
                            False,
                            f"Blocked passive background notification probe (non-tripping): {raw_path}",
                        )
                if method.upper() in ("GET", "HEAD"):
                    for candidate_path in (raw_path, dec_path):
                        if any(pat.match(candidate_path) for pat in PASSIVE_BLOCK_NO_TRIP_PATTERNS):
                            return (
                                False,
                                False,
                                f"Blocked passive background feature probe (non-tripping): {raw_path}",
                            )
        for candidate in (url, decoded_url):
            for pat in DENYLIST_URL_PATTERNS:
                if pat.search(candidate):
                    return False, True, f"Denylisted Work/blocked endpoint matched: {pat.pattern}"
        if parsed.scheme in ("data", "blob", "about"):
            return True, False, "ok"
        if parsed.scheme not in ("https", "wss"):
            return False, False, f"Disallowed scheme '{parsed.scheme}'"
        if not cls.is_host_allowed(parsed.hostname, allow_sso=allow_sso):
            return False, False, f"Host '{parsed.hostname}' is not in ChatGPT allowlist"
        return True, False, "ok"

    def _log_request(self, url: str, status: str) -> None:
        if not self.audit_log_path:
            return
        self.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).isoformat()
        with open(self.audit_log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{ts}\t{status}\t{url}\n")

    def check_circuit_breaker(self) -> None:
        if self.state_store is not None:
            broken, reason = self.state_store.is_circuit_broken(self.backend_name)
            if broken:
                raise GuardrailViolation(
                    f"chatgpt_web circuit breaker is DISABLED: {reason or 'manual reset required'}"
                )
            # Clear stale in-memory abort_reason once persistent DB breaker was reset.
            self.abort_reason = None
        elif self.abort_reason:
            raise GuardrailViolation(f"chatgpt_web aborted: {self.abort_reason}")

    def trip_now(self, reason: str) -> None:
        self.abort_reason = reason
        if self.state_store is not None:
            self.state_store.trip_circuit_breaker(self.backend_name, reason)
        if self.abort_event is not None:
            self.abort_event.set()

    def handle_url(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        method: str = "GET",
    ) -> tuple[bool, str]:
        if self.state_store is not None:
            broken, b_reason = self.state_store.is_circuit_broken(self.backend_name)
            if broken:
                msg = f"Circuit breaker already tripped: {b_reason}"
                self._log_request(url, f"ABORT({msg})")
                self.abort_reason = msg
                if self.abort_event is not None:
                    self.abort_event.set()
                return False, msg

        if headers:
            lower_hdrs = {k.lower(): v for k, v in headers.items()}
            acct_id = (lower_hdrs.get("chatgpt-account-id") or "").strip()
            if acct_id:
                allowed_accts: set[str] = {"personal"}
                env_acct = os.environ.get("VF_CHATGPT_ACCOUNT_ID", "").strip().lower()
                if env_acct:
                    allowed_accts.add(env_acct)
                if self.allowed_account_id:
                    allowed_accts.add(self.allowed_account_id)

                req_host = (urlparse(url).hostname or "").lower()
                if acct_id.lower() in allowed_accts:
                    pass
                elif (
                    self.allow_sso
                    and UUID_ACCOUNT_ID_REGEX.match(acct_id)
                    and req_host in ("chatgpt.com", "www.chatgpt.com")
                ):
                    self.observed_account_id = acct_id.lower()
                else:
                    msg = f"Blocked non-personal ChatGPT-Account-Id header: {acct_id!r}"
                    self._log_request(url, f"ABORT({msg})")
                    self.trip_now(msg)
                    return False, msg

        allowed, trip_breaker, reason = self.evaluate_request_url(
            url, allow_sso=self.allow_sso, method=method
        )
        if allowed:
            self._log_request(url, "ALLOW")
            return True, "ok"
        self._log_request(url, f"ABORT({reason})")
        if trip_breaker:
            self.trip_now(f"{reason} [{url}]")
        return False, reason

    async def attach_to_context(self, context: Any) -> None:
        """Install HTTP, header, redirect, WebSocket, and navigation kill-switches."""
        self.check_circuit_breaker()
        self.abort_event = asyncio.Event()

        async def _route_handler(route: Any) -> None:
            req = route.request
            try:
                hdrs = await req.all_headers() if hasattr(req, "all_headers") else getattr(req, "headers", {})
                method = getattr(req, "method", "GET") or "GET"
                allowed, _reason = self.handle_url(req.url, headers=hdrs, method=method)
                if not allowed:
                    await route.abort("blockedbyclient")
                    return

                is_nav = req.is_navigation_request() if hasattr(req, "is_navigation_request") else False
                req_host = (urlparse(req.url).hostname or "").lower()
                if is_nav and (not self.allow_sso or req_host in ("chatgpt.com", "www.chatgpt.com")):
                    resp = await route.fetch(max_redirects=0)
                    if 300 <= resp.status < 400:
                        loc = resp.headers.get("location")
                        if loc:
                            target = urljoin(req.url, loc)
                            ok, _ = self.handle_url(target)
                            if not ok:
                                await route.abort("blockedbyclient")
                                return
                    await route.fulfill(response=resp)
                    return

                await route.continue_()
            except Exception:
                try:
                    await route.abort("failed")
                except Exception:
                    pass

        await context.route("**/*", _route_handler)

        if hasattr(context, "route_web_socket"):
            async def _ws_handler(ws: Any) -> None:
                try:
                    allowed, _reason = self.handle_url(ws.url)
                    if allowed:
                        # Sync call: forwards allowed WebSocket traffic cleanly.
                        ws.connect_to_server()
                        return
                    await ws.close(code=1008, reason="blocked")
                except Exception:
                    try:
                        await ws.close(code=1011)
                    except Exception:
                        pass

            await context.route_web_socket("**/*", _ws_handler)

        def _on_response(response: Any) -> None:
            decoded = unquote(response.url)
            for candidate in (response.url, decoded):
                for pat in DENYLIST_URL_PATTERNS:
                    if pat.search(candidate):
                        self._log_request(response.url, "ABORT(Redirected to denylisted URL)")
                        self.trip_now(f"Redirected to denylisted URL: {response.url}")
                        return

        context.on("response", _on_response)

        def _attach_page_guard(page: Any) -> None:
            def _on_nav(frame: Any) -> None:
                if frame == page.main_frame and not self.allow_sso:
                    try:
                        self.assert_chat_url(frame.url)
                    except GuardrailViolation as exc:
                        self._log_request(frame.url, f"ABORT({exc})")
                        self.trip_now(str(exc))

            page.on("framenavigated", _on_nav)

        for existing_page in list(context.pages):
            _attach_page_guard(existing_page)
        context.on("page", _attach_page_guard)

    @staticmethod
    def launch_options(window_mode: str = "visible") -> dict[str, Any]:
        mode = (window_mode or "visible").strip().lower()
        args = [
            "--disable-extensions",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]
        if mode == "minimized":
            args.extend(
                [
                    "--start-minimized",
                    "--window-position=-32000,-32000",
                    "--window-size=1280,900",
                ]
            )
        return {
            "headless": mode == "headless",
            "service_workers": "block",
            "args": args,
        }
