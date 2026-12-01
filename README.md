# Parallax 0.8.0

Parallax is Naroth's experimental private mobile control surface. Its source now lives in the independent **Reblebro/Parallax** repository.

The companion preserves a paired local host bridge, telemetry, chat, read-only development observations, offline shell integrity checks, and reviewed update staging/rollback. Its ecosystem board shows Naroth, Voramnia, Parallax, Aether, Nexio, and Moros. A reachable bridge or saved report is **not** proof a separate application or AI engine is running.

Source directory: `ios-companion/`. On an owner-controlled Linux host, the optional installer is `ios-companion/install_service.sh`. The new service uses the private loopback address `127.0.0.1:8788`; phone access requires separately configured owner-controlled HTTPS. Old Seth.iOS releases are deprecated and are not automatically migrated.

This is an experimental PWA, **not** a native iOS app. iOS may suspend background activity and does not give a PWA unrestricted access to the device. Consent is required for phone telemetry. No live installation or active node connection has been verified.

Run `cd ios-companion && PYTHONPATH=. python3 -m unittest discover -s tests -q && node tests/smoke_sw.js && python3 updater.py --inspect .` for the local acceptance gate. Mobile acceptance tests are under `mobile_acceptance/`.

The existing Naroth report bridge may still store legacy report keys and files at `~/Dropbox/Seth-Bridge`; this is an internal data compatibility path, not a product name. Only a commit-pinned reviewed announcement in `activation-channel.json` triggers release activation. A GitHub commit alone does not install Parallax.

**Security:** Pairing tokens, host logs and user data must never be committed.