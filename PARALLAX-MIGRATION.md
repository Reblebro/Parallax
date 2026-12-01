# Project Synapse: independent Parallax migration

This supersedes the initial migration note, whose `manifest.json` missing-file report used the wrong filename. The actual PWA asset is `manifest.webmanifest`.

- Source: owner Naroth private `ios-companion/` v0.7.2 lineage, original release sequence 11; current independent candidate v0.7.3 sequence 12.
- Destination: public `Reblebro/Parallax`, isolated branch `synapse-04-20261201`.
- Migration: restored the missing monitor, installer, PWA manifest, SVG/PNG icons, regression suite, and independently allowlisted Synapse module.
- Boundary: export is a **selected source tree** with no Naroth Git history, complete AI engine, model weights, raw Waypoints or real owner credentials. The PNG assets originated in the original mobile project and are not yet final Parallax artwork.
- Distinction: old Naroth pinned mobile activation does **not** follow Parallax main and is not silently updated. No new activation channel exists on this candidate.
- Install: uses separate `parallax.service` on `127.0.0.1:8791`, isolated private config/state. Reversible installation is still subject to an independent live deployment witness.
- Verification: consult current GitHub Actions on this branch and `SYNAPSE-04-CHECKPOINT.md`. Repository writes never establish real device installation.

Retired old branding is not a distribution requirement. Internal historical receipt format names may remain to preserve the actual Naroth controller schema and owner data compatibility.
