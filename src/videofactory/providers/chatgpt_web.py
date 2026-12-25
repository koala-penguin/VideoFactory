"""ChatGPT Web (CHAT-only) image generation provider.

UI selectors adapted from MIT-licensed ChatGPT Web UI definitions
(github.com/miuuyy, src/chatgpt-ui/composer.ts & src/chatgpt-ui/turns.ts).
Strictly runs through ChatGPTGuard (CHAT tab only, service_workers='block',
context.route + route_web_socket + header/redirect kill-switch, and persistent circuit breaker).
"""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import time
from pathlib import Path
from typing import Any

from ..browser_guard import (
    ChatGPTGuard,
    GuardrailViolation,
    ProfileLock,
    load_pinned_account_id,
    minimize_window_via_cdp,
    profile_dir,
    read_blob_via_page,
    resolve_browser_executable,
    resolve_window_mode,
    save_pinned_account_id,
)
from ..state import StateStore
from .base import AccountStatus, ErrorClass, JobStatus, ProviderError, RemoteRef, StepSpec

# Verified selectors adapted from MIT composer.ts & turns.ts
CHATGPT_COMPOSER_SELECTOR = (
    'form[data-chatgpt-composer] [contenteditable="true"][role="textbox"], '
    'div.ProseMirror[contenteditable="true"][role="textbox"], '
    '[data-testid="prompt-textarea"], #prompt-textarea, '
    '[contenteditable="true"][data-lexical-editor="true"], '
    'form[data-chatgpt-composer] [data-composer-markdown][contenteditable="true"][role="textbox"]'
)
CHATGPT_SEND_BUTTON_SELECTOR = (
    'form[data-chatgpt-composer] button[aria-label="Send"], '
    'button[aria-label="Send"], '
    '[data-testid="send-button"], '
    'button[type="submit"]'
)
CHATGPT_STOP_BUTTON_SELECTOR = (
    '[data-testid="stop-button"], '
    'form[data-chatgpt-composer] button[aria-label*="Stop" i], '
    'button[aria-label="Stop streaming" i], '
    'button[aria-label="Stop generating" i]'
)
CHATGPT_USER_TURN_SELECTOR = (
    '[data-transcript-key^="user-message-"], '
    '[data-user-message-bubble="true"], '
    '[data-conversation-role="user"], '
    '[data-message-author-role="user"], '
    '[data-turn="user"]'
)
CHATGPT_ASSISTANT_TURN_SELECTOR = (
    '[data-chatgpt-assistant-response], '
    '[data-testid^="conversation-turn-"][data-turn="assistant"]:not([data-turn-key] *), '
    '[data-message-author-role="assistant"]'
)
CHATGPT_COMPLETION_ACTION_SELECTOR = (
    'button[aria-label="Copy"], button[aria-label="Read aloud"], '
    'button[data-testid="copy-turn-action-button"], [data-turn-key] .turn-action-controls button'
)
CHATGPT_FILE_INPUT_SELECTOR = 'input[type="file"]:not([disabled]):not([capture])'
CHATGPT_MULTI_FILE_INPUT_SELECTOR = 'input[type="file"][multiple]:not([disabled]):not([capture])'

CHATGPT_TURN_SNAPSHOT_JS = r"""(cfg) => {
  const userSel = cfg.user_selector;
  const asstSel = cfg.assistant_selector;
  const stopSel = cfg.stop_selector;
  const actionsSel = cfg.actions_selector;
  const excluded = new Set(cfg.exclude_srcs || []);
  const isVisible = (el) => {
    if (!el) return false;
    try {
      const st = window.getComputedStyle(el);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
    } catch (e) {}
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const turns = [...document.querySelectorAll(asstSel)];
  const talvtTurns = [...document.querySelectorAll('[data-talvt-turn-state]')].filter((el) => {
    if (el.matches(userSel)) return false;
    return Boolean(el.querySelector(
      '[data-chatgpt-assistant-response], [data-response-body], [data-testid="generated-image-gallery"], [data-web-image-tile]'
    ));
  });
  const last = turns.length ? turns[turns.length - 1] : null;
  let turnRoot = last ? (last.closest('[data-talvt-turn-state], [data-turn-key], article') || last) : null;
  if (talvtTurns.length) {
    const lastTalvt = talvtTurns[talvtTurns.length - 1];
    if (
      !turnRoot ||
      (turnRoot !== lastTalvt && !turnRoot.contains(lastTalvt) && !lastTalvt.contains(turnRoot) &&
        Boolean(turnRoot.compareDocumentPosition(lastTalvt) & Node.DOCUMENT_POSITION_FOLLOWING))
    ) {
      turnRoot = lastTalvt;
    }
  }
  const turnCount = Math.max(turns.length, talvtTurns.length);
  const stopCount = [...document.querySelectorAll(stopSel)].filter(isVisible).length;
  const turnComplete = Boolean(
    turnRoot && (
      turnRoot.getAttribute('data-talvt-turn-state') === 'complete' ||
      turnRoot.closest('[data-talvt-turn-state="complete"]')
    )
  );
  const hasActions = Boolean(
    turnComplete ||
    (turnRoot && [...turnRoot.querySelectorAll(actionsSel)].some(isVisible))
  );
  const userSrcs = [];
  const seenUser = new Set();
  for (const u of document.querySelectorAll(userSel)) {
    for (const img of u.querySelectorAll('img')) {
      const s = img.currentSrc || img.src || '';
      if (s && !seenUser.has(s)) {
        seenUser.add(s);
        userSrcs.push(s);
      }
    }
  }
  const images = [];
  const seenImg = new Set();
  let mediaLoading = false;
  if (turnRoot) {
    for (const img of turnRoot.querySelectorAll('img')) {
      if (img.closest(userSel)) continue;
      const src = img.currentSrc || img.src || '';
      if (!src || excluded.has(src) || seenUser.has(src) || src.startsWith('data:image/svg')) continue;
      if (/avatar|profile|favicon/i.test(src)) continue;
      const natW = img.naturalWidth || img.width || 0;
      const natH = img.naturalHeight || img.height || 0;
      const inGen = Boolean(img.closest(
        '[data-testid="generated-image-preview"], [data-testid="generated-image-gallery"], [data-web-image-tile]'
      ));
      const isGenHost = src.includes('oaiusercontent.com') || src.includes('/backend-api/estuary') || src.includes('/backend-api/files');
      const isCandidate = inGen
        || (natW >= 256 && natH >= 256)
        || (isGenHost && natW >= 128 && natH >= 128)
        || (src.startsWith('blob:') && (natW === 0 || natW >= 64));
      if (!isCandidate) continue;
      const loaded = Boolean(img.complete && img.naturalWidth > 0);
      if (!loaded) {
        mediaLoading = true;
        continue;
      }
      if (!seenImg.has(src)) {
        seenImg.add(src);
        images.push(src);
      }
    }
    const galleries = [...turnRoot.querySelectorAll('[data-testid="generated-image-gallery"], [data-web-image-tile]')]
      .filter((g) => !g.closest(userSel));
    if (galleries.length) {
      const hasLoadedGalleryImg = galleries.some((g) =>
        [...g.querySelectorAll('img')].some((i) => !i.closest(userSel) && i.complete && i.naturalWidth > 0)
      );
      if (!hasLoadedGalleryImg) mediaLoading = true;
    }
  }
  return {
    turn_count: turnCount,
    stop_count: stopCount,
    has_actions: hasActions,
    media_loading: mediaLoading,
    images,
    user_srcs: userSrcs,
  };
}"""


async def _find_upload_input(page: Any, *, multi: bool, timeout_s: float = 10.0) -> Any:
    """Select an enabled non-capture file input (skipping hidden camera inputs).

    ChatGPT Web keeps composer file inputs briefly ``disabled`` while React hydrates
    after the textarea becomes visible, so poll until an enabled input is present.
    """
    selectors = (
        (CHATGPT_MULTI_FILE_INPUT_SELECTOR,)
        if multi
        else (CHATGPT_MULTI_FILE_INPUT_SELECTOR, CHATGPT_FILE_INPUT_SELECTOR)
    )
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        for sel in selectors:
            loc = page.locator(sel).first
            if await loc.count():
                return loc
        if time.monotonic() >= deadline:
            break
        await page.wait_for_timeout(250)
    raise ProviderError(
        "ChatGPT reference image requested but an enabled file upload input was not found."
        if not multi
        else "ChatGPT multiple reference images requested but an enabled multiple-file upload input was not found.",
        error_class=ErrorClass.PRE_SUBMIT,
        charged="no",
    )


class ChatGPTWebProvider:
    """Automates https://chatgpt.com/ in strict CHAT-only mode for image generation."""

    name = "chatgpt_web"

    def __init__(
        self,
        *,
        profile_path: Path | None = None,
        profile_root: Path | None = None,
        account: str = "default",
        state_store: StateStore | None = None,
        work_dir: Path | None = None,
        audit_log_path: Path | None = None,
    ) -> None:
        self.profile_root = Path(profile_root) if profile_root else None
        self.profile_path = (
            Path(profile_path)
            if profile_path
            else profile_dir(self.profile_root or Path("profiles"), "chatgpt_web", account)
        )
        self.state_store = state_store
        self.work_dir = Path(work_dir) if work_dir else Path("outputs/chatgpt_web")
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log_path = audit_log_path or (self.work_dir / "chatgpt_network_audit.log")
        self.guard = ChatGPTGuard(state_store=self.state_store, audit_log_path=self.audit_log_path)

    def _profile_for_account(self, account: str) -> Path:
        if self.profile_root is not None:
            return profile_dir(self.profile_root, "chatgpt_web", account)
        return self.profile_path

    def preflight(self) -> AccountStatus:
        try:
            self.guard.check_circuit_breaker()
        except GuardrailViolation as exc:
            return AccountStatus(backend=self.name, ready=False, detail=str(exc))

        exe, kind = resolve_browser_executable("chrome")
        if not exe:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail="No Chrome/Edge/Chromium executable found for ChatGPT Web.",
            )
        has_cookies = (self.profile_path / "Default" / "Cookies").is_file() or (
            self.profile_path / "Default" / "Network" / "Cookies"
        ).is_file()
        if not has_cookies:
            return AccountStatus(
                backend=self.name,
                ready=False,
                detail=f"Not logged in yet ({kind} available). Run: vf login chatgpt",
            )
        return AccountStatus(
            backend=self.name,
            ready=True,
            detail=f"ChatGPT CHAT-only profile ready ({kind})",
        )

    def login_interactive(self, wait_seconds: int = 180) -> None:
        """Launch headed browser for manual ChatGPT sign-in on CHAT-only personal account."""
        self.guard.check_circuit_breaker()
        asyncio.run(self._login_async(wait_seconds))

    async def _login_async(self, wait_seconds: int) -> None:
        from playwright.async_api import async_playwright

        exe, _kind = resolve_browser_executable("chrome")
        if not exe:
            raise ProviderError("No Chrome/Edge/Chromium executable found.", error_class=ErrorClass.PRE_SUBMIT)

        login_guard = ChatGPTGuard(
            state_store=self.state_store,
            audit_log_path=self.audit_log_path,
            allow_sso=True,
        )
        with ProfileLock(self.profile_path):
            async with async_playwright() as p:
                opts = login_guard.launch_options("visible")
                context = await p.chromium.launch_persistent_context(
                    str(self.profile_path),
                    executable_path=exe,
                    **opts,
                )
                try:
                    await login_guard.attach_to_context(context)
                    for extra_pg in list(context.pages)[1:]:
                        await extra_pg.close()
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto("https://chatgpt.com/", wait_until="domcontentloaded")
                    print(
                        f"Sign in to your personal ChatGPT account in the opened window "
                        f"(waiting up to {wait_seconds}s for composer)..."
                    )
                    await page.locator(CHATGPT_COMPOSER_SELECTOR).first.wait_for(
                        state="visible", timeout=wait_seconds * 1000
                    )
                    if login_guard.observed_account_id is None:
                        await page.wait_for_timeout(1500)
                    login_guard.check_circuit_breaker()
                    login_guard.assert_chat_url(page.url)
                    await self._assert_personal_chat_dom(page, guard=login_guard)
                    if login_guard.observed_account_id:
                        save_pinned_account_id(self.profile_path, login_guard.observed_account_id)
                        print(f"ChatGPT login verified; pinned account ID {login_guard.observed_account_id}.")
                    else:
                        print("ChatGPT login verified.")
                finally:
                    await context.close()

    async def _assert_personal_chat_dom(self, page: Any, *, guard: ChatGPTGuard | None = None) -> None:
        """Fail closed and trip persistent breaker if Work/workspace UI appears."""
        active_guard = guard or self.guard
        bad = await page.evaluate(
            """() => {
                const txt = (document.body?.innerText || '').slice(0, 6000);
                const badges = [...document.querySelectorAll('[data-testid*="workspace"], [aria-label*="workspace" i]')]
                    .map(el => el.textContent || el.getAttribute('aria-label') || '');
                return { badges, hasWorkTab: /\\bChatGPT\\s+Work\\b/i.test(txt) };
            }"""
        )
        if bad.get("hasWorkTab"):
            reason = "Detected Work tab/mode on ChatGPT page — aborting."
            active_guard.trip_now(reason)
            raise GuardrailViolation(reason)
        for b in bad.get("badges") or []:
            if "work" in b.lower() or "enterprise" in b.lower() or "team" in b.lower():
                reason = f"Non-personal workspace indicator detected: {b!r}"
                active_guard.trip_now(reason)
                raise GuardrailViolation(reason)

    @staticmethod
    async def _collect_excluded_img_srcs(page: Any, *, user_only: bool = False) -> list[str]:
        selector = (
            ", ".join(f"{part.strip()} img" for part in CHATGPT_USER_TURN_SELECTOR.split(","))
            if user_only
            else "img"
        )
        return await page.evaluate(
            "(sel) => [...document.querySelectorAll(sel)].map(i => i.currentSrc || i.src || '').filter(Boolean)",
            selector,
        )

    @staticmethod
    async def _extract_generated_images(
        last_turn: Any, exclude_srcs: list[str] | None = None
    ) -> list[str]:
        return await last_turn.evaluate(
            """(el, cfg) => {
                const excluded = new Set(cfg.exclude_srcs || []);
                const userSel = cfg.user_selector;
                return [...el.querySelectorAll('img')]
                    .filter(img => {
                        if (img.closest(userSel)) return false;
                        const src = img.currentSrc || img.src || '';
                        if (!src || excluded.has(src) || src.startsWith('data:image/svg')) return false;
                        if (/avatar|profile|favicon/i.test(src)) return false;
                        const w = img.naturalWidth || img.width || 0;
                        const h = img.naturalHeight || img.height || 0;
                        const inGen = Boolean(img.closest(
                            '[data-testid="generated-image-preview"], [data-testid="generated-image-gallery"], [data-web-image-tile]'
                        ));
                        const isGenHost = src.includes('oaiusercontent.com') || src.includes('/backend-api/estuary') || src.includes('/backend-api/files');
                        return inGen
                            || (w >= 256 && h >= 256)
                            || (isGenHost && w >= 128 && h >= 128)
                            || (src.startsWith('blob:') && (w === 0 || w >= 64));
                    })
                    .map(img => img.currentSrc || img.src || '');
            }""",
            {"exclude_srcs": list(exclude_srcs or []), "user_selector": CHATGPT_USER_TURN_SELECTOR},
        )

    @staticmethod
    async def _snapshot_turn_state(
        page: Any, exclude_srcs: set[str] | list[str] | None = None
    ) -> dict[str, Any]:
        snap = await page.evaluate(
            CHATGPT_TURN_SNAPSHOT_JS,
            {
                "user_selector": CHATGPT_USER_TURN_SELECTOR,
                "assistant_selector": CHATGPT_ASSISTANT_TURN_SELECTOR,
                "stop_selector": CHATGPT_STOP_BUTTON_SELECTOR,
                "actions_selector": CHATGPT_COMPLETION_ACTION_SELECTOR,
                "exclude_srcs": list(exclude_srcs or []),
            },
        )
        return dict(snap or {})

    def submit(self, step: StepSpec) -> RemoteRef:
        return asyncio.run(self.submit_async(step))

    async def submit_async(self, step: StepSpec) -> RemoteRef:
        from playwright.async_api import async_playwright

        self.guard.check_circuit_breaker()
        exe, _kind = resolve_browser_executable("chrome")
        if not exe:
            raise ProviderError("No Chrome/Edge/Chromium executable found.", error_class=ErrorClass.PRE_SUBMIT)

        temporary = bool(step.params.get("temporary", False))
        target_url = "https://chatgpt.com/?temporary-chat=true" if temporary else "https://chatgpt.com/"
        timeout_s = int(step.params.get("timeout_seconds", 240))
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
        window_mode = resolve_window_mode(step.params.get("window_mode"))
        prof = self._profile_for_account(step.account)

        with ProfileLock(prof):
            async with async_playwright() as p:
                opts = self.guard.launch_options(window_mode)
                context = await p.chromium.launch_persistent_context(
                    str(prof),
                    executable_path=exe,
                    **opts,
                )
                try:
                    self.guard.allowed_account_id = load_pinned_account_id(prof)
                    await self.guard.attach_to_context(context)
                    for extra_pg in list(context.pages)[1:]:
                        await extra_pg.close()
                    page = context.pages[0] if context.pages else await context.new_page()
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    await page.goto(target_url, wait_until="domcontentloaded")
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    self.guard.check_circuit_breaker()
                    self.guard.assert_chat_url(page.url)

                    composer = page.locator(CHATGPT_COMPOSER_SELECTOR).first
                    await composer.wait_for(state="visible", timeout=30000)
                    await self._assert_personal_chat_dom(page)
                    self.guard.check_circuit_breaker()

                    excluded_srcs: set[str] = set(await self._collect_excluded_img_srcs(page))
                    if ref_files:
                        file_input = await _find_upload_input(page, multi=len(ref_files) > 1)
                        await file_input.set_input_files(ref_files)
                        await page.wait_for_timeout(2000)
                        excluded_srcs.update(await self._collect_excluded_img_srcs(page))

                    before_snap = await self._snapshot_turn_state(page, excluded_srcs)
                    before_turns = int(before_snap.get("turn_count") or 0)
                    await composer.click()
                    await composer.fill(step.prompt)
                    await page.wait_for_timeout(300)
                    self.guard.check_circuit_breaker()

                    send_btn = page.locator(CHATGPT_SEND_BUTTON_SELECTOR).first
                    if await send_btn.count() and await send_btn.is_enabled():
                        await send_btn.click()
                    else:
                        await page.keyboard.press("Enter")
                    if window_mode == "minimized":
                        await minimize_window_via_cdp(context, page)
                    submit_ts = time.monotonic()
                    await page.wait_for_timeout(2500)
                    excluded_srcs.update(await self._collect_excluded_img_srcs(page, user_only=True))

                    deadline = time.monotonic() + timeout_s
                    saved_paths: list[str] = []
                    timed_out = True
                    media_loading_polls = 0
                    while time.monotonic() < deadline:
                        if self.guard.abort_event is not None and self.guard.abort_event.is_set():
                            self.guard.check_circuit_breaker()
                        await page.wait_for_timeout(2000)
                        self.guard.check_circuit_breaker()
                        self.guard.assert_chat_url(page.url)
                        snap = await self._snapshot_turn_state(page, excluded_srcs)
                        excluded_srcs.update(snap.get("user_srcs") or [])
                        stop_count = int(snap.get("stop_count") or 0)
                        turn_count = int(snap.get("turn_count") or 0)
                        if turn_count > before_turns and stop_count == 0:
                            has_actions = bool(snap.get("has_actions"))
                            media_loading = bool(snap.get("media_loading"))
                            if ref_files and not has_actions and (time.monotonic() - submit_ts) < 12.0:
                                continue
                            if media_loading and media_loading_polls < 20:
                                media_loading_polls += 1
                                continue
                            imgs = list(snap.get("images") or [])
                            if not imgs and has_actions:
                                await page.wait_for_timeout(2000)
                                snap = await self._snapshot_turn_state(page, excluded_srcs)
                                excluded_srcs.update(snap.get("user_srcs") or [])
                                if bool(snap.get("media_loading")) and media_loading_polls < 20:
                                    media_loading_polls += 1
                                    continue
                                imgs = list(snap.get("images") or [])
                            if imgs:
                                for idx, src in enumerate(imgs):
                                    out_file = await self._save_img_from_context(
                                        context,
                                        src,
                                        f"{step.step_id}_{step.name}_{idx}",
                                        page=page,
                                    )
                                    saved_paths.append(str(out_file))
                                timed_out = False
                                break
                            if has_actions and not bool(snap.get("media_loading")) and (time.monotonic() - submit_ts) >= 12.0:
                                timed_out = False
                                break

                    if timed_out:
                        raise ProviderError(
                            f"ChatGPT Web timed out after {timeout_s}s (url={page.url})",
                            error_class=ErrorClass.POST_SUBMIT,
                            charged="no",
                            remote_ref=page.url,
                        )
                    if not saved_paths:
                        raise ProviderError(
                            f"ChatGPT Web finished without downloadable images (url={page.url})",
                            error_class=ErrorClass.POST_SUBMIT,
                            charged="no",
                            remote_ref=page.url,
                        )
                    return RemoteRef(
                        backend=self.name,
                        ref_id=step.step_id,
                        url=page.url,
                        metadata={"saved_paths": saved_paths},
                    )
                finally:
                    await context.close()

    async def _save_img_from_context(
        self, context: Any, src: str, stem: str, *, page: Any = None
    ) -> Path:
        if src.startswith("data:"):
            header, b64 = src.split(",", 1)
            mime = header.split(";")[0].replace("data:", "")
            raw = base64.b64decode(b64)
        elif src.startswith("blob:"):
            mime, raw = await read_blob_via_page(page, src)
        else:
            resp = await context.request.get(src)
            if not resp.ok:
                raise ProviderError(
                    f"Failed to download ChatGPT image ({resp.status}) from {src[:80]}",
                    error_class=ErrorClass.POST_SUBMIT,
                )
            mime = (resp.headers.get("content-type") or "image/png").split(";")[0].strip()
            raw = await resp.body()
        ext = mimetypes.guess_extension(mime) if mime and mime != "application/octet-stream" else ".png"
        ext = {".jpe": ".jpg", None: ".png"}.get(ext, ext)
        dest = self.work_dir / f"{stem}{ext}"
        dest.write_bytes(raw)
        return dest

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        if prev_ref and prev_ref.metadata.get("saved_paths"):
            existing = [p for p in prev_ref.metadata["saved_paths"] if Path(p).is_file()]
            if existing:
                return prev_ref
        return None

    def poll(self, ref: RemoteRef) -> JobStatus:
        paths = [p for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if paths:
            return JobStatus(state="done", detail="saved", outputs=[{"path": p} for p in paths])
        return JobStatus(state="failed", detail="No saved ChatGPT image files found")

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        paths = [Path(p) for p in ref.metadata.get("saved_paths", []) if Path(p).is_file()]
        if not paths:
            raise ProviderError("ChatGPT image output missing", error_class=ErrorClass.POST_SUBMIT)
        return paths
