"""Google Gemini Web (gemini.google.com/app) CDP browser provider.

Adapted from MIT-licensed Muzaqil555/gemini-pro-mcp
(src/gemini_pro_mcp/google_web.py & src/gemini_pro_mcp/flow/browser.py).
Drives gemini.google.com/app directly on the user's Google AI Pro web quota
without Antigravity CLI and without paid API billing.
"""

from __future__ import annotations

import asyncio
import base64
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

from ..browser_guard import (
    ProfileLock,
    minimize_window_via_cdp,
    profile_dir,
    read_blob_via_page,
    resolve_browser_executable,
    resolve_window_mode,
)
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec

GEMINI_URL = "https://gemini.google.com/app?hl=en"
GEMINI_PERMALINK_RE = re.compile(r"^https://gemini\.google\.com/(?:u/\d+/)?(?:app|share|gem/[^/]+)/[\w-]+")
GEMINI_DIRECT_TOOLS = {"image": "Create image", "video": "Create video"}
GEMINI_MORE_TOOLS = {"music": "Create music"}
GEMINI_TOOL_LABELS: dict[str, tuple[str, ...]] = {
    "video": ("Create video", "Videos", "Create videos"),
    "image": ("Create image", "Images", "Create images"),
    "music": ("Create music", "Music"),
}
IMAGE_VIDEO_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".mp4", ".mov", ".webm"}
)
GOOGLE_AUTH_COOKIE_NAMES: frozenset[str] = frozenset(
    {"SID", "__Secure-1PSID", "__Secure-3PSID", "SAPISID"}
)
SIGNED_IN_MARKER = "vf_gemini_signed_in.json"


def _has_google_auth_cookies(cookies: list[dict[str, Any]]) -> bool:
    for c in cookies:
        name = str(c.get("name") or "")
        val = str(c.get("value") or "").strip()
        domain = str(c.get("domain") or "").lower().lstrip(".")
        if name in GOOGLE_AUTH_COOKIE_NAMES and val and (domain == "google.com" or domain.endswith(".google.com")):
            return True
    return False


def _menu_label_regex(word: str) -> re.Pattern[str]:
    """Match a Base-UI/Angular menu word in concatenated DOM textContent (e.g. 'AutoAdapts...')."""
    clean = word.strip()
    cap = clean.capitalize()
    title_pat = rf"(?:^|[^A-Z]){re.escape(cap)}(?=[^a-z]|$|keyboard_arrow)"
    others = [re.escape(v) for v in dict.fromkeys((clean, clean.upper(), clean.lower())) if v != cap]
    if others:
        other_pat = rf"(?:^|[^A-Za-z]|check_small)(?:{'|'.join(others)})(?=[^A-Za-z]|$|keyboard_arrow)"
        return re.compile(rf"(?:{title_pat}|{other_pat})")
    return re.compile(title_pat)


RESPONSE_JS = """() => {
    const SIDENAV_SEL = 'bard-sidenav, [data-test-id="side-nav"], nav, [role="navigation"]';
    const inSidenav = (el) => Boolean(el && el.closest && el.closest(SIDENAV_SEL));
    const isVis = (el) => {
        if (!el) return false;
        try {
            const st = window.getComputedStyle(el);
            if (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0)) return false;
        } catch (e) {}
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    };
    const respSel = 'model-response, [data-message-author-role="model"], [data-test-id="model-response"]';
    const chatScope = document.querySelector('chat-window') || document.querySelector('[data-test-id="chat-container"]') || document;
    let responses = [...chatScope.querySelectorAll(respSel)].filter(el => !inSidenav(el));
    if (!responses.length) {
        responses = [...document.querySelectorAll(respSel)].filter(el => !inSidenav(el));
    }
    const last = responses.length ? responses[responses.length - 1] : null;
    const text = last ? (last.innerText || '') : '';
    const statusEl = last ? (last.hasAttribute('data-turn-status') ? last : last.querySelector('[data-turn-status]')) : null;
    const turn_status = statusEl ? (statusEl.getAttribute('data-turn-status') || '').trim().toLowerCase() : '';
    const has_actions = Boolean(
        turn_status === 'settled' ||
        (last && [...last.querySelectorAll('[data-testid="chat-response-action-bar"], message-actions')].some(isVis))
    );
    const thinking_active = Boolean(
        last && [...last.querySelectorAll('thinking-dots-animation, [data-testid="thinking-dots-animation"], [data-testid="chat-turn-thinking"]')].some(isVis)
    );
    let media_loading = false;
    const media = [];
    if (last) {
        for (const el of last.querySelectorAll('img')) {
            if (el.closest('[data-test-id="user-query"], user-query, [data-testid="spark-thinking-steps"], [data-testid="chat-response-action-bar"]')) continue;
            const src = el.currentSrc || el.src || '';
            if (!src || src.startsWith('data:image/svg') || /avatar|profile|favicon/i.test(src)) continue;
            const w = el.naturalWidth || el.width || 0;
            const h = el.naturalHeight || el.height || 0;
            const inMediaBox = Boolean(el.closest('full-width-image, generated-image, [data-testid="generated-image"], [data-test-id="generated-image"], .image-container'));
            const isCandidate = inMediaBox
                || (src.startsWith('blob:') && (w === 0 || w >= 64))
                || (w >= 128 && h >= 128);
            if (!isCandidate) continue;
            if ((inMediaBox || src.startsWith('blob:') || src.includes('googleusercontent.com')) && (!el.complete || el.naturalWidth === 0)) {
                media_loading = true;
            }
            media.push({ kind: 'image', src });
        }
        for (const el of last.querySelectorAll('video')) {
            const src = el.currentSrc || el.src || (el.querySelector('source')?.src || '');
            if (src && !src.startsWith('data:image/svg')) media.push({ kind: 'video', src });
        }
        for (const el of last.querySelectorAll('audio')) {
            const src = el.currentSrc || el.src || (el.querySelector('source')?.src || '');
            if (src && !src.startsWith('data:image/svg')) media.push({ kind: 'audio', src });
        }
    }
    return { count: responses.length, text, media, turn_status, has_actions, thinking_active, media_loading };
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


class GeminiWebProvider:
    """Drives https://gemini.google.com/app over isolated dynamic loopback CDP."""

    name = "gemini_web"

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
            else profile_dir(self.profile_root or Path("profiles"), "gemini_web", account)
        )
        self.work_dir = Path(work_dir) if work_dir else Path("outputs/gemini_web")
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def _profile_for_account(self, account: str) -> Path:
        if self.profile_root is not None:
            return profile_dir(self.profile_root, "gemini_web", account)
        return self.profile_path

    def preflight(self) -> AccountStatus:
        exe, kind = resolve_browser_executable("chrome")
        if not exe:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail="No Chrome/Edge/Chromium executable found for Gemini Web.",
            )
        has_cookies = (self.profile_path / "Default" / "Cookies").is_file() or (
            self.profile_path / "Default" / "Network" / "Cookies"
        ).is_file()
        has_marker = (self.profile_path / SIGNED_IN_MARKER).is_file()
        if not has_cookies or not has_marker:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"Not logged in yet ({kind} available). Run: vf login gemini",
            )
        return AccountStatus(
            backend=self.name,
            ready=True,
            detail=f"Gemini Web profile ready ({kind})",
        )

    @contextmanager
    def _managed_cdp_browser(
        self,
        profile_path: Path,
        start_url: str = GEMINI_URL,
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
            # Give Chrome a brief grace window if Browser.close already started flushing cookies.
            deadline_exit = time.monotonic() + 5.0
            while time.monotonic() < deadline_exit and proc.poll() is None:
                time.sleep(0.2)
            _kill_process_tree(proc)

    @staticmethod
    async def _graceful_cdp_close(browser: Any) -> None:
        """Ask Chrome over CDP to exit gracefully so cookies/session state flush before tree kill."""
        try:
            if browser.contexts:
                cdp = await browser.contexts[0].new_cdp_session(browser.contexts[0].pages[0]) if browser.contexts[0].pages else None
                if cdp is not None:
                    await cdp.send("Browser.close")
        except Exception:
            pass
        try:
            await browser.close()
        except Exception:
            pass

    def login_interactive(self, wait_seconds: int = 180) -> None:
        with ProfileLock(self.profile_path), self._managed_cdp_browser(
            self.profile_path, GEMINI_URL, window_mode="visible"
        ) as port:
            print(
                f"Sign in to Google at {GEMINI_URL} in the opened browser window "
                f"(isolated CDP 127.0.0.1:{port}, waiting up to {wait_seconds}s)..."
            )
            asyncio.run(self._wait_for_login_async(port, wait_seconds))

    @staticmethod
    async def _is_page_signed_in(context: Any, page: Any) -> bool:
        """Verify Google auth cookies plus signed-in Gemini DOM (not logged-out preview composer)."""
        if urlparse(page.url).netloc != "gemini.google.com":
            return False
        cookies = await context.cookies(["https://gemini.google.com", "https://accounts.google.com"])
        if not _has_google_auth_cookies(cookies):
            return False
        try:
            ok = await page.evaluate(
                """() => {
                    const isVisible = (el) => {
                        if (!el) return false;
                        const rect = el.getBoundingClientRect();
                        return el.offsetParent !== null && rect.width > 0 && rect.height > 0;
                    };
                    const signInLinks = [...document.querySelectorAll('a[href*="accounts.google.com/ServiceLogin"]')];
                    if (signInLinks.some(isVisible)) {
                        return false;
                    }
                    const composers = [...document.querySelectorAll(
                        'div[contenteditable="true"][role="textbox"], div.ql-editor, rich-textarea [contenteditable="true"], textarea[aria-label]'
                    )];
                    return composers.some((el) => {
                        const rect = el.getBoundingClientRect();
                        return rect.width > 0 && rect.height > 0;
                    });
                }"""
            )
            return bool(ok)
        except Exception:
            return False

    async def _wait_for_login_async(self, port: int, wait_seconds: int) -> None:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                if not browser.contexts:
                    raise ProviderError("No browser contexts exposed over CDP.", error_class=ErrorClass.PRE_SUBMIT)
                context = browser.contexts[0]
                page = next(
                    (pg for pg in context.pages if urlparse(pg.url).netloc == "gemini.google.com"),
                    None,
                ) or await context.new_page()
                if "gemini.google.com" not in page.url:
                    await page.goto(GEMINI_URL, wait_until="domcontentloaded")
                deadline = time.monotonic() + wait_seconds
                while time.monotonic() < deadline:
                    pages = list(context.pages)
                    if not pages:
                        raise ProviderError(
                            "Browser closed before Google Gemini sign-in completed.",
                            error_class=ErrorClass.PRE_SUBMIT,
                            charged="no",
                        )
                    page = next(
                        (pg for pg in pages if urlparse(pg.url).netloc == "gemini.google.com"),
                        pages[0],
                    )
                    if await self._is_page_signed_in(context, page):
                        # Let cookies flush to disk cleanly before Browser.close.
                        await page.wait_for_timeout(2000)
                        (self.profile_path / SIGNED_IN_MARKER).write_text(
                            json.dumps({"signed_in": True, "verified_at": int(time.time())}, indent=2),
                            encoding="utf-8",
                        )
                        print("Google Gemini sign-in verified.")
                        return
                    await asyncio.sleep(1.0)
                raise ProviderError(
                    f"Timed out after {wait_seconds}s waiting for Google Gemini sign-in.",
                    error_class=ErrorClass.PRE_SUBMIT,
                    charged="no",
                )
            finally:
                await self._graceful_cdp_close(browser)

    def submit(self, step: StepSpec) -> RemoteRef:
        return asyncio.run(self.submit_async(step))

    async def submit_async(self, step: StepSpec) -> RemoteRef:
        from playwright.async_api import async_playwright

        tool_mode = step.params.get("tool", "image")
        if step.step_type in ("video.generate", "video.hero"):
            tool_mode = "video"
        elif step.step_type == "audio.music":
            tool_mode = "music"
        elif step.step_type == "character.profile":
            tool_mode = "image"
        timeout_s = int(step.params.get("timeout_seconds", 600 if tool_mode == "video" else 300))
        window_mode = resolve_window_mode(step.params.get("window_mode"))
        prof = self._profile_for_account(step.account)

        with ProfileLock(prof), self._managed_cdp_browser(
            prof, GEMINI_URL, window_mode=window_mode
        ) as port:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                try:
                    if not browser.contexts:
                        raise ProviderError("No browser contexts exposed over CDP.", error_class=ErrorClass.PRE_SUBMIT)
                    context = browser.contexts[0]
                    page = next(
                        (pg for pg in context.pages if urlparse(pg.url).netloc == "gemini.google.com"),
                        None,
                    ) or await context.new_page()
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    await page.goto(GEMINI_URL, wait_until="domcontentloaded")
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    await page.wait_for_timeout(3000)
                    auth_ok = _has_google_auth_cookies(
                        await context.cookies(["https://gemini.google.com"])
                    )
                    if "accounts.google.com" in page.url or not auth_ok:
                        (prof / SIGNED_IN_MARKER).unlink(missing_ok=True)
                        raise ProviderError(
                            "Gemini Web is not signed in. Run: vf login gemini",
                            error_class=ErrorClass.PRE_SUBMIT,
                            charged="no",
                        )

                    try:
                        await self._dismiss_overlays(page)
                        skip = page.get_by_role("button", name="Use without content apps")
                        if await skip.count():
                            await skip.first.click()

                        upload_tools_btn = page.locator(
                            'button[aria-label="Open input menu to select tools and upload types"], '
                            'button[aria-label="Open input menu to select upload types"], '
                            'button[aria-label="Upload & tools"], '
                            'button[aria-label*="Add files" i], '
                            'button[aria-label*="Upload" i]'
                        ).first

                        ref_files: list[str] = []
                        raw_refs = []
                        if step.inputs.get("image"):
                            raw_refs.append(step.inputs["image"])
                        for extra_ref in step.inputs.get("refs") or []:
                            raw_refs.append(extra_ref)
                        for item in raw_refs:
                            resolved = str(Path(item).resolve())
                            if resolved not in ref_files:
                                ref_files.append(resolved)

                        # Switch from sticky text-only models (e.g. "4 Neon") to "Auto" before activating
                        # media generation tools so Gemini routes to Veo/Imagen/Lyria reliably.
                        if tool_mode in GEMINI_TOOL_LABELS:
                            await self._ensure_model_mode(
                                page, str(step.params.get("gemini_model") or "Auto")
                            )
                            await self._activate_tool_mode(page, upload_tools_btn, tool_mode)
                            if (
                                tool_mode == "video"
                                and await page.locator("main")
                                .get_by_text("You're out of videos", exact=False)
                                .count()
                            ):
                                raise ProviderError(
                                    "Gemini Web 'video' quota reached (You're out of videos for now).",
                                    error_class=ErrorClass.QUOTA,
                                    charged="no",
                                )

                        if ref_files:
                            await self._upload_ref_files(page, upload_tools_btn, ref_files)

                        await self._dismiss_overlays(page)

                        prefix = {
                            "image": "Create an image: ",
                            "video": "Generate a video: ",
                            "music": "Generate music: ",
                        }.get(tool_mode, "")
                        raw_prompt = " ".join(step.prompt.split())
                        prompt_text = (
                            raw_prompt
                            if prefix == "" or raw_prompt.lower().startswith(("create ", "generate "))
                            else f"{prefix}{raw_prompt}"
                        )

                        composer = page.locator(
                            '[data-test-id="prompt-input"][data-lexical-editor="true"], '
                            '[data-test-id="prompt-input"], '
                            'div[contenteditable="true"][role="textbox"], div.ql-editor'
                        ).first
                        await composer.wait_for(state="visible", timeout=20000)
                        before_state = await page.evaluate(RESPONSE_JS)
                        before_count = int(before_state.get("count", 0))
                        submit_url = page.url
                        await composer.click()
                        await page.keyboard.type(prompt_text, delay=2)
                        if not (await composer.inner_text()).strip():
                            await composer.fill(prompt_text)
                        await page.wait_for_timeout(800)
                    except ProviderError:
                        raise
                    except Exception as exc:
                        raise ProviderError(
                            f"Gemini Web pre-submit UI step failed: {exc}",
                            error_class=ErrorClass.PRE_SUBMIT,
                            charged="no",
                        ) from exc

                    stream_diag: dict[str, Any] = {"status": None}

                    def _on_stream_resp(resp: Any) -> None:
                        url = str(getattr(resp, "url", "") or "")
                        if "StreamGenerate" in url:
                            stream_diag["status"] = getattr(resp, "status", None)

                    page.on("response", _on_stream_resp)
                    try:
                        send_btn = page.locator(
                            '[data-test-id="chat-container"] button[data-test-id="send-button"], '
                            'button[data-test-id="send-button"], '
                            'button[aria-label*="Send" i], button.send-button'
                        ).first
                        if await send_btn.count() and await send_btn.is_visible():
                            try:
                                await send_btn.click(timeout=5000)
                            except Exception:
                                await page.keyboard.press("Enter")
                        else:
                            await page.keyboard.press("Enter")
                        if window_mode == "minimized":
                            await minimize_window_via_cdp(context, page)
                        await page.wait_for_timeout(2000)
                        # Retry once only if no navigation/response started and composer still holds text.
                        try:
                            remaining_txt = (await composer.inner_text()).strip()
                            curr_count = int((await page.evaluate(RESPONSE_JS)).get("count", 0))
                            if (
                                remaining_txt
                                and curr_count == before_count
                                and page.url == submit_url
                                and await send_btn.count()
                                and await send_btn.is_enabled()
                            ):
                                await send_btn.click(timeout=3000)
                        except Exception:
                            pass

                        expected_kind = (
                            "video"
                            if tool_mode == "video"
                            else "audio"
                            if tool_mode == "music"
                            else "image"
                            if tool_mode == "image"
                            else None
                        )
                        max_session_retries = int(
                            step.params.get("in_session_retries", 2 if tool_mode == "video" else 1)
                        )
                        saved: list[Path] = []
                        state: dict[str, Any] = {}
                        for session_attempt in range(max_session_retries + 1):
                            state = await self._wait_for_answer(
                                page, before_count, timeout_s, expected_kind=expected_kind
                            )
                            if not state.get("done"):
                                diag_extra = "; no_response_started=True" if state.get("no_response_started") else ""
                                raise ProviderError(
                                    f"Gemini Web timed out after {timeout_s}s (chat={page.url}; stream_status={stream_diag['status']}{diag_extra})",
                                    error_class=ErrorClass.POST_SUBMIT,
                                    charged="maybe" if tool_mode == "video" else "no",
                                    remote_ref=page.url,
                                )

                            saved = await self._download_media(
                                context,
                                self._select_media(state.get("media") or [], expected_kind),
                                f"{step.step_id}_{step.name}",
                                page=page,
                            )
                            if saved or tool_mode not in ("image", "video", "music"):
                                break

                            reply_excerpt = " ".join((state.get("text") or "").split())[:240]
                            if (
                                session_attempt >= max_session_retries
                                or not self._is_retryable_in_session_reply(reply_excerpt)
                            ):
                                err_cls, charged_flag = self._classify_no_media_error(
                                    reply_excerpt, tool_mode
                                )
                                raise ProviderError(
                                    f"Gemini Web produced no media files for {tool_mode} "
                                    f"(chat={page.url}; stream_status={stream_diag['status']}; reply={reply_excerpt!r})",
                                    error_class=err_cls,
                                    charged=charged_flag,
                                    remote_ref=page.url,
                                )

                            # Stay inside the same Gemini session and reply "try again" on transient refusals.
                            await page.wait_for_timeout(5000)
                            if tool_mode in GEMINI_TOOL_LABELS and not await self._is_tool_mode_active(
                                page, tool_mode
                            ):
                                try:
                                    await self._activate_tool_mode(page, upload_tools_btn, tool_mode)
                                except Exception:
                                    pass
                            before_count = max(
                                before_count,
                                int((await page.evaluate(RESPONSE_JS)).get("count", before_count)),
                                int(state.get("count", before_count)),
                            )
                            await composer.click()
                            await page.keyboard.type("try again", delay=2)
                            if not (await composer.inner_text()).strip():
                                await composer.fill("try again")
                            await page.wait_for_timeout(500)
                            if await send_btn.count() and await send_btn.is_visible():
                                try:
                                    await send_btn.click(timeout=5000)
                                except Exception:
                                    await page.keyboard.press("Enter")
                            else:
                                await page.keyboard.press("Enter")
                            await page.wait_for_timeout(2000)
                    finally:
                        if hasattr(page, "remove_listener"):
                            try:
                                page.remove_listener("response", _on_stream_resp)
                            except Exception:
                                pass

                    return RemoteRef(
                        backend=self.name,
                        ref_id=step.step_id,
                        url=page.url,
                        metadata={
                            "saved_paths": [str(s) for s in saved],
                            "text": (state.get("text") or "")[:2000],
                        },
                    )
                finally:
                    await self._graceful_cdp_close(browser)

    @staticmethod
    def _is_retryable_in_session_reply(reply_text: str) -> bool:
        low = " ".join((reply_text or "").split()).lower()
        if any(k in low for k in ("daily limit", "reached your limit", "video creation limit")):
            return False
        return any(
            k in low
            for k in (
                "high traffic",
                "full capacity",
                "lot of requests",
                "try again later",
                "encountering an error",
                "encountered an error",
                "something went wrong",
                "try something else",
                "could you try again",
                "having a hard time",
                "help you with something else",
            )
        )

    @staticmethod
    def _classify_no_media_error(reply_text: str, tool_mode: str) -> tuple[ErrorClass, str]:
        low = " ".join((reply_text or "").split()).lower()
        if any(
            k in low
            for k in (
                "limit",
                "quota",
                "reached",
                "try again later",
                "high traffic",
                "full capacity",
                "lot of requests",
                "out of videos",
            )
        ):
            return ErrorClass.QUOTA, "no"
        # Check transient UI/backend failures BEFORE policy words so "Sorry, something went wrong." is retryable.
        if any(
            k in low
            for k in (
                "encountering an error",
                "encountered an error",
                "something went wrong",
                "try something else",
                "could you try again",
                "having a hard time",
                "help you with something else",
            )
        ):
            return ErrorClass.PRE_SUBMIT, "no"
        if any(k in low for k in ("can't", "cannot", "unable", "policy", "guidelines", "sorry")):
            return ErrorClass.POLICY, "no"
        return ErrorClass.POST_SUBMIT, ("maybe" if tool_mode == "video" else "no")

    async def _ensure_model_mode(self, page: Any, target: str = "Auto") -> None:
        picker = page.locator(
            'button[data-test-id="bard-mode-menu-button"], '
            'button[aria-label*="mode picker" i], '
            'button[aria-label*="Selected model" i]'
        ).first
        if not await picker.count():
            return
        cur = (await picker.inner_text() or "").strip()
        aria = ""
        if hasattr(picker, "get_attribute"):
            try:
                aria = str((await picker.get_attribute("aria-label")) or "").strip()
            except Exception:
                aria = ""
        target_rx = _menu_label_regex(target)
        if target_rx.search(cur) or (aria and target_rx.search(aria)):
            return
        try:
            await picker.click()
            await page.wait_for_timeout(800)
            item = (
                page.locator(
                    '.cdk-overlay-pane [role="menuitemradio"], '
                    '.cdk-overlay-pane [role="menuitem"], '
                    '[role="menu"] [role="menuitemradio"], '
                    '[role="menu"] [role="menuitem"], '
                    'gem-menu-item[role="menuitemradio"], '
                    '[role="menuitemradio"], '
                    '[role="menuitem"]'
                )
                .filter(has_text=target_rx)
                .first
            )
            if await item.count():
                await item.click()
                await page.wait_for_timeout(800)
                return
        except Exception:
            pass
        await self._dismiss_overlays(page)
        if await page.locator(
            '.cdk-overlay-pane [role="menuitemradio"], [role="menu"] [role="menuitemradio"]'
        ).count():
            await page.keyboard.press("Escape")

    @staticmethod
    async def _is_tool_mode_active(page: Any, tool_mode: str) -> bool:
        deselect_selectors = {
            "video": 'button[aria-label*="Deselect Videos" i], button[aria-label*="Deselect Create video" i]',
            "image": 'button[aria-label*="Deselect Images" i], button[aria-label*="Deselect Create image" i]',
            "music": 'button[aria-label*="Deselect Music" i], button[aria-label*="Deselect Create music" i]',
        }
        sel = deselect_selectors.get(tool_mode)
        if sel and await page.locator(sel).count():
            return True
        try:
            ph = await page.evaluate(
                """() => {
                    const c = document.querySelector('div[contenteditable="true"][role="textbox"], div.ql-editor');
                    return c ? (c.getAttribute('data-placeholder') || c.getAttribute('aria-label') || '') : '';
                }"""
            )
            return tool_mode in str(ph).lower()
        except Exception:
            return False

    async def _activate_tool_mode(
        self, page: Any, upload_tools_btn: Any, tool_mode: str
    ) -> None:
        if await self._is_tool_mode_active(page, tool_mode):
            return
        try:
            await upload_tools_btn.wait_for(state="visible", timeout=10000)
        except Exception:
            pass
        labels = GEMINI_TOOL_LABELS.get(tool_mode, ())
        triggers = (
            upload_tools_btn,
            page.locator('button:has-text("Tools"), button[aria-label*="Tools" i]').first,
        )
        for attempt in range(2):
            for trigger in triggers:
                if not await trigger.count():
                    continue
                try:
                    await trigger.click()
                    await page.wait_for_timeout(800)
                    if tool_mode == "music":
                        # Try direct menu first, then expand "More tools" if absent.
                        clicked_music = False
                        for label in labels:
                            await self._abort_if_menu_item_disabled(page, label, tool_mode)
                            try:
                                await self._click_menu_item(page, label)
                                clicked_music = True
                                break
                            except ProviderError:
                                raise
                            except Exception:
                                pass
                        if not clicked_music:
                            more = page.locator('button[aria-label="More tools"]').first
                            if await more.count():
                                await more.dispatch_event("click")
                                await page.wait_for_timeout(1000)
                                for label in labels:
                                    await self._abort_if_menu_item_disabled(page, label, tool_mode)
                                    try:
                                        await self._click_menu_item(page, label)
                                        clicked_music = True
                                        break
                                    except ProviderError:
                                        raise
                                    except Exception:
                                        pass
                    else:
                        for label in labels:
                            await self._abort_if_menu_item_disabled(page, label, tool_mode)
                            try:
                                await self._click_menu_item(page, label)
                                break
                            except ProviderError:
                                raise
                            except Exception:
                                pass
                    for _ in range(4):
                        await page.wait_for_timeout(500)
                        if await self._is_tool_mode_active(page, tool_mode):
                            return
                except ProviderError:
                    raise
                except Exception:
                    pass
                try:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(300)
                except Exception:
                    pass
            if attempt == 0:
                await page.wait_for_timeout(1500)
        raise ProviderError(
            f"Failed to activate Gemini Web '{tool_mode}' tool mode.",
            error_class=ErrorClass.PRE_SUBMIT,
            charged="no",
        )

    @staticmethod
    async def _abort_if_menu_item_disabled(page: Any, name: str, tool_mode: str) -> None:
        item = (
            page.get_by_role("menuitemcheckbox", name=name)
            .or_(page.get_by_role("menuitem", name=name))
            .or_(page.get_by_role("button", name=name))
        ).first
        try:
            if await item.count():
                dis = await item.get_attribute("aria-disabled")
                if isinstance(dis, str) and dis.strip().lower() == "true":
                    raise ProviderError(
                        f"Gemini Web '{tool_mode}' tool mode is disabled in UI (daily quota reached).",
                        error_class=ErrorClass.QUOTA,
                        charged="no",
                    )
        except ProviderError:
            raise
        except Exception:
            pass

    async def _upload_ref_files(
        self, page: Any, upload_tools_btn: Any, ref_files: list[str]
    ) -> None:
        spinner_sel = 'mat-progress-spinner, mat-spinner, [role="progressbar"]'
        baseline_spinners = await page.locator(spinner_sel).count()
        blob_img_sel = 'img[src^="blob:https://gemini.google.com/"]'
        baseline_blob_imgs = await page.locator(blob_img_sel).count()
        inflight_uploads: set[int] = set()
        completed_upload_ids = 0
        any_upload_seen = False

        def _is_upload_post(req: Any) -> bool:
            method = str(getattr(req, "method", "") or "").upper()
            url = str(getattr(req, "url", "") or "")
            return method == "POST" and ("clients6.google.com/upload" in url or "/upload/" in url)

        def _on_req(req: Any) -> None:
            nonlocal any_upload_seen
            if _is_upload_post(req):
                any_upload_seen = True
                inflight_uploads.add(id(req))

        def _on_resp(resp: Any) -> None:
            nonlocal completed_upload_ids
            req = getattr(resp, "request", None)
            if req is not None and _is_upload_post(req):
                inflight_uploads.discard(id(req))
                url = str(getattr(resp, "url", "") or "")
                status = int(getattr(resp, "status", 0) or 0)
                if "upload_id=" in url and 200 <= status < 300:
                    completed_upload_ids += 1

        def _on_req_failed(req: Any) -> None:
            if _is_upload_post(req):
                inflight_uploads.discard(id(req))

        page.on("request", _on_req)
        page.on("response", _on_resp)
        page.on("requestfailed", _on_req_failed)
        try:
            # Prefer Gemini's visible "Upload files" menu + file chooser (matches human UI flow).
            if await upload_tools_btn.count():
                await upload_tools_btn.click()
                await page.wait_for_timeout(800)

            upload_item = (
                page.locator(
                    '.cdk-overlay-pane [role="menuitem"], '
                    '.cdk-overlay-pane [role="menuitemcheckbox"], '
                    '.cdk-overlay-pane button, '
                    '[role="menu"] [role="menuitem"], '
                    '[role="menu"] [role="menuitemcheckbox"], '
                    '[role="menu"] button'
                )
                .filter(has_text=re.compile(r"upload\s+(?:files?|from\s+computer)", re.I))
                .first
            )
            if await upload_item.count():
                async with page.expect_file_chooser(timeout=10000) as fc_info:
                    await upload_item.click()
                chooser = await fc_info.value
                await chooser.set_files(ref_files)
            else:
                # Legacy fallback when no Upload files menu item is present.
                file_inp = page.locator('input[type="file"]').first
                if not await file_inp.count():
                    raise ProviderError(
                        "Gemini Web reference image requested but Upload files menu item and file input were not found.",
                        error_class=ErrorClass.PRE_SUBMIT,
                        charged="no",
                    )
                await file_inp.set_input_files(ref_files)

            await self._dismiss_overlays(page)
            if await page.locator(
                '.cdk-overlay-pane [role="menuitem"], [role="menu"] [role="menuitem"]'
            ).count():
                await page.keyboard.press("Escape")

            # Wait until attachment preview renders AND Gemini's 2-step upload completes + spinners drain.
            preview_selectors = [
                '[data-test-id="chat-container"] button[aria-label^="Remove " i]',
                "img.gem-attachment-style-img",
                'button[aria-label*="Remove attachment" i]',
                'button[aria-label*="Remove file" i]',
            ]
            for f in ref_files:
                base = Path(f).name
                esc = base.replace("\\", "\\\\").replace('"', '\\"')
                preview_selectors.append(f'button[aria-label="Remove {esc}" i]')
                preview_selectors.append(f'button[aria-label="{esc}" i]')
            preview_sel = ", ".join(preview_selectors)
            start = time.monotonic()
            deadline = start + 30.0
            while time.monotonic() < deadline:
                has_preview = bool(await page.locator(preview_sel).count()) or (
                    await page.locator(blob_img_sel).count() > baseline_blob_imgs
                )
                curr_spinners = await page.locator(spinner_sel).count()
                elapsed = time.monotonic() - start
                if has_preview:
                    if any_upload_seen:
                        upload_done = (
                            not inflight_uploads
                            and completed_upload_ids >= len(ref_files)
                            and curr_spinners <= baseline_spinners
                        )
                    else:
                        upload_done = elapsed >= 4.5 and curr_spinners <= baseline_spinners
                    if upload_done:
                        await page.wait_for_timeout(1500)
                        return
                await page.wait_for_timeout(400)
            raise ProviderError(
                "Gemini Web reference image upload did not complete cleanly in composer.",
                error_class=ErrorClass.PRE_SUBMIT,
                charged="no",
            )
        finally:
            if hasattr(page, "remove_listener"):
                for ev, fn in (
                    ("request", _on_req),
                    ("response", _on_resp),
                    ("requestfailed", _on_req_failed),
                ):
                    try:
                        page.remove_listener(ev, fn)
                    except Exception:
                        pass

    @staticmethod
    async def _dismiss_overlays(page: Any) -> None:
        """Close Angular CDK modal dialogs/menus whose backdrop intercepts pointer events."""
        backdrop = page.locator(".cdk-overlay-backdrop-showing")
        for _ in range(3):
            if not await backdrop.count():
                return
            ack = page.locator(
                '[role="dialog"] button, mat-dialog-container button, .cdk-overlay-pane button'
            ).filter(
                has_text=re.compile(
                    r"^(?:got it|continue|ok|agree|accept|dismiss|close|skip|next|done|understand|use without content apps)$",
                    re.I,
                )
            ).or_(
                page.locator(
                    '[role="dialog"] button[aria-label*="Close" i], '
                    '[role="dialog"] button[aria-label*="Dismiss" i], '
                    'mat-dialog-container button[aria-label*="Close" i]'
                )
            )
            clicked = False
            if await ack.count():
                try:
                    await ack.first.click(timeout=2500)
                    await page.wait_for_timeout(600)
                    clicked = True
                except Exception:
                    pass
            if not clicked:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(500)
                if await backdrop.count():
                    try:
                        await backdrop.first.click(force=True, timeout=2000)
                        await page.wait_for_timeout(500)
                    except Exception:
                        pass

    @staticmethod
    async def _click_menu_item(page: Any, name: str) -> None:
        item = (
            page.get_by_role("menuitemcheckbox", name=name)
            .or_(page.get_by_role("menuitem", name=name))
            .or_(page.get_by_role("button", name=name))
        )
        await item.first.wait_for(state="visible", timeout=5000)
        try:
            await item.first.click(timeout=5000)
        except Exception:
            await item.first.dispatch_event("click")
        await page.wait_for_timeout(800)

    @staticmethod
    def _select_media(media: list[dict[str, Any]], expected_kind: str | None) -> list[dict[str, Any]]:
        if expected_kind:
            filtered = [m for m in media if m.get("kind") == expected_kind]
            if filtered:
                return filtered
        return media

    @staticmethod
    async def _wait_for_answer(
        page: Any,
        before_count: int,
        timeout_s: int,
        *,
        expected_kind: str | None = None,
    ) -> dict[str, Any]:
        started_at = time.monotonic()
        deadline = started_at + timeout_s
        quiet = 0
        busy_statuses = ("pending", "streaming", "in_progress", "generating", "running")
        state: dict[str, Any] = await page.evaluate(RESPONSE_JS)
        while time.monotonic() < deadline:
            await page.wait_for_timeout(1500)
            state = await page.evaluate(RESPONSE_JS)
            writing = await page.locator(
                'button[data-test-id="stop-button"], button[data-testid="stop-button"], button[aria-label^="Stop" i]'
            ).count()
            media = state.get("media") or []
            has_media = bool(media)
            media_loading = bool(state.get("media_loading"))
            thinking_active = bool(state.get("thinking_active"))
            turn_busy = str(state.get("turn_status") or "").strip().lower() in busy_statuses
            spinner = (
                0
                if (has_media and not media_loading)
                else await page.locator(
                    "model-response mat-progress-spinner, model-response mat-spinner, model-response mat-progress-bar, "
                    '[data-test-id="model-response"] mat-progress-spinner, [data-test-id="model-response"] mat-spinner, '
                    '[data-test-id="model-response"] mat-progress-bar, [data-test-id="model-response"] [role="progressbar"], '
                    '[data-test-id="model-response"] [aria-busy="true"], '
                    '[data-testid="thinking-dots-animation"], [data-testid="chat-turn-thinking"]'
                ).count()
            )
            count = int(state.get("count", 0))
            if (
                expected_kind in ("image", "video", "music")
                and timeout_s >= 60
                and count <= before_count
                and writing == 0
                and spinner == 0
                and not thinking_active
                and (time.monotonic() - started_at) >= 45.0
            ):
                state["done"] = False
                state["no_response_started"] = True
                return state
            ready = (
                count > before_count
                and writing == 0
                and spinner == 0
                and not turn_busy
                and not thinking_active
                and not media_loading
            )
            if not ready:
                quiet = 0
                continue

            if expected_kind == "video":
                has_video = any(m.get("kind") == "video" for m in media)
                if has_video:
                    quiet += 1
                    if quiet >= 2:
                        break
                    continue
                low = (state.get("text") or "").lower()
                if any(
                    k in low
                    for k in (
                        "limit",
                        "quota",
                        "reached",
                        "can't",
                        "cannot",
                        "unable",
                        "sorry",
                        "policy",
                        "not available",
                        "try again later",
                        "high traffic",
                        "full capacity",
                        "lot of requests",
                        "encountering an error",
                        "encountered an error",
                        "something went wrong",
                        "try something else",
                        "could you try again",
                        "having a hard time",
                        "help you with something else",
                    )
                ):
                    quiet += 1
                    if quiet >= 2:
                        break
                elif (not low.strip()) or any(
                    k in low
                    for k in (
                        "generating",
                        "creating",
                        "working",
                        "moment",
                        "check back",
                        "few minutes",
                        "video",
                    )
                ):
                    quiet = 0
                else:
                    quiet += 1
                    if quiet >= 12:
                        break
            elif expected_kind == "image":
                has_image = any(m.get("kind") == "image" for m in media)
                if has_image:
                    quiet += 1
                    if quiet >= 2:
                        break
                    continue
                low = (state.get("text") or "").lower()
                if state.get("has_actions") or any(
                    k in low
                    for k in (
                        "limit",
                        "quota",
                        "reached",
                        "can't",
                        "cannot",
                        "unable",
                        "sorry",
                        "policy",
                        "not available",
                        "try again later",
                        "high traffic",
                        "full capacity",
                        "lot of requests",
                        "encountering an error",
                        "encountered an error",
                        "something went wrong",
                        "try something else",
                        "could you try again",
                        "having a hard time",
                        "help you with something else",
                    )
                ):
                    quiet += 1
                    if quiet >= 2:
                        break
                elif (not low.strip()) or any(
                    k in low
                    for k in ("generating", "creating", "working", "moment")
                ):
                    quiet = 0
                else:
                    quiet += 1
                    if quiet >= 8:
                        break
            else:
                quiet += 1
                if quiet >= 2:
                    break
        state["done"] = quiet >= 2
        return state

    async def _download_media(
        self, context: Any, media: list[dict[str, Any]], stem: str, *, page: Any = None
    ) -> list[Path]:
        saved: list[Path] = []
        for idx, item in enumerate(media):
            src = item.get("src") or ""
            if not src:
                continue
            try:
                if src.startswith("data:"):
                    hdr, b64 = src.split(",", 1)
                    mime = hdr.split(";")[0].replace("data:", "")
                    raw = base64.b64decode(b64)
                elif src.startswith("blob:"):
                    mime, raw = await read_blob_via_page(page, src)
                else:
                    try:
                        resp = await context.request.get(src)
                        if not resp.ok:
                            raise RuntimeError(f"HTTP {resp.status}")
                        mime = (resp.headers.get("content-type") or "").split(";")[0].strip()
                        raw = await resp.body()
                        if not raw or mime.lower().startswith("text/html"):
                            raise RuntimeError(f"Unexpected media response mime={mime!r} bytes={len(raw)}")
                    except Exception:
                        if page is None:
                            raise
                        mime, raw = await read_blob_via_page(page, src)
            except Exception as exc:
                raise ProviderError(
                    f"Failed to download Gemini Web media #{idx} ({src[:80]}): {exc}",
                    error_class=ErrorClass.POST_SUBMIT,
                ) from exc

            guessed = (
                mimetypes.guess_extension(mime)
                if mime and mime != "application/octet-stream"
                else None
            )
            fallback = (
                ".mp4"
                if item.get("kind") == "video"
                else ".mp3"
                if item.get("kind") == "audio"
                else ".png"
            )
            ext = {".jpe": ".jpg", None: fallback}.get(guessed, guessed)
            dest = self.work_dir / f"{stem}_{idx}{ext}"
            dest.write_bytes(raw)
            saved.append(dest)
        return saved

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        if prev_ref and prev_ref.url and GEMINI_PERMALINK_RE.match(prev_ref.url):
            prof = self._profile_for_account(step.account)
            expected_kind = (
                "video"
                if step.step_type.startswith("video.")
                else "audio"
                if step.step_type.startswith("audio.")
                else "image"
                if step.step_type.startswith("image.")
                else None
            )
            saved = asyncio.run(
                self._reconcile_url(
                    prof,
                    prev_ref.url,
                    f"{step.step_id}_{step.name}",
                    expected_kind=expected_kind,
                )
            )
            if saved:
                return RemoteRef(
                    backend=self.name,
                    ref_id=step.step_id,
                    url=prev_ref.url,
                    metadata={"saved_paths": [str(s) for s in saved]},
                )
        return None

    async def _reconcile_url(
        self,
        profile_path: Path,
        chat_url: str,
        stem: str,
        *,
        expected_kind: str | None = None,
    ) -> list[Path]:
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
                    await page.wait_for_timeout(3000)
                    state = await self._wait_for_answer(
                        page,
                        0,
                        180 if expected_kind == "video" else 90,
                        expected_kind=expected_kind,
                    )
                    if not state.get("done"):
                        return []
                    return await self._download_media(
                        context,
                        self._select_media(state.get("media") or [], expected_kind),
                        stem,
                        page=page,
                    )
                finally:
                    await self._graceful_cdp_close(browser)

    def poll(self, ref: RemoteRef) -> JobStatus:
        paths = [p for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if paths:
            return JobStatus(state="done", detail="saved", outputs=[{"path": p} for p in paths])
        return JobStatus(state="failed", detail="No Gemini Web output files found")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        paths = [Path(p) for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if not paths:
            raise ProviderError("Gemini Web output missing", error_class=ErrorClass.POST_SUBMIT)
        return paths
