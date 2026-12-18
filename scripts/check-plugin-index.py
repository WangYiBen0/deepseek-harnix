#!/usr/bin/env python3
"""Validate a plugin market index against Discover format 1.

    ./scripts/check-plugin-index.py pkgs/plugins.index.json

This mirrors the checks in `@deepseek-ai/dsh-plugin-market-index` closely
enough that a malformed index fails here — in seconds, before any Nix
evaluation — instead of being rejected by Discover as a whole. It is also run
by the flake's `plugin-index` check.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.parse
from pathlib import Path

LANGUAGE_ID = re.compile(r"^[a-z]{2,8}(?:-[a-z0-9]{1,8})*$")
PACKAGE_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
COMMIT = re.compile(r"^[0-9a-f]{40}$")
PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._@+-]+$")
DATA_ICON = re.compile(
    r"^data:(?:image/svg\+xml|image/png|image/jpeg|image/webp);base64,([A-Za-z0-9+/]*={0,2})$"
)
BASE64 = re.compile(r"^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$")
MAX_INLINE_ICON_BYTES = 32 * 1024
MAX_PUBLISH_TIMESTAMP = 100_000_000_000

# Conservative node-semver range subset, matching scripts/gen-plugin-index.py.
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


class Invalid(Exception):
    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path} {reason}")


def fail(path: str, reason: str) -> None:
    raise Invalid(path, reason)


def is_object(value: object) -> bool:
    return isinstance(value, dict)


def object_at(value: object, path: str) -> dict:
    if not is_object(value):
        fail(path, "must be an object")
    return value


def nonblank_string(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        fail(path, "must be a string with a non-whitespace character")
    return value


def localized_text(value: object, path: str) -> None:
    if isinstance(value, str):
        nonblank_string(value, path)
        return
    obj = object_at(value, path)
    found_en = False
    for language, member in obj.items():
        if not LANGUAGE_ID.match(language):
            fail(f"{path}.{language}", "must be keyed by a lowercase language id")
        nonblank_string(member, f"{path}.{language}")
        if language == "en":
            found_en = True
    if not found_en:
        fail(path, "must contain en")


def optional(obj: dict, key: str, path: str, read):
    if key not in obj:
        return None
    return read(obj[key], f"{path}.{key}")


def valid_range(range_text: str) -> bool:
    r = range_text.strip()
    if not r or r.startswith("workspace:") or "," in r:
        return False
    for alternative in r.split("||"):
        part = alternative.strip()
        if not part:
            return False
        if _RANGE_HYPHEN.match(part):
            continue
        normalized = _OP_SPACE.sub(r"\1", part)
        tokens = normalized.split()
        if not tokens or not all(_RANGE_COMPARATOR.match(token) for token in tokens):
            return False
    return True


def absolute_http_url(value: object, path: str) -> str:
    text = nonblank_string(value, path)
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        fail(path, "must be an absolute URL")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        fail(path, "must be an absolute URL")
    return text


def bare_http_url(value: object, path: str) -> str:
    text = nonblank_string(value, path)
    try:
        parsed = urllib.parse.urlsplit(text)
        if parsed.username is not None or parsed.password is not None:
            fail(path, "must not contain credentials")
    except ValueError:
        fail(path, "must be an absolute URL")
    return absolute_http_url(text, path) + ("" if "?" not in text and "#" not in text else "@query")


def stripped_http_url(value: object, path: str, schemes: tuple[str, ...]) -> str:
    text = nonblank_string(value, path)
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        fail(path, "must be an absolute URL")
    if parsed.scheme not in schemes:
        fail(path, f"must use {' or '.join(s + ':' for s in schemes)}")
    if parsed.username is not None or parsed.password is not None:
        fail(path, "must not contain credentials")
    if "?" in text or "#" in text:
        fail(path, "must not contain a query or fragment")
    if not parsed.netloc:
        fail(path, "must be an absolute URL")
    return text


def package_path(value: object, path: str) -> str:
    text = nonblank_string(value, path)
    for segment in text.split("/"):
        if segment in (".", "..") or not PATH_SEGMENT.match(segment):
            fail(
                path,
                "must be a relative directory of letters, digits, and ._@+- segments without . or ..",
            )
    return text


def validate_repository(value: object, path: str) -> None:
    obj = object_at(value, path)
    stripped_http_url(obj.get("url"), f"{path}.url", ("https", "http"))
    optional(obj, "directory", path, package_path)


def validate_source(value: object, path: str) -> None:
    obj = object_at(value, path)
    kind = obj.get("type")
    if kind == "npm":
        optional(obj, "registry", path, lambda v, p: stripped_http_url(v, p, ("https", "http")))
    elif kind == "git":
        url = stripped_http_url(obj.get("url"), f"{path}.url", ("https",))
        parsed = urllib.parse.urlsplit(url)
        if not parsed.path.startswith("/") or len(parsed.path.split("/")) - 1 < 2:
            fail(f"{path}.url", "must name a repository with at least two path segments")
        if any(segment == "" for segment in parsed.path.split("/")[1:]):
            fail(f"{path}.url", "must be a canonical URL")
        if re.search(r"\.(?:tgz|tar\.gz)$", parsed.path, re.IGNORECASE):
            fail(f"{path}.url", "must name a repository, not a tarball")
        commit = nonblank_string(obj.get("commit"), f"{path}.commit")
        if not COMMIT.match(commit):
            fail(f"{path}.commit", "must be a lowercase 40-hex-digit commit SHA")
        optional(obj, "path", path, package_path)
    else:
        fail(f"{path}.type", 'must be "npm" or "git"')


def validate_engines(value: object, path: str) -> None:
    obj = object_at(value, path)

    def dsh(member: object, at: str) -> None:
        text = nonblank_string(member, at)
        if text.startswith("workspace:"):
            fail(at, "must not be a workspace: range")
        if not valid_range(text):
            fail(at, "must be a SemVer range")

    optional(obj, "dsh", path, dsh)


def validate_version(value: object, path: str) -> str:
    obj = object_at(value, path)
    version = nonblank_string(obj.get("version"), f"{path}.version")
    if not SEMVER.match(version):
        fail(f"{path}.version", "must be an exact SemVer version")
    timestamp = obj.get("publishTimestamp")
    if (
        not isinstance(timestamp, int)
        or isinstance(timestamp, bool)
        or timestamp < 0
        or timestamp >= MAX_PUBLISH_TIMESTAMP
    ):
        fail(f"{path}.publishTimestamp", "must be an integer number of Unix seconds in [0, 10^11)")
    validate_source(obj.get("source"), f"{path}.source")
    optional(obj, "engines", path, validate_engines)
    return version


def validate_index_metadata(value: object, path: str) -> dict:
    obj = {} if value is None else object_at(value, path)
    result = {"categories": {}, "labels": {}, "sortKeys": {}}
    for group in ("categories", "labels"):
        raw = obj.get(group, {})
        if raw is None:
            raw = {}
        members = object_at(raw, f"{path}.{group}")
        for ident, member in members.items():
            if ident == "":
                fail(f"{path}.{group}", "must not declare an empty id")
            declaration = object_at(member, f"{path}.{group}.{ident}")
            localized_text(declaration.get("title"), f"{path}.{group}.{ident}.title")
            result[group][ident] = declaration
    raw_sort = obj.get("sortKeys", {})
    if raw_sort is None:
        raw_sort = {}
    for ident, member in object_at(raw_sort, f"{path}.sortKeys").items():
        if ident == "":
            fail(f"{path}.sortKeys", "must not declare an empty id")
        declaration = object_at(member, f"{path}.sortKeys.{ident}")
        if declaration.get("order") not in ("asc", "desc"):
            fail(f"{path}.sortKeys.{ident}.order", 'must be "asc" or "desc"')
        localized_text(declaration.get("title"), f"{path}.sortKeys.{ident}.title")
        result["sortKeys"][ident] = declaration
    return result


def validate_plugin_metadata(value: object, path: str, metadata: dict) -> None:
    obj = {} if value is None else object_at(value, path)
    if obj.get("category") is not None:
        category = nonblank_string(obj["category"], f"{path}.category")
        if category not in metadata["categories"]:
            fail(f"{path}.category", f"references undeclared id {category!r}")
    if obj.get("keywords") is not None:
        keywords = obj["keywords"]
        if not isinstance(keywords, list):
            fail(f"{path}.keywords", "must be an array")
        for index, keyword in enumerate(keywords):
            if not isinstance(keyword, str):
                fail(f"{path}.keywords[{index}]", "must be a string")
    if obj.get("labels") is not None:
        labels = obj["labels"]
        if not isinstance(labels, list):
            fail(f"{path}.labels", "must be an array")
        seen: set[str] = set()
        for index, label in enumerate(labels):
            at = f"{path}.labels[{index}]"
            text = nonblank_string(label, at)
            if text not in metadata["labels"]:
                fail(at, f"references undeclared id {text!r}")
            if text in seen:
                fail(f"{path}.labels", "must not repeat a label")
            seen.add(text)
    if obj.get("sortKeys") is not None:
        sort_values = object_at(obj["sortKeys"], f"{path}.sortKeys")
        for ident, member in sort_values.items():
            at = f"{path}.sortKeys.{ident}"
            if ident not in metadata["sortKeys"]:
                fail(at, f"references undeclared id {ident!r}")
            if member is None:
                continue
            if isinstance(member, bool) or not isinstance(member, (int, float)) or not math.isfinite(member):
                fail(at, "must be a finite number")


def validate_icon(value: object, path: str) -> None:
    text = nonblank_string(value, path)
    if text.startswith("data:"):
        match = DATA_ICON.match(text)
        if match is None or match.group(1) == "" or not BASE64.match(match.group(1)):
            fail(path, "must be a base64 SVG, PNG, JPEG, or WebP data URL")
        payload = match.group(1)
        size = len(payload) // 4 * 3
        if payload.endswith("=="):
            size -= 2
        elif payload.endswith("="):
            size -= 1
        if size > MAX_INLINE_ICON_BYTES:
            fail(path, "must not exceed 32 KiB of decoded bytes")
        return
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        fail(path, "must be a URL reference")
    if parsed.scheme not in ("https", "") or parsed.username is not None or parsed.password is not None:
        fail(path, "must be an https URL or inline icon")


def validate_plugin(value: object, path: str, metadata: dict) -> str:
    obj = object_at(value, path)
    name = nonblank_string(obj.get("name"), f"{path}.name")
    if len(name) > 214 or not PACKAGE_NAME.match(name):
        fail(f"{path}.name", "must be a valid npm package name")
    optional(obj, "title", path, localized_text)
    optional(obj, "description", path, localized_text)
    optional(obj, "icon", path, validate_icon)
    optional(obj, "author", path, nonblank_string)

    def homepage(member: object, at: str) -> None:
        text = nonblank_string(member, at)
        try:
            parsed = urllib.parse.urlsplit(text)
        except ValueError:
            fail(at, "must be an absolute URL")
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            fail(at, "must use https: or http:")

    optional(obj, "homepage", path, homepage)
    optional(obj, "repository", path, validate_repository)
    validate_plugin_metadata(obj.get("metadata"), f"{path}.metadata", metadata)
    versions = obj.get("versions")
    if not isinstance(versions, list) or not versions:
        fail(f"{path}.versions", "must be a non-empty array")
    seen: set[str] = set()
    for index, version in enumerate(versions):
        at = f"{path}.versions[{index}]"
        parsed = validate_version(version, at)
        if parsed in seen:
            fail(f"{at}.version", f"duplicates {parsed}")
        seen.add(parsed)
    return name


def validate_index(value: object) -> int:
    root = object_at(value, "$")
    if root.get("format") != 1 or isinstance(root.get("format"), bool):
        fail("$.format", "must be 1")
    metadata = validate_index_metadata(root.get("metadata"), "$.metadata")
    plugins = root.get("plugins")
    if not isinstance(plugins, list):
        fail("$.plugins", "must be an array")
    names: set[str] = set()
    for index, plugin in enumerate(plugins):
        at = f"$.plugins[{index}]"
        name = validate_plugin(plugin, at, metadata)
        if name in names:
            fail(f"{at}.name", f"duplicates {name}")
        names.add(name)
    localized_text(root.get("title"), "$.title")
    if "description" in root:
        localized_text(root["description"], "$.description")
    return len(plugins)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate a Discover format-1 plugin index.")
    parser.add_argument(
        "index", nargs="?", type=Path, default=Path("pkgs/plugins.index.json"),
        help="index JSON to validate (default: pkgs/plugins.index.json)",
    )
    args = parser.parse_args()
    try:
        value = json.loads(args.index.read_text())
    except (OSError, json.JSONDecodeError) as error:
        sys.exit(f"{args.index}: cannot read JSON: {error}")
    try:
        count = validate_index(value)
    except Invalid as error:
        sys.exit(f"{args.index}: invalid Discover plugin index: {error}")
    print(f"{args.index}: valid Discover format-1 index with {count} plugin(s)")


if __name__ == "__main__":
    main()
