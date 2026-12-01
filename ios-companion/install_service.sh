#!/usr/bin/env bash
# Parallax v0.7.3: user-initiated installation. Private loopback host, managed versioned releases.
set -euo pipefail
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app="$HOME/.local/share/parallax"
units="$HOME/.config/systemd/user"
mkdir -p "$app/releases" "$app/updates" "$units" "$HOME/.config/parallax"
chmod 700 "$app" "$app/releases" "$app/updates" "$HOME/.config/parallax"
# Update the installed managed release only after verifying every source hash.
release="$app/releases/0.7.3-initial"
old_target=""
if [[ -L "$app/current" ]]; then
  old_target="$(readlink -f "$app/current")"
  [[ -d "$old_target" ]] || { echo 'Broken managed installation detected; preserving it.' >&2; exit 1; }
elif [[ -e "$app/current" ]]; then
  echo 'Existing unmanaged installation preserved; refusing to replace.' >&2; exit 1
fi
# Validate before touching the installed release, and refuse accidental downgrade.
python3 - "$source_dir" "$old_target" <<'PYVALIDATE'
import sys
from pathlib import Path
root=Path(sys.argv[1]);prior=sys.argv[2]
sys.path.insert(0,str(root))
import updater
incoming=updater.verify_manifest((root/updater.MANIFEST).read_bytes())
updater.verify_files(root,incoming)
if prior:
    old=updater.verify_manifest((Path(prior)/updater.MANIFEST).read_bytes())
    if old['sequence'] > incoming['sequence']:
        raise SystemExit('Refusing to downgrade Parallax')
PYVALIDATE
if [[ ! -d "$release" ]]; then
  staging="$(mktemp -d "$app/releases/.stage-v07-XXXXXXXX")"
  chmod 700 "$staging"
  python3 - "$source_dir" "$staging" <<'PYCOPY'
import sys
from pathlib import Path
src,dst=map(Path,sys.argv[1:])
sys.path.insert(0,str(src))
import updater
manifest=updater.verify_manifest((src/updater.MANIFEST).read_bytes())
updater.verify_files(src,manifest)
for filename in (*updater.ALLOWED,updater.MANIFEST):
    (dst/filename).write_bytes((src/filename).read_bytes())
    (dst/filename).chmod(0o600)
updater.verify_files(dst,manifest)
PYCOPY
  mv -T "$staging" "$release"
else
  python3 - "$source_dir" "$release" <<'PYEXISTING'
import sys
from pathlib import Path
root,release=map(Path,sys.argv[1:])
sys.path.insert(0,str(root))
import updater
incoming=updater.verify_manifest((root/updater.MANIFEST).read_bytes())
existing=updater.verify_manifest((release/updater.MANIFEST).read_bytes())
if incoming!=existing:raise SystemExit('Existing v0.7.3 release conflicts; preserving it')
updater.verify_files(release,existing)
PYEXISTING
fi
changed=0
restore_previous() {
  if [[ "$changed" == 1 ]]; then
    if [[ -n "$old_target" ]]; then
      ln -s "$old_target" "$app/.restore-$$"
      mv -Tf "$app/.restore-$$" "$app/current"
      systemctl --user restart parallax.service || true
    else
      rm -f "$app/current"
      systemctl --user stop parallax.service || true
    fi
    echo 'Parallax startup verification failed; previous installation restored.' >&2
  fi
}
trap restore_previous ERR
# Do not replace a current release of the same sequence; avoid resetting a
# healthy managed installation just because the installer was run again.
if [[ -z "$old_target" ]] || [[ "$(python3 - "$old_target" <<'PYSEQ'
import sys,json
from pathlib import Path
print(json.loads((Path(sys.argv[1])/'update-manifest.json').read_text())['sequence'])
PYSEQ
)" -lt 12 ]]; then
  pointer="$app/.parallax-next-$$"
  ln -s "$release" "$pointer"
  mv -Tf "$pointer" "$app/current"
  changed=1
fi
cat > "$units/parallax.service" <<'UNIT'
[Unit]
Description=Parallax v0.7.3 private bridge + host telemetry collector
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 %h/.local/share/parallax/current/server.py --host 127.0.0.1 --port 8791
WorkingDirectory=%h/.local/share/parallax/current
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
UNIT
cat > "$units/parallax-updater.service" <<'UNIT'
[Unit]
Description=Parallax pinned GitHub update check and atomic activation
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %h/.local/share/parallax/current/updater.py
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
TimeoutStartSec=200
UNIT
cat > "$units/parallax-updater.timer" <<'UNIT'
[Unit]
Description=Check for Parallax updates every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
RandomizedDelaySec=30s
Persistent=true
Unit=parallax-updater.service

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now parallax.service
systemctl --user restart parallax.service
systemctl --user enable --now parallax-updater.timer
python3 - "$app/current" <<'PYPROBE'
import sys
from pathlib import Path
folder=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(folder))
import updater
if not updater.probe('0.7.3'):
    raise SystemExit('Parallax bridge / collector did not pass readiness probes')
PYPROBE
changed=0
trap - ERR
printf 'Parallax v0.7.3 installed on 127.0.0.1:8791; local host telemetry collects every 2s.\n'
printf 'A private HTTPS proxy is required for the iPhone; service worker updates its UI after host activation.\n'
printf 'GitHub source updates run via gh authentication and a 15-minute user timer.\n'
printf 'Pairing token: cat ~/.config/parallax/token (do not publish).\n'
