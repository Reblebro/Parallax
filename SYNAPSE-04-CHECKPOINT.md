# Project Synapse | Directive 04 engineering checkpoint

**State:** reviewed development candidate, NOT an installed or activated release.

## Immutable evidence

- Old independent Parallax main recovered from `8d570694514db04de631c80dde29126c4fa7d54e` (incomplete migration). Private owner Naroth main independently observed at `77b6683f7ba3b057f9b045d133058f56676e9d4d`.
- Last complete successful CI candidate SHA: `1f0e0530d273cb6dd5fb50cadd22e9ab5030eec5`; branch `synapse-04-20261201`.
- Green GitHub Actions run: https://github.com/Reblebro/Parallax/actions/runs/46591794991 (exact SHA above).
- Python root suite: **14 passed**, zero skipped.
- Python restored mobile suite including actual disposable loopback HTTP and private SQLite: **101 passed, 4 skipped, zero failed** (105 collected).
- JavaScript syntax / service worker smoke: **passed**.
- Installer shell syntax: **passed**. This is not an actual systemd deployment.
- Offline deterministic SHA-256 manifest reproduction, source `updater.inspect_source`, Python compilation: **passed**. Manifest: 12 allowlisted files, version `0.7.3`, monotonic sequence `12`.
- Real owner-connected Naroth host, native model inference, physical iPhone, source promotion: **NOT measured / NOT connected**.
- Old mobile activation channel: **unchanged**; independent Parallax branch has no activation channel. No production release published, and no model or source was self-promoted.

## Architectural upgrade

**Parallax browser** = presentation and consent. **Host bridge** = authenticated, bounded gateway. **Naroth** = sole intelligence and real Waypoint owner. **Release authority** = owner.

A public source export was made from a selected mobile tree, not a private Git history migration. The dedicated repository is public; Naroth is private. Exported source is mobile-shell / bridge / developer tests only, not core model source, weights, private tokens, real Waypoints or personal telemetry. The selected older PNG icons are not final new Parallax art.

Specific endpoints: `GET /api/node/handshake`, `GET /api/node/task`, `POST /api/node/task`, `POST /api/node/cancel` scoped to the node; `POST /api/node/enroll` and `POST /api/node/revoke` require owner pairing. Server-side random credentials hashed in private SQLite, bounded validity, one node can be revoked without touching another, immutable request identity and node-bound receipts. An authenticated command is not a production promotion.

The current supervisor implementation `selfdev_supervisor97.py` exposes **local opt-in deterministic mutation**, not a trusted scheduling endpoint. Review intents remain `awaiting_authorization`. Heartbeats only establish a recent secure local status-file observation, **not** OS-process attestation or live inference.

## Refinement status (strict, not padded)

**6/20 delivered and covered by checks:** independent source baseline (2); scoped node identity (3); truthful model capability labels (7); durable idempotent queue and node receipt isolation (8); phone-visible Synapse node controls (13); 12-file release integrity and digest regeneration (17).

**10/20 substantial but incomplete:** visual branding (1: old PNG icons retained); pairing (4: existing owner token, not one-time enrollment); reachability (5: no actual owner device online); heartbeat (6: status file, not signed supervisor process); review (9: inert host authorization); reconnect (11: receipt identity retained, not measured over real network); touch and input tests (14: no physical iPhone / automated browser DOM run); privacy (16: PWA web storage has XSS limits); deployment (18: shell syntax, not actual systemd/HTTPS test); adversarial testing (19: selected real HTTP and concurrency cases, not full fuzz matrix).

**4/20 still open:** canonical Naroth Waypoint write/read witness (10); measured transport comparison (12); physical-device consent/access test (15); CPU/memory/network and iPhone measurements (20).

**Assessment rule:** a count of completed refinements is not a measure of intelligence or installed readiness. Naroth's held-out intelligence improvement was **not measured**.

## Important limits and next exact engineering operation

1. The mobile PWA currently holds the legacy owner pairing token for pre-existing chat/telemetry routes **as well as** the scoped new credential for development observations. Per-device scoping protects node endpoints but does NOT eliminate XSS risk to that legacy owner token. Migrate remaining legacy endpoints to narrow per-device scopes before treating mobile sessions as least-privilege end-to-end.
2. Forge has no trusted remotely scheduled development job API or boot/session-attested host heartbeat. An actual disposable Naroth process integrated with Parallax and canonical Waypoints is needed before reporting a complete Naroth-to-phone execution witness.
3. Run the staged owner-user install, private HTTPS PWA, verified rollback, reconnect, iPhone XR viewport/input and resource measurements on actual test hardware. CI is source evidence only.
4. No merge, branch override, activation channel or installed deployment was performed. Owner approval remains the operational gate.

Source integrity and tests are preserved at the successful commit noted above. Future changes to the 12 allowlisted files **must** regenerate `ios-companion/update-manifest.json` using `python3 tools/build_candidate_manifest.py` and rerun full CI. The monitor's SQLite migration preserves pre-existing receipts and does not delete legacy data. The separate Parallax user service runs on loopback port 8791 with its own private state.
