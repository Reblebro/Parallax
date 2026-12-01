# Parallax standalone migration checkpoint

This checkpoint records observed GitHub source state. It is not proof that an installed client updated.

- PASS: `README.md` (present)
- PASS: `ios-companion/index.html` (present)
- PASS: `ios-companion/app.js` (present)
- PASS: `ios-companion/style.css` (present)
- PASS: `ios-companion/sw.js` (present)
- PENDING: `ios-companion/manifest.json` (NOT_FOUND: Error code: NOT_FOUND; Error: GitHub API error 404: {"message":"Not Found","documentation_url":"https://docs.)
- PASS: `ios-companion/server.py` (present)
- PASS: `ios-companion/updater.py` (targets Parallax)
- PASS: `tests/test_parallax_migration.py` (present)
- PASS: `.github/workflows/parallax-validation.yml` (present)

## Next-release policy

Old Seth.Mobile / Seth.iOS builds are deprecated. The dedicated Parallax repository is the source for future Parallax versions, and Naroth remains the authoritative host intelligence. No automatic activation is claimed until Parallax-specific release manifests and endpoint checks pass.
