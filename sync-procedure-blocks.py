#!/usr/bin/env python3
"""Selectively install the shared procedure blocks without regenerating other content.

Default is read-only check. --apply creates a private preimage backup and manifest.
This is not an inter-host lock: coordinate parallel writers and inspect conflicts.
The existing full role generator carries the source leader block forward; existing
non-StockInvest guides need this selective tool when the shared block changes.
"""
import argparse
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import tomllib
import uuid
import sys
from datetime import datetime, timezone

PROJECTS = ('TheRoute', 'bjj-trainning', 'HOME-SERVER_CONFIG', 'TradingInvest',
            'home-m4-api', 'TheCareerMng', 'OdinueAnalysis', 'TheThinker',
            'OdinueDispatch', 'VoiceVault', 'TheMeal', 'TheKaiwa', 'TheAdmin',
            'TheSecondBrain')
TOOL_ROOT = Path(__file__).resolve().parent
ROOT = TOOL_ROOT.parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def copy_metadata(sourcefd, destfd):
    if sys.platform != 'darwin': return
    libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    libc.flistxattr.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    libc.flistxattr.restype = ctypes.c_ssize_t
    libc.fgetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    libc.fgetxattr.restype = ctypes.c_ssize_t
    libc.fsetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    n = libc.flistxattr(sourcefd, None, 0, 0)
    if n < 0: raise OSError(ctypes.get_errno(), 'metadata list failed')
    if not n: return
    names = ctypes.create_string_buffer(n)
    if libc.flistxattr(sourcefd, names, n, 0) != n: raise ValueError('metadata list changed')
    for name in names.raw.rstrip(b'\x00').split(b'\x00'):
        size = libc.fgetxattr(sourcefd, name, None, 0, 0, 0)
        if size < 0: raise OSError(ctypes.get_errno(), 'metadata read failed')
        value = ctypes.create_string_buffer(size)
        if libc.fgetxattr(sourcefd, name, value, size, 0, 0) != size:
            raise ValueError('metadata changed during copy')
        if libc.fsetxattr(destfd, name, value, size, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), f'metadata copy failed: {name.decode("utf-8")}')


def metadata_matches(expected, actual):
    # macOS can attach provenance to a newly-created file. Never accept a
    # removed or changed original attribute or any other unexpected attribute.
    return all(actual.get(k) == v for k, v in expected.items()) and set(actual) - set(expected) <= {'com.apple.provenance'}


def file_metadata(fd, st):
    # Read from the opened file, not by a path that could be swapped to a symlink.
    if getattr(st, 'st_flags', 0):
        raise ValueError('file flags present; refusing replacement')
    if st.st_uid != os.geteuid() or st.st_gid != os.getegid():
        raise ValueError('file ownership would change; refusing replacement')
    if sys.platform == 'darwin':
        libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        libc.flistxattr.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        libc.flistxattr.restype = ctypes.c_ssize_t
        n = libc.flistxattr(fd, None, 0, 0)
        if n < 0:
            raise ValueError('extended attributes unavailable; refusing replacement')
        attrs = {}
        if n:
            buf = ctypes.create_string_buffer(n)
            if libc.flistxattr(fd, buf, n, 0) != n:
                raise ValueError('extended attribute list changed')
            libc.fgetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
            libc.fgetxattr.restype = ctypes.c_ssize_t
            for name in buf.raw.rstrip(b'\x00').split(b'\x00'):
                size = libc.fgetxattr(fd, name, None, 0, 0, 0)
                if size < 0: raise ValueError('extended attribute cannot be read')
                value = ctypes.create_string_buffer(size)
                if libc.fgetxattr(fd, name, value, size, 0, 0) != size:
                    raise ValueError('extended attribute changed during read')
                attrs[name.decode('utf-8')] = hashlib.sha256(value.raw[:size]).hexdigest()
        libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        ctypes.set_errno(0)
        acl = libc.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
        if acl:
            libc.acl_free.argtypes = [ctypes.c_void_p]
            libc.acl_free(acl)
            raise ValueError('ACL present; refusing replacement')
        if ctypes.get_errno() != errno.ENOENT:
            raise ValueError('ACL could not be verified; refusing replacement')
        return attrs
    elif hasattr(os, 'listxattr'):
        if os.listxattr(fd):
            raise ValueError('extended attributes or ACL present; refusing replacement')
        return {}
    else:
        raise ValueError('extended metadata verification unsupported')


def open_dir(rootfd, parts):
    fd = os.dup(rootfd)
    try:
        for part in parts:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def mkdir_open(parentfd, name):
    try: os.mkdir(name, 0o700, dir_fd=parentfd)
    except FileExistsError: pass
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parentfd)


def read_file(rootfd, rel):
    parent = open_dir(rootfd, rel.parts[:-1])
    try:
        fd = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError(f'unsafe file type or link count: {rel}')
            metadata = file_metadata(fd, st)
            with os.fdopen(fd, 'rb', closefd=False) as f:
                data = f.read()
            after = os.fstat(fd)
            identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_uid, s.st_gid)
            if identity(st) != identity(after):
                raise ValueError(f'file changed during read: {rel}')
            return data, stat.S_IMODE(st.st_mode), identity(st), metadata
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def get_block(data, block):
    text = data.decode('utf-8')
    begin = block.splitlines()[0]
    end = block.splitlines()[-1]
    if text.count(begin) != text.count(end) or text.count(begin) > 1:
        raise ValueError('missing or duplicated procedure markers')
    if begin not in text:
        return None
    start = text.index(begin)
    finish = text.index(end, start) + len(end)
    return text[start:finish].replace('\r\n', '\n')


def update(data, block, kind, allow_update=False):
    text = data.decode('utf-8')
    # Preserve every existing byte outside the new or replaced block.
    newline = '\r\n' if '\r\n' in text else '\n'
    block = block.replace('\r\n', '\n').strip().replace('\n', newline)
    begin = block.splitlines()[0]
    end = block.splitlines()[-1]
    if text.count(begin) != text.count(end) or text.count(begin) > 1:
        raise ValueError('missing or duplicated procedure markers')
    if begin in text:
        start = text.index(begin)
        finish = text.index(end, start) + len(end)
        if text[start:finish] != block and not allow_update:
            raise ValueError('existing procedure block differs; review before updating')
        rendered = text[:start] + block + text[finish:]
        if kind == 'toml': tomllib.loads(rendered)
        return rendered.encode('utf-8')
    if kind == 'toml':
        marker = 'developer_instructions = """'
        if text.count(marker) != 1 or not text.startswith('# Generated from'):
            raise ValueError('unexpected or non-generated Leader TOML')
        pos = text.index(marker) + len(marker)
        rendered = text[:pos] + block + newline + newline + text[pos:]
        parsed = tomllib.loads(rendered)
        if block.replace('\r\n', '\n') not in parsed['developer_instructions'].replace('\r\n', '\n'):
            raise ValueError('leader block is not inside developer instructions')
    elif kind == 'leader':
        match = re.match(r'\A---\r?\n.*?\r?\n---\r?\n', text, re.S)
        if not match:
            raise ValueError('Leader source frontmatter missing')
        pos = match.end()
        rendered = text[:pos] + newline + block + newline + newline + text[pos:]
    else:
        match = re.match(r'\A<!-- Generated from[^\n]*\r?\n(?:\r?\n)?', text)
        pos = match.end() if match else 0
        rendered = text[:pos] + block + newline + newline + text[pos:]
    return rendered.encode('utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--update-existing', action='store_true',
                        help='update only matching source/target blocks with an approved previous block hash')
    parser.add_argument('--previous-guide-sha256')
    parser.add_argument('--previous-leader-sha256')
    parser.add_argument('--project', choices=PROJECTS, action='append',
                        help='select projects; repeat option for multiple projects')
    parser.add_argument('--root', type=Path, default=ROOT,
                        help='workspace root, or a synthetic test root')
    args = parser.parse_args()
    if args.project and len(set(args.project)) != len(args.project):
        parser.error('duplicate --project values are not allowed')
    root = args.root.resolve(strict=True)
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    guide = (TOOL_ROOT / 'procedure-guide-block.md').read_text(encoding='utf-8')
    leader = (TOOL_ROOT / 'procedure-leader-block.md').read_text(encoding='utf-8')
    entries = []
    for project in (args.project or PROJECTS):
        files = [('CLAUDE.md', guide, 'guide'), ('AGENTS.md', guide, 'guide')]
        if project != 'HOME-SERVER_CONFIG':
            files += [('.claude/agents/leader.md', leader, 'leader'),
                      ('.codex/agents/leader.toml', leader, 'toml')]
        project_entries = []
        for name, block, kind in files:
            rel = Path(project) / name
            before, mode, identity, metadata = read_file(rootfd, rel)
            after = update(before, block, kind, args.update_existing)
            project_entries.append((rel, before, after, mode, identity, block, metadata))
        if args.update_existing:
            for source, target in ((0, 1), (2, 3)) if len(files) == 4 else ((0, 1),):
                src, dst = project_entries[source], project_entries[target]
                old = get_block(src[1], src[5])
                if old != get_block(dst[1], dst[5]):
                    raise ValueError(f'source/target blocks differ; review: {project}')
                if old is not None and old != src[5].replace('\r\n', '\n').strip():
                    required = args.previous_guide_sha256 if source == 0 else args.previous_leader_sha256
                    if not required or digest(old.encode('utf-8')) != required:
                        raise ValueError(f'previous approved block hash mismatch: {project}')
        entries.extend(project_entries)
    changed = [(p, b, a, m, i, x) for p, b, a, m, i, _, x in entries if b != a]
    print(json.dumps({'root': str(root), 'files_checked': len(entries),
                      'files_changed': len(changed), 'mode': 'apply' if args.apply else 'check',
                      'changes': [str(p) for p, _, _, _, _, _ in changed]}, ensure_ascii=False, indent=2))
    if not args.apply:
        return 1 if changed else 0
    if not changed:
        return 0
    lock = root / 'cc-sync-codex' / '.procedure-sync.lock'
    ccfd = open_dir(rootfd, ('cc-sync-codex',))
    backupfd = mkdir_open(ccfd, 'backups')
    # mkdir is an advisory coordination point only for processes honoring it.
    # A leftover lock requires manual investigation, never automatic removal.
    os.mkdir(lock.name, 0o700, dir_fd=ccfd)
    lockfd = os.open(lock.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=ccfd)
    ownerfd = os.open('owner.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=lockfd)
    with os.fdopen(ownerfd, 'w', encoding='utf-8') as out:
        out.write(json.dumps({'pid': os.getpid(), 'created_utc': datetime.now(timezone.utc).isoformat()}) + '\n')
        out.flush(); os.fsync(out.fileno())
    runname = 'procedure-rollout-' + uuid.uuid4().hex
    os.mkdir(runname, 0o700, dir_fd=backupfd)
    runfd = os.open(runname, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=backupfd)
    run = root / 'cc-sync-codex' / 'backups' / runname
    manifest = []
    results = []
    for rel, before, after, mode, identity, metadata in changed:
        destdir = os.dup(runfd)
        for part in rel.parts[:-1]:
            nxt = mkdir_open(destdir, part)
            os.close(destdir)
            destdir = nxt
        parentfd = open_dir(rootfd, rel.parts[:-1])
        try:
            sourcefd = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parentfd)
            try:
                current = os.fstat(sourcefd)
                if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != identity[:2]:
                    raise RuntimeError(f'backup source changed: {rel}')
                destfd = os.open(rel.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=destdir)
                with os.fdopen(destfd, 'wb') as dest:
                    if metadata: copy_metadata(sourcefd, dest.fileno())
                    os.fchmod(dest.fileno(), 0o600)
                    dest.write(before)
                    dest.flush()
                    os.fsync(dest.fileno())
            finally:
                os.close(sourcefd)
        finally:
            os.close(parentfd)
            os.close(destdir)
        manifest.append({'path': str(rel), 'before_sha256': digest(before),
                         'after_sha256': digest(after), 'mode': mode, 'identity': identity, 'xattr_hashes': metadata})
    manifestfd = os.open('manifest.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=runfd)
    with os.fdopen(manifestfd, 'w', encoding='utf-8') as out:
        out.write(json.dumps({'created_utc': datetime.now(timezone.utc).isoformat(),
            'files': manifest}, ensure_ascii=False, indent=2) + '\n')
        out.flush(); os.fsync(out.fileno())
    # Detect parallel edits both after the initial inventory and immediately before
    # each replace. This cannot make NFS writes transactional across hosts.
    for rel, before, _, mode, identity, metadata in changed:
        if read_file(rootfd, rel) != (before, mode, identity, metadata):
            raise RuntimeError(f'preimage changed, nothing applied: {rel}; backup: {run}; lock: {lock}')
    for rel, before, after, mode, identity, metadata in changed:
        if read_file(rootfd, rel) != (before, mode, identity, metadata):
            raise RuntimeError(f'preimage changed; partial rollout possible: {rel}; backup: {run}; lock: {lock}')
        parent = open_dir(rootfd, rel.parts[:-1])
        tmp = 'procedure-tmp-' + uuid.uuid4().hex
        try:
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, mode, dir_fd=parent)
            with os.fdopen(fd, 'wb') as f:
                os.fchmod(f.fileno(), mode)
                f.write(after)
                f.flush()
                if sys.platform == 'darwin' and metadata:
                    sourcefd = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    try:
                        current = os.fstat(sourcefd)
                        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != identity[:2]:
                            raise RuntimeError(f'metadata source changed: {rel}')
                        copy_metadata(sourcefd, f.fileno())
                    finally:
                        os.close(sourcefd)
                os.fsync(f.fileno())
                tempstat = os.fstat(f.fileno())
                if (stat.S_IMODE(tempstat.st_mode) != mode or
                        (tempstat.st_uid, tempstat.st_gid) != identity[-2:] or
                        not metadata_matches(metadata, file_metadata(f.fileno(), tempstat))):
                    raise RuntimeError(f'temporary metadata differs; target untouched: {rel}; backup: {run}; lock: {lock}')
            if read_file(rootfd, rel) != (before, mode, identity, metadata):
                raise RuntimeError(f'preimage changed; partial rollout possible: {rel}; backup: {run}; lock: {lock}')
            os.replace(tmp, rel.name, src_dir_fd=parent, dst_dir_fd=parent)
            written, written_mode, written_identity, written_metadata = read_file(rootfd, rel)
            if written != after or written_mode != mode or written_identity[-2:] != identity[-2:] or not metadata_matches(metadata, written_metadata):
                raise RuntimeError(f'postimage changed; partial rollout possible: {rel}; backup: {run}; lock: {lock}')
            results.append({'path': str(rel), 'post_sha256': digest(written), 'xattr_hashes': written_metadata,
                            'added_xattrs': sorted(set(written_metadata) - set(metadata))})
        finally:
            try: os.unlink(tmp, dir_fd=parent)
            except FileNotFoundError: pass
            os.close(parent)
    resultfd = os.open('result.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=runfd)
    with os.fdopen(resultfd, 'w', encoding='utf-8') as out:
        out.write(json.dumps({'files': results}, ensure_ascii=False, indent=2) + '\n')
        out.flush(); os.fsync(out.fileno())
    os.unlink('owner.json', dir_fd=lockfd)
    os.close(lockfd)
    os.rmdir(lock.name, dir_fd=ccfd)
    os.close(runfd); os.close(backupfd); os.close(ccfd); os.close(rootfd)
    print(f'preimages and manifest: {run}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
