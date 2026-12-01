# Parallax 0.7.3 | Project Synapse (development candidate)

Parallax is a **private, owner-paired mobile interface** for Naroth, not a second AI model. It is a progressive web app (PWA) with a Python host bridge, not a native iOS binary. The independent source lives in [Reblebro/Parallax](https://github.com/Reblebro/Parallax).

**Status:** work on `synapse-04-20261201` is an unreleased, non-activated candidate. Release sequence **12** follows Naroth's independently verified mobile release 0.7.2 / sequence 11. A previous README advertised 0.8.0 without matching deployed source evidence; this candidate deliberately uses the verified code lineage. The source branch is not evidence of a working iPhone installation or an active Naroth runtime.

## Node Link: trust and responsibilities

- **Parallax browser:** explicitly paired presentation, consent, request identities and receipt recovery. The `Project Synapse / Node Link` panel shows a versioned authentication handshake and honestly marked supervisor status.
- **Parallax host bridge:** bound to `127.0.0.1:8791`; the existing owner pairing token can enroll and revoke a browser node. New random `px1_...` per-device credentials are stored hashed in the existing private SQLite store, expire after 14 days, are revocable independently, and carry only `status:read`, `task:observe` or owner-enabled `task:review` scopes. Tokens are not URL parameters. Web browser storage is **not** a secure enclave; a trusted HTTPS origin and good XSS hygiene remain essential.
- **Naroth:** remains the intelligence, authority for candidate work, model identity and canonical Waypoints. The available Forge supervisor (`selfdev_supervisor97.py`) is opt-in, local and bounded; it **does not** expose a trusted remote scheduling protocol. Parallax does not impersonate it or authorize execution.
- **Production upgrades:** always require owner review of the exact release artifact and independent activation; a mobile task or model output cannot grant approval.

Protocol version `parallax-naroth-node-v1` adds `GET /api/node/handshake`, `GET /api/node/task?id=<request_id>`, `POST /api/node/task` and `POST /api/node/cancel` under scoped node credentials. `POST /api/node/enroll` and `POST /api/node/revoke` are available **only** with the owner pairing token. Payloads are restricted to exact allowed keys and development kinds. A review request is recorded as `awaiting_authorization`, not reported as executing. The existing read-only tasks inspect source identity or historical experimental evidence. Receipt ownership is bound to the enrolling node.

The supervisor observation parses Naroth's real `seth-development-supervisor-v1` record contract with file ownership, size, schema and freshness checks. The presence of a recent file is **not** independently verified process liveness, inference or proof that the host is online. Stale, future-dated and unsafe records are explicitly rejected.

## Source, installation and tests

- App source: `ios-companion/`. Human-approved, local-only installer: `ios-companion/install_service.sh`.
- Managed user storage: `~/.local/share/parallax/`. Owner config: `~/.config/parallax/`. Units: `parallax.service`, `parallax-updater.timer`, `parallax-updater.service`. Legacy Seth installations are not automatically modified.
- A private owner-controlled HTTPS reverse proxy is needed for iPhone access. Never expose the host HTTP listener publicly. iOS can suspend the PWA in the background; continuous phone execution is not guaranteed.
- The `update-manifest.json` binds the exact 12 allowlisted release files, including `synapse.py`, to SHA-256 hashes, v0.7.3 and sequence 12. No Parallax activation announcement is published by this branch; a GitHub commit never installs itself.
- Baseline tests: `cd ios-companion && PYTHONPATH=. python3 -m unittest discover -s tests -v && node tests/smoke_sw.js && python3 updater.py --inspect .`.
- Repository CI: `.github/workflows/parallax-validation.yml` runs root source checks, mobile Python/HTTP regression, JavaScript and service worker checks and source-integrity inspection against the exact candidate.

No external analytics or mandatory cloud AI. Phone sensor and telemetry permissions remain optional and revocable. Do not add owner tokens, private Waypoints, model weights, private Naroth history or personal diagnostic data to this public source repository.

## Known nonvalidated work

Live laptop / RTX host connection, a true Forge-to-Waypoint job correlation, a physical iPhone XR test, native iOS signing, real device resource measurements and a staged production update/rollback have **not been verified** here. A passing disposable CI test would be a contract and integration test for the source, not those external systems.

See `SYNAPSE-04-CHECKPOINT.md` for exact tested changes and any current CI acceptance result.
