# vf-example-plugin

A minimal [VideoFactory](../../../README.md) provider plugin. It adds the `solid_card` backend
with one model, `solid_card:flat`, which renders a flat-colour PNG card on your own machine:
no account, no network and no credits. Copy this folder to start your own plugin.

```bash
# inside the VideoFactory project venv (never the system Python)
pip install -e examples/plugins/vf-example-plugin
vf plugins          # solid_card  loaded  solid_card:flat
```

Use it in a manifest:

```yaml
steps:
  - name: card
    type: image.generate
    model: solid_card:flat
    params: {color: "#1B2A4A", width: 1280, height: 720}
```

See [docs/PLUGINS.md](../../../docs/PLUGINS.md) for the full guide.
