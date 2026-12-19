# Provider Plugins

A provider plugin is a separately installed Python package that adds a new backend to
VideoFactory: a free API, an open-weight model server, or anything else that can take a step
and return media files. Plugins are found through the `videofactory.providers` entry-point
group, so nothing in VideoFactory itself has to change.

A complete, runnable example lives in
[`examples/plugins/vf-example-plugin/`](../examples/plugins/vf-example-plugin/). It renders
flat-colour PNG cards locally and is covered by `tests/test_example_plugin.py`.

The quickest start is `vf plugins new my_api`, which writes `vf-my-api-plugin/` with a
`pyproject.toml` entry point, a provider skeleton that fails safely (`PRE_SUBMIT`, no models
routed) until you fill it in, and offline tests that check VideoFactory will accept it.

## 1. Write the provider

A provider is any object with a `name` and five methods (the `Provider` protocol in
`videofactory.providers.base`):

| Method | Called | Returns |
| --- | --- | --- |
| `preflight()` | by `vf doctor` and before runs | `AccountStatus(backend, ready, detail)` |
| `submit(step)` | once per step, after the cache misses | `RemoteRef` naming the job |
| `reconcile(step, prev_ref)` | after a crash, before submitting again | the existing `RemoteRef`, or `None` |
| `poll(ref)` | until the job ends | `JobStatus(state="running" / "done" / "failed")` |
| `download(ref, dest_dir)` | once the job is done | list of files written under `dest_dir` |

`step` is a `StepSpec` with `step_id`, `step_type`, `model_id`, `prompt`, `inputs`, `params`
and `cost_class`. VideoFactory verifies every downloaded file (images with Pillow, video and
audio with `ffprobe`) and stores it in its SHA-256 asset cache, so a re-run is a cache hit.

Raise `ProviderError` for failures and classify them honestly, because the orchestrator uses
the class to decide whether credits may have been spent:

- `ErrorClass.PRE_SUBMIT` with `charged="no"`: rejected before any work started (bad params,
  missing key). Fallback to the next model is safe.
- `ErrorClass.QUOTA`, `POLICY`, `GUARDRAIL`: the service refused; say whether it charged.
- `ErrorClass.POST_SUBMIT` with `charged="maybe"`: the job may have run and been billed.

## 2. Export a factory

The entry point names a callable that VideoFactory calls with a `ProviderContext`:

```python
def create_provider(ctx):          # ctx.workspace_root, ctx.account, ctx.work_dir, ctx.profiles_dir
    return MyProvider(ctx)
```

`ctx.work_dir` is `<workspace>/outputs/<backend>` for scratch files. The returned provider's
`name` must equal the entry-point name.

## 3. Declare your models (optional)

Give the factory a `vf_models` attribute with `models.yaml`-style entries and VideoFactory
routes steps to them:

```python
create_provider.vf_models = {
    "my_backend:fast": {
        "task_types": ["video.generate"],          # required, non-empty
        "cost_tier": "TIER_1_WEB_FREE_QUOTA",      # TIER_0_LOCAL_FREE / TIER_1_WEB_FREE_QUOTA / TIER_2_SUBSCRIPTION_CREDITS
        "cost_class": "free",                      # required: free or metered
        "cli_model": "my-fast",                    # optional short alias
        "max_duration_s": 10,                      # optional
    },
}
```

Rules: ids must start with `<backend>:`, unknown keys are rejected (so typos fail loudly), and a
plugin whose model id or alias would take over an existing one is skipped as a whole. Plugin
models come after the built-in ones in automatic routing, so pick them with `model:` or
`backend:` in a manifest step, or by having only your backend available.

## 4. Register the entry point

```toml
[project.entry-points."videofactory.providers"]
my_backend = "my_package:create_provider"
```

The name (2-40 lowercase letters, digits or `_`) is the backend name. It can't be a built-in
backend (`comfyui`, `flow`, `chatgpt_web`, `gemini_web`, `notebooklm`, `local`).

## 5. Install and check

Install into the same project venv as VideoFactory, never the system Python:

```bash
pip install -e examples/plugins/vf-example-plugin
vf plugins
```

`vf plugins` lists each loaded plugin with its models, and every skipped one with the reason
(import error, bad name, bad `vf_models`, clashing model). A broken plugin never stops the
built-in backends from working.

## Safety

- Plugins are ordinary Python code that runs with your permissions. Install only ones you trust.
- Set `VF_DISABLE_PLUGINS=1` to turn discovery off completely.
- Prefer official APIs. Keep credentials out of manifests and out of git: read them from the
  environment or from files under `ctx.profiles_dir`, which is git-ignored.
