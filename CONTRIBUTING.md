# Contributing to VideoFactory

Thank you for helping make multi-backend AI video creation open, frugal, and reliable! This guide covers setting up a development environment, adding a new free/web-quota provider, and the safety rules every PR must respect.

## 1. Development Setup

```bash
git clone https://github.com/koala-penguin/VideoFactory.git
cd VideoFactory
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
cp .env.example .env               # Windows PowerShell: Copy-Item .env.example .env
pytest -v
```

Unit tests **must pass offline** without live ComfyUI, Chrome logins, or proprietary CLIs (optional live contract tests automatically `pytest.skip(...)` when external CLIs or local ComfyUI are absent).

## 2. Adding a New Free or Web-Quota Video / Image Provider

Let's walk through adding a hypothetical `kling_web` video/image provider.

### Step 1: Implement the `Provider` Protocol

Create `src/videofactory/providers/kling_web.py` matching the `Provider` protocol in [`src/videofactory/providers/base.py`](src/videofactory/providers/base.py):

```python
from pathlib import Path
from videofactory.providers.base import AccountStatus, JobStatus, RemoteRef, StepSpec


class KlingWebProvider:
    name = "kling_web"

    def preflight(self) -> AccountStatus:
        """Check Chrome/CLI availability and signed-in session readiness."""
        ...

    def submit(self, step: StepSpec) -> RemoteRef:
        """Validate inputs, enforce guardrails, submit job, return RemoteRef."""
        ...

    def reconcile(self, step: StepSpec, prev_ref: RemoteRef | None) -> RemoteRef | None:
        """Recover/resume an in-flight job on crash without double-submitting."""
        ...

    def poll(self, ref: RemoteRef) -> JobStatus:
        """Check job status: return JobStatus(state='running' | 'done' | 'failed', ...)."""
        ...

    def download(self, ref: RemoteRef, dest_dir: Path) -> list[Path]:
        """Download completed outputs into dest_dir and return local file paths."""
        ...
```

Implementation guidelines:
- Isolate any browser profile under `profiles/` via `profile_dir(...)` and `ProfileLock`.
- Keep heavy provider-specific dependencies optional or in an isolated helper venv rather than bloating core `pyproject.toml` dependencies.
- Never use `edge-tts` for speech; prefer native video audio generation or let local neural TTS models handle explicit standalone voice tracks.

### Step 2: Register Models & Fallback Chains

Add the new backend and models in [`src/videofactory/config/models.yaml`](src/videofactory/config/models.yaml):
- Define `backend`, `task_types` (`image.generate`, `video.generate`, `video.hero`, etc.), `cost_tier` (`TIER_1_WEB_FREE_QUOTA` / `TIER_2_SUBSCRIPTION_CREDITS` / `TIER_0_LOCAL_FREE`), `cost_class` (`free` or `metered`), `max_duration_s`, and `max_refs`.
- Add the model ID to the appropriate chains under `cloud_first_routing` (and optionally `local_first_routing`).

### Step 3: Wire Provider Instantiation & Tests

- Register instantiation in [`src/videofactory/orchestrator.py`](src/videofactory/orchestrator.py) (`_build_providers`) and login support in [`src/videofactory/cli.py`](src/videofactory/cli.py) if browser login is needed.
- Add offline unit tests in `tests/` covering:
  - `preflight()` ready vs not-logged-in states
  - `submit()` / `poll()` / `download()` happy path with mocked Playwright/HTTP
  - Quota exhaustion (`ErrorClass.QUOTA`, `charged="no"`) triggering automatic fallback to the next backend
  - Timeout / post-submit failure (`charged="maybe"`) transitions into `UNKNOWN_SUBMIT` rather than unsafe retry
  - `reconcile()` recovery without re-submitting

## 3. Non-Negotiable Engineering Guardrails

### Credit & Quota Safety (`charged="no"` vs `"maybe"`)

- Set **`charged="no"`** ONLY when a failure provably occurred before the remote backend accepted work (validation error, expired cookies before submit, pre-submit quota block).
- Set **`charged="maybe"`** on any network/timeout/ambiguous error *after* sending the submit action. The orchestrator records `UNKNOWN_SUBMIT` and runs `reconcile()` on retry so users are never double-charged.
- Respect `daily_budgets` and `circuit_breakers`; never swallow `GuardrailViolation` or weaken `ChatGPTGuard`.

### Zero Telemetry & Strict PII Exclusion

- Do not add analytics, crash reporting, update-check pings, or phone-home HTTP calls.
- Never commit secrets, API keys, cookies, `.sqlite` databases, absolute personal workstation paths (such as `%USERPROFILE%\...`, `/home/<user>/...`), personal emails/usernames, or private project assets.
- Use synthetic image/audio buffers (`PIL.Image.new(...)`, generated WAV/FFmpeg testsrc) in tests.

### Respect Platform Terms

Automate only workflows permitted on the user's own authenticated session. Do not add multi-account rotation, CAPTCHA bypasses, or quota-evasion features.

## 4. Pull Request Checklist

- [ ] `pytest -v` passes completely offline (and cleanly skips missing external CLIs/GPUs)
- [ ] All failures classify `ErrorClass` and `charged` accurately (`"maybe"` when uncertain)
- [ ] Zero telemetry, hardcoded user paths, credentials, or binary test assets added
- [ ] `src/videofactory/config/models.yaml` and `README.md` routing table updated when adding providers
