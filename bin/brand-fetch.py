#!/usr/bin/env python3
# Vendored from pivotal-energy-solutions/axis bin/brand-fetch.py at commit 519470d4d2; change it there, then copy it here.
"""brand-fetch.py - stdlib port of @pivotal-energy-solutions/brand's bin/brand-fetch.mjs.

Pulls published brand files into axis at build or deploy time, never at runtime:

    brand-fetch.py --out <dir> --select <pattern[=dest],...> [--version latest|x.y.z] [--from-npm x.y.z]
                   [--from-dir <dist>] [--fallback <dir>] [--strip <prefix>] [--base-url <https url>]
    brand-fetch.py --check <dir>

All or nothing: every selected file is downloaded and checked against the manifest's sha256 and the page rules (an
allowlist for HTML and SVG, no @import or absolute url() in CSS) before any is written. A network fetch is bounded:
30 s in all, 5 MiB a file, 20 MiB in all. On any failure the committed fallback (the last good output, by default --out itself) is verified and used, with a
warning; exit 1 only when there is neither a fetch nor a good fallback, or the arguments are wrong. Each written text
file carries a GENERATED header; <out>/BRAND_VERSION and <out>/brand-manifest.json record what was written so
`--check` can catch hand edits.

The Node script is the reference. axis/core/tests/fixtures/brand_fetch/CONTRACT.md lists the rules a port must keep,
and axis/core/tests/test_brand_fetch.py runs the shared scenarios against this file. Python 3.13, stdlib only.
"""

__author__ = "Steven K"
__date__ = "12/08/26 10:00 AM"
__copyright__ = "Copyright 2011-2026 Pivotal Energy Solutions. All rights reserved."
__credits__ = ["Steven K"]

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

PACKAGE = "@pivotal-energy-solutions/brand"
DEFAULT_BASE_URL = "https://pivotalenergy.com/_site/brand"
TIMEOUT_S = 10
# The whole network fetch must finish within deadline_ms; one body may be at most max_file_bytes and all of them
# together max_total_bytes. Going over any of them is a fetch failure.
LIMITS = {
    "deadline_ms": 30_000,
    "max_file_bytes": 5 * 1024 * 1024,
    "max_total_bytes": 20 * 1024 * 1024,
}
_CHUNK = 64 * 1024
MAX_REDIRECTS = 3
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
VERSION_FILE = "BRAND_VERSION"
MANIFEST_FILE = "brand-manifest.json"
SOURCES = {"network", "npm", "dir"}
SEMVER = re.compile(r"\d+\.\d+\.\d+", re.ASCII)
HEX64 = re.compile(r"[0-9a-f]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9_@+-][A-Za-z0-9._@+-]*")


class UsageError(Exception):
    pass


class FetchError(Exception):
    pass


@dataclass
class Result:
    exit: int
    warned: bool
    source: str | None
    version: str | None


FAILED = Result(exit=1, warned=False, source=None, version=None)


def is_semver(value) -> bool:
    return isinstance(value, str) and SEMVER.fullmatch(value) is not None


def is_hex64(value) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------------------------------- JSON as JavaScript does


def _is_array_index(key: str) -> bool:
    return key.isascii() and key.isdigit() and str(int(key)) == key and int(key) < 2**32 - 1


def js_order(value):
    """Reorders object keys the way a JavaScript object holds them: array-index keys ascending, then the rest."""
    if isinstance(value, dict):
        index = sorted((k for k in value if _is_array_index(k)), key=int)
        rest = [k for k in value if not _is_array_index(k)]
        return {k: js_order(value[k]) for k in index + rest}
    if isinstance(value, list):
        return [js_order(v) for v in value]
    return value


def _reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def json_parse(data):
    """JSON.parse: NaN and Infinity are errors, object key order follows JavaScript."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    return js_order(json.loads(data, parse_constant=_reject_constant))


def json_stringify(value) -> str:
    """JSON.stringify(value, null, 2) for the values brand files hold (the round trip catches the rest)."""
    return json.dumps(value, indent=2, ensure_ascii=False)


def js_entries(value):
    """Object.entries for a parsed object or array."""
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, list):
        return [(str(i), v) for i, v in enumerate(value)]
    return []


# ------------------------------------------------------------------------------------------- generated header


def header_text(version: str) -> str:
    return (
        f"GENERATED from {PACKAGE} {version} — do not edit. Change the tokens in "
        "pivotal-energy-solutions/pivotal-website (packages/brand)."
    )


_HEADER = (
    r"GENERATED from @pivotal-energy-solutions/brand \d+\.\d+\.\d+ — do not edit\. Change the tokens in "
    r"pivotal-energy-solutions/pivotal-website \(packages/brand\)\."
).encode("utf-8")
CSS_HEADER = re.compile(rb"/\* " + _HEADER + rb" \*/\n")
SCSS_HEADER = re.compile(rb"// " + _HEADER + rb"\n")
HTML_HEADER = re.compile(rb"(<!DOCTYPE[^>\n]*>\r?\n)?<!-- " + _HEADER + rb" -->\n", re.IGNORECASE)
DOCTYPE = re.compile(rb"<!DOCTYPE[^>\n]*>\r?\n", re.IGNORECASE)


def extension(path: str) -> str:
    match = re.search(r"\.([a-z0-9]+)$", path, re.IGNORECASE | re.ASCII)
    return match.group(1).lower() if match else ""


def add_generated_header(path: str, data: bytes, version: str) -> bytes:
    """The header style follows the file type of the manifest path; binary files get none."""
    text = header_text(version)
    ext = extension(path)
    if ext == "css":
        return f"/* {text} */\n".encode() + data
    if ext == "scss":
        return f"// {text}\n".encode() + data
    if ext == "html":
        match = DOCTYPE.match(data)
        end = match.end() if match else 0
        return data[:end] + f"<!-- {text} -->\n".encode() + data[end:]
    if ext == "json":
        value = json_parse(data)
        if not isinstance(value, dict):
            raise ValueError(f"{path} is not a JSON object")
        return (json_stringify({"_generated": text, **value}) + "\n").encode("utf-8")
    return data


def strip_generated_header(path: str, data: bytes) -> bytes:
    """Exactly undoes add_generated_header; bytes without a header come back unchanged."""
    data = bytes(data)
    ext = extension(path)
    if ext in ("css", "scss"):
        match = (CSS_HEADER if ext == "css" else SCSS_HEADER).match(data)
        return data[match.end() :] if match else data
    if ext == "html":
        match = HTML_HEADER.match(data)
        if not match:
            return data
        return data[: len(match.group(1) or b"")] + data[match.end() :]
    if ext == "json":
        try:
            value = json_parse(data)
        except ValueError:
            return data
        if not isinstance(value, dict) or not value:
            return data
        if next(iter(value)) != "_generated" or not isinstance(value["_generated"], str):
            return data
        rest = {k: v for k, v in value.items() if k != "_generated"}
        return (json_stringify(rest) + "\n").encode("utf-8")
    return data


def verifies(source_path: str, data: bytes, version: str, expected: str) -> bool:
    """Stripped bytes hash to the manifest's sha256 and re-adding the header gives back exactly the file."""
    try:
        stripped = strip_generated_header(source_path, data)
        return (
            sha256(stripped) == expected
            and add_generated_header(source_path, stripped, version) == data
        )
    except Exception:
        return False


# ------------------------------------------------------------------------------------------- page rules

# What a fetched page or SVG may contain: an allowlist, not a blocklist. The names are the ones the brand package's own
# generated pages and logo SVGs use. tests/fixtures/page_rules/rules.json holds the same lists (the tests check this
# literal against it) and cases.json the accept and reject cases every port must reproduce, messages included.
PAGE_RULES = {
    "supportHosts": ["support.pivotalenergysolutions.com"],
    "html": {
        "tags": [
            "a", "body", "circle", "div", "g", "h1", "head", "html", "link", "main", "meta", "p", "path", "polygon",
            "rect", "style", "svg", "text", "title", "tspan",
        ],
        "attributes": [
            "aria-label", "charset", "class", "content", "cx", "cy", "d", "fill", "font-size", "font-weight", "height",
            "href", "lang", "name", "points", "r", "rel", "role", "rx", "sizes", "stroke-linecap", "stroke-linejoin",
            "stroke-width", "text-anchor", "transform", "type", "viewBox", "width", "x", "xmlns", "y",
        ],
    },
    "svg": {
        "tags": ["circle", "defs", "g", "path", "polygon", "polyline", "rect", "style", "svg"],
        "attributes": [
            "aria-label", "class", "cx", "cy", "d", "data-name", "enable-background", "fill", "fill-rule", "height",
            "id", "points", "r", "role", "style", "transform", "version", "viewBox", "width", "x", "xml:space",
            "xmlns", "xmlns:xlink", "y",
        ],
        "xmlDeclarations": [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<?xml version="1.0" encoding="utf-8"?>',
        ],
    },
    "namespaces": {"xmlns": "http://www.w3.org/2000/svg", "xmlns:xlink": "http://www.w3.org/1999/xlink"},
    "urlAttributes": [
        "action", "background", "cite", "data", "formaction", "href", "icon", "imagesrcset", "longdesc", "lowsrc",
        "manifest", "ping", "poster", "src", "srcset", "xlink:href",
    ],
    "rawText": ["style", "title"],
    "entities": {
        "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ", "copy": "©",
        "mdash": "—", "ndash": "–", "hellip": "…", "lsquo": "‘", "rsquo": "’",
        "ldquo": "“", "rdquo": "”",
    },
}  # fmt: skip


class PageRuleError(Exception):
    pass


_RULE_SETS = {
    kind: {
        "tags": {t.lower() for t in PAGE_RULES[kind]["tags"]},
        "attributes": {a.lower() for a in PAGE_RULES[kind]["attributes"]},
    }
    for kind in ("html", "svg")
}
_URL_ATTRIBUTES = set(PAGE_RULES["urlAttributes"])
# JavaScript's trim() and \s, which differ from Python's str.strip() and re's \s (﻿, \x85, \x1c-\x1f).
_JS_SPACE = "\t\n\v\f\r                  　﻿"  # fmt: skip
_JS_SPACES = re.compile(f"[{_JS_SPACE}]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ENTITY = re.compile(r"&(?:#([0-9]{1,7})|#[xX]([0-9a-fA-F]{1,6})|([A-Za-z][A-Za-z0-9]*));")
_TAG_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_ATTR = re.compile(r'[ \t\n\r\f]+([A-Za-z_:][A-Za-z0-9_.:-]*)="([^"]*)"')
_TAG_END = re.compile(r"[ \t\n\r\f]*(/?)>")
_END_TAG = re.compile(r"</([A-Za-z][A-Za-z0-9-]*)[ \t\n\r\f]*>")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_SUPPORT_URL = re.compile(r"https://([^/?#]*)(?:[/?#]|\Z)")
_DOCTYPE_HTML = re.compile(r"<!DOCTYPE html>", re.IGNORECASE | re.ASCII)
# What no CSS may contain, inline or in a stylesheet: @import and the functions that load from a plain string
# (image-set, src), IE's expression(), any escape (it could spell any of these) and < (it could close a <style>
# element a consumer inlines the CSS into). Matched on the text lower-cased, with control characters removed.
CSS_DENIED = ["@import", "expression(", "image-set(", "-webkit-image-set(", "src(", "\\", "<"]
_CSS_URL = re.compile(r"url\(", re.IGNORECASE | re.ASCII)
_LOCAL_REFERENCE = re.compile(r"#[A-Za-z_][A-Za-z0-9_-]*\Z")
_CSS_SPACE = " \t\n\r\f"


def _js_trim(value: str) -> str:
    return value.strip(_JS_SPACE)


def _decode(text: str, where: str) -> str:
    """Text with every character reference decoded; an & that is not a known reference fails (no browser guessing)."""
    out = []
    i = 0
    while True:
        amp = text.find("&", i)
        if amp == -1:
            out.append(text[i:])
            return "".join(out)
        out.append(text[i:amp])
        m = _ENTITY.match(text, amp)
        if not m:
            raise PageRuleError(f"a raw & in {where}")
        if m.group(3) is not None:
            named = PAGE_RULES["entities"].get(m.group(3))
            if named is None:
                raise PageRuleError(f"the unknown reference &{m.group(3)}; in {where}")
            out.append(named)
        else:
            code = int(m.group(1), 10) if m.group(1) is not None else int(m.group(2), 16)
            if code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                raise PageRuleError(f"an invalid reference in {where}")
            out.append(chr(code))
        i = m.end()


def allowed_target(value: str) -> bool:
    """/path (exactly one leading slash), #fragment, the empty string (this document) or https to a support host. Tabs,
    newlines and control characters are removed and \\ read as /, as a browser does."""
    v = _js_trim(_CONTROL.sub("", value)).replace("\\", "/")
    if v == "" or v.startswith("#"):
        return True
    if v.startswith("/"):
        return not v.startswith("//")
    m = _SUPPORT_URL.match(v)
    return bool(m) and m.group(1) in PAGE_RULES["supportHosts"]


def _css_denied(css: str) -> list[str]:
    flat = _CONTROL.sub("", css).lower()
    return [bad for bad in CSS_DENIED if bad in flat]


def _check_css(css: str, where: str) -> None:
    """Inline CSS (a style attribute or element, or any attribute holding url() such as an SVG fill) may not load
    anything: its only url() targets are fragments in the same document, url(#id)."""
    flat = _CONTROL.sub("", css)
    if _CSS_URL.search(flat):
        targets = _css_url_targets(flat)
        if targets is None or not all(_LOCAL_REFERENCE.match(t) for t in targets):
            raise PageRuleError(f'{where} contains "url("')
    bad = next(iter(_css_denied(css)), None)
    if bad:
        raise PageRuleError(f"{where} contains {json.dumps(bad)}")


def _css_url_targets(css: str) -> list[str] | None:
    """Every url( target in a stylesheet, read the way CSS tokenizes it: a quoted target runs to its matching quote
    (a newline or the end of the text first is undecidable), then optional whitespace and ); an unquoted one runs to
    ), and may not hold a quote, ( or inner whitespace. None when any is undecidable. Escapes are refused already."""
    targets = []
    for m in _CSS_URL.finditer(css):
        i = m.end()
        while i < len(css) and css[i] in _CSS_SPACE:
            i += 1
        if i < len(css) and css[i] in "\"'":
            quote = css[i]
            end = css.find(quote, i + 1)
            if end == -1:
                return None
            target = css[i + 1 : end]
            if any(c in target for c in "\n\r\f"):
                return None
            i = end + 1
            while i < len(css) and css[i] in _CSS_SPACE:
                i += 1
            if i >= len(css) or css[i] != ")":
                return None
        else:
            end = css.find(")", i)
            if end == -1:
                return None
            target = css[i:end].rstrip(_CSS_SPACE)
            if any(c in target for c in "\"'(" + _CSS_SPACE):
                return None
        targets.append(target)
    return targets


def _check_attribute(tag: str, name: str, raw: str, kind: str) -> None:
    key = name.lower()
    if key == "http-equiv":
        raise PageRuleError(f"<{tag}> has http-equiv: no <meta http-equiv> is allowed")
    if key not in _RULE_SETS[kind]["attributes"]:
        raise PageRuleError(f"the attribute {name} on <{tag}> is not allowed")
    value = _decode(raw, f"the {name} attribute of <{tag}>")
    clean = _js_trim(_CONTROL.sub("", value))
    if key in PAGE_RULES["namespaces"]:
        if clean != PAGE_RULES["namespaces"][key]:
            raise PageRuleError(f'{name}="{clean}" on <{tag}> is not the expected namespace')
        return
    if key == "charset" and clean.lower() != "utf-8":
        raise PageRuleError(f'charset="{clean}" on <{tag}> is not utf-8')
    if key == "style":
        _check_css(value, f"the style attribute of <{tag}>")
        return
    if _CSS_URL.search(clean):
        # Any other attribute holding url( (an SVG fill or stroke) is CSS too: only url(#id).
        _check_css(value, f"the {name} attribute of <{tag}>")
    if key in ("srcset", "imagesrcset"):
        targets = [(_JS_SPACES.split(_js_trim(c)) or [""])[0] for c in clean.split(",")]
    elif key == "ping":
        targets = _JS_SPACES.split(clean)
    else:
        targets = [clean]
    is_url = key in _URL_ATTRIBUTES
    for t in targets:
        looks_like_url = bool(_SCHEME.match(t)) or t.replace("\\", "/").startswith("//")
        if (is_url or looks_like_url) and not allowed_target(t):
            raise PageRuleError(f'{name}="{t}" on <{tag}> leaves the site')


def _tokenize_page(text: str, kind: str) -> None:
    """Strict: double-quoted attributes only, no comments, CDATA, processing instructions or other markup declarations
    (an SVG may open with one of the known XML declarations, a page with <!DOCTYPE html>), no < inside <style> or
    <title>. Anything it cannot account for fails; html.parser's leniency is not used on purpose."""
    # ESC switches encodings in ISO-2022 decoders; a page is UTF-8 and has no use for one.
    if "\x1b" in text:
        raise PageRuleError("a raw ESC character")
    rules = _RULE_SETS[kind]
    i = 0
    if kind == "svg":
        decl = next((d for d in PAGE_RULES["svg"]["xmlDeclarations"] if text.startswith(d)), None)
        if decl:
            i = len(decl)
    elif _DOCTYPE_HTML.match(text):
        i = len("<!DOCTYPE html>")
    while i < len(text):
        lt = text.find("<", i)
        _decode(text[i : len(text) if lt == -1 else lt], "text")
        if lt == -1:
            return
        i = lt
        if text.startswith("<!--", i):
            raise PageRuleError("a comment")
        if text.startswith("<![CDATA[", i):
            raise PageRuleError("a CDATA section")
        if text.startswith("<!", i) or text.startswith("<?", i):
            raise PageRuleError("a markup declaration or processing instruction")
        if text.startswith("</", i):
            m = _END_TAG.match(text, i)
            if not m:
                raise PageRuleError("a malformed end tag")
            if m.group(1).lower() not in rules["tags"]:
                raise PageRuleError(f"the tag </{m.group(1)}> is not allowed")
            i = m.end()
            continue
        m = _TAG_NAME.match(text, i + 1)
        if not m:
            raise PageRuleError("a stray <")
        name = m.group(0)
        tag = name.lower()
        if tag not in rules["tags"]:
            raise PageRuleError(f"the tag <{name}> is not allowed")
        i = m.end()
        seen = set()
        while True:
            end = _TAG_END.match(text, i)
            if end:
                i = end.end()
                # A browser ignores the slash on <style/> and <title/> and reads raw text up to the end tag.
                if tag in PAGE_RULES["rawText"] and end.group(1):
                    raise PageRuleError(f"a self-closing <{tag}/>")
                if tag in PAGE_RULES["rawText"]:
                    close = text.find("<", i)
                    m = None if close == -1 else _END_TAG.match(text, close)
                    if not m or m.group(1).lower() != tag:
                        raise PageRuleError(f"a < inside <{tag}>")
                    # Decoded in both kinds: an SVG's style, and an inline <svg><style> in a page (foreign content),
                    # get their references decoded by the parser, and decoding cannot hide a literal url(.
                    body = _decode(text[i:close], f"<{tag}>")
                    if tag == "style":
                        _check_css(body, "<style>")
                    i = m.end()
                break
            a = _ATTR.match(text, i)
            if not a:
                raise PageRuleError(
                    f'a malformed attribute in <{name}> (only name="value" is allowed)'
                )
            key = a.group(1).lower()
            if key in seen:
                raise PageRuleError(f"<{name}> repeats the attribute {a.group(1)}")
            seen.add(key)
            _check_attribute(tag, a.group(1), a.group(2), kind)
            i = a.end()


def page_problems(path: str, data: bytes) -> list[str]:
    """Problems with a selected file's published bytes (no generated header): [] when it may be written. HTML and SVG
    go through the allowlist; CSS and SCSS may hold nothing in CSS_DENIED and only url() targets with no : or //."""
    ext = extension(path)
    if ext not in ("html", "svg", "css", "scss"):
        return []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [f"{path} is not valid UTF-8"]
    if text.startswith("﻿"):
        text = text[1:]  # As TextDecoder does.
    if ext in ("css", "scss"):
        problems = [f"{path} contains {json.dumps(bad)}" for bad in _css_denied(text)]
        targets = _css_url_targets(_CONTROL.sub("", text))
        if targets is None:
            problems.append(f"{path} has a url() that cannot be read")
        else:
            problems += [f"{path} loads {t} with url()" for t in targets if ":" in t or "//" in t]
        return problems
    try:
        _tokenize_page(text, ext)
    except PageRuleError as e:
        return [f"{path} fails the page rules: {e}"]
    return []


# ------------------------------------------------------------------------------------------- selection


def safe_path(path) -> bool:
    """Relative, slash-separated, no empty, dot-leading or traversal segments: safe to join onto --out or a URL."""
    return (
        isinstance(path, str)
        and 0 < len(path) < 512
        and all(SEGMENT.fullmatch(s) for s in path.split("/"))
    )


def glob_to_regex(pattern: str) -> re.Pattern:
    """`*` matches within a path segment, `**` across segments (`**/` also matches no segment)."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*" and pattern[i + 1 : i + 2] == "*":
            i += 1
            if pattern[i + 1 : i + 2] == "/":
                i += 1
                out += "(?:.*/)?"
            else:
                out += ".*"
        elif c == "*":
            out += "[^/]*"
        elif c in ".+?^${}()|[]\\":
            out += "\\" + c
        else:
            out += c
        i += 1
    return re.compile(out, re.DOTALL)


@dataclass
class Selector:
    raw: str
    pattern: str
    regex: re.Pattern | None = None
    dest: str | None = None


def parse_selectors(select: str | None) -> list[Selector]:
    items = [s.strip() for s in str(select or "").split(",")]
    items = [s for s in items if s]
    if not items:
        raise UsageError("--select needs at least one pattern")
    selectors = []
    for raw in items:
        if "=" not in raw:
            selectors.append(Selector(raw=raw, pattern=raw, regex=glob_to_regex(raw)))
            continue
        pattern, dest = raw.split("=", 1)
        if "*" in pattern:
            raise UsageError(f"--select {raw}: only a single file (no *) can be renamed")
        if not safe_path(pattern) or not safe_path(dest):
            raise UsageError(f"--select {raw}: both sides must be relative paths")
        selectors.append(Selector(raw=raw, pattern=pattern, dest=dest))
    return selectors


def select_files(paths: list[str], selectors: list[Selector], strip: str) -> dict[str, str]:
    """Maps output path -> manifest path. A selector that matches nothing is the consumer's mistake."""
    mapping: dict[str, str] = {}
    for s in selectors:
        if s.dest is not None:
            hits = [p for p in paths if p == s.pattern]
        else:
            hits = [p for p in paths if s.regex.fullmatch(p)]
        if not hits:
            raise UsageError(f"--select {s.raw} matches no file in the manifest")
        for source in hits:
            if s.dest is not None:
                to = s.dest
            else:
                to = source[len(strip) :] if strip and source.startswith(strip) else source
            if not safe_path(to) or to in (VERSION_FILE, MANIFEST_FILE):
                raise UsageError(f'cannot write {source} to "{to}"')
            if to in mapping and mapping[to] != source:
                raise UsageError(f"{to} would be written from both {mapping[to]} and {source}")
            mapping[to] = source
    return mapping


# ------------------------------------------------------------------------------------------- options


@dataclass
class Options:
    out: str
    fallback: str
    selectors: list[Selector]
    strip: str
    kind: str
    version: str
    from_npm: str | None
    from_dir: str | None
    base: str
    requested: str


def _origin(parts) -> str:
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def _host(url: str) -> str:
    parts = urlsplit(url)
    return _origin(parts)[len("https://") :]


def validate(
    out=None,
    select=None,
    version=None,
    from_npm=None,
    from_dir=None,
    fallback=None,
    strip=None,
    base_url=None,
) -> Options:
    if not out:
        raise UsageError("--out is required")
    sources = [
        name
        for name, value in (
            ("--version", version),
            ("--from-npm", from_npm),
            ("--from-dir", from_dir),
        )
        if value is not None
    ]
    if len(sources) > 1:
        raise UsageError(f"{' and '.join(sources)} cannot be used together")
    if base_url is not None and (from_npm is not None or from_dir is not None):
        raise UsageError("--base-url only applies to a network fetch")
    if version is not None and version != "latest" and not is_semver(version):
        raise UsageError(f"--version must be latest or x.y.z, not {version}")
    if from_npm is not None and not is_semver(from_npm):
        raise UsageError(f"--from-npm must be x.y.z, not {from_npm}")
    base = DEFAULT_BASE_URL
    if base_url is not None:
        try:
            parts = urlsplit(base_url)
            parts.port  # noqa: B018 - raises on a bad port
        except ValueError:
            raise UsageError(f"--base-url is not a URL: {base_url}") from None
        if not parts.scheme or not (parts.netloc or parts.path):
            raise UsageError(f"--base-url is not a URL: {base_url}")
        if parts.scheme.lower() != "https" or not parts.hostname:
            raise UsageError(f"--base-url must be an https:// URL, not {base_url}")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise UsageError("--base-url must not carry credentials, a query or a fragment")
        base = (_origin(parts) + (parts.path or "/")).rstrip("/")
    selectors = parse_selectors(select)
    kind = "dir" if from_dir is not None else "npm" if from_npm is not None else "network"
    if kind == "dir":
        requested = f"from {from_dir}"
    elif kind == "npm":
        requested = f"{from_npm} from npm"
    else:
        requested = version or "latest"
    return Options(
        out=os.path.abspath(out),
        fallback=os.path.abspath(fallback if fallback is not None else out),
        selectors=selectors,
        strip=strip or "",
        kind=kind,
        version=version or "latest",
        from_npm=from_npm,
        from_dir=from_dir,
        base=base,
        requested=requested,
    )


# ------------------------------------------------------------------------------------------- sources


def parse_json(data: bytes, where: str):
    try:
        return json_parse(data)
    except ValueError:
        raise FetchError(f"{where} is not valid JSON") from None


def check_manifest(manifest, expected: str | None, where: str) -> dict:
    if not isinstance(manifest, dict) or not is_semver(manifest.get("version")):
        raise FetchError(f"{where} has no valid version")
    if expected and manifest["version"] != expected:
        raise FetchError(f"{where} is for version {manifest['version']}, expected {expected}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise FetchError(f"{where} has no files map")
    for path, digest in files.items():
        if not safe_path(path) or not is_hex64(digest):
            raise FetchError(
                f"{where} lists an invalid entry {json.dumps(path, ensure_ascii=False)}"
            )
    return manifest


class _Response:
    def __init__(self, status, headers, read):
        self.status, self.headers, self._read = status, headers, read

    def read(self, *size):
        return self._read(*size)


def default_opener() -> urllib.request.OpenerDirector:
    """https only, and no redirect handler: a 3xx comes back as it is so request() can check the target."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _open(opener, url: str, timeout: float = TIMEOUT_S):
    """One request with the timeout; an HTTP error status is a response, not an exception."""
    try:
        res = opener.open(url, timeout=timeout)
    except urllib.error.HTTPError as e:
        return _Response(e.code, e.headers, getattr(e, "read1", None) or e.read)
    except TimeoutError:
        raise FetchError(f"{url}: timed out after {TIMEOUT_S} s") from None
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, TimeoutError):
            raise FetchError(f"{url}: timed out after {TIMEOUT_S} s") from None
        raise FetchError(f"{url}: {reason}") from None
    except OSError as e:
        raise FetchError(f"{url}: {e}") from None
    status = getattr(res, "status", None) or getattr(res, "code", None)
    return _Response(status, res.headers, getattr(res, "read1", None) or res.read)


def _header(headers, name: str):
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    return getter(name) or getter(name.title()) if getter else None


class Budget:
    """The deadline and size limits for one network fetch, shared by all its requests. clock() is in ms."""

    def __init__(self, limits: dict, clock):
        self.limits, self.clock = limits, clock
        self.deadline_at = clock() + limits["deadline_ms"]
        self.total = 0

    def check(self) -> None:
        if self.clock() > self.deadline_at:
            raise FetchError(
                f"the whole fetch took longer than {self.limits['deadline_ms'] // 1000} s"
            )

    def timeout(self) -> float:
        return max(0.001, min(TIMEOUT_S, (self.deadline_at - self.clock()) / 1000))

    def read(self, res, url: str) -> bytes:
        """Reads a body in chunks, failing as soon as it passes the per-file or total cap or the deadline."""
        cap = self.limits["max_file_bytes"]
        declared = (_header(res.headers, "content-length") or "").strip()
        if declared.isascii() and declared.isdigit() and int(declared) > cap:
            raise FetchError(
                f"{url} is {int(declared)} bytes, over the {cap} byte limit for one file"
            )
        chunks, size = [], 0
        while True:
            try:
                chunk = res.read(_CHUNK)
            except TimeoutError:
                self.check()
                raise FetchError(f"{url}: timed out after {TIMEOUT_S} s") from None
            except OSError as e:
                self.check()
                raise FetchError(f"{url}: {e}") from None
            if not chunk:
                break
            size += len(chunk)
            self.total += len(chunk)
            if size > cap:
                raise FetchError(f"{url} is over the {cap} byte limit for one file")
            if self.total > self.limits["max_total_bytes"]:
                raise FetchError(
                    f"the fetch is over the {self.limits['max_total_bytes']} byte limit for all files"
                )
            self.check()
            chunks.append(chunk)
        return b"".join(chunks)


def request(url: str, host: str, opener, budget: Budget):
    """Follows at most MAX_REDIRECTS redirects itself, and only to https on the base URL's host."""
    current = url
    hop = 0
    while True:
        budget.check()
        try:
            res = _open(opener, current, budget.timeout())
        except FetchError:
            budget.check()
            raise
        if res.status not in REDIRECT_STATUSES:
            return res
        location = _header(res.headers, "location")
        if not location:
            raise FetchError(f"{current} returned HTTP {res.status} without a Location")
        try:
            target = urljoin(current, location)
            parts = urlsplit(target)
            parts.port  # noqa: B018 - raises on a bad port
        except ValueError:
            raise FetchError(f"{current} redirected to an invalid URL {location}") from None
        if (
            parts.scheme.lower() != "https"
            or not parts.hostname
            or _host(target) != host
            or parts.username
            or parts.password
        ):
            raise FetchError(f"{current} redirected to {target}, off https://{host}: refused")
        if hop >= MAX_REDIRECTS:
            raise FetchError(f"{url} redirected more than {MAX_REDIRECTS} times")
        current = target
        hop += 1


@dataclass
class Source:
    source: str
    manifest: dict
    read: object


def network_source(opts: Options, opener, budget: Budget) -> Source:
    base = urlsplit(opts.base)
    host = _host(opts.base)
    origin = _origin(base)
    base_path = base.path.rstrip("/")

    def get(url: str) -> bytes:
        res = request(url, host, opener, budget)
        if res.status != 200:
            raise FetchError(f"{url} returned HTTP {res.status}")
        return budget.read(res, url)

    if opts.version == "latest":
        latest_url = f"{opts.base}/latest.json"
        latest = parse_json(get(latest_url), latest_url)
        version = latest.get("version") if isinstance(latest, dict) else None
        if not is_semver(version):
            raise FetchError(f"{latest_url} has no valid version")
        path = latest.get("manifest")
        under_base = (
            isinstance(path, str)
            and path.startswith(f"{base_path}/")
            and path.endswith("/manifest.json")
            and not re.search(r"[\\?#%]|//", path)
            and not any(s in (".", "..") for s in path.split("/"))
        )
        if not under_base:
            raise FetchError(
                f"{latest_url} names manifest {json.dumps(path, ensure_ascii=False)}, "
                f"which is not under {opts.base}/"
            )
        manifest_url = f"{origin}{path}"
        expected = version
    else:
        manifest_url = f"{opts.base}/{opts.version}/manifest.json"
        expected = opts.version
    manifest = check_manifest(parse_json(get(manifest_url), manifest_url), expected, manifest_url)
    folder = manifest_url[: -len("manifest.json")]
    return Source("network", manifest, lambda path: get(f"{folder}{path}"))


def _os_reason(e: OSError) -> str:
    import errno

    return errno.errorcode.get(e.errno, str(e)) if e.errno else str(e)


def dir_source(folder: str, expected: str | None, source: str) -> Source:
    where = os.path.join(folder, "manifest.json")
    try:
        with open(where, "rb") as f:
            data = f.read()
    except OSError as e:
        raise FetchError(f"cannot read {where}: {_os_reason(e)}") from None
    manifest = check_manifest(parse_json(data, where), expected, where)

    def read(path: str) -> bytes:
        try:
            with open(os.path.join(folder, path), "rb") as f:
                return f.read()
        except OSError as e:
            raise FetchError(f"cannot read {os.path.join(folder, path)}: {_os_reason(e)}") from None

    return Source(source, manifest, read)


def default_npm_pack(spec: str, dest: str) -> str:
    out = subprocess.run(  # nosec B603 B607
        ["npm", "pack", spec, "--json", "--pack-destination", dest],
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    ).stdout
    return os.path.join(dest, os.path.basename(json.loads(out)[0]["filename"]))


@dataclass
class Output:
    source_path: str
    sha256: str
    data: bytes


@dataclass
class FileSet:
    version: str
    source: str
    outputs: dict[str, Output]


def fetch_set(opts: Options, opener, npm_pack, cleanup: list[str], budget: Budget) -> FileSet:
    """Downloads and verifies the whole selection in memory. Returns the set to write, or raises."""
    if opts.kind == "dir":
        src = dir_source(os.path.abspath(opts.from_dir), None, "dir")
    elif opts.kind == "npm":
        tmp = tempfile.mkdtemp(prefix="brand-fetch-npm-")
        cleanup.append(tmp)
        spec = f"{PACKAGE}@{opts.from_npm}"
        try:
            tgz = npm_pack(spec, tmp)
            subprocess.run(  # nosec B603 B607
                ["tar", "-xzf", tgz, "-C", tmp], check=True, capture_output=True
            )
        except subprocess.CalledProcessError as e:
            why = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or str(e))
            raise FetchError(f"npm pack {spec} failed: {str(why).strip()}") from None
        except Exception as e:
            raise FetchError(f"npm pack {spec} failed: {str(e).strip()}") from None
        src = dir_source(os.path.join(tmp, "package", "dist"), opts.from_npm, "npm")
    else:
        src = network_source(opts, opener, budget)

    version, files = src.manifest["version"], src.manifest["files"]
    selection = select_files(list(files), opts.selectors, opts.strip)
    sources = list(dict.fromkeys(selection.values()))
    data: dict[str, bytes] = {}
    problems = []
    for source_path in sources:
        try:
            body = src.read(source_path)
        except Exception as e:
            problems.append(str(e))
            continue
        if sha256(body) != files[source_path]:
            problems.append(f"{source_path} does not match its manifest sha256")
        elif refused := page_problems(source_path, body):
            problems.extend(refused)
        else:
            data[source_path] = body
    if problems:
        raise FetchError("\n".join(problems))

    outputs = {}
    for to, source_path in selection.items():
        try:
            headed = add_generated_header(source_path, data[source_path], version)
        except Exception as e:
            raise FetchError(f"cannot add the generated header to {source_path}: {e}") from None
        if not verifies(source_path, headed, version, files[source_path]):
            raise FetchError(f"{source_path} does not survive adding and stripping its header")
        outputs[to] = Output(source_path, files[source_path], headed)
    return FileSet(version, src.source, outputs)


# ------------------------------------------------------------------------------------------- output and fallback


def read_output_manifest(folder: str) -> dict:
    path = os.path.join(folder, MANIFEST_FILE)
    if not os.path.exists(path):
        raise ValueError(f"{path} not found")
    try:
        with open(path, encoding="utf-8") as f:
            manifest = json_parse(f.read())
    except (ValueError, UnicodeDecodeError):
        raise ValueError(f"{path} is not valid JSON") from None
    if not isinstance(manifest, dict):
        manifest = {}
    version, source, files = manifest.get("version"), manifest.get("source"), manifest.get("files")
    if not is_semver(version) or source not in SOURCES or not isinstance(files, (dict, list)):
        raise ValueError(f"{path} is malformed")
    for to, entry in js_entries(files):
        entry = entry if isinstance(entry, dict) else {}
        if (
            not safe_path(to)
            or not safe_path(entry.get("from"))
            or not is_hex64(entry.get("sha256"))
        ):
            raise ValueError(f"{path} lists an invalid entry {json.dumps(to, ensure_ascii=False)}")
    return {"version": version, "source": source, "files": dict(js_entries(files))}


def _try_write(out: str, file_set: FileSet, error) -> bool:
    """write_set, with a file-system failure reported naming the path instead of a traceback, so --fetch-or-keep
    still applies."""
    try:
        write_set(out, file_set)
        return True
    except OSError as e:
        error(f"cannot write {e.filename or out}: {_os_reason(e)}")
        return False


def write_set(out: str, file_set: FileSet) -> None:
    try:
        previous = read_output_manifest(out)
    except Exception:
        previous = None  # No earlier output to tidy up.
    for to in (previous or {}).get("files", {}):
        if to not in file_set.outputs:
            try:
                os.remove(os.path.join(out, to))
            except FileNotFoundError:
                pass
    for to, output in file_set.outputs.items():
        target = os.path.join(out, to)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            f.write(output.data)
    with open(os.path.join(out, VERSION_FILE), "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{file_set.version}\n")
    files = {
        to: {"from": o.source_path, "sha256": o.sha256}
        for to, o in sorted(file_set.outputs.items())
    }
    manifest = {"version": file_set.version, "source": file_set.source, "files": files}
    with open(os.path.join(out, MANIFEST_FILE), "w", encoding="utf-8", newline="\n") as f:
        f.write(json_stringify(manifest) + "\n")


def load_fallback(folder: str, selectors: list[Selector], strip: str) -> FileSet:
    """Raises (with the reason) unless every file verifies and the set is what --select and --strip pick."""
    manifest = read_output_manifest(folder)
    version = manifest["version"]
    try:
        with open(os.path.join(folder, VERSION_FILE), encoding="utf-8", newline="") as f:
            recorded = f.read()
    except OSError as e:
        raise ValueError(
            f"cannot read {os.path.join(folder, VERSION_FILE)}: {_os_reason(e)}"
        ) from None
    if recorded != f"{version}\n":
        raise ValueError(f"{VERSION_FILE} does not say {version}")
    outputs = {}
    for to, entry in manifest["files"].items():
        path = os.path.join(folder, to)
        if not os.path.exists(path):
            raise ValueError(f"{to} is missing")
        with open(path, "rb") as f:
            data = f.read()
        if not verifies(entry["from"], data, version, entry["sha256"]):
            raise ValueError(f"{to} does not match {PACKAGE} {version}")
        refused = page_problems(entry["from"], strip_generated_header(entry["from"], data))
        if refused:
            raise ValueError("\n".join(refused))
        outputs[to] = Output(entry["from"], entry["sha256"], data)
    mismatch = selection_mismatch(manifest["files"], selectors, strip)
    if mismatch:
        raise ValueError(f"it {mismatch}")
    return FileSet(version, manifest["source"], outputs)


def selection_mismatch(files: dict, selectors: list[Selector], strip: str) -> str | None:
    """Why a recorded set ({to: {from}}) is not what --select and --strip pick from its own from paths, or None."""
    try:
        sources = list(dict.fromkeys(entry["from"] for entry in files.values()))
        expected = select_files(sources, selectors, strip)
    except UsageError as e:
        return f"does not cover the selection: {e}"
    same = len(expected) == len(files) and all(
        expected.get(to) == entry["from"] for to, entry in files.items()
    )
    return None if same else "was fetched with a different --select or --strip"


# ------------------------------------------------------------------------------------------- reporting


def format_warning(message: str, env) -> tuple[str, str]:
    if (env or {}).get("GITHUB_ACTIONS") == "true":
        escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return "stdout", f"::warning title=Brand fetch::{escaped}"
    lines = ["WARNING: brand fetch", "", *message.split("\n")]
    width = max(len(line) for line in lines)
    rule = f"+{'-' * (width + 2)}+"
    return "stderr", "\n".join([rule, *[f"| {line.ljust(width)} |" for line in lines], rule])


def _default_log(stream: str, text: str) -> None:
    target = sys.stdout if stream == "stdout" else sys.stderr
    target.write(f"{text}\n")
    target.flush()


# ------------------------------------------------------------------------------------------- entry points


def fetch_brand(
    options: dict, *, opener=None, env=None, log=None, npm_pack=None, now=None, limits=None
) -> Result:
    opener = opener if opener is not None else default_opener()
    env = env if env is not None else os.environ
    log = log or _default_log
    npm_pack = npm_pack or default_npm_pack
    now = now or (lambda: time.monotonic() * 1000)
    limits = {**LIMITS, **(limits or {})}

    def error(message: str) -> None:
        log("stderr", f"brand-fetch: {message}")

    try:
        opts = validate(**options)
    except UsageError as e:
        error(str(e))
        return FAILED

    started = now()
    cleanup: list[str] = []
    file_set, reason = None, None
    try:
        file_set = fetch_set(opts, opener, npm_pack, cleanup, Budget(limits, now))
    except UsageError as e:
        error(str(e))
        return FAILED
    except Exception as e:
        reason = str(e)
    finally:
        for folder in cleanup:
            shutil.rmtree(folder, ignore_errors=True)

    if file_set is not None:
        if not _try_write(opts.out, file_set, error):
            return FAILED
        log(
            "stdout",
            f"brand-fetch: {PACKAGE} {file_set.version} ({file_set.source}), {len(file_set.outputs)} files "
            f"to {opts.out} in {round(now() - started)} ms",
        )
        return Result(exit=0, warned=False, source=file_set.source, version=file_set.version)

    try:
        fallback = load_fallback(opts.fallback, opts.selectors, opts.strip)
    except Exception as e:
        error(
            f"could not fetch {PACKAGE} {opts.requested}:\n{reason}\n"
            f"and {opts.fallback} has no usable fallback: {e}"
        )
        return FAILED
    elsewhere = opts.fallback != opts.out
    if elsewhere and not _try_write(opts.out, fallback, error):
        return FAILED
    copied = f", copied from {opts.fallback}" if elsewhere else ""
    stream, text = format_warning(
        f"Could not fetch {PACKAGE} {opts.requested}:\n{reason}\n"
        f"The committed fallback (version {fallback.version}) was used{copied}.",
        env,
    )
    log(stream, text)
    return Result(exit=0, warned=True, source="fallback", version=fallback.version)


def check_brand(folder: str, *, log=None) -> Result:
    """Re-verifies every file in <folder>/brand-manifest.json; one line per problem."""
    log = log or _default_log
    out = os.path.abspath(folder)
    try:
        manifest = read_output_manifest(out)
    except Exception as e:
        log("stderr", f"brand-fetch: {e}")
        return FAILED
    v = manifest["version"]
    problems = check_problems(out, manifest)
    if problems:
        for problem in problems:
            log("stderr", f"brand-fetch: {problem}")
        return Result(exit=1, warned=False, source=None, version=v)
    log("stdout", f"brand-fetch: {len(manifest['files'])} files in {out} match {PACKAGE} {v}")
    return Result(exit=0, warned=False, source=None, version=v)


def check_problems(out: str, manifest: dict) -> list[str]:
    v = manifest["version"]
    problems = []
    version_path = os.path.join(out, VERSION_FILE)
    recorded = None
    if os.path.exists(version_path):
        with open(version_path, encoding="utf-8", errors="replace", newline="") as f:
            recorded = f.read()
    if recorded != f"{v}\n":
        problems.append(f"{VERSION_FILE} does not say {v}. Re-run brand-fetch.")
    for to, entry in manifest["files"].items():
        path = os.path.join(out, to)
        if not os.path.exists(path):
            problems.append(
                f"{to} is missing. It is generated from {PACKAGE} {v}: re-run brand-fetch."
            )
            continue
        with open(path, "rb") as f:
            data = f.read()
        if not verifies(entry["from"], data, v, entry["sha256"]):
            problems.append(
                f"{to} differs from {PACKAGE} {v}. It is generated — do not edit it. Change the tokens in "
                "pivotal-energy-solutions/pivotal-website (packages/brand), then re-run brand-fetch."
            )
        else:
            # A committed copy is held to the same page rules as a fetch: an out-of-policy copy is neither kept nor
            # used.
            problems += page_problems(entry["from"], strip_generated_header(entry["from"], data))
    return problems


USAGE = (
    "usage: brand-fetch --out <dir> --select <pattern[=dest],...> [--version latest|x.y.z] [--from-npm x.y.z] "
    "[--from-dir <dist>] [--fallback <dir>] [--strip <prefix>] [--base-url <https url>]\n"
    "       brand-fetch --check <dir>\n"
    "--fetch-or-keep: if the fetch fails in any way, keep --out when it verifies and matches --select, warn and exit 0"
)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def _parser() -> _Parser:
    parser = _Parser(prog="brand-fetch", add_help=False, allow_abbrev=False)
    for name in (
        "out",
        "select",
        "version",
        "from-npm",
        "from-dir",
        "fallback",
        "strip",
        "base-url",
        "check",
    ):
        parser.add_argument(f"--{name}", dest=name.replace("-", "_"))
    parser.add_argument("--fetch-or-keep", dest="fetch_or_keep", action="store_true")
    return parser


def run(argv, *, opener=None, env=None, log=None, npm_pack=None, now=None, limits=None) -> Result:
    log = log or _default_log
    try:
        values = vars(_parser().parse_args(list(argv)))
    except UsageError as e:
        log("stderr", f"brand-fetch: {e}\n{USAGE}")
        return FAILED
    keep = values.pop("fetch_or_keep")
    if values["check"] is not None:
        if keep or any(v is not None for k, v in values.items() if k != "check"):
            log("stderr", f"brand-fetch: --check takes no other options\n{USAGE}")
            return FAILED
        return check_brand(values["check"], log=log)
    if not values["out"] or not values["select"]:
        log("stderr", USAGE)
        return FAILED
    options = {k: v for k, v in values.items() if k != "check"}
    result = fetch_brand(
        options, opener=opener, env=env, log=log, npm_pack=npm_pack, now=now, limits=limits
    )
    if result.exit == 0 or not keep:
        return result
    return keep_committed_copy(
        values["out"], env=env, log=log, select=values["select"], strip=values["strip"]
    )


def keep_committed_copy(out: str, *, env=None, log=None, select=None, strip=None) -> Result:
    """--fetch-or-keep: after any failed fetch, including a usage error such as a selected file missing from the
    live manifest, keep --out as committed if it verifies and was fetched for exactly this --select and --strip. A
    website publish must never fail a deploy; a broken committed copy, or one made for another selection, still does
    (exit 1)."""
    env = env if env is not None else os.environ
    log = log or _default_log
    folder = os.path.abspath(out)
    try:
        manifest = read_output_manifest(folder)
        problems = check_problems(folder, manifest)
        mismatch = selection_mismatch(manifest["files"], parse_selectors(select), strip or "")
        if mismatch:
            problems.append(f"the committed copy {mismatch}")
    except Exception as e:
        problems, manifest = [str(e)], None
    if problems:
        for problem in problems:
            log("stderr", f"brand-fetch: {problem}")
        log(
            "stderr",
            f"brand-fetch: the fetch failed and the committed copy in {folder} does not verify",
        )
        return FAILED
    stream, text = format_warning(
        f"brand-fetch could not refresh {folder} (see the error above).\n"
        f"The committed copy (version {manifest['version']}) was kept.",
        env,
    )
    log(stream, text)
    return Result(exit=0, warned=True, source="fallback", version=manifest["version"])


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]).exit)
