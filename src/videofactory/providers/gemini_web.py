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
    profile_dir,
    read_blob_via_page,
    resolve_browser_executable,
)
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec

GEMINI_URL = "https://gemini.google.com/app?hl=en"
GEMINI_PERMALINK_RE = re.compile(r"^https://gemini\.google\.com/(?:u/\d+/)?(?:app|share|gem/[^/]+)/[\w-]+")
GEMINI_DIRECT_TOOLS = {"image": "Create image", "video": "Create video"}
GEMINI_MORE_TOOLS = {"music": "Create music"}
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


RESPONSE_JS = """() => {
    let responses = [...document.querySelectorAll('model-response')];
    if (!responses.length) {
        responses = [...document.querySelectorAll('[data-message-author-role="model"]')];
    }
    const last = responses.length ? responses[responses.length - 1] : null;
    const text = last ? (last.innerText || '') : '';
    const media = last ? [
        ...[...last.querySelectorAll('img')]
            .filter(el => {
                const src = el.currentSrc || el.src || '';
                if (!src || src.startsWith('data:image/svg')) return false;
                const w = el.naturalWidth || el.width || 0;
                const h = el.naturalHeight || el.height || 0;
                if (src.startsWith('blob:') && (w === 0 || w >= 64)) return true;
                return w >= 128 && h >= 128;
            })
            .map(el => ({ kind: 'image', src: el.currentSrc || el.src || '' })),
        ...[...last.querySelectorAll('video')].map(el => ({
            kind: 'video',
            src: el.currentSrc || el.src || (el.querySelector('source')?.src || ''),
        })),
        ...[...last.querySelectorAll('audio')].map(el => ({
            kind: 'audio',
            src: el.currentSrc || el.src || (el.querySelector('source')?.src || ''),
        })),
    ].filter(m => m.src && !m.src.startsWith('data:image/svg')) : [];
    return { count: responses.length, text, media };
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
        self, profile_path: Path, start_url: str = GEMINI_URL
    ) -> Iterator[int]:
        """Launch isolated browser on an ephemeral CDP port and flush/teardown cleanly."""
        exe, _kind = resolve_browser_executable("chrome")
        if not exe:
            raise ProviderError("No Chrome/Edge/Chromium executable found.", error_class=ErrorClass.PRE_SUBMIT)
        port = _alloc_free_port()
        profile_path.mkdir(parents=True, exist_ok=True)
        args = [
            exe,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_path}",
            "--no-first-run",
            "--no-default-browser-check",
            "--lang=en-US",
            "--accept-lang=en-US,en",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            start_url,
        ]
        proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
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
            self.profile_path, GEMINI_URL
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
        timeout_s = int(step.params.get("timeout_seconds", 300))
        prof = self._profile_for_account(step.account)

        with ProfileLock(prof), self._managed_cdp_browser(prof, GEMINI_URL) as port:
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
                    await page.goto(GEMINI_URL, wait_until="domcontentloaded")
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

                        if ref_files:
                            file_inp = page.locator('input[type="file"]').first
                            if not await file_inp.count() and await upload_tools_btn.count():
                                await upload_tools_btn.click()
                                await page.wait_for_timeout(800)
                            file_inp = page.locator('input[type="file"]').first
                            if await file_inp.count():
                                await file_inp.set_input_files(ref_files)
                                await page.keyboard.press("Escape")
                                await page.wait_for_timeout(3500)
                            else:
                                upload_item = page.locator(
                                    '[role="menuitem"], [role="menuitemcheckbox"], button'
                                ).filter(has_text=re.compile(r"upload\s+(?:files?|from\s+computer)", re.I)).first
                                if not await upload_item.count():
                                    raise ProviderError(
                                        "Gemini Web reference image requested but file upload input was not found.",
                                        error_class=ErrorClass.PRE_SUBMIT,
                                        charged="no",
                                    )
                                async with page.expect_file_chooser(timeout=10000) as fc_info:
                                    await upload_item.click()
                                chooser = await fc_info.value
                                await chooser.set_files(ref_files)
                                await page.keyboard.press("Escape")
                                await page.wait_for_timeout(3500)

                        if tool_mode in GEMINI_DIRECT_TOOLS or tool_mode in GEMINI_MORE_TOOLS:
                            try:
                                if await upload_tools_btn.count():
                                    await upload_tools_btn.click()
                                    await page.wait_for_timeout(800)
                                    if tool_mode in GEMINI_MORE_TOOLS:
                                        more = page.locator('button[aria-label="More tools"]').first
                                        if await more.count():
                                            await more.dispatch_event("click")
                                            await page.wait_for_timeout(1000)
                                        await self._click_menu_item(page, GEMINI_MORE_TOOLS[tool_mode])
                                    else:
                                        await self._click_menu_item(page, GEMINI_DIRECT_TOOLS[tool_mode])
                            except Exception:
                                pass

                        await self._dismiss_overlays(page)

                        prefix = {
                            "image": "Create an image: ",
                            "video": "Generate a video: ",
                            "music": "Generate music: ",
                        }.get(tool_mode, "")
                        prompt_text = (
                            step.prompt
                            if prefix == "" or step.prompt.lower().startswith(("create ", "generate "))
                            else f"{prefix}{step.prompt}"
                        )

                        composer = page.locator('div[contenteditable="true"][role="textbox"], div.ql-editor').first
                        await composer.wait_for(state="visible", timeout=20000)
                        before_state = await page.evaluate(RESPONSE_JS)
                        before_count = int(before_state.get("count", 0))
                        await composer.click()
                        await composer.fill(prompt_text)
                        await page.wait_for_timeout(400)
                    except ProviderError:
                        raise
                    except Exception as exc:
                        raise ProviderError(
                            f"Gemini Web pre-submit UI step failed: {exc}",
                            error_class=ErrorClass.PRE_SUBMIT,
                            charged="no",
                        ) from exc
                    await page.keyboard.press("Enter")

                    state = await self._wait_for_answer(page, before_count, timeout_s)
                    if not state.get("done"):
                        raise ProviderError(
                            f"Gemini Web timed out after {timeout_s}s (chat={page.url})",
                            error_class=ErrorClass.POST_SUBMIT,
                            charged="maybe" if tool_mode == "video" else "no",
                            remote_ref=page.url,
                        )

                    expected_kind = (
                        "video"
                        if tool_mode == "video"
                        else "audio"
                        if tool_mode == "music"
                        else "image"
                        if tool_mode == "image"
                        else None
                    )
                    saved = await self._download_media(
                        context,
                        self._select_media(state.get("media") or [], expected_kind),
                        f"{step.step_id}_{step.name}",
                        page=page,
                    )
                    if not saved and tool_mode in ("image", "video", "music"):
                        raise ProviderError(
                            f"Gemini Web produced no media files for {tool_mode} (chat={page.url})",
                            error_class=ErrorClass.POST_SUBMIT,
                            charged="maybe" if tool_mode == "video" else "no",
                            remote_ref=page.url,
                        )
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
        item = page.get_by_role("menuitemcheckbox", name=name).or_(
            page.get_by_role("menuitem", name=name)
        )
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
    async def _wait_for_answer(page: Any, before_count: int, timeout_s: int) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        quiet = 0
        state: dict[str, Any] = await page.evaluate(RESPONSE_JS)
        while time.monotonic() < deadline:
            await page.wait_for_timeout(1500)
            state = await page.evaluate(RESPONSE_JS)
            writing = await page.locator('button[aria-label="Stop response"]').count()
            has_media = bool(state.get("media"))
            spinner = (
                0
                if has_media
                else await page.locator(
                    "model-response mat-progress-spinner, model-response mat-spinner"
                ).count()
            )
            if int(state.get("count", 0)) > before_count and writing == 0 and spinner == 0:
                quiet += 1
            else:
                quiet = 0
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

        with ProfileLock(profile_path), self._managed_cdp_browser(profile_path, chat_url) as port:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                try:
                    if not browser.contexts:
                        return []
                    context = browser.contexts[0]
                    page = context.pages[0] if context.pages else await context.new_page()
                    if page.url != chat_url:
                        await page.goto(chat_url, wait_until="domcontentloaded")
                    await page.wait_for_timeout(3000)
                    state = await self._wait_for_answer(page, 0, 90)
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
