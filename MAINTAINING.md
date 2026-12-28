# Maintaining rpi-ws281x-ledfx

This is a fork of [rpi-ws281x/rpi-ws281x-python](https://github.com/rpi-ws281x/rpi-ws281x-python)
with a ctypes build, wheels and CI on top. It wraps
[rpi_ws281x](https://github.com/jgarff/rpi_ws281x), vendored as the git
submodule `ext/rpi_ws281x` and never patched.

## What keeps it current

| What | How | Who acts |
| --- | --- | --- |
| GitHub Actions, uv.lock, Python deps, the tools in mise.toml | Renovate, from the org preset `github>LedFx/renovate-config`. Non-majors automerge on green CI after 14 days; majors wait 30 days and need a person. | Renovate; majors reviewed by a maintainer |
| release-ci (wheel plan, publication) | Renovate offers each release at once, never automerged. All pins in `build.yml` name the same commit, v0.5.0 or newer: older ones refuse `py3-none` platform wheels. | Maintainer reviews |
| C library | Renovate's git-submodules manager on `ext/rpi_ws281x`, which follows `master` by commit. Never automerged (see below). | Maintainer reviews |
| Upstream fork | Renovate bumps the marker below when `rpi-ws281x/rpi-ws281x-python` moves. The PR is the prompt to review upstream. Never automerged. | Maintainer reviews |
| New Python releases | Nothing to rebuild: the `py3-none` wheels already install on new versions. Add the version to `[tool.cibuildwheel] build` so CI tests the same wheel on it. | Maintainer |
| Shared checks | Renovate bumps the commit of [LedFx/.github](https://github.com/LedFx/.github) in `hk.pkl` and `autofix.yml`. Never automerged: what is there runs in every LedFx repository. | Maintainer reviews |
| Lint and workflow security | hk (ruff, actionlint, zizmor, ...) on every PR and weekly; autofix.ci pushes what it can fix. | CI, autofix.ci |
| Releases | release-please keeps a release PR open. | Maintainer merges it |

In a bump of the C library, check `src/shim/rpiws.c` against the new code. It
includes `ws2811.c` and relies on the way its error paths leave things, on
`struct ws2811_device` and on `ws2811_cleanup`. It also repeats two pieces of
it: `mode_of` has the pins of `set_driver_mode`, and `release` the steps of
`ws2811_fini`. Check also that the list of C files in `setup.py` and the notices
in `LICENSES/` still match.

## How it is built

There are three layers. `src/shim/rpiws.c` is a small C shim over the C
library, built into `libws281x.so` without `Python.h`. `_rpi_ws281x` loads it
with ctypes, which releases the GIL during each call, and keeps the names of
upstream's low-level functions. `rpi_ws281x` is upstream's `PixelStrip` on top
of those. Since nothing is compiled against Python, one `py3-none` wheel for
each platform (aarch64 and armv7l, glibc) serves every Python. ARMv6 builds
from the sdist, which needs only setuptools and a C compiler.

CI builds the armv7l wheel on GitHub's arm64 runners. Most of them execute
32-bit Arm code themselves. On the others the job sets up QEMU and takes a few
times as long. The ARMv6 build always runs under QEMU.

## What CI runs

Pull requests, tags, the weekly schedule and manual runs run everything: lint,
every wheel, the sdist and the ARMv6 build. The exception is a release PR that
changes only the version and changelog: it builds nothing, on the PR, in the
merge queue or on `main`, and neither does a change to the changelog alone. The
release's tag builds everything.

With a merge queue on `main`, a PR still runs as above. The queue runs less:
lint and the sdist job, which compiles from source and tests on x86_64. It
builds no wheels, as all of them are ARM. The push to `main` of a commit the
queue tested runs the wheels, the sdist and the ARMv6 build (for a release,
nothing). So a failure there shows on `main`, after the merge.

## Syncing upstream

Last reviewed upstream commit (Renovate updates this line):

upstream: https://github.com/rpi-ws281x/rpi-ws281x-python master@50cc48bbb5d6ab2d205e58606892514a29571f5e

When Renovate opens a PR bumping it:

```sh
git remote add upstream https://github.com/rpi-ws281x/rpi-ws281x-python  # once
git fetch upstream
git log --oneline <old-sha>..upstream/master
```

The layout and the build here differ from upstream, so port fixes by hand. Skip
upstream CI and release changes; ours are different. Add a test for each port.
Merge the marker bump in the same PR as the ports, or on its own if nothing
applies.

## Releasing

PR titles must be [Conventional Commits](https://www.conventionalcommits.org/)
(the `Conventional PR title` check): PRs are squash-merged with the title as
the commit message, and release-please builds the version and changelog from
those. `feat` bumps the minor version, `fix`/`perf` the patch version, `!`
marks a breaking change. A C library bump that needs a release takes a
`fix(deps):` title.

1. release-please keeps a `chore(main): release X.Y.Z` PR open with the version
   bump (pyproject.toml, uv.lock) and CHANGELOG.md. Edit its notes in the PR if
   needed.
2. Merge it. With the
   [merge queue](https://github.com/LedFx/.github/blob/main/docs/merge-queue.md),
   add it when the queue is empty: what is queued ahead of it would be in the
   release but not in its notes. release-please tags `vX.Y.Z` and creates a
   draft GitHub release.
3. The tag runs CI (`build.yml`): it builds and tests the wheels and the sdist,
   publishes to PyPI through trusted publishing (with attestations) from the
   `pypi` environment, then attaches the files to the draft release and
   publishes it.

To retry a failed release, re-run the failed jobs of the tag's CI run. The plan
job refuses a tag that does not match the version in pyproject.toml.
If the lint job names a fault in an action that became known after the tag, running it
again doesn't help: update the action on `main` and release a new version.

## Local checks

With [mise](https://mise.jdx.dev) installed (`mise exec --` runs its uv, also
where mise isn't activated in your shell):

```sh
git submodule update --init
mise install
mise run check
python3 ci/test_shared_release.py
mise exec -- uv build
mise exec -- uv venv --clear
mise exec -- uv pip install dist/*.whl --group test
mise exec -- uv run --no-project pytest tests
```

## Repository settings

These live in GitHub, not in this repo. Renovate's automerge relies on them:

- Ruleset `main`: changes go through PRs (no approval needed), no force pushes
  or deletion, and the required checks (from GitHub Actions only) are
  `CI passed` and `Conventional PR title`. Repo admins can bypass it on a PR.
  Never rename `CI passed`; add new gating jobs to its `needs`, each with a
  plan output of its own name. It is green only when every job the plan asked
  for succeeded.
- [Merge queue](https://github.com/LedFx/.github/blob/main/docs/merge-queue.md):
  with it on `main`, a green PR is added to the queue (**Merge when ready**)
  and merges once both required checks pass there too.
- Merges: squash only, with the PR title as the commit message.
- `pypi` environment: deploys from `v*` tags only. PyPI's trusted publisher
  names this environment and `build.yml`.
- Org secrets `AUTOMATION_APP_CLIENT_ID` / `AUTOMATION_APP_PRIVATE_KEY` (the
  ledfx-automation app) available to this repo, and the app installed on it:
  release-please.yml, pr-title.yml and lint-notify.yml mint its token.
- The autofix.ci app installed on this repo.
- Actions: workflow token is read-only by default and can't approve PRs.
- Security: Dependabot alerts on (Renovate reads them to raise `[SECURITY]` PRs
  immediately) but Dependabot security updates off, so each advisory gets one
  PR. Secret scanning, push protection and private vulnerability reporting on.
- Renovate skips forks unless `renovate.json` on `main` sets
  `"forkProcessing": "enabled"`. Its runs are on the Mend dashboard
  (developer.mend.io).
- Issues enabled, for Renovate's Dependency Dashboard and bug reports.

## Supported versions

CPython 3.11 and later, with and without the GIL. CI tests the wheels on 3.11
through 3.15, including 3.14t and 3.15t. When a CPython version reaches end of
life, drop it from `[tool.cibuildwheel] build`; when 3.11 goes, also raise
`requires-python` and the ruff target.
