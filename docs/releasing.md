# Release workflow

How a maintainer turns the main branch into a tagged Aegis release. The
release check automates every verifiable step. Tagging and publishing are
done by a person, on purpose.

## 1. Decide the version

Read the `[Unreleased]` section of `CHANGELOG.md` and apply
[the versioning rules](versioning.md#package-version-semantic-versioning):

| The unreleased changes include... | Bump |
|---|---|
| Removals or behaviour changes to a stable API (after deprecation) | minor before 1.0, major after |
| New features | minor |
| Only fixes | patch |

If a public surface changed, update its API version in
`aegis.API_VERSIONS`: minor for additions, major for breaks. Keep
`plugins.api.API_VERSION` equal to `API_VERSIONS["plugins"]`; the release
check compares them.

## 2. Prepare the release commit

1. Set `__version__` in `aegis/__init__.py`.
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, list
   the API versions, and start a new empty `[Unreleased]` above it.
3. **Deprecations:** remove everything whose announced removal version is this
   release, and list each under **Removed**.
4. **Breaking changes:** for each one, add a section to
   [migration.md](migration.md).
5. **Settings:** if any were added or changed, regenerate the generated files:
   `aegis env-example --write`, `aegis env-example --write --yaml`, and the
   table in `docs/configuration.md` from `core.settings.markdown_table()`.

## 3. Run the release check

```bash
aegis release-check --build          # or: python scripts/release.py --build
```

| Check | Fails when |
|---|---|
| version format | `__version__` isn't PEP 440 `X.Y.Z` or `X.Y.Z(a\|b\|rc)N` |
| changelog entry | the newest released entry in `CHANGELOG.md` isn't this version |
| plugin API version | `plugins.api.API_VERSION` differs from `aegis.API_VERSIONS["plugins"]` |
| license | there's no `LICENSE` file |
| generated files | `.env.example`, `aegis.example.yaml` or the docs settings table are stale |
| git tree | there are uncommitted changes (use `--allow-dirty` only for rehearsals) |
| tag | `vX.Y.Z` already exists |
| tests | the full suite fails |
| wheel build | the wheel doesn't build, lacks key files, or has the wrong version |

Fix everything it reports and run it again until it passes. Beyond that,
smoke-test by hand:
- `aegis doctor` on a fresh clone;
- `aegis start -e rover --script examples/rover_demo/commands.txt`;
- `aegis start`, then `aegis stop`.

## 4. Tag and publish (by hand)

```bash
git commit -am "Release X.Y.Z"
git tag -a vX.Y.Z -m "Aegis X.Y.Z"
git push origin main vX.Y.Z
```

Create the release on your Git host from the tag, and paste the version's
changelog entry as the release notes.

Distribution in the preview phase: Aegis runs from its source tree
(`memory.json`, `models/`, `logs/` and `mind/` live there), so a release is
the **tagged source**, installed with `install.bat` / `install.sh`
(`pip install -e .`). The wheel built by the check verifies packaging only.
It isn't published, because it doesn't yet carry the `mind/`, `embodiments/`
and UI files Aegis needs at runtime.

## 5. After the release

- `[Unreleased]` is empty and ready.
- If the next release will be a pre-release, set `__version__` to the next
  development version, for example `0.6.0a1`.
- Open issues for anything the release deferred.

## Hotfixes

Fix on `main`, then:
1. Bump the patch version.
2. Add a `[X.Y.Z+1]` changelog entry listing only the fix.
3. Run the release check and tag.

Never re-tag an existing version.
