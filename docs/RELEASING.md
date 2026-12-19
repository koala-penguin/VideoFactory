# Releasing VideoFactory to PyPI

The `Publish` workflow (`.github/workflows/publish.yml`) builds the sdist and wheel, checks them
with `twine check`, installs the wheel into a clean venv and runs `vf demo --plan-only`, then
uploads with PyPI trusted publishing. It only runs when a maintainer starts it by hand; pushes,
tags and pull requests never publish.

## One-time setup (maintainer)

1. On [TestPyPI](https://test.pypi.org/manage/account/publishing/) and
   [PyPI](https://pypi.org/manage/account/publishing/), add a *pending trusted publisher*:
   project `videofactory`, owner `koala-penguin`, repository `VideoFactory`, workflow
   `publish.yml`, environment `testpypi` (TestPyPI) or `pypi` (PyPI).
2. In the GitHub repository settings, create the environments `testpypi` and `pypi`. Adding
   yourself as a required reviewer on `pypi` gives every real release a final approval step.

No API token is needed or stored.

## Each release

1. Bump `version` in `pyproject.toml` and `__version__` in `src/videofactory/__init__.py`, and
   move the `[Unreleased]` notes in `CHANGELOG.md` under the new version.
2. Merge to `main` with CI green.
3. Actions > **Publish** > Run workflow with target `testpypi`, then try it:
   `pipx install --index-url https://test.pypi.org/simple/ --pip-args="--extra-index-url https://pypi.org/simple/" videofactory`
   and `vf demo`.
4. Run the workflow again with target `pypi`. Afterwards `pipx install videofactory` works.

A version number can be uploaded only once per index, so bump it before re-publishing.
