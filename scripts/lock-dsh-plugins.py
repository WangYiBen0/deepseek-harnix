#!/usr/bin/env python3
"""Regenerate the pin lock for the default dsh plugin catalog.

The declarations say *what* a plugin is; this script works out *which bytes*
and writes the lock (`pkgs/plugins.lock.json` by default):

    ./scripts/lock-dsh-plugins.py            # regenerate
    ./scripts/lock-dsh-plugins.py --check    # structural drift, no network
    ./scripts/lock-dsh-plugins.py --check --online
                                             # also refetch tarball hashes

A downstream catalog uses the same tool with its own paths — and `nix run
github:WangYiBen0/deepseek-harnix#update-plugin-lock` runs it straight from
the flake:

    nix run github:WangYiBen0/deepseek-harnix#update-plugin-lock -- \
      --declarations ./my-plugins.nix --lock ./plugins.lock.json

Per declaration:

* **registry plugin** (`npmName`): the version its argument or the `latest`
  tag resolves to, the tarball hash, and — when the tarball declares runtime
  dependencies but ships no lockfile — a `package-lock.json` resolved from it,
  stored under `<lock dir>/plugin-locks/` and referenced relative to the lock
  file. `latest` is how a declaration *tracks* the registry while the build
  stays reproducible.
* **GitHub plugin** (`github`): tracks the head of the repository's default
  branch (or `branch`), exactly like `pkgs/git.json` tracks dsh itself. The
  lock freezes the resolved rev, the tree hash, the version the tree's
  `package.json` carries and the dependency-store hash — so a regeneration,
  not an edit, is what moves a tracked plugin.
* **source plugin** (`source`): the fetcher stays in the declaration (it is a
  Nix expression, not data); only the dependency hash is generated.
* any plugin whose build installs dependencies gets a dependency-store hash
  (`npmDepsHash` / `pnpmDepsHash` / `yarnDepsHash`).

A dependency-store hash is not a value one can just fetch: it is the answer to
a build with a deliberately wrong hash, which Nix reports as `got: sha256-…`.
This script performs that build — but only when it must: the lock records a
fingerprint of every input the hash depends on (the lockfile bytes, the
tool versions of the fetchers), and while the fingerprint matches, recorded
hashes are reused without any build. A tracked plugin whose HEAD moved without
 touching its dependencies re-pins in seconds. When a probe is needed, `--jobs`
runs several side by side, and a `nestedPnpmDir` plugin's nested store and
outer workspace are broken in one shared build instead of two. Nobody copies
digests out of build logs by hand any more.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# Overridable per run: a downstream catalog points `--lock`/`--declarations`
# at its own files. `LOCK_DIR` follows the lock (generated `package-lock.json`
# trees live next to it), while the *builders* always come from a flake root —
# this checkout by default, the flake's own store copy under `nix run`.
LOCK = REPO / "pkgs" / "plugins.lock.json"
LOCK_DIR = LOCK.parent / "plugin-locks"
DECLARATIONS = REPO / "pkgs" / "dsh-plugin-catalog.nix"
FLAKE = REPO

GOT = re.compile(r"got:\s+(sha256-[A-Za-z0-9+/=]+)")
DEP_HASHES = ("npmDepsHash", "pnpmDepsHash", "yarnDepsHash", "nestedPnpmDepsHash")
NPM_LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock")

# Set by --refetch-dep-hashes: ignore recorded lockfile fingerprints and
# re-derive every dependency-store hash even when nothing seems to have moved.
REFETCH_DEP_HASHES = False
# Bootstrap mode: pin every Git tree and record its manifest, but leave
# dependency-store hashes for a later (incremental) run. A full first pass
# over a topic-sized catalog spends almost all of its time in npm/pnpm, so the
# source pins are written first; evaluation only needs those.
SOURCE_ONLY = False
# `nix store prefetch-file --unpack` downloads through the Nix daemon, which
# is slow and leaves an unkillable nixbld child when GitHub stalls. The curl
# transport extracts and hashes the same tree itself; the hash is identical
# (verified against prefetch-file), and a stalled download is just a timeout.
PREFETCH_TRANSPORT = "nix"
# Temporary trees the curl transport extracted. `one()` removes each entry's
# trees after it is processed, so a full run does not accumulate archives.
_TEMP_DIRS: list[Path] = []
# One archive per repository commit, shared by all workspace packages that
# point into that same tree. A monorepo with forty plugins would otherwise be
# downloaded (and unpacked) forty times; the slot keeps the tree alive until
# the last plugin in the group releases it.
_TREE_CACHE: dict[tuple[str, str], "_TreeSlot"] = {}
_TREE_ERRORS: dict[tuple[str, str], BaseException] = {}
_TREE_LOCK = threading.Lock()
_TLS = threading.local()


def _releases() -> list:
    releases = getattr(_TLS, "releases", None)
    if releases is None:
        releases = []
        _TLS.releases = releases
    return releases


class _TreeSlot:
    __slots__ = ("event", "hash", "path", "error", "refs")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.hash: str | None = None
        self.path: Path | None = None
        self.error: BaseException | None = None
        self.refs = 0


# Parallel dep-hash probes log from several threads; keep lines whole.
_say_lock = threading.Lock()


def say(*args: object) -> None:
    with _say_lock:
        print(*args, file=sys.stderr)


def safe_key(key: str) -> str:
    """A lock key as a Nix-store-safe filename component.

    Scoped npm names carry `/` and `@`; Nix store path names accept only
    letters, digits, `+ - . _ ? =`, so encode the rest.
    """
    out: list[str] = []
    for char in key:
        if char == "/":
            out.append("__")
        elif re.match(r"[A-Za-z0-9._+-]", char):
            out.append(char)
        else:
            out.append("_")
    return "".join(out)


def nix(*args: str, impure: bool = False) -> subprocess.CompletedProcess[str]:
    argv = ["nix", "--extra-experimental-features", "nix-command flakes"]
    # `--impure` is a per-command flag, not a global one, so it goes after the
    # subcommand (which is `args[0]`).
    if impure:
        argv += [args[0], "--impure", *args[1:]]
    else:
        argv += args
    return subprocess.run(argv, capture_output=True, text=True)


def curl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["curl", "-fsSL", "--retry", "5", "--retry-delay", "2", *args],
        capture_output=True,
        text=True,
    )


def declarations(path: Path) -> dict[str, dict]:
    """The declaration table, as data.

    Read through Nix rather than by parsing the file: a declaration contains a
    fetcher, a path and possibly `packageDir`, and re-implementing Nix's own
    evaluation of them here is how the two drift apart.
    """
    expr = (
        "let d = import " + json.dumps(str(path.resolve())) + "; in builtins.toJSON ("
        "builtins.mapAttrs (k: v: {"
        # A registry declaration defaults to the ecosystem's naming
        # convention, `dsh-<key>`; a source or github declaration builds from
        # its own fetcher and carries no npmName at all.
        '  npmName = v.npmName or (if v ? source || v ? github then null else "dsh-" + k);'
        "  npmVersion = v.npmVersion or null;"
        "  npmVersionRange = v.npmVersionRange or null;"
        "  npmVersionRegex = v.npmVersionRegex or null;"
        "  packageDir = v.packageDir or null;"
        "  nestedPnpmDir = v.nestedPnpmDir or null;"
        "  version = v.version or null;"
        "  github = v.github or null;"
        "  fetchSubmodules = v.fetchSubmodules or false;"
        "  source = if v ? source then toString v.source else null;"
        "}) d)"
    )
    # `--raw`, not `--json`: the expression already applies
    # `builtins.toJSON`, and `--json` would encode the resulting *string*
    # a second time (producing a JSON string, not an object).
    proc = nix("eval", "--raw", "--expr", expr, impure=True)
    if proc.returncode != 0:
        sys.exit(f"cannot evaluate {path}:\n{proc.stderr}")
    return json.loads(proc.stdout)


def normalize_github(gh) -> dict:
    """A `github` declaration is "owner/repo" or `{ owner, repo, branch, rev }`.

    `branch` names what to *track* (the default branch when absent). `rev`
    pins an exact commit instead — the generated Discover index uses it so
    the lock and index always describe the same tree.
    """
    if isinstance(gh, str):
        parts = gh.split("/")
        if len(parts) != 2 or not all(parts):
            sys.exit(f'github must be "owner/repo", got {gh!r}')
        return {"owner": parts[0], "repo": parts[1], "branch": None, "rev": None}
    if not isinstance(gh, dict) or not {"owner", "repo"} <= set(gh):
        sys.exit(f"github needs owner and repo, got {gh!r}")
    return {
        "owner": gh["owner"],
        "repo": gh["repo"],
        "branch": gh.get("branch"),
        "rev": gh.get("rev"),
    }


def ls_remote(base: str, ref: str) -> str:
    """Resolve a remote ref to a commit id — for a plugin this is the exact
    analogue of reading the branch head into `pkgs/git.json`."""
    proc = subprocess.run(["git", "ls-remote", base, ref],
                          capture_output=True, text=True)
    head = proc.stdout.split()
    if proc.returncode != 0:
        sys.exit(f"cannot resolve {ref} of {base}:\n{proc.stderr}")
    if not head:
        sys.exit(f"{base} has no {ref} to track")
    return head[0]


def npm_metadata(name: str) -> dict:
    proc = curl(f"https://registry.npmjs.org/{name.replace('/', '%2f')}")
    if proc.returncode != 0:
        sys.exit(f"cannot read npm metadata for {name}:\n{proc.stderr}")
    return json.loads(proc.stdout)


def tarball_url(name: str, version: str) -> str:
    encoded = name.replace("/", "%2f")
    base = name.rsplit("/", 1)[-1]
    return f"https://registry.npmjs.org/{encoded}/-/{base}-{version}.tgz"


# ── npm version resolution ─────────────────────────────────────────────────
# Just enough node-semver to pick a version out of a range: comparators
# `>=`, `>`, `<=`, `<`, `=`, `^`, `~` and a bare or wildcarded version,
# ANDed together when space-separated. A prerelease never satisfies a range
# unless one of the comparators anchors a prerelease at the same release
# triple — the node-semver rule — so `>=0.3.1` ignores `0.4.0-beta.1`.

_SEMVER = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_COMPARATOR = re.compile(
    r"^(>=|<=|>|<|=|\^|~)?\s*v?(\d+|x|\*)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?"
    r"(?:-([0-9A-Za-z.-]+))?$"
)


def _pre_tuple(text: str | None) -> tuple:
    """A semver prerelease as comparable tuples: numeric < alphanumeric."""
    if not text:
        return ()
    return tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in text.split(".")
    )


def parse_version(text: str):
    """(major, minor, patch, rank, prerelease) or None when `text` is not semver.

    `rank` orders a release above prereleases of the same triple (0 when a
    prerelease is present, 1 when not), which plain tuple concatenation gets
    backwards — semver says 1.2.3 > 1.2.3-beta.1."""
    m = _SEMVER.match(text.strip())
    if m is None:
        return None
    pre = _pre_tuple(m.group(4))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, pre)


def parse_comparator(text: str):
    """One comparator as (predicate, prerelease anchor).

    The anchor is the (major, minor, patch) of a comparator that carries its
    own prerelease, or None; a prerelease version satisfies a range only when
    some comparator anchors it at the same release triple."""
    m = _COMPARATOR.match(text.strip())
    if m is None:
        sys.exit(f"unsupported npm version comparator: {text!r} "
                 "(use >=, >, <=, <, =, ^, ~, or a bare version)")
    op = m.group(1) or "="
    parts = [m.group(i) for i in (2, 3, 4)]
    missing = [p is None or p in ("x", "*") for p in parts]
    if parts[0] in ("x", "*"):
        maj = 0
        missing[0] = True
    else:
        maj = int(parts[0])
    minor = 0 if missing[1] else int(parts[1])
    patch = 0 if missing[2] else int(parts[2])
    pre = _pre_tuple(m.group(5))
    if pre and any(missing):
        sys.exit(f"unsupported npm version comparator: {text!r} "
                 "(a prerelease cannot sit on a wildcard)")

    if op in (">=", "<=", ">", "<"):
        v = (maj, minor, patch, 0 if pre else 1, pre)
        ops = {
            ">=": lambda w: w >= v,
            "<=": lambda w: w <= v,
            ">": lambda w: w > v,
            "<": lambda w: w < v,
        }
        return ops[op], (v[:3] if pre else None)
    if op == "=":
        if missing[0]:
            return (lambda w: True), None
        if missing[1]:
            # `1` (and `1.x`): every 1.y.z.
            lo, hi = (maj, 0, 0, 1, ()), (maj + 1, 0, 0, 1, ())
            return (lambda w, lo=lo, hi=hi: lo <= w < hi), None
        if missing[2]:
            # `1.2` and `1.2.x`: every 1.2.z.
            lo, hi = (maj, minor, 0, 1, ()), (maj, minor + 1, 0, 1, ())
            return (lambda w, lo=lo, hi=hi: lo <= w < hi), None
        v = (maj, minor, patch, 0 if pre else 1, pre)
        return (lambda w, v=v: w == v), (v[:3] if pre else None)
    # ^ and ~: at least `lo`, below the first version that would break the
    # promise. The 0.0.x special case bumps the patch instead.
    lo = (maj, minor, patch, 0 if pre else 1, pre)
    if op == "^":
        if missing[1] or maj > 0:
            hi = (maj + 1, 0, 0, 1, ())
        elif missing[2] or minor > 0:
            hi = (0, minor + 1, 0, 1, ())
        else:
            hi = (0, 0, patch + 1, 1, ())
    else:
        if missing[1]:
            hi = (maj + 1, 0, 0, 1, ())
        elif maj == 0 and minor == 0:
            hi = (0, 0, patch + 1, 1, ())
        else:
            hi = (maj, minor + 1, 0, 1, ())
    return (lambda w, lo=lo, hi=hi: lo <= w < hi), (lo[:3] if pre else None)


def range_satisfies(version, comparators) -> bool:
    """Does a parsed version satisfy every comparator of the range?"""
    if not all(pred(version) for pred, _ in comparators):
        return False
    if not version[3]:
        return any(anchor == version[:3] for _, anchor in comparators)
    return True


def resolve_npm_version(key: str, decl: dict) -> str:
    """The version a registry declaration resolves to.

    An explicit `npmVersion` is taken as-is (it outranks the constraints).
    Otherwise `npmVersionRange` (node-semver comparators) or
    `npmVersionRegex` (a full match against the version string) filters the
    published versions and the highest survivor wins; with neither, the
    package's `dist-tags.latest` does. Whatever resolves freezes into the
    lock, so builds stay reproducible either way."""
    name = decl["npmName"]
    declared = decl["npmVersion"]
    if declared is not None and declared != "latest":
        if decl.get("npmVersionRange") or decl.get("npmVersionRegex"):
            say(f"  {key}: an explicit npmVersion outranks npmVersionRange/npmVersionRegex")
        return declared
    regex = decl.get("npmVersionRegex")
    range_text = decl.get("npmVersionRange")
    if regex is not None and range_text is not None:
        sys.exit(f"{key}: name ONE of npmVersionRange and npmVersionRegex")
    meta = npm_metadata(name)
    if regex is None and range_text is None:
        version = meta.get("dist-tags", {}).get("latest")
        if not version:
            sys.exit(f"{name} publishes no dist-tags.latest")
        return version
    comparators = None
    if range_text is not None:
        comparators = [parse_comparator(t) for t in range_text.split()]
    candidates = []
    for text in meta.get("versions", {}):
        version = parse_version(text)
        if version is None:
            continue
        if comparators is not None:
            if not range_satisfies(version, comparators):
                continue
        elif re.fullmatch(regex, text) is None:
            continue
        candidates.append((version, text))
    if not candidates:
        want = f"no published version matches {range_text!r}" if comparators \
            else f"no published version matches /{regex}/"
        sys.exit(f"{key}: {want}")
    return max(candidates)[1]


def prefetch(
    url: str, store_name: str | None = None, unpack: bool = False,
) -> tuple[str, Path]:
    """Fetch `url` into the store; return (hash, store path). With `unpack`,
    the hash is of the *unpacked tree* — the same hash fetchFromGitHub wants."""
    args = ["store", "prefetch-file", "--json"]
    if store_name is not None:
        args += ["--name", store_name]
    if unpack:
        args.append("--unpack")
    proc = nix(*args, url)
    if proc.returncode != 0:
        sys.exit(f"cannot fetch {url}:\n{proc.stderr}")
    info = json.loads(proc.stdout)
    return info["hash"], Path(info["storePath"])


def unpack(tarball: Path, dest: Path) -> None:
    dest.mkdir(parents=True)
    subprocess.run(
        ["tar", "xzf", str(tarball), "-C", str(dest), "--strip-components=1"],
        check=True,
    )


def _release_tree(key: tuple[str, str], slot: _TreeSlot) -> None:
    root: Path | None = None
    with _TREE_LOCK:
        slot.refs -= 1
        if slot.refs <= 0:
            if _TREE_CACHE.get(key) is slot:
                del _TREE_CACHE[key]
            if slot.path is not None:
                root = slot.path.parent
    if root is not None:
        shutil.rmtree(root, ignore_errors=True)


def _fetch_curl_tree(url: str) -> tuple[str, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="dsh-plugin-tree-"))
    tarball = tmp / "archive.tar.gz"
    tree = tmp / "tree"
    # Large monorepos can be hundreds of megabytes. Abort a transfer only
    # when it actually stalls (the speed limit), not because it is big;
    # a fixed `--max-time` cut off genuine archives and restarted them from
    # zero. HTTP/1.1 avoids codeload's HTTP/2 stream resets on long downloads.
    proc = curl(
        "--http1.1",
        "--connect-timeout", "20",
        "--retry", "5",
        "--retry-delay", "3",
        "--retry-all-errors",
        "--speed-limit", "1024",
        "--speed-time", "120",
        "-o", str(tarball),
        url,
    )
    if proc.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(
            f"cannot fetch {url}: {(proc.stderr or '').strip()[-400:]}"
        )
    try:
        unpack(tarball, tree)
    except (subprocess.CalledProcessError, OSError) as error:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"cannot unpack {url}: {error}") from error
    tarball.unlink(missing_ok=True)
    hashed = nix("hash", "path", "--type", "sha256", str(tree))
    if hashed.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(
            f"cannot hash the unpacked tree for {url}: {hashed.stderr.strip()[-400:]}"
        )
    return hashed.stdout.strip(), tree


def acquire_tree(url: str, rev: str) -> tuple[str, Path]:
    """Fetch (or share) the unpacked tree for a repository commit."""
    key = (url, rev)
    failed = _TREE_ERRORS.get(key)
    if failed is not None:
        # A monorepo's packages share one tree; retrying the same stalled
        # archive for each of its forty packages would spend the whole run
        # re-failing. The next invocation gets a fresh chance.
        raise failed
    owner = False
    with _TREE_LOCK:
        slot = _TREE_CACHE.get(key)
        if slot is None:
            slot = _TreeSlot()
            _TREE_CACHE[key] = slot
            slot.refs = 1
            owner = True
        else:
            slot.refs += 1
    if owner:
        say(f"  downloading tree {url}")
        try:
            slot.hash, slot.path = _fetch_curl_tree(url)
        except BaseException as error:  # noqa: BLE001 - propagated below
            slot.error = error
            _TREE_ERRORS[key] = error
        finally:
            slot.event.set()
        if slot.error is not None:
            _release_tree(key, slot)
            raise slot.error
        return slot.hash, slot.path

    slot.event.wait()
    if slot.error is not None or slot.path is None or slot.hash is None:
        _release_tree(key, slot)
        raise slot.error or RuntimeError(f"no tree fetched for {url}")
    return slot.hash, slot.path


def prefetch_tree(url: str, store_name: str, rev: str) -> tuple[str, Path]:
    """Fetch a GitHub archive and return the hash of its unpacked tree.

    `fetchFromGitHub` hashes the unpacked tree, not the tarball. The default
    transport is Nix's own prefetcher; `curl` avoids the daemon and shares one
    extracted tree across every plugin of a monorepo.
    """
    if PREFETCH_TRANSPORT != "curl":
        return prefetch(url, store_name, unpack=True)
    hash_, tree = acquire_tree(url, rev)
    key = (url, rev)
    with _TREE_LOCK:
        slot = _TREE_CACHE[key]
    _releases().append((key, slot))
    return hash_, tree


# `dep_hash` outcomes that are not a hash. Both used to be `None`, which made
# "this plugin installs nothing" indistinguishable from "the build died for a
# reason I did not understand" — a pin would then silently stay absent.
NO_DEPS = object()   # the build succeeded: no fetcher, nothing to pin
DEP_FAILED = object()  # the build failed without naming a hash


def run_dep_build(
    key: str, entry: dict, node_bin: str,
    declarations_path: Path, strip: tuple = None,
) -> tuple[int, str, str]:
    """One `nix build` with this key's dependency hashes deliberately wrong.

    Only the hash fields in `strip` are removed from the stub entry; every
    other field of the entry — including hashes to keep, such as a nested
    store's — stays as passed in. The stub carries only this plugin: the
    probe expression selects exactly `.key`, and the builders evaluate
    nothing else. Returns (exit code, stdout, stderr).
    """
    stub_entry = {k: v for k, v in entry.items() if k not in (strip or DEP_HASHES)}
    stub = {
        "version": 1,
        "plugins": {key: stub_entry},
    }
    # Next to the real lock, not in /tmp: a generated `npmLockfile` resolves
    # as `<lock dir>/plugin-locks/…` (mkDshPlugin joins it onto the lock's
    # directory), and the stub build must see the same file the real build
    # will — otherwise the build dies in the source-injection step, before
    # the dependency fetcher can report the hash this function reads back.
    stub_path = LOCK.parent / f".{safe_key(key)}.dep-stub.json"
    with open(stub_path, "w") as f:
        json.dump(stub, f)
    env = {**os.environ, "PATH": f"{node_bin}:{os.environ['PATH']}"}
    # The builders come from the flake root — this checkout, or, under
    # `nix run …#update-plugin-lock`, the flake's own store copy (the script
    # itself is not inside the flake then). The *declarations* stay wherever
    # the caller put them.
    expr = (
        'let f = builtins.getFlake "path:' + str(FLAKE) + '";'
        " pkgs = f.inputs.nixpkgs.legacyPackages.${builtins.currentSystem};"
        f" in (import {FLAKE / 'pkgs' / 'dsh-plugins.nix'} "
        f"{{ inherit pkgs;"
        # `/. + "…"` turns the string back into a *path*: a lock entry that
        # names an npmLockfile makes mkDshPlugin resolve it against
        # `dirOf pluginLock`, which throws unless pluginLock is a path.
        f" pluginLock = /. + {json.dumps(str(stub_path.resolve()))};"
        f" declarations = {json.dumps(str(declarations_path.resolve()))}; }})"
        f".{json.dumps(key)}"
    )
    try:
        proc = subprocess.run(
            ["nix", "--extra-experimental-features", "nix-command flakes",
             "build", "-L", "--no-link", "--keep-going", "--impure",
             "--expr", expr],
            capture_output=True,
            text=True,
            env=env,
        )
    finally:
        os.unlink(stub_path)
    return proc.returncode, proc.stdout, proc.stderr


def _write_dep_fail_log(key: str, out: str, err: str) -> None:
    # A failure here is a puzzle for whoever runs this next; a last-line
    # summary is not enough to solve it. Keep the whole build log next to the
    # lock and say where it went.
    log = LOCK.parent / f".{safe_key(key)}.dep-fail.log"
    log.write_text(out + err)
    say(f"  ! {key}: build failed without naming a hash; full log: {log}")
    say("    " + (err.strip().splitlines() or ["(no output)"])[-1])


def dep_hash(
    key: str, entry: dict, node_bin: str,
    declarations_path: Path, strip: tuple = None,
) -> object:
    """Learn a dependency-store hash from a build with a deliberately wrong one.

    The probe builds exactly this plugin against a stub lock, so no other
    entry is involved. With several fetchers in one build the last `got:`
    line is otherwise some unrelated hash, which silently writes a wrong pin.

    Returns the SRI hash, {NO_DEPS} when the build succeeded (so the plugin
    installs nothing and needs no dependency pin), or {DEP_FAILED} when it
    failed for a reason that is not a hash mismatch.
    """
    rc, out, err = run_dep_build(key, entry, node_bin, declarations_path, strip)
    if rc == 0:
        return NO_DEPS
    found = GOT.findall(out + err)
    if found:
        return found[-1]
    _write_dep_fail_log(key, out, err)
    return DEP_FAILED


_FETCHER_VERSIONS: dict | None = None


def fetcher_versions() -> dict:
    """The tools the dependency fetchers run, plus lib.fakeHash for probes.

    A store hash is a function of the lockfile content AND the versions of
    the package managers that materialize it. Both are recorded next to the
    hashes, so the build-free reuse path can tell a dependency change from a
    nixpkgs bump: when they differ, reuse is refused and the hashes are
    probed again.
    """
    global _FETCHER_VERSIONS
    if _FETCHER_VERSIONS is None:
        proc = nix(
            "eval", "--raw", "--expr",
            # currentSystem + an unlocked path flake: impure by construction.
            'let f = builtins.getFlake "path:' + str(FLAKE) + '";'
            " pkgs = f.inputs.nixpkgs.legacyPackages.${builtins.currentSystem}; in"
            " builtins.toJSON {"
            " pnpm = pkgs.pnpm_11.version;"
            " node = pkgs.nodejs_24.version;"
            " fakeHash = pkgs.lib.fakeHash; }",
            impure=True,
        )
        if proc.returncode != 0:
            sys.exit(f"cannot resolve fetcher versions:\n{proc.stderr}")
        _FETCHER_VERSIONS = json.loads(proc.stdout)
    return _FETCHER_VERSIONS


def fetcher_fingerprint() -> dict:
    """The recorded shape of fetcher_versions() — no probe-only fields."""
    return {k: v for k, v in fetcher_versions().items() if k != "fakeHash"}


_DRV = re.compile(r"fixed-output derivation '([^']+\.drv)'")


def got_by_drv(log: str) -> dict[str, str]:
    """Pair every failing fixed-output derivation with its `got:` hash.

    Nix names the derivation first and prints the hash it produced below.
    When one build deliberately breaks several fetchers at once, this pairing
    — not the last `got:` line — is what tells the pins apart.
    """
    found: dict[str, str] = {}
    current = None
    for line in log.splitlines():
        m = _DRV.search(line)
        if m:
            current = m.group(1)
            continue
        g = GOT.search(line)
        if g and current:
            found[current] = g.group(1)
    return found
def node_bin() -> str:
    proc = nix(
        "build",
        "--no-link",
        "--print-out-paths",
        "--impure",
        "--expr",
        # FLAKE, not REPO: under `nix run` the script lives in a store bin
        # dir, where REPO is nowhere near a flake. The app passes the flake's
        # own store copy as --flake-root; a direct checkout run sets FLAKE to
        # this repo. Either way this is the flake whose nixpkgs the dep-hash
        # builds use, so node must come from the same one.
        'let f = builtins.getFlake "path:' + str(FLAKE) + '"; in '
        "f.inputs.nixpkgs.legacyPackages.${builtins.currentSystem}.nodejs_24",
    )
    if proc.returncode != 0:
        sys.exit(f"cannot resolve nodejs_24 from the flake:\n{proc.stderr}")
    return str(Path(proc.stdout.strip().splitlines()[-1]) / "bin")


def generate_lockfile(
    key: str, source: Path, *, omit_dev: bool = True, tarball: bool = False,
) -> Path | None:
    """A `package-lock.json` for a tree that ships none.

    Registry tarballs pass `tarball=True` and default to `--omit=dev` because
    their build installs only the published runtime tree. A GitHub tree runs
    its build script, so the caller asks for devDependencies too: `npm ci`
    there consumes the complete lockfile.
    """
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "pkg"
        if tarball:
            unpack(source, work)
        else:
            # The fetched Nix tree is read-only in the store. Copy it to a
            # writable scratch directory (preserving symlinks) before npm
            # writes its lockfile and cache bookkeeping.
            shutil.copytree(source, work, symlinks=True)
            for directory, _dirs, files in os.walk(work):
                os.chmod(directory, os.stat(directory).st_mode | stat.S_IWUSR)
                for name in files:
                    path = os.path.join(directory, name)
                    if not os.path.islink(path):
                        os.chmod(path, os.stat(path).st_mode | stat.S_IWUSR)
        # A private cache inside the scratch directory: npm's default
        # (~/.npm/_cacache) is not writable in a sandboxed or read-only home,
        # and a shared cache would make the generated lock depend on whatever
        # happened to be in it already.
        command = [
            "npm", "install", "--package-lock-only", "--ignore-scripts",
            "--legacy-peer-deps",
        ]
        if omit_dev:
            command.append("--omit=dev")
        proc = subprocess.run(
            command,
            cwd=str(work),
            capture_output=True,
            text=True,
            env={**os.environ, "npm_config_cache": str(Path(tmp) / "cache")},
        )
        if proc.returncode != 0:
            tail = proc.stderr.strip().splitlines()[-1:] or ["(no output)"]
            say(f"  ! {key}: cannot resolve its dependency tree: {tail[0]}")
            return None
        out = LOCK_DIR / f"{safe_key(key)}.package-lock.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(json.loads((work / "package-lock.json").read_text()), indent=2) + "\n")
        return out


def github_entry(
    key: str, decl: dict, known: dict | None, node: str | None,
    declarations_path: Path,
) -> dict:
    """A GitHub-tracked plugin: the declaration names the repo (and optionally
    a branch to track); the lock freezes the resolved head — rev, tree hash,
    the version the tree's `package.json` carries and the dependency hash.

    This is the plugin analogue of `pkgs/git.json`: a regeneration, not an
    edit, moves the pin. The dependency hashes are re-derived whenever the
    tree's lockfiles or the fetcher tool versions change — the lock records a
    fingerprint of both, so a HEAD that moved without touching dependencies
    re-pins without a build, while yesterday's hash is never taken on faith.
    """
    gh = normalize_github(decl["github"])
    base = f"https://github.com/{gh['owner']}/{gh['repo']}"
    pinned = gh.get("rev")
    if pinned is not None:
        if not isinstance(pinned, str) or not re.fullmatch(r"[0-9a-f]{40}", pinned):
            sys.exit(f"{key}: github.rev must be a lowercase 40-hex commit SHA, got {pinned!r}")
        rev = pinned
    else:
        ref = f"refs/heads/{gh['branch']}" if gh["branch"] else "HEAD"
        rev = ls_remote(base, ref)
    entry: dict = {"rev": rev}

    # Fast path: if an existing lock entry matches the resolved rev, reuse it
    # (skip the tree hash probe and all dep-hash work). Callers pass this
    # key's existing entry, not the whole plugins map.
    old = known
    # Same rev does not mean the same build inputs: the declaration chooses
    # which package in the tree is the plugin (`packageDir`), whether git
    # submodules come with it (`fetchSubmodules`), and whether a nested pnpm
    # store is needed. Reuse only when every one of those matches. The manifest
    # snapshot must also carry the fields static compatibility requirements
    # derive from; entries written before those fields existed are refreshed
    # once rather than reused without them.
    old_manifest = (old.get("manifest") or { }) if old else { }
    if (
        old
        and old.get("rev") == rev
        and old.get("manifest") is not None
        and old.get("packageDir", "") == (decl.get("packageDir") or "")
        and bool(old.get("fetchSubmodules", False)) == bool(decl.get("fetchSubmodules", False))
        and old.get("nestedPnpmDir") == decl.get("nestedPnpmDir")
        and (decl.get("version") is None or old.get("version") == decl["version"])
        and (not old.get("npmLockfile") or (LOCK.parent / old["npmLockfile"]).is_file())
        and (not decl.get("nestedPnpmDir") or "nestedPnpmDepsHash" in old)
        # Same rev means the same tree — but a nixpkgs bump can change what
        # the fetchers produce from it, so only entries probed under the
        # current tool versions are safe to hand on unexamined.
        and old.get("fetcherVersions") == fetcher_fingerprint()
        and not REFETCH_DEP_HASHES
        and (not old.get("depsPending") or SOURCE_ONLY)
        and isinstance(old_manifest.get("engines"), dict)
        and isinstance(old_manifest.get("peerDependencies"), dict)
        and isinstance(old_manifest.get("peerDependenciesMeta"), dict)
    ):
        old_lockfile = old_manifest.get("lockfile")
        # A lockfile (even one with zero dependencies) makes mkDshPlugin
        # fetch a dependency-store hash, while a tree with dependencies and
        # no lockfile cannot build until the dependency pass resolves one.
        # Entries recorded before this normalization (or by an older
        # source-only run) must not look "resolved" with no hash at all.
        old_needed = (
            "npmDepsHash" if old.get("npmLockfile") or old_lockfile == "npm"
            else "pnpmDepsHash" if old_lockfile == "pnpm"
            else "yarnDepsHash" if old_lockfile == "yarn"
            else None
        )
        needs_source_pending = (
            SOURCE_ONLY
            and not old.get("depsPending")
            and (
                old_needed is not None
                or old_manifest.get("dependencyCount", 0) > 0
            )
            and (old_needed is None or not old.get(old_needed))
        )
        reused = dict(old, depsPending=True) if needs_source_pending else old
        say(f"  {key}: rev unchanged ({rev[:7]}), reusing lock entry")
        return reused
    if decl.get("fetchSubmodules"):
        # prefetch-file cannot fetch git submodules, but fetchFromGitHub with
        # `fetchSubmodules = true` can. Learn the hash the way dep_hash does —
        # let a stub fetch fail and read its `got:` line — then fetch for real
        # to read the tree (version, lockfiles).
        def probe_expr(hash_expr: str) -> str:
            return (
                'let f = builtins.getFlake "path:' + str(FLAKE) + '";'
                " pkgs = f.inputs.nixpkgs.legacyPackages.${builtins.currentSystem}; in "
                f"pkgs.fetchFromGitHub {{ owner = {json.dumps(gh['owner'])};"
                f" repo = {json.dumps(gh['repo'])}; rev = {json.dumps(rev)};"
                f" fetchSubmodules = true; hash = {hash_expr}; }}"
            )

        proc = nix("build", "-L", "--no-link", "--impure",
                   "--expr", probe_expr("pkgs.lib.fakeHash"))
        found = GOT.findall(proc.stdout + proc.stderr)
        if not found:
            sys.exit(f"{key}: cannot probe the {gh['owner']}/{gh['repo']} tree "
                     f"hash (does {gh['repo']} exist?):\n{proc.stderr}")
        hash_ = found[-1]
        proc = nix("build", "-L", "--no-link", "--print-out-paths",
                   "--impure", "--expr", probe_expr(json.dumps(hash_)))
        if proc.returncode != 0:
            sys.exit(f"{key}: cannot fetch {gh['owner']}/{gh['repo']} at "
                     f"{rev[:7]}:\n{proc.stderr}")
        tree = Path(proc.stdout.strip().splitlines()[-1])
    else:
        hash_, tree = prefetch_tree(
            f"{base}/archive/{rev}.tar.gz",
            store_name=f"{gh['repo']}-{rev[:7]}.tar.gz",
            rev=rev,
        )
    entry["hash"] = hash_
    if decl.get("packageDir"):
        entry["packageDir"] = decl["packageDir"]
    if decl.get("fetchSubmodules"):
        entry["fetchSubmodules"] = True
    if decl.get("nestedPnpmDir"):
        entry["nestedPnpmDir"] = decl["nestedPnpmDir"]

    package_dir = decl.get("packageDir") or ""
    root = tree / package_dir if package_dir else tree
    # Make the lock the authority: if the declaration does not supply a version,
    # and the lock entry has one, use the lock's version. Otherwise, if the
    # tree's package.json has no version and the declaration does not either,
    # fail loudly rather than silently substituting "0.0.0".
    manifest = json.loads((root / "package.json").read_text())
    # Record the manifest fields mkDshPlugin normally reads through an
    # import-from-derivation build. With this in the lock, evaluating the
    # package (including the flake's foreign-system outputs) needs no IFD.
    locks = {
        "pnpm-lock.yaml": "pnpmDepsHash",
        "package-lock.json": "npmDepsHash",
        "yarn.lock": "yarnDepsHash",
    }
    # A workspace member does not have to sit directly under the repository
    # root: a monorepo may keep its workspace root in a subdirectory (for
    # example `plugins/`). Find the nearest ancestor of the package (including
    # itself) that ships a lockfile, and record that as the build's source root
    # so mkDshPlugin sees package.json and its lockfile together.
    workspace_dir = ""
    candidates = []
    current = package_dir
    while True:
        candidates.append(current)
        if not current:
            break
        parent = posixpath.dirname(current)
        if parent == current:
            break
        current = parent
    for candidate in candidates:
        base = tree / candidate if candidate else tree
        if any((base / f).is_file() for f in locks):
            workspace_dir = candidate
            break
    lock_root = tree / workspace_dir if workspace_dir else tree
    lockfile_kind = next((kind for f, kind in [("pnpm-lock.yaml", "pnpm"), ("package-lock.json", "npm"), ("yarn.lock", "yarn")] if (lock_root / f).is_file()), None)
    deps = manifest.get("dependencies")
    dev_deps = manifest.get("devDependencies")
    scripts = manifest.get("scripts")
    has_deps = (
        isinstance(deps, dict) and bool(deps)
        or isinstance(dev_deps, dict) and bool(dev_deps)
    )
    if lockfile_kind is None and has_deps and not SOURCE_ONLY:
        # A GitHub tree without a lockfile cannot install its declared ranges
        # offline. Resolve them once here, next to the lock (like generated
        # registry-tarball locks) and inject the result into the fetched tree
        # at build time. Isolate the package being built: without an existing
        # workspace lock, a nested packageDir becomes the build root.
        workspace_dir = package_dir
        lock_root = tree / workspace_dir if workspace_dir else tree
        generated = generate_lockfile(key, lock_root, omit_dev=False)
        if generated is None:
            sys.exit(
                f"{key}: github plugin {gh['owner']}/{gh['repo']} declares "
                "dependencies but ships no lockfile and npm could not resolve "
                "its dependency tree"
            )
        entry["npmLockfile"] = str(generated.relative_to(LOCK.parent))
        lockfile_kind = "npm"
    if workspace_dir:
        entry["workspaceDir"] = workspace_dir
    pnpm_auto_install_peers = None
    if lockfile_kind == "pnpm":
        m = re.search(
            r"^[ \t]*autoInstallPeers:[ \t]*(true|false)[ \t]*$",
            (lock_root / "pnpm-lock.yaml").read_text(),
            re.MULTILINE,
        )
        if m:
            pnpm_auto_install_peers = m.group(1) == "true"
    # The builder's only use of the raw npm lockfile is deciding whether a
    # platform-specific binary needs --force on this system. Record the cpu/os
    # constraints in the manifest snapshot so a fetched tree never needs an
    # import-from-derivation read of package-lock.json (which would also fail
    # on a foreign system).
    npm_lock_platform_entries = []
    if lockfile_kind == "npm":
        npm_lock_data = None
        if entry.get("npmLockfile"):
            npm_lock_data = json.loads((LOCK.parent / entry["npmLockfile"]).read_text())
        elif (lock_root / "package-lock.json").is_file():
            npm_lock_data = json.loads((lock_root / "package-lock.json").read_text())
        if isinstance(npm_lock_data, dict):
            for item in (npm_lock_data.get("packages") or {}).values():
                if not isinstance(item, dict) or item.get("optional"):
                    continue
                if "cpu" not in item and "os" not in item:
                    continue
                cpu = item.get("cpu") or []
                oses = item.get("os") or []
                if isinstance(cpu, str):
                    cpu = [cpu]
                if isinstance(oses, str):
                    oses = [oses]
                npm_lock_platform_entries.append({"cpu": cpu, "os": oses})
    entry["manifest"] = {
        "name": manifest.get("name") if isinstance(manifest.get("name"), str) else None,
        "version": manifest.get("version") if isinstance(manifest.get("version"), str) else None,
        "description": manifest.get("description") if isinstance(manifest.get("description"), str) else "",
        "hasBuildScript": isinstance(scripts, dict) and bool(scripts.get("build")),
        "lockfile": lockfile_kind,
        "dependencyCount": (len(deps) if isinstance(deps, dict) else 0)
            + (len(dev_deps) if isinstance(dev_deps, dict) else 0),
        "runtimeDependencyCount": len(deps) if isinstance(deps, dict) else 0,
        "pnpmAutoInstallPeers": pnpm_auto_install_peers,
        "npmLockPlatformEntries": npm_lock_platform_entries,
        # Static compatibility requirements are derived from these fields at
        # evaluation time, so a fetched tree never needs an IFD package.json
        # read to prove it admits a harness version.
        "engines": manifest.get("engines") if isinstance(manifest.get("engines"), dict) else {},
        "peerDependencies": manifest.get("peerDependencies") if isinstance(manifest.get("peerDependencies"), dict) else {},
        "peerDependenciesMeta": manifest.get("peerDependenciesMeta") if isinstance(manifest.get("peerDependenciesMeta"), dict) else {},
    }
    if decl.get("version") is not None:
        entry["version"] = decl["version"]
    elif old and "version" in old:
        entry["version"] = old["version"]
    elif manifest.get("version") is not None:
        entry["version"] = manifest["version"]
    else:
        # No version anywhere — the lock still pins HEAD rev + source hash;
        # version stays null and consumers must not assume semver metadata.
        entry["version"] = None

    # A tree with dependencies either shipped a lockfile or just got one
    # generated above. Anything left here would fail the builder's assert.
    has_lock = lockfile_kind is not None
    if has_deps and not has_lock and not SOURCE_ONLY:
        sys.exit(
            f"{key}: github plugin {gh['owner']}/{gh['repo']} declares "
            "dependencies but has no dependency lockfile"
        )
    nd = decl.get("nestedPnpmDir")
    if nd and not (tree / nd / "pnpm-lock.yaml").is_file():
        sys.exit(
            f"{key}: nestedPnpmDir {nd!r} ships no pnpm-lock.yaml; the "
            "build's nested offline install would have nothing to resolve."
        )

    # A store hash is a function of the lockfile content and the fetcher tool
    # versions, so fingerprint exactly those. When the fingerprint matches the
    # recorded one, the pinned hashes are still true — reuse them without any
    # build. This is the common case for a plugin tracking a HEAD that moved
    # without touching dependencies, and it is what keeps regeneration cheap.
    lock_hashes: dict = {}
    for lock in locks:
        p = lock_root / lock
        if p.is_file():
            hash_key = f"{workspace_dir}/{lock}" if workspace_dir else lock
            lock_hashes[hash_key] = hashlib.sha256(p.read_bytes()).hexdigest()
    if entry.get("npmLockfile"):
        generated = LOCK.parent / entry["npmLockfile"]
        hash_key = f"{workspace_dir}/package-lock.json" if workspace_dir else "package-lock.json"
        lock_hashes[hash_key] = hashlib.sha256(generated.read_bytes()).hexdigest()
    if nd:
        lock_hashes[f"{nd}/pnpm-lock.yaml"] = hashlib.sha256(
            (tree / nd / "pnpm-lock.yaml").read_bytes()
        ).hexdigest()

    if entry.get("npmLockfile"):
        lock_field = "npmDepsHash"
    elif lockfile_kind is not None:
        lock_field = next(fl for f, fl in locks.items() if (lock_root / f).is_file())
    else:
        lock_field = None
    needed = [lock_field] if lock_field is not None else []
    if entry.get("npmLockfile") and "npmDepsHash" not in needed:
        needed.append("npmDepsHash")
    if nd:
        needed.append("nestedPnpmDepsHash")
    fingerprint = fetcher_fingerprint()
    if (
        not REFETCH_DEP_HASHES
        and lock_hashes
        and (old or {}).get("lockHashes") == lock_hashes
        and (old or {}).get("fetcherVersions") == fingerprint
        and all(old.get(n) for n in needed)
    ):
        for n in needed:
            entry[n] = old[n]
        entry["lockHashes"] = lock_hashes
        entry["fetcherVersions"] = fingerprint
        say(f"  {key}: lockfiles unchanged, reusing dep hashes (no build)")
        return entry

    if SOURCE_ONLY and (has_lock or has_deps):
        entry["depsPending"] = True

    if has_lock and node is not None and not SOURCE_ONLY:
        if nd:
            # One build breaks BOTH fetchers at once — they download in
            # parallel inside it, which halves the wall time — and the hashes
            # are attributed by derivation name (got_by_drv). The nested
            # fetcher cannot even evaluate without a hash in its lock entry,
            # so the stub carries fakeHash for it and nothing for the outer
            # one: both fail with a `got:` line each.
            entry["nestedPnpmDepsHash"] = fetcher_versions()["fakeHash"]
            outer_field = lock_field
            # strip only the OUTER hash: the nested fakeHash above must stay,
            # or the builders refuse to evaluate at all (no nested pin yet).
            rc, out, err = run_dep_build(
                key, entry, node, declarations_path,
                strip=(outer_field,),
            )
            if rc == 0:
                say(f"  {key}: installs nothing; no dependency hashes to pin")
            else:
                pairs = got_by_drv(out + err)
                nested = [h for d, h in pairs.items() if "nested-store" in d]
                outer = [
                    h for d, h in pairs.items()
                    if "nested-store" not in d
                    and re.search(r"-(pnpm|npm|yarn)-deps\.drv$", d)
                ]
                if len(nested) != 1 or len(outer) != 1:
                    _write_dep_fail_log(key, out, err)
                    sys.exit(
                        f"{key}: could not attribute its dependency-store "
                        "hashes (nested + outer); full log next to the lock"
                    )
                entry["nestedPnpmDepsHash"] = nested[0]
                entry[outer_field] = outer[0]
        else:
            found = dep_hash(key, entry, node, declarations_path)
            if found is DEP_FAILED:
                sys.exit(f"{key}: could not determine its dependency-store hash")
            if found is not NO_DEPS and lock_field is not None:
                entry[lock_field] = found

    entry["lockHashes"] = lock_hashes
    entry["fetcherVersions"] = fingerprint
    return entry


def registry_entry(
    key: str, decl: dict, known: dict | None, node: str | None,
    declarations_path: Path,
) -> dict:
    name = decl["npmName"]
    version = resolve_npm_version(key, decl)
    url = tarball_url(name, version)
    entry: dict = {"version": version}

    # Fast path: if the lock already pins this exact version, reuse the entry.
    # Skips the tarball prefetch and all dep-hash work. Callers pass this
    # key's existing entry, not the whole plugins map.
    old = known
    if old and old.get("version") == version:
        say(f"  {key}: version unchanged ({version}), reusing lock entry")
        return old

    hash_, tarball = prefetch(url, f"{name.rsplit('/', 1)[-1]}-{version}.tgz")
    entry["hash"] = hash_

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "pkg"
        unpack(tarball, work)
        manifest = json.loads((work / "package.json").read_text())
        ships_lock = any((work / f).exists() for f in NPM_LOCKFILES)
    needs_tree = bool(manifest.get("dependencies"))
    if not needs_tree:
        return entry

    if not ships_lock:
        generated = generate_lockfile(key, tarball, tarball=True)
        if generated is not None:
            entry["npmLockfile"] = str(generated.relative_to(LOCK.parent))
    if node is not None:
        found = dep_hash(key, entry, node, declarations_path)
        if found is DEP_FAILED:
            sys.exit(f"{key}: could not determine its dependency-store hash")
        if found is not NO_DEPS:
            entry["npmDepsHash"] = found
    return entry


def source_entry(
    key: str, decl: dict, known: dict | None, node: str | None,
    declarations_path: Path,
) -> dict:
    """A source plugin keeps its fetcher; only the dependency hash is ours."""
    source = Path(decl["source"])
    root = source / decl["packageDir"] if decl.get("packageDir") else source
    locks = {
        "pnpm-lock.yaml": "pnpmDepsHash",
        "package-lock.json": "npmDepsHash",
        "yarn.lock": "yarnDepsHash",
    }
    # Keep the previous hashes only as a fallback for the probe stub below.
    entry = {k: v for k, v in (known or {}).items() if k in DEP_HASHES}
    has_lock = any((source / f).is_file() for f in locks)
    if has_lock and node is not None and not any(entry.values()):
        found = dep_hash(key, entry, node, declarations_path)
        if found is DEP_FAILED:
            sys.exit(f"{key}: could not determine its dependency-store hash")
        if found is not NO_DEPS:
            field = next(field for f, field in locks.items() if (source / f).is_file())
            entry[field] = found
    if root.is_dir():
        manifest = json.loads((root / "package.json").read_text())
        entry.setdefault("version", manifest.get("version", "0.0.0"))
        deps = manifest.get("dependencies")
        dev_deps = manifest.get("devDependencies")
        has_deps = (
            isinstance(deps, dict) and bool(deps)
            or isinstance(dev_deps, dict) and bool(dev_deps)
        )
        if SOURCE_ONLY and has_lock and not any(entry.values()):
            entry["depsPending"] = True
    return entry


def main() -> None:
    global LOCK, LOCK_DIR, DECLARATIONS, FLAKE
    parser = argparse.ArgumentParser(description="Regenerate the dsh plugin lock.")
    parser.add_argument("--check", action="store_true",
                        help="report drift and exit 1 instead of rewriting")
    parser.add_argument("--online", action="store_true",
                        help="with --check: refetch tarballs to compare hashes")
    parser.add_argument("--declarations", type=Path, default=None,
                        help="declarations file to resolve (default: this repo's catalog)")
    parser.add_argument("--lock", type=Path, default=None,
                        help="lock file to write (default: this repo's; generated "
                             "package-lock trees land next to it)")
    parser.add_argument("--flake-root", type=Path, default=FLAKE,
                        help="the flake whose plugin builders the resolution builds "
                             "against (default: this repo)")
    parser.add_argument("--only", metavar="KEY[,KEY…]", default=None,
                        help="resolve only these declarations (comma-separated); "
                             "everything else keeps its lock entry")
    parser.add_argument("--jobs", type=int, default=None,
                        help="how many dependency-hash probes to run side by side "
                             "(default: 4, or DSH_LOCK_JOBS)")
    parser.add_argument("--refetch-dep-hashes", action="store_true",
                        help="ignore recorded lockfile fingerprints and re-derive "
                             "every dependency-store hash")
    parser.add_argument("--source-only", action="store_true",
                        help="pin Git trees and manifests only; record "
                             "`depsPending` instead of probing npm/pnpm")
    parser.add_argument("--transport", choices=("nix", "curl"), default="nix",
                        help="archive transport for Git trees (default: nix)")
    parser.add_argument("--max-seconds", type=int, default=None,
                        help="stop scheduling new entries after this many seconds "
                             "(CI budget; the lock is checkpointed)")
    args = parser.parse_args()
    # Path defaults anchor to *this checkout* — but under `nix run
    # …#update-plugin-lock` the script file lives in the store, where
    # `__file__` is nowhere near a flake, so anchor to the caller's working
    # directory instead (which is the checkout, in-repo, and a downstream's
    # own root when they run the app from theirs).
    base = REPO if (REPO / "flake.nix").is_file() else Path.cwd()
    DECLARATIONS = args.declarations or base / "pkgs" / "dsh-plugin-catalog.nix"
    LOCK = args.lock or base / "pkgs" / "plugins.lock.json"
    LOCK_DIR = LOCK.parent / "plugin-locks"
    FLAKE = args.flake_root

    global REFETCH_DEP_HASHES, SOURCE_ONLY, PREFETCH_TRANSPORT
    REFETCH_DEP_HASHES = args.refetch_dep_hashes
    SOURCE_ONLY = args.source_only
    PREFETCH_TRANSPORT = args.transport

    decls = declarations(DECLARATIONS)
    if args.only:
        wanted = [k.strip() for k in args.only.split(",") if k.strip()]
        unknown = [k for k in wanted if k not in decls]
        if unknown:
            sys.exit(f"--only: no declaration named {', '.join(unknown)}")
        decls = {k: d for k, d in decls.items() if k in wanted}
    old = json.loads(LOCK.read_text()) if LOCK.is_file() else {"version": 1, "plugins": {}}
    old_plugins = old.get("plugins", {})

    old_skipped = old.get("skipped", {})
    if not isinstance(old_skipped, dict):
        sys.exit(f"{LOCK}: `skipped` must be an object")

    if args.check:
        stale = 0
        for key, decl in decls.items():
            entry = old_plugins.get(key)
            if key in old_skipped:
                if entry is not None:
                    say(f"  {key:<28} is both pinned and skipped in the lock")
                    stale += 1
                continue
            if entry is None:
                say(f"  {key:<28} has no lock entry")
                stale += 1
                continue
            if decl.get("github"):
                if decl.get("nestedPnpmDir") and "nestedPnpmDepsHash" not in entry:
                    say(f"  {key:<28} entry has no `nestedPnpmDepsHash`")
                    stale += 1
                for field in ("rev", "hash", "version", "manifest"):
                    if field not in entry:
                        say(f"  {key:<28} entry has no `{field}`")
                        stale += 1
                manifest = entry.get("manifest")
                if isinstance(manifest, dict) and not entry.get("depsPending"):
                    needed = []
                    if entry.get("npmLockfile") or manifest.get("lockfile") == "npm":
                        needed.append("npmDepsHash")
                    elif manifest.get("lockfile") == "pnpm":
                        needed.append("pnpmDepsHash")
                    elif manifest.get("lockfile") == "yarn":
                        needed.append("yarnDepsHash")
                    for field in needed:
                        if field not in entry:
                            say(f"  {key:<28} entry has no `{field}`")
                            stale += 1
                if args.online and "rev" in entry:
                    gh = normalize_github(decl["github"])
                    base = f"https://github.com/{gh['owner']}/{gh['repo']}"
                    if gh.get("rev") is not None:
                        head = gh["rev"]
                    else:
                        ref = f"refs/heads/{gh['branch']}" if gh["branch"] else "HEAD"
                        head = ls_remote(base, ref)
                    if head != entry["rev"]:
                        say(f"  {key:<28} tracked head moved")
                        say(f"    recorded: {entry['rev']}")
                        say(f"    expected: {head}")
                        stale += 1
            elif decl["npmName"]:
                for field in ("version", "hash"):
                    if field not in entry:
                        say(f"  {key:<28} entry has no `{field}`")
                        stale += 1
                declared = decl["npmVersion"]
                if declared is not None and declared != "latest":
                    # mkDshPlugin lets an explicit version win over the lock,
                    # so a moved declaration builds against the OLD tarball
                    # hash and fails loudly; catch it here instead.
                    if entry.get("version") != declared:
                        say(f"  {key:<28} declaration pins {declared}, "
                            f"lock has {entry.get('version')}")
                        stale += 1
                elif args.online and "version" in entry:
                    want = resolve_npm_version(key, decl)
                    if want != entry["version"]:
                        say(f"  {key:<28} resolution moved")
                        say(f"    recorded: {entry['version']}")
                        say(f"    expected: {want}")
                        stale += 1
                if args.online and "version" in entry:
                    url = tarball_url(decl["npmName"], entry["version"])
                    want, _ = prefetch(url)
                    if want != entry.get("hash"):
                        say(f"  {key:<28} tarball hash is stale")
                        say(f"    recorded: {entry.get('hash')}")
                        say(f"    expected: {want}")
                        stale += 1
            lockfile = entry.get("npmLockfile")
            if lockfile and not (LOCK.parent / lockfile).is_file():
                say(f"  {key:<28} names a missing lockfile: {lockfile}")
                stale += 1
        for key in old_plugins:
            if key not in decls:
                say(f"  {key:<28} lock entry has no declaration")
                stale += 1
        for key in old_skipped:
            if key not in decls:
                say(f"  {key:<28} skipped marker has no declaration")
                stale += 1
        if stale:
            sys.exit(f"\n{stale} lock entr{'y' if stale == 1 else 'ies'} out of date;"
                     " run ./scripts/lock-dsh-plugins.py")
        print("lock is up to date")
        return

    # Source-only runs never touch the dependency fetchers, so they do not
    # need the Node toolchain evaluated (which is itself a store build).
    node = None if SOURCE_ONLY else node_bin()
    if node is not None:
        os.environ["PATH"] = f"{node}:{os.environ['PATH']}"

    def one(key: str, decl: dict) -> dict:
        known = old_plugins.get(key)
        before = len(_TEMP_DIRS)
        try:
            if decl.get("github"):
                return github_entry(key, decl, known, node, DECLARATIONS)
            if decl["npmName"]:
                return registry_entry(key, decl, known, node, DECLARATIONS)
            return source_entry(key, decl, known, node, DECLARATIONS)
        finally:
            for tmp in _TEMP_DIRS[before:]:
                shutil.rmtree(tmp, ignore_errors=True)
            del _TEMP_DIRS[before:]

    def release_trees() -> None:
        for cache_key, slot in _releases():
            _release_tree(cache_key, slot)
        _releases().clear()

    # Dependency probes are independent fixed-output builds; run them side by
    # side. A catalog that changed one plugin is bottlenecked by that plugin
    # either way — a mixed one stops paying the sum of all of them.
    jobs = args.jobs or int(os.environ.get("DSH_LOCK_JOBS", "4"))

    # The curl transport shares one extracted tree per repository commit. A
    # monorepo's plugins therefore run as one work item: keeping the tree
    # pinned while the group is processed is not left to timing between a
    # bounded thread pool's submissions (which could evict the tree and
    # re-download a small archive between packages). Ordering does not affect
    # the lock (it is written sorted).
    if PREFETCH_TRANSPORT == "curl":
        grouped: dict[str, list[tuple[str, dict]]] = {}
        rest: list[tuple[str, dict]] = []
        for key, decl in decls.items():
            gh_decl = decl.get("github")
            if not gh_decl:
                rest.append((key, decl))
                continue
            gh = normalize_github(gh_decl)
            grouped.setdefault(f"{gh['owner']}/{gh['repo']}", []).append((key, decl))
        work: list[list[tuple[str, dict]]] = [
            sorted(grouped[repo]) for repo in sorted(grouped)
        ]
        work.extend([[item] for item in rest])
    else:
        work = [[item] for item in decls.items()]
    result: dict[str, dict] = {}
    skipped: dict[str, str] = {}

    def run_group(items: list[tuple[str, dict]]) -> list[tuple[str, dict | None, BaseException | None]]:
        outcomes: list[tuple[str, dict | None, BaseException | None]] = []
        try:
            for key, decl in items:
                try:
                    entry = one(key, decl)
                except (Exception, SystemExit) as error:
                    outcomes.append((key, None, error))
                else:
                    outcomes.append((key, entry, None))
        finally:
            release_trees()
        return outcomes

    def record(key: str, entry: dict | None, error: BaseException | None) -> None:
        if error is not None:
            skipped[key] = reason_of(error)
            say(f"  skipped {key}: {skipped[key]}")
            return
        assert entry is not None
        result[key] = entry
        print(f"  {key:<28} {entry.get('version', '?')}")
        if len(result) % 100 == 0:
            write_lock(result, skipped)

    def write_lock(current: dict[str, dict], current_skipped: dict[str, str]) -> None:
        """Write atomically, so a killed full-catalog run leaves a usable
        checkpoint instead of a truncated JSON file. The next run reuses every
        completed entry through the normal fast path."""
        doc = {
            "_comment": (
                "Generated by scripts/lock-dsh-plugins.py from "
                f"{DECLARATIONS.name}. Never edit by hand: bump the declaration, "
                "then regenerate."
            ),
            "version": 1,
            "plugins": current,
        }
        if current_skipped:
            doc["skipped"] = current_skipped
        tmp = LOCK.with_name(f".{LOCK.name}.tmp")
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, LOCK)

    # --only resolves a subset: everything else keeps its previous entry (or
    # skipped marker) instead of disappearing from the lock.
    if args.only:
        all_keys = old_plugins.keys() | old_skipped.keys()
        for key in all_keys:
            if key not in wanted:
                if key in old_plugins:
                    result[key] = old_plugins[key]
                elif key in old_skipped:
                    skipped[key] = str(old_skipped[key])

    def reason_of(error: BaseException) -> str:
        text = " ".join(str(error).split())
        if not text:
            text = type(error).__name__
        return text[:1000]

    started = time.monotonic()
    budget_hit = False

    def within_budget() -> bool:
        nonlocal budget_hit
        if args.max_seconds is None:
            return True
        if time.monotonic() - started >= args.max_seconds:
            budget_hit = True
            return False
        return True

    if jobs <= 1:
        for group in work:
            if not within_budget():
                break
            for key, entry, error in run_group(group):
                record(key, entry, error)
    else:
        from concurrent.futures import FIRST_COMPLETED, wait

        # Keep only `jobs` work items alive: submitting the whole catalog at
        # once was fine for a handful, but a topic-sized catalog with a time
        # budget has to stop scheduling when the budget expires, and a huge
        # pending queue would also delay writing a checkpoint.
        pending: dict = {}
        remaining = iter(work)
        exhausted = False

        def fill() -> None:
            nonlocal exhausted
            while not exhausted and len(pending) < jobs:
                if not within_budget():
                    exhausted = True
                    break
                try:
                    group = next(remaining)
                except StopIteration:
                    exhausted = True
                    break
                pending[pool.submit(run_group, group)] = group

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            fill()
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done:
                    group = pending.pop(fut)
                    try:
                        outcomes = fut.result()
                    except BaseException as error:  # noqa: BLE001
                        outcomes = [(key, None, error) for key, _ in group]
                    for key, entry, error in outcomes:
                        record(key, entry, error)
                # If the budget expired while these were running, `fill()`
                # stops scheduling new entries and this drains the in-flight
                # ones before returning. That leaves a clean checkpoint.
                fill()

    if budget_hit:
        # Preserve every entry this run did not reach: a CI budget is not a
        # declaration removal. The next run resumes from the same lock.
        for key in decls:
            if key in result or key in skipped:
                continue
            if key in old_plugins:
                result[key] = old_plugins[key]
            elif key in old_skipped:
                skipped[key] = str(old_skipped[key])
        say(f"  stopped at the {args.max_seconds}s budget; unfinished entries kept")

    # Sorted, so regenerating an unchanged catalog is a no-op diff. Unsorted
    # output made every run look like a change and hid real ones.
    write_lock(result, skipped)

    # Drop generated lockfiles no entry names any more (a plugin that moved to
    # an upstream lockfile or was dropped from the catalog).
    referenced = {
        (LOCK.parent / entry["npmLockfile"]).resolve()
        for entry in result.values()
        if entry.get("npmLockfile")
    }
    if LOCK_DIR.is_dir():
        for path in sorted(LOCK_DIR.glob("*.package-lock.json")):
            if path.resolve() not in referenced:
                path.unlink()
                say(f"  removed unused generated lockfile {path}")
    try:
        where = LOCK.relative_to(REPO)
    except ValueError:
        where = LOCK  # a downstream lock lives outside this checkout
    extra = f" ({len(skipped)} skipped)" if skipped else ""
    say(f"wrote {where} with {len(result)} entries{extra}")


if __name__ == "__main__":
    main()
