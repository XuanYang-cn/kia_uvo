# Audited fork maintenance

This fork preserves a known-good China Hyundai baseline without modifying the
installed Home Assistant integration in place.

## Release provenance

- Upstream repository: `Hyundai-Kia-Connect/kia_uvo`
- Audited upstream tag: `v3.6.0`
- Audited upstream commit: `95ff5bc8bd0faf930349732a7aa8bcbf3193b7ed`
- Fork release branch: `release/v3.6.0-cn.1`
- Fork release tag: `v3.6.0-cn.1`
- Manifest version: `3.6.0-cn.1`
- API dependency: official `hyundai_kia_connect_api==4.23.1`
- HACS release asset: `kia_uvo.zip`

The China Hyundai workaround is intentionally separated from release metadata:

1. `cd60ce40f79af697a9f216da523821d7fb127e0e` — config-flow registration
   for first configuration and reauthentication, plus the shared registration
   adapter.
2. `9988faeca536b8f90800602cc611318cfd27ec24` — coordinator registration
   for existing entries and later full logins.

Both commits are small enough to audit and cherry-pick. They retain the
`kia_uvo` directory, domain, config entry data, unique IDs, devices, and entity
identity.

## Build and verify

Use Python 3.14 and install the pinned test environment outside Home Assistant:

```bash
python -m pip install uv==0.11.16
uv venv .venv --python 3.14
uv pip install --python .venv/bin/python -r requirements_test.txt
PYTHONPATH=. .venv/bin/python -m pytest -q -W error::RuntimeWarning
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python scripts/build_release.py
unzip -t dist/kia_uvo.zip
shasum -a 256 dist/kia_uvo.zip
```

The build is deterministic: two builds from the same checkout must have the
same SHA-256 digest. The asset contains the contents of
`custom_components/kia_uvo` at the archive root because HACS extracts a
`zip_release` asset directly into that integration directory.

Tests replace the external vehicle API boundary and never connect to a real
account, vehicle, or command endpoint. Coverage includes first configuration,
reauthentication, loading an existing healthy config entry, and an existing
entry falling back to a complete login.

## Rebuild from another audited upstream tag

Do not merge upstream `master` into a release branch. Rebuild from the exact
reviewed tag instead:

```bash
git fetch upstream --tags
git switch --detach <audited-upstream-tag>
git switch -c release/<upstream-version>-cn.<release-number>
git cherry-pick \
  cd60ce40f79af697a9f216da523821d7fb127e0e \
  9988faeca536b8f90800602cc611318cfd27ec24
```

Then review conflicts against the target API implementation, keep the official
API dependency pinned to the approved version, assign a distinct manifest
version, run the complete test/build sequence, and publish a new immutable tag
and `kia_uvo.zip` asset. Reuse the release workflow and HACS metadata from the
last audited fork tag only after reviewing their diff.

Do not upgrade beyond the API version approved by the Home Assistant operations
repository. In particular, this baseline does not include KiaUvo v3.7.0, API
4.24.0, an API-library fork, or the incomplete CCS2 force-refresh path.

## Publish

Push the release branch, create the immutable tag at the reviewed commit, and
attach the deterministic asset:

```bash
git push --set-upstream origin release/v3.6.0-cn.1
git tag -a v3.6.0-cn.1 -m "KiaUvo v3.6.0 China baseline 1"
git push origin v3.6.0-cn.1
gh release create v3.6.0-cn.1 dist/kia_uvo.zip \
  --title "v3.6.0-cn.1" \
  --notes-file <reviewed-release-notes.md>
```

Record the branch head, tag target, release URL, asset URL, SHA-256 digest, and
test output in the Home Assistant operations repository before migration.

## Roll back

Keep `v3.6.0-cn.1` immutable as the current healthy China-patched baseline. To
roll back a later fork release:

1. Confirm a full Home Assistant backup and an external copy of the currently
   installed integration exist.
2. In HACS, select `v3.6.0-cn.1` from this fork and redownload it. Do not add the
   official repository alongside the fork; only one repository may own the
   `kia_uvo` domain.
3. Restart Home Assistant and run its configuration check.
4. Compare against the pre-migration health point: 49 registered entities, 47
   loaded entities, and zero unavailable entities.
5. Inspect KiaUvo logs. Do not execute a real vehicle command merely to prove
   package rollback.
