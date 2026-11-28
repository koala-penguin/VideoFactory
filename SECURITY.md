# Security Policy

## Reporting a Vulnerability

If you discover a security issue (such as credential leakage, path traversal, accidental paid-endpoint routing, or unsafe local server exposure in `vf studio`), please **do not open a public issue with exploit details**.

Instead, report it privately via GitHub's **"Report a vulnerability"** advisory feature on the repository Security tab.

## Security Design Principles

- **Local-only Studio Binding**: `vf studio` binds strictly to `127.0.0.1` and protects state-changing routes with a per-run `X-VF-Token`.
- **ChatGPT Guardrail (`ChatGPTGuard`)**: Enforces personal `https://chatgpt.com/` CHAT mode only, blocking Work/Enterprise workspaces, `/codex`, `/wham`, and paid OpenAI API SDK calls with a persistent circuit breaker.
- **Credit & State Integrity**: Metered requests record `SUBMIT_INTENT` before submission and transition ambiguous failures (`charged="maybe"`) to `UNKNOWN_SUBMIT` for reconciliation rather than blind retry.
- **Never Commit Runtime Artifacts**: Keep `/profiles/`, `/state.sqlite*`, `/.env`, `/projects/`, `/outputs/`, and `/assets/` strictly local and out of git history.
