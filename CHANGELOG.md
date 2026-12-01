# Parallax development notes

## Standalone repository baseline (unreleased)

Parallax replaces Seth.Mobile / Seth.iOS as the owner-facing mobile interface for Naroth.

### Work in this repository

- Establish a dedicated `Reblebro/Parallax` source repository.
- Bring forward the existing mobile PWA shell and local Python bridge where available from Naroth's historical `ios-companion/` tree.
- Move the mobile source updater's repository target to `Reblebro/Parallax`.
- Establish smoke tests for source identity, Python syntax, PWA shell presence, and avoidance of embedded credentials.
- Introduce a read-only, dependency-free host-link diagnostic with explicit private-network targeting and machine-readable status.
- Add GitHub Actions baseline validation.

### Release policy

- Legacy Seth.Mobile releases and update channels are deprecated after renaming.
- A code commit alone does not constitute a released or installed app.
- Do not activate an old Naroth source commit through the dedicated Parallax activation channel.
- A new Parallax release requires an independently verified activation manifest, confirmed running Naroth host connection, mobile test, and rollout receipt.

### Architecture

- **Parallax**: mobile UI and node observability.
- **Naroth**: authenticated, local host intelligence and project cognition.
- **Voramnia**: intended shared OS substrate.
- **Aether / Nexio / Moros**: distinct browser, compatibility, and launcher nodes.

Parallax must label unavailable data as unavailable. Offline cached UI is never evidence that Naroth is currently connected, and authorized actions remain subject to host-side permissions.
