#!/usr/bin/env python3
"""Remove only a UTF-8 BOM from one hooks.json; default is read-only.

This is a cooperating lock and checked replacement, not an NFS compare-and-swap.
The original and a manifest are kept; a failed run leaves its lock for inspection.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import uuid
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('procedure_safety', HERE / 'sync-procedure-blocks.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
PROJECTS = s.PROJECTS + ('StockInvest',)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True, choices=PROJECTS)
    parser.add_argument('--root', type=Path, default=HERE.parent)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-sha256')
    args = parser.parse_args()
    if args.apply and not args.expected_sha256:
        parser.error('--apply requires --expected-sha256')
    root = args.root.resolve(strict=True)
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    rel = Path(args.project) / '.codex' / 'hooks.json'
    before, mode, identity, metadata = s.read_file(rootfd, rel)
    sha = s.digest(before)
    if args.expected_sha256 and args.expected_sha256.lower() != sha:
        raise ValueError(f'expected preimage SHA mismatch: {rel}')
    # Validate before writing; never rewrite serialized JSON or its line endings.
    parsed = json.loads(before.decode('utf-8-sig'))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('hooks'), dict):
        raise ValueError('hooks JSON object missing')
    has_bom = before.startswith(b'\xef\xbb\xbf')
    after = before[3:] if has_bom else before
    print(json.dumps({'project': args.project, 'before_sha256': sha,
                      'after_sha256': s.digest(after), 'bom_present': has_bom,
                      'mode': 'apply' if args.apply else 'check'}), flush=True)
    if not args.apply:
        return 1 if has_bom else 0
    if not has_bom:
        return 0
    ccfd = s.open_dir(rootfd, ('cc-sync-codex',))
    backupfd = s.mkdir_open(ccfd, 'backups')
    lockname = '.hooks-bom.lock'
    os.mkdir(lockname, 0o700, dir_fd=ccfd)
    lockfd = os.open(lockname, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=ccfd)
    ownerfd = os.open('owner.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=lockfd)
    with os.fdopen(ownerfd, 'w') as f:
        json.dump({'pid': os.getpid(), 'created_utc': datetime.now(timezone.utc).isoformat()}, f)
        f.flush(); os.fsync(f.fileno())
    runname = 'hooks-bom-' + uuid.uuid4().hex
    os.mkdir(runname, 0o700, dir_fd=backupfd)
    runfd = os.open(runname, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=backupfd)
    backup = os.open('hooks.json.before', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=runfd)
    with os.fdopen(backup, 'wb') as f:
        if sys.platform == 'darwin' and metadata:
            srcdir = s.open_dir(rootfd, rel.parts[:-1])
            try:
                source = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=srcdir)
                try:
                    st = os.fstat(source)
                    if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != identity[:2]:
                        raise RuntimeError('backup metadata source changed')
                    s.copy_metadata(source, f.fileno())
                finally: os.close(source)
            finally: os.close(srcdir)
        f.write(before); f.flush(); os.fsync(f.fileno())
    record = {'path': str(rel), 'before_sha256': sha, 'after_sha256': s.digest(after),
              'mode': mode, 'identity': identity, 'xattr_hashes': metadata}
    out = os.open('manifest.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=runfd)
    with os.fdopen(out, 'w') as f:
        json.dump(record, f, ensure_ascii=False, indent=2); f.flush(); os.fsync(f.fileno())
    if s.read_file(rootfd, rel) != (before, mode, identity, metadata):
        raise RuntimeError('preimage changed; target not replaced')
    parent = s.open_dir(rootfd, rel.parts[:-1])
    tmp = 'hooks-bom-tmp-' + uuid.uuid4().hex
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, mode, dir_fd=parent)
        with os.fdopen(fd, 'wb') as f:
            os.fchmod(f.fileno(), mode)
            f.write(after); f.flush()
            if sys.platform == 'darwin' and metadata:
                sourcefd = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                try:
                    st = os.fstat(sourcefd)
                    if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != identity[:2]:
                        raise RuntimeError('metadata source changed')
                    s.copy_metadata(sourcefd, f.fileno())
                finally: os.close(sourcefd)
            os.fsync(f.fileno())
            st = os.fstat(f.fileno())
            if (stat.S_IMODE(st.st_mode) != mode or (st.st_uid, st.st_gid) != identity[-2:] or
                    not s.metadata_matches(metadata, s.file_metadata(f.fileno(), st))):
                raise RuntimeError('temporary metadata differs; target untouched')
        if s.read_file(rootfd, rel) != (before, mode, identity, metadata):
            raise RuntimeError('preimage changed; target not replaced')
        os.replace(tmp, rel.name, src_dir_fd=parent, dst_dir_fd=parent)
        written, wmode, wid, wattrs = s.read_file(rootfd, rel)
        if written != after or wmode != mode or wid[-2:] != identity[-2:] or not s.metadata_matches(metadata, wattrs):
            raise RuntimeError('postimage mismatch; inspect backup and lock')
        out = os.open('result.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=runfd)
        with os.fdopen(out, 'w') as f:
            json.dump({'post_sha256': s.digest(written), 'xattr_hashes': wattrs,
                       'added_xattrs': sorted(set(wattrs) - set(metadata))}, f)
            f.flush(); os.fsync(f.fileno())
    finally:
        try: os.unlink(tmp, dir_fd=parent)
        except FileNotFoundError: pass
        os.close(parent)
    os.unlink('owner.json', dir_fd=lockfd)
    os.close(lockfd); os.rmdir(lockname, dir_fd=ccfd)
    os.close(runfd); os.close(backupfd); os.close(ccfd); os.close(rootfd)
    print(f'preimage and manifest: {root / "cc-sync-codex" / "backups" / runname}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
