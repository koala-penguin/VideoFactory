"""Meta Muse Web (https://muse.ai/) CDP browser provider."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse

from PIL import Image

from ..browser_guard import (
    ProfileLock,
    minimize_window_via_cdp,
    profile_dir,
    read_blob_via_page,
    resolve_browser_executable,
    resolve_window_mode,
)
from ..manifest import build_character_profile_prompt
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec

MUSE_URL = "https://muse.ai/"
MUSE_HOSTS: frozenset[str] = frozenset({"muse.ai", "www.muse.ai", "meta.ai", "www.meta.ai"})
MUSE_AUTH_COOKIE_NAMES: frozenset[str] = frozenset(
    {"hatch_sess", "hatch_gw", "__Host-hatch_one_tap"}
)
SIGNED_IN_MARKER = "vf_muse_signed_in.json"
RATE_STATE_FILE = "vf_muse_rate_state.json"

DEFAULT_MIN_INTERVAL_S = 60
DEFAULT_RATE_LIMIT_COOLDOWN_S = 900
DEFAULT_WEEKLY_LIMIT_COOLDOWN_S = 3600

_RETRY_AFTER_RE = re.compile(
    r"(?:in|after|wait)\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b",
    re.IGNORECASE,
)

_APPROVAL_GATE_RE = re.compile(
    r"needs your approval|approve this action|approval required|grant permission",
    re.IGNORECASE,
)
_WEEKLY_LIMIT_RE = re.compile(
    r"weekly limit|token limit|out of tokens|token allowance|usage limit|quota reached|reached your limit|credit limit",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"rate limit|too many requests|slow down|try again in|try again later|temporarily unavailable|high demand",
    re.IGNORECASE,
)
_POLICY_REFUSAL_RE = re.compile(
    r"can't generate|cannot generate|unable to generate|violates|policy|guidelines|not allowed|inappropriate|harmful|copyright|third-party",
    re.IGNORECASE,
)


def parse_retry_after_seconds(text: str) -> int | None:
    """Parse phrases like 'in 15 minutes', 'in 2 hours', or 'in 90 seconds' into seconds."""
    if not text:
        return None
    m = _RETRY_AFTER_RE.search(text)
    if not m:
        return None
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("h"):
        return qty * 3600
    if unit.startswith("m"):
        return qty * 60
    return qty


def load_rate_state(profile_path: Path) -> dict[str, Any]:
    """Load persisted per-profile pacing and cooldown state for muse_web."""
    path = Path(profile_path) / RATE_STATE_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_rate_state(profile_path: Path, data: dict[str, Any]) -> Path:
    """Persist per-profile pacing and cooldown state for muse_web."""
    prof = Path(profile_path)
    prof.mkdir(parents=True, exist_ok=True)
    path = prof / RATE_STATE_FILE
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    return path


def active_cooldown_remaining(profile_path: Path, now: float | None = None) -> tuple[float, str | None]:
    """Return (remaining_seconds, reason) when a rate/token cooldown is active, else (0.0, None)."""
    cur = time.time() if now is None else float(now)
    state = load_rate_state(profile_path)
    until = float(state.get("cooldown_until") or 0.0)
    if until > cur:
        return until - cur, (str(state.get("reason") or "") or None)
    return 0.0, None


def record_rate_limit(
    profile_path: Path,
    *,
    cooldown_seconds: float,
    reason: str,
    kind: str = "rate_limit",
    now: float | None = None,
) -> dict[str, Any]:
    """Record a rate-limit or weekly-token cooldown deadline on the profile state file."""
    cur = time.time() if now is None else float(now)
    state = load_rate_state(profile_path)
    state.update(
        {
            "cooldown_until": cur + max(0.0, float(cooldown_seconds)),
            "cooldown_kind": kind,
            "reason": reason,
            "recorded_at": cur,
        }
    )
    save_rate_state(profile_path, state)
    return state


def record_submit_timestamp(profile_path: Path, now: float | None = None) -> dict[str, Any]:
    """Record the latest submit timestamp for cross-process pacing across agents."""
    cur = time.time() if now is None else float(now)
    state = load_rate_state(profile_path)
    state["last_submit_at"] = cur
    save_rate_state(profile_path, state)
    return state


def classify_muse_error_text(text: str) -> tuple[ErrorClass, str, int | None] | None:
    """Classify an assistant/system message into (ErrorClass, kind, cooldown_seconds) if it signals an error."""
    if not text or not text.strip():
        return None
    if _APPROVAL_GATE_RE.search(text):
        return ErrorClass.GUARDRAIL, "approval_gate", None
    if _WEEKLY_LIMIT_RE.search(text):
        retry = parse_retry_after_seconds(text) or DEFAULT_WEEKLY_LIMIT_COOLDOWN_S
        return ErrorClass.QUOTA, "weekly_limit", retry
    if _RATE_LIMIT_RE.search(text):
        retry = parse_retry_after_seconds(text) or DEFAULT_RATE_LIMIT_COOLDOWN_S
        return ErrorClass.QUOTA, "rate_limit", retry
    if _POLICY_REFUSAL_RE.search(text):
        return ErrorClass.POLICY, "policy", None
    return None


def _has_muse_auth_cookies(cookies: list[dict[str, Any]]) -> bool:
    for c in cookies:
        name = str(c.get("name") or "")
        val = str(c.get("value") or "").strip()
        domain = str(c.get("domain") or "").lower().lstrip(".")
        if not val:
            continue
        if name in MUSE_AUTH_COOKIE_NAMES and (domain == "muse.ai" or domain.endswith(".muse.ai")):
            return True
        if (domain == "meta.ai" or domain.endswith(".meta.ai")) and name:
            return True
    return False


MUSE_RESPONSE_JS = """(baselineIds) => {
    const baseSet = new Set(Array.isArray(baselineIds) ? baselineIds : []);
    const isVis = (el) => {
        if (!el) return false;
        try {
            const st = window.getComputedStyle(el);
            if (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0)) {
                return false;
            }
        } catch (e) {}
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    };
    const logRoot = document.querySelector('div[role="log"]') || document;
    let items = [...logRoot.querySelectorAll('[data-message-item="true"][data-message-role="assistant"]')];
    if (!items.length) {
        items = [...logRoot.querySelectorAll('[data-message-item="true"][data-message-side="agent"]')];
    }
    const newItems = items.filter((el, idx) => {
        const mid = el.getAttribute('data-message-id') || el.getAttribute('data-message-turn-id') || ('idx:' + idx);
        return !baseSet.has(mid);
    });
    const new_assistant_ids = newItems.map(
        (el, idx) => el.getAttribute('data-message-id') || el.getAttribute('data-message-turn-id') || ('idx:' + idx)
    );
    const textParts = [];
    const media = [];
    const download_urls = [];
    let media_loading = false;
    const seenSrc = new Set();

    for (const msg of newItems) {
        const t = (msg.innerText || '').trim();
        if (t) textParts.push(t);
        for (const el of msg.querySelectorAll('img')) {
            if (el.closest('[data-message-role="user"], [data-message-side="user"]')) continue;
            const src = el.currentSrc || el.src || '';
            if (!src || src.startsWith('data:image/svg') || /avatar|profile|favicon|emoji/i.test(src)) continue;
            const w = el.naturalWidth || 0;
            const h = el.naturalHeight || 0;
            const rw = el.getBoundingClientRect().width || 0;
            const rh = el.getBoundingClientRect().height || 0;
            const inMediaBox = Boolean(el.closest('[data-testid*="image" i], [data-testid*="media" i], [data-testid*="attachment" i], figure, picture'));
            const isCandidate = src.startsWith('blob:')
                || inMediaBox
                || (w >= 128 && h >= 128)
                || (rw >= 128 && rh >= 128);
            if (!isCandidate) continue;
            if (!el.complete || w === 0) {
                media_loading = true;
            }
            if (!seenSrc.has(src)) {
                seenSrc.add(src);
                media.push({ kind: 'image', src, w, h, complete: Boolean(el.complete) });
            }
        }
        for (const a of msg.querySelectorAll('a[download], a[aria-label*="Download" i]')) {
            const href = a.href || a.getAttribute('href') || '';
            if (href && !seenSrc.has(href)) {
                download_urls.push(href);
            }
        }
    }

    const lastNew = newItems.length ? newItems[newItems.length - 1] : null;
    const has_actions = Boolean(
        lastNew && [...lastNew.querySelectorAll('button')].some((b) => {
            if (!isVis(b)) return false;
            const aria = (b.getAttribute('aria-label') || '').trim().toLowerCase();
            return aria === 'react' || aria === 'reply' || aria === 'more options';
        })
    );

    const chatRoot = logRoot.parentElement || document;
    const streaming_active = Boolean(
        [...chatRoot.querySelectorAll(
            'button[aria-label*="Stop" i], button[aria-label*="Cancel" i], [aria-busy="true"], [data-testid*="thinking" i], [data-testid*="streaming" i], [data-testid*="loading" i]'
        )].some(isVis)
    );

    const approvalBtnRx = /^(?:approve|allow once|always allow)$/i;
    const approval_gate = Boolean(
        [...document.querySelectorAll('button, [role="button"]')].some((b) => {
            if (!isVis(b)) return false;
            const txt = (b.innerText || b.getAttribute('aria-label') || '').trim();
            return approvalBtnRx.test(txt);
        })
    );

    return {
        new_assistant_ids,
        text: textParts.join('\\n'),
        media,
        download_urls,
        media_loading,
        has_actions,
        streaming_active,
        approval_gate,
    };
}"""


def _alloc_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()


def _collect_ref_images(inputs: dict[str, Any]) -> list[str]:
    raw_refs: list[Any] = []
    if inputs.get("image"):
        raw_refs.append(inputs["image"])
    if inputs.get("seed_image"):
        raw_refs.append(inputs["seed_image"])
    for key in ("refs", "references"):
        extra = inputs.get(key)
        if isinstance(extra, list):
            raw_refs.extend(extra)
    resolved: list[str] = []
    for item in raw_refs:
        if not item:
            continue
        p = str(Path(str(item)).resolve())
        if p not in resolved:
            resolved.append(p)
    return resolved


def _build_muse_prompt(step: StepSpec) -> str:
    raw = step.prompt.strip()
    if step.step_type == "character.profile" and raw:
        raw = build_character_profile_prompt(raw)
    aspect = str(step.params.get("aspect") or "").strip()
    if aspect and aspect not in raw:
        raw = f"{raw} Aspect ratio: {aspect}.".strip()
    low = raw.lower()
    if not low.startswith(("generate ", "create ", "draw ", "make ")):
        raw = (
            "Generate the image directly and output the image itself "
            "(do not browse external sites or request tool approvals). "
            + raw
        )
    return raw


def _validate_image_bytes(raw: bytes, mime: str) -> tuple[bool, str]:
    if not raw or mime.lower().startswith("text/html") or "svg" in mime.lower():
        return False, mime
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.size
            fmt = (img.format or "").lower()
    except Exception:
        return False, mime
    if w < 128 or h < 128:
        return False, mime
    ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif"}.get(fmt)
    if not ext:
        guessed = mimetypes.guess_extension(mime) if mime and mime != "application/octet-stream" else None
        ext = {".jpe": ".jpg", None: ".png"}.get(guessed, guessed)
    return True, ext


class MuseWebProvider:
    """Drives https://muse.ai/ over isolated dynamic loopback CDP."""

    name = "muse_web"

    def __init__(
        self,
        *,
        profile_path: Path | None = None,
        profile_root: Path | None = None,
        account: str = "default",
        work_dir: Path | None = None,
    ) -> None:
        self.profile_root = Path(profile_root) if profile_root else None
        self.profile_path = (
            Path(profile_path)
            if profile_path
            else profile_dir(self.profile_root or Path("profiles"), "muse_web", account)
        )
        self.work_dir = Path(work_dir) if work_dir else Path("outputs/muse_web")
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def _profile_for_account(self, account: str) -> Path:
        if self.profile_root is not None:
            return profile_dir(self.profile_root, "muse_web", account)
        return self.profile_path

    def preflight(self) -> AccountStatus:
        exe, kind = resolve_browser_executable("chrome")
        if not exe:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail="No Chrome/Edge/Chromium executable found for Muse Web.",
            )
        has_cookies = (self.profile_path / "Default" / "Cookies").is_file() or (
            self.profile_path / "Default" / "Network" / "Cookies"
        ).is_file()
        has_marker = (self.profile_path / SIGNED_IN_MARKER).is_file()
        if not has_cookies or not has_marker:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"Not logged in yet ({kind} available). Run: vf login muse",
            )
        remaining_s, reason = active_cooldown_remaining(self.profile_path)
        if remaining_s > 0:
            state = load_rate_state(self.profile_path)
            mins = max(1, int((remaining_s + 59) // 60))
            return AccountStatus(
                backend=self.name,
                ready=True,
                detail=f"Muse Web profile ready ({kind}; cooldown {mins}m remaining: {reason or 'rate_limit'})",
                extra={
                    "cooldown_until": state.get("cooldown_until"),
                    "remaining_s": round(remaining_s, 1),
                    "cooldown_reason": reason,
                },
            )
        return AccountStatus(
            backend=self.name,
            ready=True,
            detail=f"Muse Web profile ready ({kind})",
        )

    @contextmanager
    def _managed_cdp_browser(
        self,
        profile_path: Path,
        start_url: str = MUSE_URL,
        *,
        window_mode: str = "visible",
    ) -> Iterator[int]:
        """Launch isolated browser on an ephemeral CDP port and flush/teardown cleanly."""
        exe, _kind = resolve_browser_executable("chrome")
        if not exe:
            raise ProviderError("No Chrome/Edge/Chromium executable found.", error_class=ErrorClass.PRE_SUBMIT)
        port = _alloc_free_port()
        resolved_profile = Path(profile_path).resolve()
        resolved_profile.mkdir(parents=True, exist_ok=True)
        mode = (window_mode or "visible").strip().lower()
        args = [
            exe,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={resolved_profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--lang=en-US",
            "--accept-lang=en-US,en",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]
        if mode == "headless":
            args.append("--headless=new")
        elif mode == "minimized":
            args.extend(["--start-minimized", "--window-position=-32000,-32000", "--window-size=1280,900"])
        args.append(start_url)
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if mode == "minimized" and os.name == "nt":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7  # SW_SHOWMINNOACTIVE: launch minimized without stealing focus
            popen_kwargs["startupinfo"] = si
        proc = subprocess.Popen(args, **popen_kwargs)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise ProviderError(
                        f"Browser exited early with code {proc.returncode} while opening CDP.",
                        error_class=ErrorClass.PRE_SUBMIT,
                    )
                if _port_open(port):
                    break
                time.sleep(0.3)
            else:
                raise ProviderError(
                    f"Browser failed to open isolated CDP port 127.0.0.1:{port}",
                    error_class=ErrorClass.PRE_SUBMIT,
                )
            yield port
        finally:
            deadline_exit = time.monotonic() + 5.0
            while time.monotonic() < deadline_exit and proc.poll() is None:
                time.sleep(0.2)
            _kill_process_tree(proc)

    @staticmethod
    async def _graceful_cdp_close(browser: Any) -> None:
        """Ask Chrome over CDP to exit gracefully so cookies/session state flush before tree kill."""
        try:
            if browser.contexts:
                cdp = (
                    await browser.contexts[0].new_cdp_session(browser.contexts[0].pages[0])
                    if browser.contexts[0].pages
                    else None
                )
                if cdp is not None:
                    await cdp.send("Browser.close")
        except Exception:
            pass
        try:
            await browser.close()
        except Exception:
            pass

    @staticmethod
    async def _is_page_signed_in(context: Any, page: Any) -> bool:
        """Verify Muse auth cookies plus a visible signed-in composer without login gates."""
        parsed = urlparse(page.url)
        if parsed.netloc.lower() not in MUSE_HOSTS:
            return False
        path = (parsed.path or "").lower()
        if path.startswith(("/login", "/signin", "/auth", "/oauth")):
            return False
        cookies = await context.cookies(["https://muse.ai", "https://meta.ai", "https://www.meta.com"])
        if not _has_muse_auth_cookies(cookies):
            return False
        try:
            ok = await page.evaluate(
                """() => {
                    const isVis = (el) => {
                        if (!el) return false;
                        try {
                            const st = window.getComputedStyle(el);
                            if (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0)) {
                                return false;
                            }
                        } catch (e) {}
                        const r = el.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    };
                    const loginRx = /^(?:log\\s*in|sign\\s*in|continue\\s+with\\s+(?:facebook|meta)|get\\s+started)$/i;
                    const ctas = [...document.querySelectorAll('a, button, [role="button"]')];
                    const hasLoginCta = ctas.some((el) => {
                        if (!isVis(el)) return false;
                        const txt = (el.innerText || el.getAttribute('aria-label') || '').trim();
                        return loginRx.test(txt);
                    });
                    if (hasLoginCta) return false;
                    const composers = [...document.querySelectorAll(
                        'textarea, [contenteditable="true"], [role="textbox"]'
                    )];
                    return composers.some(isVis);
                }"""
            )
            return bool(ok)
        except Exception:
            return False

    @staticmethod
    async def _capture_dom_probe(context: Any, page: Any) -> dict[str, Any]:
        """Capture a read-only, secret-free DOM & cookie-name snapshot for Phase 2 selector wiring."""
        cookies = await context.cookies(["https://muse.ai", "https://meta.ai", "https://www.meta.com"])
        cookie_meta = sorted(
            {(str(c.get("name") or ""), str(c.get("domain") or "")) for c in cookies if c.get("name")},
            key=lambda item: (item[1], item[0]),
        )
        dom_info = await page.evaluate(
            """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    try {
                        const st = window.getComputedStyle(el);
                        if (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0)) {
                            return false;
                        }
                    } catch (e) {}
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const clip = (v, n) => String(v || '').trim().slice(0, n);
                const composers = [...document.querySelectorAll('textarea, [contenteditable="true"], [role="textbox"]')]
                    .filter(isVis)
                    .map((el) => ({
                        tag: el.tagName.toLowerCase(),
                        role: clip(el.getAttribute('role'), 40),
                        ariaLabel: clip(el.getAttribute('aria-label'), 80),
                        placeholder: clip(el.getAttribute('placeholder') || el.getAttribute('data-placeholder'), 80),
                        dataTestId: clip(el.getAttribute('data-testid') || el.getAttribute('data-test-id'), 80),
                        id: clip(el.id, 60),
                        className: clip(el.className, 120),
                    }));
                const file_inputs = [...document.querySelectorAll('input[type="file"]')]
                    .map((el) => ({
                        accept: clip(el.getAttribute('accept'), 120),
                        multiple: Boolean(el.multiple),
                        id: clip(el.id, 60),
                        name: clip(el.name, 60),
                        ariaLabel: clip(el.getAttribute('aria-label'), 80),
                        dataTestId: clip(el.getAttribute('data-testid') || el.getAttribute('data-test-id'), 80),
                    }));
                const buttons = [...document.querySelectorAll('button, [role="button"], [role="menuitem"]')]
                    .filter(isVis)
                    .slice(0, 60)
                    .map((el) => ({
                        tag: el.tagName.toLowerCase(),
                        role: clip(el.getAttribute('role'), 40),
                        text: clip(el.innerText, 60),
                        ariaLabel: clip(el.getAttribute('aria-label'), 80),
                        dataTestId: clip(el.getAttribute('data-testid') || el.getAttribute('data-test-id'), 80),
                        type: clip(el.getAttribute('type'), 30),
                    }));
                const landmarks = [...document.querySelectorAll('main, form, nav')]
                    .slice(0, 30)
                    .map((el) => ({
                        tag: el.tagName.toLowerCase(),
                        role: clip(el.getAttribute('role'), 40),
                        ariaLabel: clip(el.getAttribute('aria-label'), 80),
                        dataTestId: clip(el.getAttribute('data-testid') || el.getAttribute('data-test-id'), 80),
                    }));
                return {
                    title: document.title || '',
                    composers,
                    file_inputs,
                    buttons,
                    landmarks,
                };
            }"""
        )
        return {
            "captured_at": int(time.time()),
            "url": page.url,
            "title": dom_info.get("title", ""),
            "cookie_names": [{"name": n, "domain": d} for n, d in cookie_meta],
            "composers": dom_info.get("composers", []),
            "file_inputs": dom_info.get("file_inputs", []),
            "buttons": dom_info.get("buttons", []),
            "landmarks": dom_info.get("landmarks", []),
        }

    def login_interactive(self, wait_seconds: int = 300) -> None:
        with ProfileLock(self.profile_path), self._managed_cdp_browser(
            self.profile_path, MUSE_URL, window_mode="visible"
        ) as port:
            print(
                f"Sign in to Meta Muse at {MUSE_URL} in the opened browser window "
                f"(isolated CDP 127.0.0.1:{port}, waiting up to {wait_seconds}s)..."
            )
            asyncio.run(self._wait_for_login_async(port, wait_seconds))

    async def _wait_for_login_async(self, port: int, wait_seconds: int) -> None:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                if not browser.contexts:
                    raise ProviderError("No browser contexts exposed over CDP.", error_class=ErrorClass.PRE_SUBMIT)
                context = browser.contexts[0]
                page = next(
                    (pg for pg in context.pages if urlparse(pg.url).netloc.lower() in MUSE_HOSTS),
                    None,
                ) or await context.new_page()
                if urlparse(page.url).netloc.lower() not in MUSE_HOSTS:
                    await page.goto(MUSE_URL, wait_until="domcontentloaded")
                deadline = time.monotonic() + wait_seconds
                while time.monotonic() < deadline:
                    pages = list(context.pages)
                    if not pages:
                        raise ProviderError(
                            "Browser closed before Meta Muse sign-in completed.",
                            error_class=ErrorClass.PRE_SUBMIT,
                            charged="no",
                        )
                    page = next(
                        (pg for pg in pages if urlparse(pg.url).netloc.lower() in MUSE_HOSTS),
                        pages[0],
                    )
                    if await self._is_page_signed_in(context, page):
                        await page.wait_for_timeout(2000)
                        (self.profile_path / SIGNED_IN_MARKER).write_text(
                            json.dumps(
                                {
                                    "signed_in": True,
                                    "verified_at": int(time.time()),
                                    "url": page.url,
                                },
                                indent=2,
                            ),
                            encoding="utf-8",
                        )
                        probe = await self._capture_dom_probe(context, page)
                        (self.work_dir / "phase1_dom_probe.json").write_text(
                            json.dumps(probe, indent=2, ensure_ascii=False),
                            encoding="utf-8",
                        )
                        print("Meta Muse sign-in verified.")
                        return
                    await asyncio.sleep(1.0)
                raise ProviderError(
                    f"Timed out after {wait_seconds}s waiting for Meta Muse sign-in.",
                    error_class=ErrorClass.PRE_SUBMIT,
                    charged="no",
                )
            finally:
                await self._graceful_cdp_close(browser)

    def submit(self, step: StepSpec) -> RemoteRef:
        return asyncio.run(self.submit_async(step))

    async def submit_async(self, step: StepSpec) -> RemoteRef:
        from playwright.async_api import async_playwright

        prof = self._profile_for_account(step.account)
        ref_paths = _collect_ref_images(step.inputs)
        if len(ref_paths) > 10:
            raise ProviderError(
                f"Muse Web supports at most 10 reference images; got {len(ref_paths)}.",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            )
        for rp in ref_paths:
            if not Path(rp).is_file():
                raise ProviderError(
                    f"Reference image not found: {rp}",
                    error_class=ErrorClass.PRE_SUBMIT,
                    charged="no",
                )

        timeout_s = int(step.params.get("timeout_seconds", 300))
        window_mode = resolve_window_mode(step.params.get("window_mode"))
        min_interval = int(
            step.params.get(
                "min_interval_s",
                os.environ.get("VF_MUSE_MIN_INTERVAL_S", DEFAULT_MIN_INTERVAL_S),
            )
        )

        with ProfileLock(prof):
            # Fail-fast before launching Chrome if a rate-limit or weekly-token cooldown is active.
            remaining_s, reason = active_cooldown_remaining(prof)
            if remaining_s > 0:
                raise ProviderError(
                    f"Muse Web in cooldown ({reason or 'rate_limit'}); retry in {int(remaining_s)}s",
                    error_class=ErrorClass.QUOTA,
                    charged="no",
                )

            # Enforce cross-process pacing across agents sharing this Muse profile.
            if min_interval > 0:
                last_submit = float(load_rate_state(prof).get("last_submit_at") or 0.0)
                if last_submit > 0:
                    elapsed = time.time() - last_submit
                    if 0 <= elapsed < min_interval:
                        await asyncio.sleep(min_interval - elapsed)

            with self._managed_cdp_browser(prof, MUSE_URL, window_mode=window_mode) as port:
                async with async_playwright() as p:
                    browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                    try:
                        if not browser.contexts:
                            raise ProviderError(
                                "No browser contexts exposed over CDP.",
                                error_class=ErrorClass.PRE_SUBMIT,
                                charged="no",
                            )
                        context = browser.contexts[0]
                        page = next(
                            (pg for pg in context.pages if urlparse(pg.url).netloc.lower() in MUSE_HOSTS),
                            None,
                        ) or await context.new_page()
                        if window_mode == "minimized":
                            await minimize_window_via_cdp(context, page)
                        await page.goto(MUSE_URL, wait_until="domcontentloaded")
                        if window_mode == "minimized":
                            await minimize_window_via_cdp(context, page)
                        await page.wait_for_timeout(3000)

                        if not await self._is_page_signed_in(context, page):
                            cookies = await context.cookies(["https://muse.ai", "https://meta.ai"])
                            if not _has_muse_auth_cookies(cookies):
                                (prof / SIGNED_IN_MARKER).unlink(missing_ok=True)
                            raise ProviderError(
                                "Muse Web is not signed in. Run: vf login muse",
                                error_class=ErrorClass.PRE_SUBMIT,
                                charged="no",
                            )

                        http_429_retry_after: dict[str, int | None] = {"val": None, "hit": False}
                        seen_image_responses: list[dict[str, str]] = []

                        def _on_response(resp: Any) -> None:
                            try:
                                status = int(getattr(resp, "status", 0) or 0)
                                headers = {
                                    str(k).lower(): str(v)
                                    for k, v in (getattr(resp, "headers", None) or {}).items()
                                }
                                if status == 429:
                                    http_429_retry_after["hit"] = True
                                    ra = headers.get("retry-after", "").strip()
                                    if ra.isdigit():
                                        http_429_retry_after["val"] = int(ra)
                                    return
                                if status != 200:
                                    return
                                ct = headers.get("content-type", "").split(";")[0].strip().lower()
                                if not ct.startswith("image/") or "svg" in ct or "icon" in ct:
                                    return
                                cl = headers.get("content-length", "").strip()
                                if cl.isdigit() and int(cl) < 25000:
                                    return
                                u = str(getattr(resp, "url", "") or "")
                                if u and u not in {x["url"] for x in seen_image_responses}:
                                    seen_image_responses.append({"kind": "image", "src": u, "url": u, "mime": ct})
                            except Exception:
                                pass

                        page.on("response", _on_response)

                        try:
                            # Isolate each run in a fresh side chat when available.
                            sw = page.locator('[data-testid="hatch-chat-switcher-trigger"]').first
                            try:
                                await sw.wait_for(state="visible", timeout=15000)
                                await sw.click(timeout=5000)
                                new_btn = page.locator(
                                    '[data-testid="hatch-side-chats-panel-shell"] button:has-text("New side chat")'
                                ).first
                                await new_btn.wait_for(state="visible", timeout=5000)
                                await new_btn.click(timeout=5000)
                                await page.wait_for_timeout(2000)
                            except Exception:
                                try:
                                    await page.keyboard.press("Escape")
                                except Exception:
                                    pass

                            composer = page.locator(
                                'textarea[aria-label="Message"], textarea[placeholder="Message"], textarea'
                            ).first
                            await composer.wait_for(state="visible", timeout=20000)

                            baseline_state = await page.evaluate(
                                """() => {
                                    const logRoot = document.querySelector('div[role="log"]') || document;
                                    let items = [...logRoot.querySelectorAll('[data-message-item="true"][data-message-role="assistant"]')];
                                    if (!items.length) {
                                        items = [...logRoot.querySelectorAll('[data-message-item="true"][data-message-side="agent"]')];
                                    }
                                    const ids = items.map(
                                        (el, idx) => el.getAttribute('data-message-id') || el.getAttribute('data-message-turn-id') || ('idx:' + idx)
                                    );
                                    const imgs = [...logRoot.querySelectorAll('img')]
                                        .map((i) => i.currentSrc || i.src || '')
                                        .filter(Boolean);
                                    return { ids, imgs };
                                }"""
                            )
                            baseline_ids: list[str] = list(baseline_state.get("ids") or [])
                            baseline_imgs: set[str] = set(baseline_state.get("imgs") or [])
                            seen_image_responses.clear()

                            if ref_paths:
                                file_input = page.locator('input[type="file"]').first
                                await file_input.set_input_files(ref_paths)
                                await page.wait_for_timeout(2500)
                                # Wait briefly if an upload progress indicator is visible in composer area.
                                up_deadline = time.monotonic() + 15.0
                                while time.monotonic() < up_deadline:
                                    busy = await page.evaluate(
                                        """() => Boolean(document.querySelector('[aria-busy="true"], [role="progressbar"]'))"""
                                    )
                                    if not busy:
                                        break
                                    await asyncio.sleep(0.5)

                            prompt_text = _build_muse_prompt(step)
                            await composer.click()
                            await composer.fill(prompt_text)
                            await page.wait_for_timeout(400)

                            send_btn = page.locator('button[aria-label="Send"]').first
                            sent = False
                            try:
                                await send_btn.wait_for(state="visible", timeout=15000)
                                if await send_btn.is_enabled():
                                    await send_btn.click(timeout=5000)
                                    sent = True
                            except Exception:
                                pass
                            if not sent:
                                await composer.focus()
                                await page.keyboard.press("Enter")
                        except ProviderError:
                            raise
                        except Exception as exc:
                            raise ProviderError(
                                f"Muse Web pre-submit UI step failed: {exc}",
                                error_class=ErrorClass.PRE_SUBMIT,
                                charged="no",
                            ) from exc

                        record_submit_timestamp(prof)
                        if window_mode == "minimized":
                            await minimize_window_via_cdp(context, page)

                        state = await self._wait_for_response(
                            page=page,
                            prof=prof,
                            baseline_ids=baseline_ids,
                            baseline_imgs=baseline_imgs,
                            timeout_s=timeout_s,
                            http_429_state=http_429_retry_after,
                        )
                        media = [
                            m
                            for m in (state.get("media") or [])
                            if (m.get("src") or "") not in baseline_imgs
                        ]
                        download_urls = [
                            u for u in (state.get("download_urls") or []) if u not in baseline_imgs
                        ]
                        stem = f"{step.step_id}_{step.name}"
                        saved: list[Path] = []
                        if media:
                            saved = await self._harvest_lightbox_images(
                                context=context,
                                page=page,
                                assistant_ids=state.get("new_assistant_ids") or [],
                                baseline_imgs=baseline_imgs,
                                fallback_media=media,
                                stem=stem,
                            )
                        if not saved:
                            if not media and not download_urls and seen_image_responses:
                                media = [
                                    m for m in seen_image_responses if m.get("src") not in baseline_imgs
                                ]
                            saved = await self._download_and_verify_images(
                                context=context,
                                page=page,
                                media=media,
                                download_urls=download_urls,
                                stem=stem,
                            )
                        if not saved:
                            excerpt = " ".join((state.get("text") or "").split())[:240]
                            raise ProviderError(
                                f"Muse Web finished without generating an image (url={page.url}; reply={excerpt!r})",
                                error_class=ErrorClass.POST_SUBMIT,
                                charged="no",
                                remote_ref=page.url,
                            )

                        return RemoteRef(
                            backend=self.name,
                            ref_id=step.step_id,
                            url=page.url,
                            metadata={
                                "saved_paths": [str(p) for p in saved],
                                "text": (state.get("text") or "")[:400],
                                "assistant_ids": state.get("new_assistant_ids") or [],
                            },
                        )
                    finally:
                        await self._graceful_cdp_close(browser)

    async def _wait_for_response(
        self,
        *,
        page: Any,
        prof: Path,
        baseline_ids: list[str],
        baseline_imgs: set[str],
        timeout_s: int,
        http_429_state: dict[str, Any],
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        first_media_at: float | None = None
        last_text = ""
        text_unchanged_since: float | None = None
        policy_seen_since: float | None = None
        last_snap: dict[str, Any] = {}

        while time.monotonic() < deadline:
            if http_429_state.get("hit"):
                cd = http_429_state.get("val") or DEFAULT_RATE_LIMIT_COOLDOWN_S
                record_rate_limit(
                    prof,
                    cooldown_seconds=cd,
                    reason="HTTP 429 Too Many Requests",
                    kind="rate_limit",
                )
                raise ProviderError(
                    f"Muse Web HTTP 429 rate limit; cooldown {cd}s recorded",
                    error_class=ErrorClass.QUOTA,
                    charged="no",
                    remote_ref=page.url,
                )

            snap = await page.evaluate(MUSE_RESPONSE_JS, baseline_ids)
            last_snap = snap
            if snap.get("approval_gate"):
                raise ProviderError(
                    "Muse Web requested an agent approval action; aborted by safety guardrail.",
                    error_class=ErrorClass.GUARDRAIL,
                    charged="no",
                    remote_ref=page.url,
                )

            cand_media = [
                m for m in (snap.get("media") or []) if (m.get("src") or "") not in baseline_imgs
            ]
            cand_dl = [u for u in (snap.get("download_urls") or []) if u not in baseline_imgs]
            text = str(snap.get("text") or "")
            streaming = bool(snap.get("streaming_active"))
            has_actions = bool(snap.get("has_actions"))

            if not cand_media and not cand_dl:
                err_info = classify_muse_error_text(text)
                if err_info is not None:
                    err_cls, kind, cd = err_info
                    if err_cls == ErrorClass.QUOTA:
                        cd_s = float(cd or DEFAULT_RATE_LIMIT_COOLDOWN_S)
                        record_rate_limit(prof, cooldown_seconds=cd_s, reason=kind, kind=kind)
                        raise ProviderError(
                            f"Muse Web quota/rate limit ({kind}): {text[:240]!r}",
                            error_class=ErrorClass.QUOTA,
                            charged="no",
                            remote_ref=page.url,
                        )
                    if err_cls == ErrorClass.GUARDRAIL:
                        raise ProviderError(
                            f"Muse Web approval guardrail triggered: {text[:240]!r}",
                            error_class=ErrorClass.GUARDRAIL,
                            charged="no",
                            remote_ref=page.url,
                        )
                    if err_cls == ErrorClass.POLICY:
                        if not streaming:
                            if policy_seen_since is None:
                                policy_seen_since = time.monotonic()
                            elif time.monotonic() - policy_seen_since >= 4.0:
                                raise ProviderError(
                                    f"Muse Web policy refusal: {text[:240]!r}",
                                    error_class=ErrorClass.POLICY,
                                    charged="no",
                                    remote_ref=page.url,
                                )
                        else:
                            policy_seen_since = None
                else:
                    policy_seen_since = None

            if cand_media or cand_dl:
                if first_media_at is None:
                    first_media_at = time.monotonic()
                loading = bool(snap.get("media_loading"))
                if (not loading and not streaming) or (time.monotonic() - first_media_at >= 25.0):
                    await page.wait_for_timeout(2000)
                    snap = await page.evaluate(MUSE_RESPONSE_JS, baseline_ids)
                    return snap
            else:
                if text and text == last_text:
                    if text_unchanged_since is None:
                        text_unchanged_since = time.monotonic()
                    low = text.lower()
                    still_working = any(k in low for k in ("generating", "creating", "working"))
                    settle_threshold = 60.0 if still_working else 15.0
                    if (
                        not streaming
                        and has_actions
                        and (time.monotonic() - text_unchanged_since) >= settle_threshold
                    ):
                        return snap
                else:
                    last_text = text
                    text_unchanged_since = time.monotonic() if text else None

            await asyncio.sleep(1.5)

        raise ProviderError(
            f"Muse Web timed out after {timeout_s}s (url={page.url}; partial_reply={last_snap.get('text', '')[:160]!r})",
            error_class=ErrorClass.POST_SUBMIT,
            charged="maybe",
            remote_ref=page.url,
        )

    async def _harvest_lightbox_images(
        self,
        *,
        context: Any,
        page: Any,
        assistant_ids: list[str],
        baseline_imgs: set[str],
        fallback_media: list[dict[str, Any]],
        stem: str,
    ) -> list[Path]:
        """Open each generated-image button and download full-res (2K) bytes WHILE dialog stays open."""
        if page is None or not hasattr(page, "locator"):
            return []

        thumb_srcs = {str(m.get("src") or "") for m in fallback_media if m.get("src")}
        thumb_max_w = max((int(m.get("w") or 0) for m in fallback_media), default=0)

        msg_locators: list[Any] = []

        async def _collect_from_scope(scope_sel: str) -> None:
            for btn_sel in (
                f'{scope_sel} button[aria-label^="Open generated image"]',
                f'{scope_sel} button:has(img)',
                f'{scope_sel} img',
            ):
                loc = page.locator(btn_sel)
                try:
                    cnt = await loc.count()
                except Exception:
                    cnt = 0
                if cnt > 0:
                    for idx in range(cnt):
                        msg_locators.append(loc.nth(idx))
                    return

        if assistant_ids:
            for mid in assistant_ids:
                if mid.startswith("idx:"):
                    continue
                await _collect_from_scope(f'[data-message-item="true"][data-message-id="{mid}"]')
        if not msg_locators:
            all_open = page.locator(
                '[data-message-item="true"][data-message-role="assistant"] button[aria-label^="Open generated image"]'
            )
            try:
                cnt = await all_open.count()
            except Exception:
                cnt = 0
            if cnt:
                msg_locators.append(all_open.nth(cnt - 1))

        if not msg_locators:
            return []

        saved_paths: list[Path] = []
        seen_srcs: set[str] = set()
        for idx, btn in enumerate(msg_locators):
            try:
                await btn.scroll_into_view_if_needed(timeout=3000)
                try:
                    await btn.click(timeout=5000)
                except Exception:
                    await btn.click(force=True, timeout=5000)

                deadline = time.monotonic() + 15.0
                best: dict[str, Any] | None = None
                while time.monotonic() < deadline:
                    cand = await page.evaluate(
                        """() => {
                            const dlgs = [...document.querySelectorAll('[role="dialog"]')];
                            if (!dlgs.length) return null;
                            const imgs = [];
                            for (const dlg of dlgs) {
                                for (const i of dlg.querySelectorAll('img')) {
                                    if (!i.complete || (i.naturalWidth || 0) <= 0) continue;
                                    const src = i.currentSrc || i.src || '';
                                    if (!src || src.startsWith('data:image/svg')) continue;
                                    imgs.push({
                                        src,
                                        w: i.naturalWidth || 0,
                                        h: i.naturalHeight || 0,
                                    });
                                }
                            }
                            imgs.sort((a, b) => (b.w * b.h) - (a.w * a.h));
                            return imgs[0] || null;
                        }"""
                    )
                    if cand and cand.get("src") and cand["src"] not in baseline_imgs:
                        best = cand
                        w_val = int(cand.get("w") or 0)
                        if (cand.get("src") not in thumb_srcs or w_val > max(thumb_max_w, 600)) and w_val >= 800:
                            break
                    await asyncio.sleep(0.4)

                if best and best.get("src") and best["src"] not in seen_srcs:
                    seen_srcs.add(best["src"])
                    dl = await self._download_and_verify_images(
                        context=context,
                        page=page,
                        media=[{"kind": "image", "src": best["src"], "w": best.get("w", 0), "h": best.get("h", 0)}],
                        download_urls=[],
                        stem=f"{stem}_lb{idx}",
                    )
                    saved_paths.extend(dl)
            except Exception:
                pass
            finally:
                try:
                    close_btn = page.locator('[role="dialog"] button[aria-label="Close"]').first
                    if await close_btn.count() and await close_btn.is_visible():
                        await close_btn.click(timeout=3000)
                    else:
                        await page.keyboard.press("Escape")
                    await page.wait_for_timeout(400)
                except Exception:
                    pass

        return saved_paths

    async def _download_and_verify_images(
        self,
        *,
        context: Any,
        page: Any,
        media: list[dict[str, Any]],
        download_urls: list[str],
        stem: str,
    ) -> list[Path]:
        urls: list[str] = []
        for item in media:
            src = str(item.get("src") or "").strip()
            if src and src not in urls:
                urls.append(src)
        for u in download_urls:
            if u and u not in urls:
                urls.append(u)

        saved: list[Path] = []
        for idx, src in enumerate(urls):
            raw = b""
            mime = ""
            if src.startswith("data:"):
                try:
                    hdr, b64 = src.split(",", 1)
                    mime = hdr.split(";")[0].replace("data:", "").strip()
                    raw = base64.b64decode(b64)
                except Exception:
                    continue
            elif src.startswith("blob:"):
                try:
                    mime, raw = await read_blob_via_page(page, src)
                except Exception:
                    continue
            else:
                try:
                    resp = await context.request.get(src)
                    if resp.ok:
                        mime = (resp.headers.get("content-type") or "").split(";")[0].strip()
                        raw = await resp.body()
                except Exception:
                    raw = b""
                if not raw or mime.lower().startswith("text/html"):
                    try:
                        mime, raw = await read_blob_via_page(page, src)
                    except Exception:
                        continue

            ok, ext = _validate_image_bytes(raw, mime)
            if not ok:
                continue
            dest = self.work_dir / f"{stem}_{idx}{ext}"
            dest.write_bytes(raw)
            saved.append(dest)
        return saved

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        if prev_ref is None:
            return None
        existing = [p for p in prev_ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if existing:
            return prev_ref
        if not prev_ref.url:
            return None
        parsed = urlparse(prev_ref.url)
        if parsed.netloc.lower() not in MUSE_HOSTS or parsed.path in ("", "/"):
            return None
        prof = self._profile_for_account(step.account)
        saved = asyncio.run(self._reconcile_url(prof, prev_ref.url, f"{step.step_id}_{step.name}"))
        if saved:
            return RemoteRef(
                backend=self.name,
                ref_id=step.step_id,
                url=prev_ref.url,
                metadata={"saved_paths": [str(p) for p in saved]},
            )
        return None

    async def _reconcile_url(self, profile_path: Path, chat_url: str, stem: str) -> list[Path]:
        from playwright.async_api import async_playwright

        window_mode = resolve_window_mode()
        with ProfileLock(profile_path), self._managed_cdp_browser(
            profile_path, chat_url, window_mode=window_mode
        ) as port:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                try:
                    if not browser.contexts:
                        return []
                    context = browser.contexts[0]
                    page = context.pages[0] if context.pages else await context.new_page()
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    if page.url != chat_url:
                        await page.goto(chat_url, wait_until="domcontentloaded")
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    try:
                        await page.locator(
                            '[data-message-item="true"][data-message-role="assistant"] img'
                        ).first.wait_for(state="visible", timeout=15000)
                    except Exception:
                        await page.wait_for_timeout(4000)
                    snap = await page.evaluate(MUSE_RESPONSE_JS, [])
                    media = snap.get("media") or []
                    if media:
                        saved = await self._harvest_lightbox_images(
                            context=context,
                            page=page,
                            assistant_ids=snap.get("new_assistant_ids") or [],
                            baseline_imgs=set(),
                            fallback_media=media,
                            stem=stem,
                        )
                        if saved:
                            return saved
                    return await self._download_and_verify_images(
                        context=context,
                        page=page,
                        media=media,
                        download_urls=snap.get("download_urls") or [],
                        stem=stem,
                    )
                finally:
                    await self._graceful_cdp_close(browser)

    def poll(self, ref: RemoteRef) -> JobStatus:
        paths = [p for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if paths:
            return JobStatus(state="done", detail="saved", outputs=[{"path": p} for p in paths])
        return JobStatus(state="failed", detail="Missing saved Muse Web outputs")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        paths = [Path(p) for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if not paths:
            raise ProviderError("Missing saved Muse Web outputs", error_class=ErrorClass.POST_SUBMIT)
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out: list[Path] = []
        for src in paths:
            if src.parent.resolve() == dest_dir.resolve():
                out.append(src)
            else:
                target = dest_dir / src.name
                target.write_bytes(src.read_bytes())
                out.append(target)
        return out
