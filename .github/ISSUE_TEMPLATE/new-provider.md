---
name: New Free / Web-Quota Provider Request
about: Propose or volunteer to add a new free, web-quota, or local video/image generation provider
title: "[Provider] Add support for <Platform Name>"
labels: enhancement, help wanted
---

## Platform Overview
- **Provider Name & Website**: e.g. Kling AI / Hailuo / Pika / Runway / Luma / Wan Web
- **Supported Capabilities**: (`image.generate`, `character.profile`, `video.generate`, `video.hero`, `audio.music`, etc.)
- **Native Audio Support**: Yes / No (dialogue, lip-sync, SFX?)
- **Quota / Access Tier**: Free daily credits / Web subscription quota / Open-weight ComfyUI workflow

## Integration Details
- **Reference Inputs Supported**: Single keyframe (`inputs.image`) / Multi-reference (`inputs.refs`) / Text-only
- **Max Clip Duration & Resolution**: e.g. 5s–10s, 1080p
- **Session / Auth Mechanism**: Isolated Playwright CDP / Dedicated isolated CLI venv / Local HTTP API
- **Credit-Safety Notes**: How should post-submit timeouts classify `charged="maybe"` and reconcile via `RemoteRef`?

## Contributor Checklist
- [ ] I would like to open a PR for this provider (optional)
- [ ] Confirmed zero telemetry & Terms-compliant user-session usage
