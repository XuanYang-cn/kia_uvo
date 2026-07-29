# Audited fork maintenance

This fork preserves a known-good China Hyundai baseline without modifying the
installed Home Assistant integration in place.

## Release provenance

- Upstream repository: `Hyundai-Kia-Connect/kia_uvo`
- Audited upstream tag: `v3.8.1`
- Audited upstream commit: `64ef3dc0c14deef6d80b7b2257c0ac65828949a7`
- Fork release branch: `release/v3.8.2-cn.1`
- Fork release tag: `v3.8.2-cn.1`
- Manifest version: `3.8.2-cn.1`
- API dependency: official `hyundai_kia_connect_api==4.25.5`
- HACS release asset: `kia_uvo.zip`

The China Hyundai workaround is intentionally separated from release metadata:

1. `cd60ce40f79af697a9f216da523821d7fb127e0e` — config-flow registration
   for first configuration and reauthentication, plus the shared registration
   adapter.
2. `9988faeca536b8f90800602cc611318cfd27ec24` — coordinator registration
   for existing entries and later full logins.

Those two fix commits are small enough to audit and cherry-pick. Two follow-up
commits complete the reusable seam and its integration-level coverage:

3. `6faca20ede6672fbca434db8104a68f8eee831f0` — exercise the complete Home
   Assistant setup seam without mocking integration internals.
4. `fba820726d11e4cdd2e0fe0a47980d4f92535233` — centralize manager creation,
   contain the typed API adapter, and verify stable device/entity registry IDs.

Issue 05 adds the action-lifecycle release delta as three separately reviewed
commits:

5. `382b301a0b339480b4924ac994d6bc71cd7f593d` — expose a stable per-vehicle
   action-status sensor, persistent lifecycle state, and serialized commands.
6. `5fe4a53ac30a2faa7594fe0b3a14ac7b6e050bd6` — harden completion timestamps,
   cancellation persistence, the atomic climate-temperature sequence, operation
   identity, and confirmation-result coverage.
7. `231651adad9cb644aab26258888943fc96b567a3` — expose a stable
   `unsynchronized` terminal state instead of requiring consumers to interpret
   human-readable status text.

Issue 06 adds truthful climate-control behavior as three separately reviewed
commits:

8. `d58ac8df815b5f5952ebf71c2c34670d08f846b7` — route climate start,
   stop, and running temperature changes through the shared lifecycle, and only
   synchronize against observable climate state and target temperature.
9. `fa6c7d0183740c3b5a8ed246c32717274f7764a2` — centralize the supported
   climate temperature ranges so validation and entity metadata cannot drift.
10. `addc4e6dc65f7165b279c3599a43be5f62b1a657` — preserve the China API's
    native Celsius semantics even when response unit metadata is misleading or
    absent.

Issue 07 adds the window-control transport and lifecycle as three separately
reviewed commits:

11. `76d4465f7d63e5e6151e849d47a3ce8737d406a4` — adapt the pinned China
    API's native token-only control headers to the inherited window method's
    token-plus-vehicle call without changing header contents.
12. `4ddf42732ce1c13c4c1c8defb31e69259e253a19` — route whole-window and
    individual-window entrypoints through one requested-window target model,
    shared serialization, and observed lifecycle.
13. `bc4aa13e9f5b50b728aec14cf6c38743deb506a1` — preserve existing China
    token-only callers while supporting the inherited window call shape.

Issue 08 separates safe cache observation from manual vehicle wake-up in seven
separately reviewed commits:

14. `24c02947385dd30c09b6d9310f46fa33e996e36b` — keep every scheduled
    coordinator refresh cached-only and treat the configured force interval as
    manual eligibility policy rather than a second schedule.
15. `ad560892c342734e14ef48241168125baf7e7886` — add one enabled per-vehicle
    cloud-cache button and a truthful `sending` → `completed` / `failed` /
    `interrupted` lifecycle without changing the vehicle-data timestamp.
16. `2603edcd3fd32018dd82b7e35f2c8e17c6931bae` — route the existing force
    button and `force_update` service through the shared per-vehicle gate,
    expose manual eligibility, fail closed for the unverified China CCS2 path,
    and claim `synced` only when the vehicle-data timestamp advances.
17. `f22fd691d6e94c13b7965a25351c1b078f806866` — centralize refresh timestamp
    and eligibility semantics in typed domain values, rejecting future cloud or
    vehicle timestamps as proof that an operation advanced.
18. `702e964cf94fc2bd9fca7c25fcaf4f2388b4d8cd` — require `update` and
    `force_update` to resolve one explicit KiaUvo vehicle device instead of
    inferring a target from account cardinality.
19. `e5566baa047d4cab4716eaeac39efa2ed74518cb` — keep the per-vehicle action
    gate held until a cancelled cache or force executor step has actually
    stopped, including repeated caller cancellation.
20. `9a61b4f5ba2f4edb2a892ae5a0b5610d4b1024fe` — make the manual freshness
    threshold inclusive, so a vehicle becomes eligible exactly when its data
    reaches the configured minimum age, while consolidating scripted refresh
    outcomes in the integration-seam tests.
21. `6e04d8dd38534c271ee48d2f2e4f5395ebd7b219` — correct all eleven remaining
    shipped locales so the configured value is a manual minimum-data-age
    threshold, both refresh services require one selected vehicle, and force
    refresh states its 12V/account-limit cost and non-realtime result honestly.
22. `ae0dab0e32ab8d96c1ca392671d12ecb05db4a56` — preserve the China
    authorization-code refresh token, use the China OAuth refresh request
    shape, and recover legacy stored tokens through the existing device ID.

Together they retain the `kia_uvo` directory, domain, config entry data, unique
IDs, devices, and existing entity identity. The action-status entity uses a
stable per-vehicle unique ID without changing prior registry IDs. Climate,
window, cache, and force operations reuse that entity. The safe cache button is
the only fork-specific registry identity; the existing force button keeps its
unique ID. Upstream `v3.8.1` also adds its released entity and valet changes, so
the previous 51/49/2 China runtime count must not be reused as the post-upgrade
baseline until the release is installed and inventoried.

Window close can synchronize only from exact closed telemetry. Open and vent
remain `unsynchronized` when the vehicle merely reports non-closed because
current China state cannot distinguish the requested opening amount. Force
refresh can synchronize only from a trustworthy advancing vehicle-data
timestamp.

The API does not expose public hooks for China device registration, the
inherited window header mismatch, or the China token contract. The fork confines
those private seams to `ChinaHyundaiDeviceRegistration`,
`ChinaWindowControlHeaders`, and `ChinaHyundaiTokenCompatibility`, while every
integration path constructs managers through `create_vehicle_manager`. API
`4.25.5` contains the upstream Australia/New Zealand refresh-token repair; the
local token adapter applies the equivalent raw-token preservation to China and
keeps China's required refresh `redirect_uri`. Any API upgrade must review all
three typed seams before the local commits are transplanted.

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
(cd dist && shasum -a 256 -c kia_uvo.zip.sha256)
```

The build is deterministic: two builds from the same checkout must have the
same SHA-256 digest. The asset contains the contents of
`custom_components/kia_uvo` at the archive root because HACS extracts a
`zip_release` asset directly into that integration directory.

Tests replace the external vehicle API boundary and never connect to a real
account, vehicle, or command endpoint. Coverage includes first configuration,
reauthentication, loading an existing healthy config entry, an existing entry
falling back to a complete login, cached-only polling, separate cache and force
entrypoints, eligibility revalidation, timeout semantics, per-vehicle
serialization, cancellation, restart interruption, legacy China token
self-healing, and healthy China refresh-token exchange.

## Rebuild from another audited upstream tag

Do not merge upstream `master` into a release branch. Rebuild from the exact
reviewed tag instead:

```bash
git fetch upstream --tags
git switch --detach <audited-upstream-tag>
git switch -c release/<upstream-version>-cn.<release-number>
git cherry-pick \
  cd60ce40f79af697a9f216da523821d7fb127e0e \
  9988faeca536b8f90800602cc611318cfd27ec24 \
  6faca20ede6672fbca434db8104a68f8eee831f0 \
  fba820726d11e4cdd2e0fe0a47980d4f92535233 \
  382b301a0b339480b4924ac994d6bc71cd7f593d \
  5fe4a53ac30a2faa7594fe0b3a14ac7b6e050bd6 \
  231651adad9cb644aab26258888943fc96b567a3 \
  d58ac8df815b5f5952ebf71c2c34670d08f846b7 \
  fa6c7d0183740c3b5a8ed246c32717274f7764a2 \
  addc4e6dc65f7165b279c3599a43be5f62b1a657 \
  76d4465f7d63e5e6151e849d47a3ce8737d406a4 \
  4ddf42732ce1c13c4c1c8defb31e69259e253a19 \
  bc4aa13e9f5b50b728aec14cf6c38743deb506a1 \
  24c02947385dd30c09b6d9310f46fa33e996e36b \
  ad560892c342734e14ef48241168125baf7e7886 \
  2603edcd3fd32018dd82b7e35f2c8e17c6931bae \
  f22fd691d6e94c13b7965a25351c1b078f806866 \
  702e964cf94fc2bd9fca7c25fcaf4f2388b4d8cd \
  e5566baa047d4cab4716eaeac39efa2ed74518cb \
  9a61b4f5ba2f4edb2a892ae5a0b5610d4b1024fe \
  6e04d8dd38534c271ee48d2f2e4f5395ebd7b219 \
  ae0dab0e32ab8d96c1ca392671d12ecb05db4a56
```

Then review conflicts against the target API implementation, keep the official
API dependency pinned to the approved version, assign a distinct manifest
version, run the complete test/build sequence, and publish a new policy-frozen
tag and `kia_uvo.zip` asset. Reuse the release workflow and HACS metadata from
the last audited fork tag only after reviewing their diff.

Do not upgrade beyond the API version approved by the Home Assistant operations
repository. This baseline includes the official API `4.25.5`; it does not use
an API-library fork, and the China CCS2 force-refresh path remains fail closed.

## Publish

Push the release branch and create the policy-frozen tag at the reviewed commit.
The tag-triggered release workflow reruns verification and creates the GitHub
release with `kia_uvo.zip` and its SHA-256 file:

```bash
git push --set-upstream origin release/v3.8.2-cn.1
git tag -a v3.8.2-cn.1 -m "KiaUvo v3.8.1 China token refresh recovery"
git push origin v3.8.2-cn.1
gh release view v3.8.2-cn.1
```

If the workflow fails after the tag is published, fix the workflow on a new
release commit and create a new tag. Do not silently replace the tag or upload
an asset built from a different commit.

Record the branch head, tag target, release URL, asset URL, SHA-256 digest, and
test output in the Home Assistant operations repository before migration.

## Roll back

Keep the policy-frozen `v3.6.1-cn.6` release and a verified external cn.6
archive as the immediate rollback baseline until `v3.8.2-cn.1` is installed and
validated. To roll back `v3.8.2-cn.1` after deployment:

1. Confirm a full Home Assistant backup and an external copy of the currently
   installed integration exist.
2. In HACS, select `v3.6.1-cn.6` from this fork and redownload it. Do not add the
   official repository alongside the fork; only one repository may own the
   `kia_uvo` domain.
3. Restart Home Assistant and run its configuration check.
4. Compare against the cn.6 baseline: 51 registered entities, 49 loaded
   entities, 2 integration-disabled buttons, 1 unavailable entity, and 5
   unknown entities. The cache-check button and action-status entity must remain
   present, and the lifecycle must remain idle.
5. Inspect KiaUvo logs. Do not execute a real lock, climate, window, or other
   vehicle command merely to prove package rollback.
