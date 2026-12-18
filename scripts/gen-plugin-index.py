#!/usr/bin/env python3
"""Build a Discover (plugin market format 1) index from GitHub topic dsh-plugins.

The GitHub topic `dsh-plugins` is open to everyone: some repositories carry
the topic without being DSH plugins, some are private workspace roots, and
some publish a package.json that *claims* a bundle while its patch files are
missing or empty. A repository only becomes an entry here when a package in
its default-branch tree:

  * is not `"private": true`,
  * has a valid npm package name and exact SemVer version,
  * declares `dsh.bundle.patch` as a path or a non-empty list of paths, and
  * every declared patch file exists inside that package and is non-empty
    (comments-only counts as empty — dsh refuses such a patch layer at boot).

The output is the official DSH plugin market index format 1 (the same
document Discover reads): `scripts/check-plugin-index.py` validates it,
`pkgs/dsh-plugin-index-declarations.nix` turns its pinned Git sources into
Nix declarations, and `pkgs/dsh-plugin-catalog.nix` merges them with the
hand-maintained fixtures for the plugin lock/builders. The scanner is
deliberately standalone so it can move to a separate public catalog repository
and this flake can keep consuming a published index.

Usage:
    ./scripts/gen-plugin-index.py --output pkgs/plugins.index.json

Environment:
    GITHUB_TOKEN / GH_TOKEN   raises the GitHub API limit; recommended in CI.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import http.client
import json
import os
import posixpath
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOPIC = "dsh-plugins"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
SCAN_DEPTH = 3
SKIPPED_DIRECTORIES = {"node_modules", "test", "tests", "fixtures", "examples", "example"}

PACKAGE_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._@+-]+$")
DSH_PEER = re.compile(r"^@deepseek-ai/dsh(?:-|$)")
CURRENT_DSH = {"workspace:*", "workspace:^", "workspace:~"}
HTTP_URL = re.compile(r"^https?://", re.IGNORECASE)
LANGUAGE_ID = re.compile(r"^[a-z]{2,8}(?:-[a-z0-9]{1,8})*$")

_print_lock = threading.Lock()
_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}


def say(*args: object) -> None:
    with _print_lock:
        print(*args, file=sys.stderr)


def is_object(value: object) -> bool:
    return isinstance(value, dict)


def is_bundle(manifest: object) -> bool:
    if not is_object(manifest):
        return False
    dsh = manifest.get("dsh")
    if not is_object(dsh):
        return False
    bundle = dsh.get("bundle")
    if not is_object(bundle):
        return False
    patch = bundle.get("patch")
    if isinstance(patch, str):
        return bool(patch.strip())
    return (
        isinstance(patch, list)
        and bool(patch)
        and all(isinstance(p, str) and p.strip() for p in patch)
    )


def is_private(manifest: object) -> bool:
    return is_object(manifest) and manifest.get("private") is True


def bundle_patches(manifest: dict) -> list[str]:
    bundle = ((manifest.get("dsh") or {}).get("bundle") or {})
    patch = bundle.get("patch")
    if isinstance(patch, str):
        return [patch]
    if isinstance(patch, list) and all(isinstance(p, str) for p in patch):
        return patch
    return []


def valid_package_dir(directory: str) -> bool:
    return all(
        segment not in (".", "..") and PATH_SEGMENT.match(segment) is not None
        for segment in directory.split("/")
    )


def normalize_patch_path(package_dir: str, patch: str) -> str | None:
    """Return a repo-relative POSIX path, or None when it leaves the package."""
    if not patch or patch.startswith("/") or "\x00" in patch:
        return None
    rel = posixpath.normpath(posixpath.join(package_dir, patch) if package_dir else patch)
    if rel in (".", "..") or rel.startswith("../"):
        return None
    if package_dir and rel != package_dir and not rel.startswith(package_dir + "/"):
        return None
    return rel


def valid_package_name(name: object) -> bool:
    return isinstance(name, str) and 0 < len(name) <= 214 and PACKAGE_NAME.match(name) is not None


def valid_semver(version: object) -> bool:
    return isinstance(version, str) and SEMVER.match(version) is not None


def text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def trims(value: object) -> str | None:
    t = text(value)
    return t.strip() if t is not None else None


def http_get(
    url: str, *, token: str | None, binary: bool = False, cache_ttl: float = 0.0,
    cache: bool = True, total_timeout: float = 120.0, attempts: int = 6,
):
    """GET a URL. Returns None on 404/410; raises on other permanent errors.

    Transient 5xx/429, malformed or truncated responses and GitHub's primary
    rate-limit 403 wait and retry. The result is cached in memory for the
    lifetime of one process so a repository with several packages is not
    downloaded repeatedly; large API payloads opt out with `cache=False`.
    `total_timeout` bounds one attempt even when bytes trickle in slowly.

    curl (HTTP/2 with in-process retries) is preferred when available: under
    concurrency it survives the TLS resets and half-open connections that
    urllib stalls on. The urllib path stays as a portable fallback.
    """
    key = url
    if cache:
        with _cache_lock:
            hit = _cache.get(key)
        if hit is not None:
            stored_at, value = hit
            if cache_ttl <= 0 or time.monotonic() - stored_at <= cache_ttl:
                return value

    headers = {"User-Agent": "deepseek-harnix-plugin-index", "Accept": "application/json"}
    if token and API in url:
        headers["Authorization"] = f"Bearer {token}"
    rate_waits = 0

    if shutil.which("curl"):
        command = [
            "curl", "-sS", "--connect-timeout", "8",
            "--max-time", str(max(5, min(25, int(total_timeout)))),
            "--retry", "3", "--retry-all-errors", "--retry-delay", "1",
            "-w", "\n%{http_code}",
        ]
        for name, value in headers.items():
            command += ["-H", f"{name}: {value}"]
        command.append(url)
        curl_attempt = 0
        while True:
            curl_attempt += 1
            try:
                proc = subprocess.run(command, capture_output=True, timeout=max(10, total_timeout + 15))
            except (subprocess.TimeoutExpired, OSError):
                if curl_attempt >= min(attempts, 3):
                    # curl gave up at the transport layer; let the urllib
                    # fallback below try before failing the request.
                    break
                time.sleep(min(10.0, 1.5 ** curl_attempt))
                continue
            if proc.returncode == 0 and b"\n" in proc.stdout:
                body, status_raw = proc.stdout.rsplit(b"\n", 1)
                try:
                    status = int(status_raw)
                except ValueError:
                    status = -1
                if status in (404, 410):
                    value = None
                elif 200 <= status < 300:
                    try:
                        value = body if binary else body.decode("utf-8")
                    except UnicodeDecodeError as error:
                        raise RuntimeError(f"cannot decode {url.split('?')[0]} as UTF-8") from error
                elif status in (403, 429):
                    rate_waits += 1
                    if rate_waits > 5:
                        raise RuntimeError(f"GitHub rate limit persisted on {url.split('?')[0]}")
                    wait = 62.0 if status == 429 or "search" in url else 20.0
                    say(f"  rate limit on {url.split('?')[0]}; waiting {wait:.0f}s")
                    time.sleep(wait)
                    continue
                elif status >= 500:
                    if curl_attempt >= max(2, min(attempts, 4)):
                        raise RuntimeError(f"cannot fetch {url.split('?')[0]}: HTTP {status}")
                    time.sleep(min(15.0, 1.5 ** curl_attempt))
                    continue
                else:
                    raise RuntimeError(f"cannot fetch {url.split('?')[0]}: HTTP {status}")
                if cache:
                    with _cache_lock:
                        _cache[key] = (time.monotonic(), value)
                return value
            if curl_attempt >= max(2, min(attempts, 4)):
                # Transport failure (TLS reset, timeout, truncation): the
                # urllib path below often gets through when curl's HTTP/2
                # connection is the thing being reset.
                break
            time.sleep(min(10.0, 1.5 ** curl_attempt))

    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url, headers=headers)
        try:
            deadline = time.monotonic() + total_timeout
            with urllib.request.urlopen(req, timeout=min(60.0, total_timeout)) as resp:
                chunks = []
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"reading {url.split('?')[0]} exceeded {total_timeout:.0f}s")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                value = raw if binary else raw.decode("utf-8")
        except urllib.error.HTTPError as err:
            if err.code in (404, 410):
                value = None
            elif err.code in (403, 429):
                remaining = err.headers.get("X-RateLimit-Remaining")
                reset = err.headers.get("X-RateLimit-Reset")
                if err.code == 429 or remaining == "0" or "rate limit" in (err.reason or "").lower():
                    rate_waits += 1
                    if rate_waits > 5:
                        raise
                    wait = 60.0
                    if reset and reset.isdigit():
                        wait = max(1.0, min(3600.0, float(reset) - time.time() + 1.0))
                    say(f"  rate limit on {url.split('?')[0]}; waiting {wait:.0f}s")
                    time.sleep(wait)
                    continue
                if attempt > max(2, attempts):
                    raise
                time.sleep(min(20.0, 1.5**attempt))
                continue
            elif err.code >= 500:
                if attempt > max(2, attempts):
                    raise
                time.sleep(min(20.0, 1.5**attempt))
                continue
            else:
                raise
        except (
            urllib.error.URLError, TimeoutError, OSError, ssl.SSLError,
            http.client.HTTPException,
        ):
            if attempt >= attempts:
                raise
            time.sleep(min(20.0, 1.5**attempt))
            continue
        if cache:
            with _cache_lock:
                _cache[key] = (time.monotonic(), value)
        return value


def api_json(
    url: str, token: str | None, *, total_timeout: float = 120.0, attempts: int = 6,
):
    last_error: Exception | None = None
    for attempt in range(max(1, attempts)):
        try:
            body = http_get(
                url, token=token, cache=False, total_timeout=total_timeout,
                attempts=max(2, attempts - attempt),
            )
        except Exception as error:  # noqa: BLE001 - retry transport/runtime failures
            last_error = error
            if attempt + 1 >= attempts:
                raise RuntimeError(f"GitHub API request failed for {url.split('?')[0]}: {error}") from error
            time.sleep(min(10.0, 1.5 ** (attempt + 1)))
            continue
        if body is None:
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError as error:
            last_error = error
            if attempt + 1 >= attempts:
                raise RuntimeError(
                    f"GitHub API returned malformed JSON for {url.split('?')[0]}: {error}"
                ) from error
            time.sleep(min(10.0, 1.5 ** (attempt + 1)))
    raise RuntimeError(f"GitHub API request failed for {url.split('?')[0]}: {last_error}")


def raw_get(repo: str, ref: str, path: str) -> str | None:
    # raw.githubusercontent.com is outside the API rate limit. The branch name
    # or exact commit both work; pinning the commit is used after resolution.
    quoted = urllib.parse.quote(path, safe="/")
    url = f"{RAW}/{repo}/{urllib.parse.quote(ref, safe='')}/{quoted}"
    # curl negotiates HTTP/2 and retries stalled/TLS-reset transfers in-process;
    # Python's urllib opens a fresh HTTP/1.1 TLS connection per request and is
    # noticeably flakier against the raw host under concurrency. Keep urllib as
    # a fallback for environments without curl.
    if shutil.which("curl"):
        try:
            proc = subprocess.run(
                ["curl", "-sS", "--connect-timeout", "10", "--max-time", "25",
                 "--retry", "8", "--retry-all-errors", "--retry-delay", "1",
                 "--retry-max-time", "60", "-w", "\n%{http_code}", url],
                capture_output=True, timeout=85,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"cannot fetch {url}: timed out") from error
        if proc.returncode == 0:
            output = proc.stdout
            if b"\n" in output:
                body, status_raw = output.rsplit(b"\n", 1)
                try:
                    status = int(status_raw)
                except ValueError:
                    status = -1
                if status in (404, 410):
                    return None
                if 200 <= status < 300:
                    try:
                        return body.decode("utf-8")
                    except UnicodeDecodeError as error:
                        raise RuntimeError(f"cannot decode {url} as UTF-8") from error
        # Fall through to Python's client: the two implementations often
        # disagree on which transient TLS reset got through.
    try:
        return http_get(url, token=None, total_timeout=20.0, attempts=5)
    except Exception as error:
        raise RuntimeError(f"cannot fetch {url}: {error}") from error


def raw_manifest(repo: str, ref: str, directory: str) -> object | None:
    path = posixpath.join(directory, "package.json") if directory else "package.json"
    body = raw_get(repo, ref, path)
    if body is None:
        return None
    try:
        value = json.loads(body)
    except json.JSONDecodeError:
        return None
    return value if is_object(value) else None


def raw_manifests(
    repo: str, ref: str, directories: list[str], workers: int = 6,
) -> list[tuple[str, object]]:
    """Read several package manifests at once, preserving directory order."""
    if not directories:
        return []
    if len(directories) == 1:
        return [(directories[0], raw_manifest(repo, ref, directories[0]))]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(directories))) as pool:
        manifests = list(pool.map(lambda d: raw_manifest(repo, ref, d), directories))
    return list(zip(directories, manifests))


def search_page(query: str, page: int, token: str | None) -> dict:
    params = urllib.parse.urlencode({"q": query, "per_page": 100, "page": page, "sort": "updated", "order": "asc"})
    data = api_json(f"{API}/search/repositories?{params}", token)
    if not is_object(data):
        raise RuntimeError(f"GitHub search returned no JSON for {query!r} page {page}")
    if page == 1:
        say(f"  search {query}: {data.get('total_count', 0)} repositories")
    return data


def search_query_all(query: str, token: str | None) -> list[dict]:
    first = search_page(query, 1, token)
    total = int(first.get("total_count") or 0)
    items = list(first.get("items") or [])
    pages = (total + 99) // 100
    for page in range(2, pages + 1):
        data = search_page(query, page, token)
        items.extend(data.get("items") or [])
    return items


def search_topic(topic: str, token: str | None) -> list[dict]:
    """Enumerate every repository with a topic, past the 1000-result search cap.

    GitHub's search API only serves the first 1000 hits. Partitioning by
    creation date keeps each query below that cap; a very busy single day is
    partitioned further by star counts.
    """
    start = dt.date(2008, 1, 1)
    end = dt.date.today() + dt.timedelta(days=1)
    all_items: dict[str, dict] = {}

    def fetch_partition(lo: dt.date, hi: dt.date, stars: str = "") -> None:
        qualifier = f" created:{lo.isoformat()}..{hi.isoformat()}"
        q = f"topic:{topic}{stars}{qualifier}"
        first = search_page(q, 1, token)
        total = int(first.get("total_count") or 0)
        if total > 1000 and lo < hi:
            mid = lo + (hi - lo) // 2
            fetch_partition(lo, mid, stars)
            fetch_partition(mid + dt.timedelta(days=1), hi, stars)
            return
        if total > 1000:
            # A single day with >1000 repositories: split by stars ranges.
            for qual in [" stars:0", " stars:1..1", " stars:2..5", " stars:6..20",
                         " stars:21..100", " stars:101..1000", " stars:>1000"]:
                sub = search_page(f"topic:{topic}{qual}{qualifier}", 1, token)
                if int(sub.get("total_count") or 0) > 1000:
                    say(f"  warning: partition {q}{qual} still exceeds 1000 results")
                for item in search_query_all(f"topic:{topic}{qual}{qualifier}", token):
                    if item.get("private") is not True:
                        all_items[item["full_name"]] = item
            return
        for item in list(first.get("items") or []):
            if item.get("private") is not True:
                all_items[item["full_name"]] = item
        for page in range(2, (total + 99) // 100 + 1):
            data = search_page(q, page, token)
            for item in data.get("items") or []:
                if item.get("private") is not True:
                    all_items[item["full_name"]] = item

    fetch_partition(start, end)
    return [all_items[name] for name in sorted(all_items)]


def repo_metadata(full_name: str, token: str | None) -> dict | None:
    data = api_json(f"{API}/repos/{full_name}", token)
    if not is_object(data) or data.get("private") is True:
        return None
    return {
        "full_name": data.get("full_name", full_name),
        "default_branch": data.get("default_branch", "main"),
        "pushed_at": data.get("pushed_at"),
        "description": data.get("description"),
        "stargazers_count": data.get("stargazers_count", 0),
        "html_url": data.get("html_url", f"https://github.com/{full_name}"),
    }


def git_head_sha(repo: str, branch: str) -> str | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"}
    for attempt in range(3):
        try:
            proc = subprocess.run(
                ["git", "ls-remote", f"https://github.com/{repo}.git", f"refs/heads/{branch}"],
                capture_output=True, text=True, timeout=20, env=env,
            )
        except (subprocess.TimeoutExpired, OSError):
            proc = None
        if proc is not None and proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
                    return parts[0]
        time.sleep(1.0 + attempt)
    return None


def tree_paths(repo: str, ref: str, token: str | None):
    """Serve the recursive tree of a ref, or (None, truncated).

    One attempt with a short total deadline: huge repositories can stream a
    multi-megabyte recursive tree for minutes. The caller falls back to lazy
    directory listings, which fetch only the paths a workspace glob or the
    depth-bounded scan actually needs.
    """
    url = f"{API}/repos/{repo}/git/trees/{urllib.parse.quote(ref, safe='')}?recursive=1"
    try:
        data = api_json(url, token, total_timeout=20.0, attempts=1)
    except Exception as error:  # noqa: BLE001 - lazy tree fallback handles it
        say(f"  note: {repo}: recursive tree unavailable ({error}); trying lazy directory scan")
        return None, False
    if not is_object(data):
        return None, False
    paths: dict[str, str] = {}
    for entry in data.get("tree") or []:
        if not is_object(entry) or not isinstance(entry.get("path"), str):
            continue
        paths[entry["path"]] = entry.get("type", "")
    return paths, bool(data.get("truncated"))


class LazyTree:
    """Non-recursive directory listings backed by GitHub's tree API.

    Used when a repository's recursive tree is too large or unavailable.
    Starting from the root tree, each needed subdirectory is looked up by its
    parent's tree entry and fetched on demand, caching the result per call.
    """

    def __init__(self, repo: str, ref: str, token: str | None) -> None:
        self.repo = repo
        self.token = token
        self.cache: dict[str, list[dict] | None] = {}
        url = f"{API}/repos/{repo}/git/trees/{urllib.parse.quote(ref, safe='')}"
        data = api_json(url, token, total_timeout=15.0, attempts=2)
        entries = data.get("tree") if is_object(data) else None
        self.cache[""] = (
            [e for e in entries if is_object(e) and isinstance(e.get("path"), str)]
            if entries is not None
            else None
        )

    def entries(self, directory: str) -> list[dict] | None:
        if directory in self.cache:
            return self.cache[directory]
        parent = posixpath.dirname(directory)
        name = posixpath.basename(directory)
        parent_entries = self.entries(parent)
        entry = next(
            (
                e for e in (parent_entries or [])
                if e.get("path") == name and e.get("type") == "tree"
            ),
            None,
        )
        if entry is None or not isinstance(entry.get("sha"), str):
            self.cache[directory] = None
            return None
        url = f"{API}/repos/{self.repo}/git/trees/{entry['sha']}"
        data = api_json(url, self.token, total_timeout=15.0, attempts=2)
        entries = data.get("tree") if is_object(data) else None
        result = (
            [e for e in entries if is_object(e) and isinstance(e.get("path"), str)]
            if entries is not None
            else None
        )
        self.cache[directory] = result
        return result


def _expand_globs_lazy(
    globs: list[str], tree: LazyTree, repo: str, ref: str,
) -> dict[str, dict]:
    """Expand workspace globs with lazy directory listings, returning manifests."""
    matched: set[str] = set()
    seen_walk: set[tuple[str, tuple[str, ...], int]] = set()

    def walk(relative: str, parts: tuple[str, ...], depth: int) -> None:
        state = (relative, parts, depth)
        if state in seen_walk:
            return
        seen_walk.add(state)
        if not parts:
            matched.add(relative)
            return
        head, tail = parts[0], parts[1:]
        entries = tree.entries(relative) or []
        directories = [
            e["path"] for e in entries
            if e.get("type") == "tree" and not e["path"].startswith(".")
            and e["path"] != "node_modules"
        ]
        if head == "**":
            walk(relative, tail, depth)
            if depth < SCAN_DEPTH:
                for name in directories:
                    walk(posixpath.join(relative, name), parts, depth + 1)
            return
        for name in directories:
            if segment_matches(head, name):
                walk(posixpath.join(relative, name), tail, depth + 1)

    for glob in globs:
        cleaned = glob.removeprefix("./").strip("/")
        parts = tuple(p for p in cleaned.split("/") if p)
        if not parts or ".." in parts:
            continue
        walk("", parts, 0)
    manifests: dict[str, dict] = {}
    for directory in sorted(matched):
        manifest = raw_manifest(repo, ref, directory)
        if is_bundle(manifest) and not is_private(manifest):
            manifests[directory] = manifest
    return manifests


def _scan_lazy(
    tree: LazyTree, repo: str, ref: str, max_directories: int = 512,
) -> dict[str, dict]:
    """Depth-bounded fallback scan using lazy directory listings."""
    found: dict[str, dict] = {}
    visited = 0

    def walk(relative: str, depth: int) -> None:
        nonlocal visited
        entries = tree.entries(relative) or []
        for entry in entries:
            if entry.get("type") != "tree":
                continue
            name = entry["path"]
            if name.startswith(".") or name in SKIPPED_DIRECTORIES:
                continue
            child = posixpath.join(relative, name)
            manifest = raw_manifest(repo, ref, child)
            if is_bundle(manifest) and not is_private(manifest):
                found[child] = manifest
            elif depth < SCAN_DEPTH:
                visited += 1
                if visited <= max_directories:
                    walk(child, depth + 1)

    walk("", 1)
    if visited > max_directories:
        say(f"  warning: {repo}: lazy directory scan truncated after {max_directories} directories")
    return found


def parse_pnpm_workspace(body: str | None) -> list[str]:
    if body is None:
        return []
    globs: list[str] = []
    in_packages = False
    for raw_line in body.splitlines():
        line = raw_line.split("#", 1)[0].rstrip() if not raw_line.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        if re.match(r"^packages\s*:", line):
            in_packages = True
            rest = line.split(":", 1)[1].strip()
            if rest.startswith("[") and rest.endswith("]"):
                for part in rest[1:-1].split(","):
                    value = part.strip().strip("'\"")
                    if value:
                        globs.append(value)
                in_packages = False
            continue
        if in_packages:
            if not raw_line.startswith((" ", "\t")):
                in_packages = False
                continue
            stripped = line.strip()
            if stripped.startswith("-"):
                value = stripped[1:].strip().strip("'\"")
                if value:
                    globs.append(value)
    return globs


def workspace_globs(manifest: object, pnpm_body: str | None) -> list[str]:
    result: list[str] = []
    if is_object(manifest):
        workspaces = manifest.get("workspaces")
        if isinstance(workspaces, list):
            result.extend(x for x in workspaces if isinstance(x, str))
        elif is_object(workspaces) and isinstance(workspaces.get("packages"), list):
            result.extend(x for x in workspaces["packages"] if isinstance(x, str))
    result.extend(parse_pnpm_workspace(pnpm_body))
    return [g for g in result if isinstance(g, str) and not g.startswith("!")]


def segment_matches(pattern: str, name: str) -> bool:
    regex = "^" + ".*".join(re.escape(part) for part in pattern.split("*")) + "$"
    return re.match(regex, name) is not None


def match_glob(parts: list[str], directory: str) -> bool:
    dir_parts = [] if directory in ("", ".") else directory.split("/")

    def walk(pat: list[str], cur: list[str]) -> bool:
        if not pat:
            return not cur
        if pat[0] == "**":
            return walk(pat[1:], cur) or (bool(cur) and walk(pat, cur[1:]))
        return bool(cur) and segment_matches(pat[0], cur[0]) and walk(pat[1:], cur[1:])

    return walk(parts, dir_parts)


def expand_workspace_globs(globs: list[str], paths: dict[str, str]) -> list[str]:
    directories = {""}
    for path, kind in paths.items():
        if kind == "tree":
            directories.add(path)
    matched: set[str] = set()
    for glob in globs:
        cleaned = glob.removeprefix("./").strip("/")
        parts = [p for p in cleaned.split("/") if p]
        if not parts or ".." in parts:
            continue
        for directory in directories:
            if match_glob(parts, directory):
                matched.add(directory)
    return sorted(matched)


def patch_is_valid(repo: str, ref: str, package_dir: str, manifest: dict) -> tuple[bool, str]:
    patches = bundle_patches(manifest)
    if not patches:
        return False, "bundle.patch is empty"
    for patch in patches:
        rel = normalize_patch_path(package_dir, patch)
        if rel is None:
            return False, f"patch path {patch!r} leaves the package"
        body = raw_get(repo, ref, rel)
        if body is None:
            return False, f"patch file {rel} is missing"
        meaningful = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                meaningful = True
                break
        if not meaningful:
            return False, f"patch file {rel} is empty or comments-only"
    return True, ""


# A conservative subset of node-semver's range grammar. The official
# validator calls semver.validRange on every listed engines.dsh, and one
# malformed value rejects the WHOLE index. Anything this grammar does not
# prove valid is omitted (`engines` is optional), never emitted as a guess.
_NUM = r"(?:0|[1-9]\d*)"
_WILD = r"[xX*]"
_PRE_IDENT = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
_PRE = rf"(?:-{_PRE_IDENT}(?:\.{_PRE_IDENT})*)?"
_BUILD = r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
_FULL_VERSION = rf"v?{_NUM}\.{_NUM}\.{_NUM}{_PRE}{_BUILD}"
_PARTIAL_VERSION = (
    rf"v?(?:"
    rf"{_NUM}(?:\.{_NUM}(?:\.(?:{_NUM}|{_WILD}))?|\.{_WILD}(?:\.{_WILD})?)?"
    rf"|{_WILD}(?:\.{_WILD}(?:\.{_WILD})?)?"
    rf")"
)
_RANGE_VERSION = rf"(?:{_FULL_VERSION}|{_PARTIAL_VERSION})"
_RANGE_OP = r"(?:>=|<=|>|<|=|\^|~>|~)"
_RANGE_COMPARATOR = re.compile(rf"^{_RANGE_OP}?{_RANGE_VERSION}$")
_RANGE_HYPHEN = re.compile(rf"^{_RANGE_VERSION}\s+-\s+{_RANGE_VERSION}$")
_OP_SPACE = re.compile(rf"(?<!\S)({_RANGE_OP})\s+")


def valid_range(range_text: str) -> bool:
    r = range_text.strip()
    if not r or r.startswith("workspace:") or "," in r:
        return False
    alternatives = r.split("||")
    for alternative in alternatives:
        part = alternative.strip()
        if not part:
            return False
        if _RANGE_HYPHEN.match(part):
            continue
        normalized = _OP_SPACE.sub(r"\1", part)
        tokens = normalized.split()
        if not tokens:
            return False
        if not all(_RANGE_COMPARATOR.match(token) for token in tokens):
            return False
    return True


class InvalidRange(ValueError):
    """The manifest declares an invalid engines.dsh range."""


def dsh_range(manifest: dict) -> str | None:
    engines = manifest.get("engines")
    if is_object(engines) and isinstance(engines.get("dsh"), str):
        declared = engines["dsh"].strip()
        if not valid_range(declared):
            raise InvalidRange(f"engines.dsh {declared!r} is not a supported SemVer range")
        return declared
    peers = manifest.get("peerDependencies")
    if not is_object(peers):
        return None
    ranges = []
    for name, value in peers.items():
        if DSH_PEER.match(name) and isinstance(value, str) and value not in CURRENT_DSH:
            trimmed = value.strip()
            if trimmed != "*":
                ranges.append(trimmed)
    unique = list(dict.fromkeys(ranges))
    if len(unique) == 1 and valid_range(unique[0]):
        return unique[0]
    return None


def display_fields(manifest: dict, repo_meta: dict, package_dir: str) -> dict:
    entry: dict = {}
    description = text(manifest.get("description"))
    if description:
        entry["description"] = description
    author = manifest.get("author")
    if is_object(author):
        author = author.get("name")
    if isinstance(author, str):
        name = re.sub(r"<[^>]*>|\([^)]*\)", "", author).strip()
        if name:
            entry["author"] = name
    homepage = text(manifest.get("homepage"))
    if homepage:
        try:
            parsed = urllib.parse.urlsplit(homepage)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                entry["homepage"] = homepage
        except ValueError:
            pass
    repository = {"url": f"https://github.com/{repo_meta['full_name']}"}
    if package_dir:
        directory = package_dir.strip("/")
        if all(seg not in (".", "..") and PATH_SEGMENT.match(seg) for seg in directory.split("/")):
            repository["directory"] = directory
    entry["repository"] = repository
    metadata: dict = {}
    keywords = manifest.get("keywords")
    if isinstance(keywords, list) and all(isinstance(k, str) for k in keywords):
        metadata["keywords"] = keywords
    stars = repo_meta.get("stargazers_count")
    if isinstance(stars, int) and stars >= 0:
        metadata["sortKeys"] = {"github_stars": stars}
    if metadata:
        entry["metadata"] = metadata
    return entry


def publish_timestamp(repo_meta: dict) -> int:
    value = repo_meta.get("pushed_at")
    if isinstance(value, str):
        try:
            return max(0, int(dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()))
        except ValueError:
            pass
    return int(time.time())


def commit_sha(repo: str, branch: str, token: str | None = None) -> str:
    sha = git_head_sha(repo, branch)
    if sha is None and token:
        # `git ls-remote` occasionally loses a connection under high
        # concurrency; ask the API for the same ref before giving up on a
        # genuine plugin.
        try:
            data = api_json(
                f"{API}/repos/{repo}/git/ref/heads/{urllib.parse.quote(branch, safe='')}",
                token,
                total_timeout=20.0,
                attempts=2,
            )
        except Exception:  # noqa: BLE001 - reported as the original failure
            data = None
        if is_object(data):
            obj = data.get("object")
            candidate = obj.get("sha") if is_object(obj) else None
            if isinstance(candidate, str) and re.fullmatch(r"[0-9a-f]{40}", candidate):
                return candidate
    if sha is None:
        raise RuntimeError(f"cannot resolve {repo} default branch {branch!r}")
    return sha


def discover_packages(repo_meta: dict, ref: str, token: str | None) -> list[tuple[str, dict]]:
    """Return candidate (package_dir, manifest) bundle locations in a repo."""
    repo = repo_meta["full_name"]
    root = raw_manifest(repo, ref, "")
    candidates: list[tuple[str, dict]] = []

    if is_bundle(root) and not is_private(root):
        candidates = [("", root)]
    else:
        # A private root manifest is commonly a workspace shell, not a
        # plugin: keep scanning its workspace members. Workspace declarations
        # need the tree; fallback nested scan does too.
        pnpm_body = raw_get(repo, ref, "pnpm-workspace.yaml")
        globs = workspace_globs(root, pnpm_body)
        paths, truncated = tree_paths(repo, ref, token)
        if paths is not None and not truncated:
            if globs:
                dirs = expand_workspace_globs(globs, paths)
                for directory, manifest in raw_manifests(repo, ref, dirs):
                    if is_bundle(manifest) and not is_private(manifest):
                        candidates.append((directory, manifest))
            if not candidates:
                manifest_paths = []
                for path, kind in paths.items():
                    if kind != "blob" or not path.endswith("/package.json") and path != "package.json":
                        continue
                    directory = posixpath.dirname(path)
                    if not directory:
                        continue
                    parts = directory.split("/")
                    if len(parts) > SCAN_DEPTH:
                        continue
                    if any(part.startswith(".") or part in SKIPPED_DIRECTORIES for part in parts):
                        continue
                    manifest_paths.append(directory)
                for directory, manifest in raw_manifests(repo, ref, sorted(set(manifest_paths))):
                    if is_bundle(manifest) and not is_private(manifest):
                        candidates.append((directory, manifest))
        else:
            tree = LazyTree(repo, ref, token)
            if tree.cache.get("") is None:
                raise RuntimeError(f"cannot read repository tree for {repo}")
            lazy_found: dict[str, dict] = {}
            if globs:
                lazy_found.update(_expand_globs_lazy(globs, tree, repo, ref))
            if not lazy_found:
                lazy_found.update(_scan_lazy(tree, repo, ref))
            candidates = sorted(lazy_found.items(), key=lambda item: item[0])

    return candidates


def process_repo(repo_meta: dict, token: str | None) -> list[dict]:
    repo = repo_meta["full_name"]
    branch = repo_meta.get("default_branch") or "main"
    # Read the branch first: repositories without a bundle should not pay for
    # a git ls-remote. Once packages are found, pin the commit and re-read the
    # manifests and patches at that exact commit, so source.commit and the
    # content that was validated agree even if the branch moved mid-scan.
    packages = discover_packages(repo_meta, branch, token)
    if not packages:
        return []
    sha = commit_sha(repo, branch, token)
    entries = []
    timestamp = publish_timestamp(repo_meta)
    for directory, _manifest in packages:
        manifest = raw_manifest(repo, sha, directory)
        if not (is_bundle(manifest) and not is_private(manifest)):
            continue
        name = manifest.get("name")
        version = manifest.get("version")
        if not valid_package_name(name) or not valid_semver(version):
            say(f"  skipped {repo}{'/' + directory if directory else ''}: invalid package name/version")
            continue
        if directory and not valid_package_dir(directory):
            say(f"  skipped {repo}/{directory} ({name}): package directory is not representable in a Discover index path")
            continue
        ok, reason = patch_is_valid(repo, sha, directory, manifest)
        if not ok:
            say(f"  skipped {repo}{'/' + directory if directory else ''} ({name}) at {sha[:7]}: {reason}")
            continue
        try:
            range_text = dsh_range(manifest)
        except InvalidRange as error:
            say(f"  skipped {repo}{'/' + directory if directory else ''} ({name}): {error}")
            continue
        version_entry: dict = {
            "version": version,
            "publishTimestamp": timestamp,
            "source": {
                "type": "git",
                "url": f"https://github.com/{repo}",
                "commit": sha,
            },
        }
        if directory:
            version_entry["source"]["path"] = directory
        if range_text is not None:
            version_entry["engines"] = {"dsh": range_text}
        entry = {"name": name, "title": name,
                 **display_fields(manifest, repo_meta, directory),
                 "versions": [version_entry]}
        entries.append(entry)
    return entries


def repo_of_entry(entry: dict) -> str | None:
    for version in entry.get("versions") or []:
        source = version.get("source") or {}
        url = source.get("url")
        if isinstance(url, str) and url.startswith("https://github.com/"):
            return url.removeprefix("https://github.com/").removesuffix(".git")
    return None


def build_index(
    repos: list[dict], token: str | None, jobs: int,
    previous_plugins: list[dict] | None = None,
) -> dict:
    plugins: list[dict] = []
    seen: dict[str, str] = {}
    results: dict[str, list[dict]] = {}
    previous_by_repo: dict[str, list[dict]] = {}
    for entry in previous_plugins or []:
        if not is_object(entry):
            continue
        repo = repo_of_entry(entry)
        if repo is not None:
            previous_by_repo.setdefault(repo, []).append(entry)
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(process_repo, meta, token): meta["full_name"] for meta in repos}
        completed = 0
        for future in concurrent.futures.as_completed(futures):
            repo = futures[future]
            completed += 1
            if completed % 100 == 0 or completed == len(futures):
                say(f"  scanned {completed}/{len(futures)} repositories")
            try:
                results[repo] = future.result()
            except Exception as error:  # noqa: BLE001 - one bad repo must not kill the scan
                if repo in previous_by_repo:
                    say(f"  error {repo}: {error} (keeping previous index entry)")
                    results[repo] = previous_by_repo[repo]
                else:
                    say(f"  error {repo}: {error}")
                    results[repo] = []
    # Walk repositories in a stable order: when two publish the same npm name,
    # the winner must not depend on which network request finished first.
    for repo in sorted(results):
        for entry in results[repo]:
            name = entry["name"]
            if name in seen:
                say(f"  duplicate package {name}: keeping {seen[name]}, skipping {repo}")
                continue
            seen[name] = repo
            plugins.append(entry)
    plugins.sort(key=lambda p: p["name"])
    return {
        "format": 1,
        "title": {"en": "dsh-plugins"},
        "description": {
            "en": "DSH plugins published under the GitHub topic dsh-plugins.",
        },
        "metadata": {
            "sortKeys": {
                "github_stars": {
                    "title": {"en": "GitHub stars"},
                    "order": "desc",
                },
            },
        },
        "plugins": plugins,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a Discover plugin market index from GitHub topic dsh-plugins.")
    parser.add_argument("--output", type=Path, required=True, help="index.json path to write")
    parser.add_argument("--topic", default=TOPIC, help=f"GitHub topic to scan (default: {TOPIC})")
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                        help="GitHub API token (default: GITHUB_TOKEN or GH_TOKEN)")
    parser.add_argument("--jobs", type=int, default=12, help="repositories inspected at once (default: 12)")
    parser.add_argument("--limit", type=int, default=None, help="only inspect the first N repositories (testing)")
    parser.add_argument("--input", type=Path, default=None,
                        help="read repository records from a JSON file instead of searching GitHub")
    parser.add_argument("--repo", action="append", default=[], metavar="OWNER/REPO",
                        help="inspect only this repository (repeatable; implies no topic search)")
    parser.add_argument("--previous", type=Path, default=None,
                        help="keep a previous index entry when its repository cannot be fetched")
    args = parser.parse_args()

    if args.jobs < 1:
        sys.exit("--jobs must be at least 1")

    if args.repo:
        repos = []
        for full_name in args.repo:
            meta = repo_metadata(full_name, args.token)
            if meta is None:
                sys.exit(f"cannot read repository {full_name}")
            repos.append(meta)
    elif args.input is not None:
        data = json.loads(args.input.read_text())
        items = data.get("items") if is_object(data) else data
        if not isinstance(items, list):
            sys.exit("--input must contain a list of repository records")
        repos = []
        for item in items:
            if not is_object(item) or not isinstance(item.get("full_name"), str):
                continue
            if item.get("private") is True:
                continue
            repos.append({
                "full_name": item["full_name"],
                "default_branch": item.get("default_branch", "main"),
                "pushed_at": item.get("pushed_at"),
                "description": item.get("description"),
                "stargazers_count": item.get("stargazers_count", 0),
                "html_url": item.get("html_url", f"https://github.com/{item['full_name']}"),
            })
        repos.sort(key=lambda r: r["full_name"])
    else:
        repos = search_topic(args.topic, args.token)

    if args.limit is not None:
        repos = repos[:args.limit]

    previous_plugins: list[dict] | None = None
    if args.previous is not None and args.previous.is_file():
        previous_data = json.loads(args.previous.read_text())
        if is_object(previous_data) and isinstance(previous_data.get("plugins"), list):
            previous_plugins = previous_data["plugins"]

    say(f"scanning {len(repos)} repositories from topic {args.topic}")
    started = time.monotonic()
    index = build_index(repos, args.token, args.jobs, previous_plugins)
    output = json.dumps(index, indent=2, ensure_ascii=False) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(output)
    say(f"wrote {args.output} with {len(index['plugins'])} plugin(s) in {time.monotonic() - started:.1f}s")


if __name__ == "__main__":
    main()
