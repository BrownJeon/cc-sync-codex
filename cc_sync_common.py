"""Shared helpers for the Python ports of the cc-sync-codex PowerShell generators.

Python 3 standard library only. Each helper mirrors one PowerShell/.NET behaviour the original
scripts relied on, so generated files stay byte-identical to what sync-projects.ps1 and
sync-agent-bridge.ps1 produced:

- Get-Content -Raw -Encoding UTF8  -> read_text (BOM stripped, no newline translation, $null for empty files)
- Get-ChildItem without -Force     -> list_* (dot-prefixed "hidden" entries skipped on Unix)
- ConvertTo-Json (PowerShell 7)    -> ps_json_string / ps_json_dumps (Newtonsoft escaping, 2-space indent)
- ConvertTo-CanonicalJson          -> canonical_json
- String.TrimEnd() / TrimStart()   -> net_trim_end / net_trim_start (.NET whitespace set)
- PowerShell -eq / -contains       -> ps_eq / ps_contains (case-insensitive, canonical-equivalence aware)
"""
import json
import os
import re
import sys
import unicodedata

BOM = '﻿'
BOM_BYTES = b'\xef\xbb\xbf'


class SyncError(Exception):
    """Equivalent of a PowerShell `throw`: the run stops with exit code 1."""


def run_main(main):
    """Run a generator entry point with PowerShell-like failure semantics (message on stderr, exit 1)."""
    try:
        code = main()
    except SyncError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0 if code is None else code


# --- text -------------------------------------------------------------------------------------

def read_text(path):
    """Get-Content -LiteralPath <path> -Raw -Encoding UTF8: strips one BOM, keeps CRLF, $null when empty."""
    with open(path, 'rb') as handle:
        data = handle.read()
    if not data:
        return None
    text = data.decode('utf-8', errors='replace')
    if text.startswith(BOM):
        text = text[1:]
    return text


def read_text_required(path, what=None):
    """read_text for a value PowerShell immediately used as a string (a $null there is a terminating error)."""
    text = read_text(path)
    if text is None:
        raise SyncError(f'You cannot call a method on a null-valued expression ({what or path} is empty).')
    return text


def read_first_line(path):
    """Get-Content -TotalCount 1: the first line without its terminator, or None for an empty file."""
    text = read_text(path)
    if text is None:
        return None
    return re.split(r'\r\n|\r|\n', text, maxsplit=1)[0]


def has_bom(path):
    with open(path, 'rb') as handle:
        return handle.read(3) == BOM_BYTES


def _is_net_whitespace(char):
    return char in '\t\n\x0b\x0c\r\x85\xa0' or unicodedata.category(char) in ('Zs', 'Zl', 'Zp')


def net_trim_end(text, chars=None):
    """String.TrimEnd() (no arguments: .NET whitespace) or TrimEnd(chars)."""
    end = len(text)
    while end > 0 and (text[end - 1] in chars if chars is not None else _is_net_whitespace(text[end - 1])):
        end -= 1
    return text[:end]


def net_trim_start(text, chars=None):
    start = 0
    while start < len(text) and (text[start] in chars if chars is not None else _is_net_whitespace(text[start])):
        start += 1
    return text[start:]


def net_trim(text, chars=None):
    return net_trim_start(net_trim_end(text, chars), chars)


# --- PowerShell comparison semantics ----------------------------------------------------------

def _ps_fold(value):
    return unicodedata.normalize('NFC', value).casefold()


def ps_eq(left, right):
    """PowerShell -eq for the scalar values these scripts compare (strings case-insensitively, numbers by value)."""
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, str):
        if isinstance(right, bool):
            right = 'True' if right else 'False'
        return _ps_fold(left) == _ps_fold(str(right))
    if isinstance(left, bool):
        if isinstance(right, str):
            return right.strip() != '' and right.lower() in ('true', 'false') and (right.lower() == 'true') == left
        return left == bool(right)
    if isinstance(left, (int, float)):
        if isinstance(right, str):
            try:
                return float(right.strip()) == float(left)
            except ValueError:
                return False
        if isinstance(right, (int, float)):
            return float(left) == float(right)
        return False
    return left == right


def ps_contains(collection, value):
    """PowerShell -contains / -in: case-insensitive membership."""
    return any(ps_eq(item, value) for item in collection)


def ps_like_contains(value, needle):
    """`$value -like '*needle*'` (case-insensitive substring; $null never matches)."""
    if value is None:
        return False
    if isinstance(value, bool):
        value = 'True' if value else 'False'
    return _ps_fold(needle) in _ps_fold(str(value))


def ps_string(value):
    """[string]$value: $null -> ''."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def ci_property(obj, name):
    """PSObject.Properties[name] on a ConvertFrom-Json object: case-insensitive. Returns (actual_name, value) or None."""
    if not isinstance(obj, dict):
        return None
    if name in obj:
        return name, obj[name]
    folded = name.casefold()
    for key, value in obj.items():
        if key.casefold() == folded:
            return key, value
    return None


def ci_get(obj, name):
    """`$obj.name` member access: case-insensitive, $null when absent or when obj is not an object."""
    found = ci_property(obj, name)
    return None if found is None else found[1]


def as_array(value):
    """@($value): $null -> one-element array holding $null is NOT produced here; callers check $null first."""
    if isinstance(value, list):
        return list(value)
    return [value]


# --- JSON (PowerShell 7 ConvertFrom-Json / ConvertTo-Json) ------------------------------------

def _reject_duplicate_keys(pairs):
    result = {}
    folded = set()
    for key, value in pairs:
        marker = key.casefold()
        if marker in folded:
            raise ValueError(f'Cannot convert the JSON string because it contains keys with different casing or duplicates: {key}')
        folded.add(marker)
        result[key] = value
    return result


def ps_json_loads(text):
    """ConvertFrom-Json: like PowerShell 7 it refuses duplicate (also case-only different) keys. $null input -> None."""
    if text is None:
        return None
    text = text.lstrip(BOM)
    if text.strip() == '':
        return None
    return json.loads(text, object_pairs_hook=_reject_duplicate_keys)


_NEWTONSOFT_EXTRA = {'\u0085': '\\u0085', ' ': '\\u2028', ' ': '\\u2029'}


def _newtonsoft_fix(serialized):
    for char, escape in _NEWTONSOFT_EXTRA.items():
        serialized = serialized.replace(char, escape)
    return serialized


def ps_json_string(value):
    """ConvertTo-Json -InputObject <string> -Compress (Newtonsoft default escaping, non-ASCII kept)."""
    return _newtonsoft_fix(json.dumps(value, ensure_ascii=False))


def ps_json_dumps(value):
    """ConvertTo-Json -Depth 32 (PowerShell 7): two-space indent, ': ' separator, no trailing newline."""
    return _newtonsoft_fix(json.dumps(value, ensure_ascii=False, indent=2))


def canonical_json(value):
    """ConvertTo-CanonicalJson: key-order-insensitive serialization used only for equality checks."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def json_round_trip(value):
    """`$value | ConvertTo-Json -Depth 32 | ConvertFrom-Json`."""
    return ps_json_loads(ps_json_dumps(value))


# --- file system ------------------------------------------------------------------------------

def _visible(name):
    return not name.startswith('.')


def list_files(directory, suffix=None, prefix=None):
    """Get-ChildItem -LiteralPath <dir> [-Filter '<prefix>*<suffix>'] -File: non-hidden regular files, sorted."""
    result = []
    for entry in sorted(os.scandir(directory), key=lambda item: item.name):
        if not _visible(entry.name) or not entry.is_file():
            continue
        if suffix is not None and not entry.name.lower().endswith(suffix.lower()):
            continue
        if prefix is not None and not entry.name.lower().startswith(prefix.lower()):
            continue
        result.append(entry)
    return result


def list_dirs(directory):
    """Get-ChildItem -LiteralPath <dir> -Directory: non-hidden directories, sorted."""
    return [entry for entry in sorted(os.scandir(directory), key=lambda item: item.name) if _visible(entry.name) and entry.is_dir()]


def walk_files(directory):
    """Get-ChildItem -File -Recurse without -Force: skips hidden files and does not enter hidden or linked directories."""
    for current, dirnames, filenames in os.walk(directory, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if _visible(name))
        for name in sorted(filenames):
            if _visible(name):
                yield os.path.join(current, name)


def base_name(name):
    """FileInfo.BaseName: the name without its last extension."""
    stem, _ext = os.path.splitext(name)
    return stem


def is_link(path):
    """PowerShell 7 FileSystemInfo.LinkType on Unix: symbolic link, or a regular file with more than one hard link."""
    if os.path.islink(path):
        return True
    try:
        info = os.stat(path)
    except OSError:
        return False
    return os.path.isfile(path) and info.st_nlink > 1


def write_text(path, text, bom=False):
    """[System.IO.File]::WriteAllText(path, text, UTF8Encoding(bom)): truncates in place, keeping an existing file's mode."""
    data = (BOM_BYTES if bom else b'') + text.encode('utf-8')
    with open(path, 'wb') as handle:
        handle.write(data)


def ensure_parent(path):
    parent = os.path.dirname(path)
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)


# --- role definitions -------------------------------------------------------------------------

_FRONTMATTER = re.compile(r'^---\r?\n(.*?)\r?\n---\r?\n(.*)$', re.S | re.I)
_NAME = re.compile(r'^name:\s*(.+?)\s*$', re.M)
_DESCRIPTION = re.compile(r'^description:\s*(.+?)\s*$', re.M)


def read_frontmatter(text, missing_message):
    """Read-Frontmatter: name/description from the YAML header, body after it."""
    match = _FRONTMATTER.search(text or '')
    if not match:
        raise SyncError('Expected YAML frontmatter followed by a Markdown body.')
    metadata, body = match.group(1), match.group(2)
    name = _NAME.search(metadata)
    description = _DESCRIPTION.search(metadata)
    if not name or not description:
        raise SyncError(missing_message)
    return {
        'Name': net_trim(name.group(1), '"\''),
        'Description': net_trim(description.group(1), '"\''),
        'Body': body,
    }


def toml_basic_multiline(text):
    """`$body.Replace('\\', '\\\\').Replace('"', '\\"')` used inside developer_instructions = \"\"\"...\"\"\"."""
    return text.replace('\\', '\\\\').replace('"', '\\"')
