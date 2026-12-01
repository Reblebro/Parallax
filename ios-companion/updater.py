#!/usr/bin/env python3
"""Parallax opt-in managed GitHub source updater (standard library only).

Downloads allowlisted app files at one immutable Git commit; validates the
release SHA-256 manifest; stages and checks them; atomically switches the app;
rolls back on a failed loopback health probe. No update from phone messages.
"""
from __future__ import annotations
import argparse
import ast
import base64
import fcntl
import hashlib
import http.client
import json
import os
import resource
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

REPO = 'Reblebro/Parallax'
PATH = 'ios-companion'
ALLOWED = ('server.py','monitor.py','synapse.py','updater.py','index.html','app.js','style.css','sw.js',
           'manifest.webmanifest','icon.svg','icon-192.png','icon-512.png')
MANIFEST = 'update-manifest.json'
CHANNEL = f'repos/{REPO}/contents/{PATH}/activation-channel.json?ref=main'
LIMITS = {'server.py':150000,'monitor.py':100000,'synapse.py':50000,'updater.py':150000,'index.html':100000,'app.js':160000,
          'style.css':120000,'sw.js':25000,'manifest.webmanifest':6000,
          'icon.svg':20000,'icon-192.png':100000,'icon-512.png':150000}
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'0\.[0-9]+\.[0-9]+')


def gh(*args):
    try:
        proc = subprocess.run(['gh','api',*args],timeout=25,capture_output=True,check=False)
    except (subprocess.TimeoutExpired,OSError) as exc:
        raise RuntimeError('GitHub CLI is unavailable or timed out') from exc
    if proc.returncode:
        raise RuntimeError('GitHub access failed; verify gh authentication and private repo access')
    if len(proc.stdout)>300000:
        raise RuntimeError('oversized GitHub response')
    return proc.stdout


def json_api(path):
    try:
        return json.loads(gh(path))
    except (ValueError,UnicodeError) as exc:
        raise RuntimeError('invalid GitHub API response') from exc


def resolve_head():
    """Kept for compatibility/debugging; no longer used for activation."""
    head = json_api(f'repos/{REPO}/git/ref/heads/main')
    sha = head.get('object',{}).get('sha')
    if not isinstance(sha,str) or not SHA.fullmatch(sha):
        raise RuntimeError('invalid branch SHA')
    return sha


def activation_announcement():
    """Only the reviewed, commit-pinned channel can activate a new release.

    Unannounced commits to main are *not* automatically executable updates.
    GitHub authentication establishes repository provenance, not a separate
    cryptographic publisher signature or independent test attestation.
    """
    envelope = json_api(CHANNEL)
    if type(envelope) is not dict or envelope.get('type') != 'file' or envelope.get('encoding') != 'base64':
        raise RuntimeError('invalid activation channel envelope')
    try:
        raw = base64.b64decode(''.join(envelope['content'].split()), validate=True)
        if len(raw)>4096:raise ValueError('oversized channel')
        entry=json.loads(raw)
    except (ValueError,TypeError,KeyError,UnicodeError) as exc:
        raise RuntimeError('invalid activation channel encoding') from exc
    if (type(entry) is not dict or set(entry) != {'format','version','sequence','commit'}
        or entry['format'] != 'seth-ios-activation-v1'
        or type(entry['sequence']) is not int or entry['sequence'] < 1
        or type(entry['version']) is not str or not VERSION.fullmatch(entry['version'])
        or type(entry['commit']) is not str or not SHA.fullmatch(entry['commit'])):
        raise RuntimeError('invalid activation channel')
    return entry


def content_at(commit, filename, limit):
    if not SHA.fullmatch(commit) or filename not in (*ALLOWED,MANIFEST):
        raise ValueError('non-allowlisted GitHub object')
    obj = json_api(f'repos/{REPO}/contents/{PATH}/{filename}?ref={commit}')
    if obj.get('type') != 'file' or obj.get('encoding') != 'base64':
        raise RuntimeError('unexpected GitHub object type')
    try:
        contents = base64.b64decode(''.join(obj['content'].split()),validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError('invalid GitHub file encoding') from exc
    if len(contents)>limit:
        raise RuntimeError('oversized application file')
    return contents


def verify_manifest(blob):
    if len(blob)>20000:
        raise ValueError('oversized update manifest')
    try:
        manifest = json.loads(blob)
        if type(manifest) is not dict or set(manifest) != {'format','sequence','version','files'}:
            raise ValueError('unsupported manifest')
        if manifest['format'] != 'seth-ios-release-v1' or type(manifest['sequence']) is not int or manifest['sequence'] < 1:
            raise ValueError('invalid sequence or schema')
        if not isinstance(manifest['version'],str) or not VERSION.fullmatch(manifest['version']):
            raise ValueError('invalid release version')
        files=manifest['files']
        if type(files) is not dict or set(files)!=set(ALLOWED) or not all(type(v) is str and DIGEST.fullmatch(v) for v in files.values()):
            raise ValueError('unknown files or invalid digests')
        return manifest
    except (ValueError,TypeError,KeyError) as exc:
        raise ValueError('invalid release manifest') from exc


def verify_files(root, manifest):
    for name, expected in manifest['files'].items():
        path = root/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>LIMITS[name]:
            raise ValueError('missing or unsafe release file: '+name)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            raise ValueError('hash mismatch: '+name)
    for name in ('server.py','monitor.py','synapse.py','updater.py'):
        ast.parse((root/name).read_text(encoding='utf-8'), filename=name)
    if f'VERSION = "{manifest["version"]}"' not in (root/'server.py').read_text():
        raise ValueError('server release identity mismatch')
    # Prevent a correctly hashed but internally mismatched browser bundle.
    if f"const APP_VERSION = '{manifest['version']}'" not in (root/'app.js').read_text():
        raise ValueError('browser release identity mismatch')
    if (f"const VERSION = '{manifest['version']}'" not in (root/'sw.js').read_text()
            or f"parallax-shell-v{manifest['version']}" not in (root/'sw.js').read_text()):
        raise ValueError('offline shell release identity mismatch')
    node = shutil.which('node')
    if node:
        for name in ('app.js','sw.js'):
            cmd = subprocess.run([node,'--check',str(root/name)],capture_output=True,timeout=8)
            if cmd.returncode:
                raise ValueError('JavaScript syntax check failed: '+name)


def inspect_source(root, baseline=None, run_tests=False):
    """Read-only, machine-readable source checkpoint for future Seth agents.

    This gives Seth.Main a reusable inventory and exact changed-file evidence.
    Nothing here modifies source, runs a model, or promotes a release. Tests
    only run in an opt-in Bubblewrap isolation (no unsandboxed fallback).
    """
    root=Path(root).expanduser().resolve(strict=True)
    manifest=verify_manifest((root/MANIFEST).read_bytes())
    verify_files(root,manifest)
    inventory=[]
    for name in ALLOWED:
        raw=(root/name).read_bytes()
        item={'file':name,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}
        if name.endswith('.py'):
            tree=ast.parse(raw,filename=name)
            item['top_level_functions']=[node.name for node in tree.body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))]
            item['top_level_classes']=[node.name for node in tree.body if isinstance(node,ast.ClassDef)]
            item['imports']=sorted({name for node in ast.walk(tree) for name in
                                    ([node.module.split('.')[0]] if isinstance(node,ast.ImportFrom) and node.module
                                     else [a.name.split('.')[0] for a in node.names] if isinstance(node,ast.Import) else [])})
        inventory.append(item)
    report={'format':'seth-ios-source-inspection-v1','version':manifest['version'],
            'sequence':manifest['sequence'],'integrity':'verified',
            'scope':'Read-only, source-hash-bound inspection. Not proof of correctness, live inference, or overall intelligence.',
            'files':inventory,'total_bytes':sum(item['bytes'] for item in inventory),
            'test_execution':'not_requested'}
    if baseline is not None:
        baseline=Path(baseline).expanduser().resolve(strict=True)
        before=verify_manifest((baseline/MANIFEST).read_bytes())
        verify_files(baseline,before)
        report['comparison']={
            'baseline_version':before['version'],'baseline_sequence':before['sequence'],
            'changed_files':sorted(n for n in ALLOWED if before['files'][n]!=manifest['files'][n]),
            'sequence_increased':manifest['sequence']>before['sequence'],
            'baseline_integrity':'verified'}
    if run_tests:
        report['test_execution']=isolated_tests(root)
    # Candidate-authored tests cannot independently approve changes; this
    # flag is intentionally always false until a separate trusted gate exists.
    report['ready_for_independent_review']=bool(report['test_execution']=='passed'
                                      and report.get('comparison',{}).get('sequence_increased',False)
                                      and bool(report.get('comparison',{}).get('changed_files')))
    report['candidate_approved']=False
    return report


def isolated_tests(root, timeout=90):
    """Run *candidate-owned* regression tests without home/network access.

    Candidate tests can be misleading; a true independent acceptance gate must
    also use separately held, owner-approved tests. Thus passing here alone
    never activates a release, and it is not claimed as model self-improvement.
    """
    if not (root/'tests').is_dir():return 'unavailable_no_candidate_tests'
    bwrap=shutil.which('bwrap')
    if not bwrap:return 'unavailable_no_bubblewrap'
    cmd=[bwrap,'--unshare-all','--die-with-parent','--new-session','--clearenv',
         '--setenv','HOME','/tmp','--setenv','PYTHONDONTWRITEBYTECODE','1',
         '--setenv','PATH','/usr/bin:/bin','--proc','/proc','--dev','/dev','--tmpfs','/tmp']
    for directory in ('/usr','/bin','/lib','/lib64'):
        if Path(directory).exists():cmd.extend(['--ro-bind',directory,directory])
    cmd.extend(['--ro-bind',str(root),'/work','--chdir','/work','/usr/bin/python3',
                '-m','unittest','discover','-s','tests','-q'])
    def limits():
        resource.setrlimit(resource.RLIMIT_CPU,(min(timeout,120),min(timeout,120)))
        resource.setrlimit(resource.RLIMIT_FSIZE,(1024*1024,1024*1024))
    try:
        result=subprocess.run(cmd,stdin=subprocess.DEVNULL,capture_output=True,
                              timeout=timeout,preexec_fn=limits,check=False)
    except (OSError,subprocess.TimeoutExpired):return 'unavailable_or_timeout'
    return 'passed' if result.returncode==0 else 'failed'


def private_directory(root):
    root.mkdir(parents=True,mode=0o700,exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError('updater directory must be mode 0700 and not symlinked')


def installed_sequence(current):
    if not current.exists() and not current.is_symlink():
        return 0
    try:
        doc=verify_manifest((current/MANIFEST).read_bytes())
        # Never trust a manifest sequence without checking the installed bytes.
        # Otherwise a corrupt release can be reported as 'current' forever.
        verify_files(current,doc)
        return doc['sequence']
    except (OSError,ValueError,SyntaxError) as exc:
        raise RuntimeError('installed release is corrupt or incomplete; refusing activation') from exc


def probe(version, port=8791, attempts=18):
    """Verify *this release* is running AND its collector is producing samples.

    The readiness endpoint is authenticated; a responding HTTP process alone is
    insufficient to activate an update. Three consecutive healthy probes help
    guard against momentary success during startup.
    """
    successes = 0
    for _ in range(attempts):
        try:
            token = get_local_token()
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=1.2)
            try:
                conn.request('GET', '/api/readiness', headers={'Authorization':'Bearer '+token})
                response = conn.getresponse()
                data = response.read(1024)
                if response.status == 200:
                    result = json.loads(data)
                    valid = (type(result) is dict and result.get('version') == version and
                             result.get('ready') is True and result.get('collector') == 'healthy' and
                             result.get('app_shell') == 'present')
                else:
                    valid = False
            finally:
                conn.close()
            successes = successes + 1 if valid else 0
            if successes >= 3:
                return True
        except (OSError, ValueError, http.client.HTTPException):
            successes = 0
        time.sleep(0.5)
    return False


def get_local_token():
    """Use only the locally configured secret, never a GitHub-supplied value."""
    value = os.environ.get('PARALLAX_TOKEN') or os.environ.get('SETH_IOS_TOKEN')
    if value is None:
        path = Path(os.environ.get('PARALLAX_TOKEN_FILE',os.environ.get('SETH_IOS_TOKEN_FILE','~/.config/parallax/token'))).expanduser()
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise ValueError('unsafe local pairing token file')
        value = path.read_text(encoding='utf-8').strip()
    if not isinstance(value, str) or not 24 <= len(value) <= 249 or '\n' in value:
        raise ValueError('invalid local pairing token')
    return value


def restart_service():
    cmd=subprocess.run(['systemctl','--user','restart','parallax.service'],timeout=15,capture_output=True)
    return cmd.returncode==0


def write_status(root, **fields):
    updates=root/'updates'
    private_directory(updates)
    payload={'format':'seth-ios-update-status-v1','checked_at':int(time.time()),**fields}
    with tempfile.NamedTemporaryFile(dir=updates,prefix='.status-',mode='w',delete=False) as f:
        tmp=Path(f.name)
        os.chmod(tmp,0o600)
        json.dump(payload,f,sort_keys=True)
        f.write('\n')
    os.replace(tmp,updates/'status.json')


def switch(current, target):
    temp=current.parent/('.next-'+str(os.getpid()))
    temp.unlink(missing_ok=True)
    temp.symlink_to(target)
    os.replace(temp,current)


def update(root=None, port=8791, check_only=False):
    root=Path(root or '~/.local/share/parallax').expanduser()
    private_directory(root)
    lockfile=root/'update.lock'
    if lockfile.is_symlink():
        raise ValueError('refusing linked update lock')
    with open(lockfile,'a+b') as lock:
        os.chmod(lockfile,0o600)
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        current=root/'current'
        previous=current.resolve() if current.is_symlink() else None
        seq=installed_sequence(current)
        announcement=activation_announcement()
        head=announcement['commit']
        manifest_data=content_at(head,MANIFEST,20000)
        manifest=verify_manifest(manifest_data)
        if manifest['sequence'] != announcement['sequence'] or manifest['version'] != announcement['version']:
            raise RuntimeError('activation announcement does not match pinned release')
        if manifest['sequence'] <= seq:
            write_status(root,status='current',version=manifest['version'],sequence=seq,commit=head)
            return 'current'
        if check_only:
            write_status(root,status='available',version=manifest['version'],sequence=manifest['sequence'],commit=head)
            return 'available'
        releases=root/'releases'
        private_directory(releases)
        release=releases/(manifest['version']+'-'+head[:12])
        if not release.is_dir():
            staging=Path(tempfile.mkdtemp(prefix='.stage-',dir=releases))
            try:
                for name in ALLOWED:
                    raw=content_at(head,name,LIMITS[name])
                    if hashlib.sha256(raw).hexdigest()!=manifest['files'][name]:
                        raise RuntimeError('GitHub release hash mismatch: '+name)
                    (staging/name).write_bytes(raw)
                    os.chmod(staging/name,0o600)
                (staging/MANIFEST).write_bytes(manifest_data)
                verify_files(staging,manifest)
                os.rename(staging,release)
            finally:
                if staging.exists():shutil.rmtree(staging)
        else:
            verify_files(release,manifest)
        if not current.is_symlink():
            write_status(root,status='staged',version=manifest['version'],sequence=manifest['sequence'],commit=head)
            return 'staged (no managed service)'
        switch(current,release)
        # The service restart itself can raise (missing systemctl, timeout, I/O
        # errors). Regardless of how activation fails, restore the prior release.
        try:
            if restart_service() and probe(manifest['version'],port=port):
                write_status(root,status='activated',version=manifest['version'],sequence=manifest['sequence'],commit=head)
                return 'activated'
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            pass
        if previous and previous.is_dir():
            switch(current,previous)
            try:
                restart_service()
            except (OSError, subprocess.TimeoutExpired):
                pass  # Leave the previous release selected for later recovery.
        else:
            current.unlink(missing_ok=True)
        write_status(root,status='rolled_back',version=manifest['version'],sequence=manifest['sequence'],commit=head)
        raise RuntimeError('new app failed activation; rolled back to previous release')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-only',action='store_true')
    parser.add_argument('--inspect',type=Path,help='Read-only candidate source inspection (no activation)')
    parser.add_argument('--baseline',type=Path,help='Optional verified source baseline to compare')
    parser.add_argument('--isolated-tests',action='store_true',help='Run candidate suite only when Bubblewrap is available')
    parser.add_argument('--root',type=Path)
    parser.add_argument('--port',type=int,default=8787)
    args=parser.parse_args()
    try:
        if args.inspect is not None:
            print(json.dumps(inspect_source(args.inspect,args.baseline,args.isolated_tests),
                             sort_keys=True,indent=2))
            return 0
        if args.baseline or args.isolated_tests:parser.error('--baseline/--isolated-tests require --inspect')
        result=update(args.root,args.port,args.check_only)
        print('Seth.iOS updater:',result)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, SyntaxError) as e:
        print('Seth.iOS update did not activate:',str(e),file=sys.stderr)
        return 1

if __name__=='__main__':raise SystemExit(main())
