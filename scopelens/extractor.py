"""
extractor.py — Pattern matching engine for ScopeLens.

This is the "brain" of the tool. Given an HTML page or a JS file,
it scans the text for patterns that suggest API endpoints.

Each pattern has:
  - a compiled regex
  - a name (used for reporting)
  - which capture group contains the URL/path
  - the endpoint type it implies (REST, GraphQL, etc.)
  - a base confidence score

We collect every match as an Evidence object and return raw findings
(before normalization/deduplication — that happens in normalizer.py).

Important: we only FIND things here. We don't decide if they're real
endpoints or filter them. That's the normalizer's job.

FIXES in this version:
  - _extract_method_hint now detects HTML form method="post" correctly
  - Template literals like ${var} are detected and skipped early
"""

import logging
import re
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .models import EndpointType, Evidence, Finding, HttpMethod

logger = logging.getLogger("scopelens.extractor")


# ── Pattern definitions ───────────────────────────────────────────────────────
# Each entry: (pattern_name, regex, group_index, endpoint_type, base_confidence)
#
# group_index = which capture group in the regex has the URL/path
# base_confidence = starting score before the scorer adjusts it

PATTERNS: list[tuple[str, re.Pattern, int, EndpointType, float]] = [
    # fetch("/api/users") or fetch('https://...')
    (
        "fetch_call",
        re.compile(r"""fetch\s*\(\s*['"`]([^'"`\s]{3,200})['"`]"""),
        1, EndpointType.REST, 0.85,
    ),
    # axios.get("/api/data")  axios.post(...)  etc.
    (
        "axios_call",
        re.compile(r"""axios\s*\.\s*(?:get|post|put|patch|delete|head)\s*\(\s*['"`]([^'"`\s]{3,200})['"`]""", re.IGNORECASE),
        1, EndpointType.REST, 0.85,
    ),
    # axios({ url: "/api/..." })
    (
        "axios_config",
        re.compile(r"""axios\s*\(\s*\{[^}]*url\s*:\s*['"`]([^'"`\s]{3,200})['"`]""", re.IGNORECASE | re.DOTALL),
        1, EndpointType.REST, 0.80,
    ),
    # new XMLHttpRequest() then .open("GET", "/api/...")
    (
        "xhr_open",
        re.compile(r"""\.open\s*\(\s*['"`](GET|POST|PUT|PATCH|DELETE)['"`]\s*,\s*['"`]([^'"`\s]{3,200})['"`]""", re.IGNORECASE),
        2, EndpointType.REST, 0.85,
    ),
    # GraphQL: operationName or query: `query { ... }`
    (
        "graphql_query",
        re.compile(r"""(?:query|mutation|subscription)\s*\{""", re.IGNORECASE),
        0, EndpointType.GRAPHQL, 0.70,
    ),
    # GraphQL endpoint hint: /graphql  /api/graphql
    (
        "graphql_endpoint",
        re.compile(r"""['"`](/(?:[a-z0-9_-]*/)*graphql(?:/[a-z0-9_-]*)?)['"`]""", re.IGNORECASE),
        1, EndpointType.GRAPHQL, 0.80,
    ),
    # WebSocket: new WebSocket("wss://...")
    (
        "websocket_new",
        re.compile(r"""new\s+WebSocket\s*\(\s*['"`](wss?://[^'"`\s]{3,200})['"`]""", re.IGNORECASE),
        1, EndpointType.WS, 0.90,
    ),
    # WebSocket path hint: io("https://...") from socket.io
    (
        "socketio",
        re.compile(r"""(?:io|socket\.io)\s*\(\s*['"`]([^'"`\s]{3,200})['"`]""", re.IGNORECASE),
        1, EndpointType.WS, 0.75,
    ),
    # Hardcoded route strings: "/api/v1/something"
    (
        "api_path_string",
        re.compile(r"""['"`](/api(?:/v\d+)?/[a-z0-9_/-]{2,100})['"`]""", re.IGNORECASE),
        1, EndpointType.REST, 0.60,
    ),
    # RPC hints: .call(  .invoke(  .rpc(
    (
        "rpc_call",
        re.compile(r"""\.(?:call|invoke|rpc|dispatch)\s*\(\s*['"`]([a-z0-9_./-]{3,80})['"`]""", re.IGNORECASE),
        1, EndpointType.RPC, 0.55,
    ),
    # HTML form actions: <form action="/submit" method="post">
    (
        "form_action",
        re.compile(r"""<form[^>]+action\s*=\s*['"]([^'"]{3,200})['"]""", re.IGNORECASE),
        1, EndpointType.REST, 0.75,
    ),
    # href with /api/ path
    (
        "href_api_path",
        re.compile(r"""href\s*=\s*['"]([^'"#]{0,200}/api/[^'"]{2,100})['"]""", re.IGNORECASE),
        1, EndpointType.REST, 0.65,
    ),
]

# Separate method-detection patterns
METHOD_PATTERNS: list[tuple[str, re.Pattern, HttpMethod]] = [
    ("fetch_method", re.compile(r"""method\s*:\s*['"`](GET|POST|PUT|PATCH|DELETE)['"`]""", re.IGNORECASE), HttpMethod.GET),
    ("axios_method", re.compile(r"""axios\.(get|post|put|patch|delete)\s*\(""", re.IGNORECASE), HttpMethod.GET),
    ("xhr_method", re.compile(r"""\.open\s*\(\s*['"`](GET|POST|PUT|PATCH|DELETE)['"`]""", re.IGNORECASE), HttpMethod.GET),
]

# Strings we should always skip — they're library code, not real endpoints
IGNORELIST = {
    "/api/",
    "/api/v1/",
    "/api/v2/",
    "http://",
    "https://",
    "",
}

# Regex to detect JS template literals like ${variable} — these aren't real URLs
TEMPLATE_LITERAL_RE = re.compile(r"\$\{")


def _is_template_literal(value: str) -> bool:
    """
    Return True if this string contains a JS template literal placeholder.
    e.g. "${N.apiHost}/forms/${id}/submit" is NOT a real URL — it's a
    JavaScript string that only becomes a real URL after the code runs.
    We can't resolve these statically, so we skip them.
    """
    return bool(TEMPLATE_LITERAL_RE.search(value))


def _extract_method_hint(text: str) -> HttpMethod:
    """
    Look at surrounding text and try to guess the HTTP method.
    Returns HttpMethod.UNKNOWN if we can't tell.

    FIX: Now checks HTML form method="post" attribute first,
    which is what was causing /session and /login to show UNKNOWN.
    """
    # ── Fix: check HTML form method attribute ────────────────────────────
    # This catches: <form action="/login" method="post">
    form_method_match = re.search(
        r"""<form[^>]+method\s*=\s*['"](\w+)['"]""",
        text,
        re.IGNORECASE,
    )
    if form_method_match:
        try:
            return HttpMethod(form_method_match.group(1).upper())
        except ValueError:
            pass

    # ── Check JS method patterns ─────────────────────────────────────────
    for _, pattern, _ in METHOD_PATTERNS:
        m = pattern.search(text)
        if m:
            try:
                return HttpMethod(m.group(1).upper())
            except (ValueError, IndexError):
                pass

    # ── Plain string checks as fallback ──────────────────────────────────
    lower = text.lower()
    if "axios.get" in lower or "method: 'get'" in lower or 'method: "get"' in lower:
        return HttpMethod.GET
    if "axios.post" in lower or "method: 'post'" in lower or 'method: "post"' in lower:
        return HttpMethod.POST
    if "axios.put" in lower or "method: 'put'" in lower:
        return HttpMethod.PUT
    if "axios.delete" in lower or "method: 'delete'" in lower:
        return HttpMethod.DELETE
    if "axios.patch" in lower or "method: 'patch'" in lower:
        return HttpMethod.PATCH

    return HttpMethod.UNKNOWN


def _run_patterns(text: str, source_url: str, base_url: str) -> list[Finding]:
    """
    Apply all PATTERNS to a chunk of text.
    Returns a list of raw (unnormalized) Finding objects.

    text       : the full HTML or JS content
    source_url : where this text came from (for evidence)
    base_url   : used to resolve relative URLs to absolute
    """
    raw_findings: list[Finding] = []
    lines = text.splitlines()

    for pattern_name, regex, group_idx, endpoint_type, base_conf in PATTERNS:
        for match in regex.finditer(text):
            try:
                if group_idx == 0:
                    # Pattern matched whole expression (e.g. graphql_query)
                    raw_value = match.group(0)
                else:
                    raw_value = match.group(group_idx)
            except IndexError:
                continue

            raw_value = raw_value.strip()

            # Skip empty, too-short, or ignorelisted values
            if not raw_value or raw_value in IGNORELIST or len(raw_value) < 2:
                continue

            # ── NEW: skip JS template literals ────────────────────────────
            # These look like fetch(`${host}/api/${id}`) — not resolvable
            if _is_template_literal(raw_value):
                logger.debug(f"Skipping template literal: {raw_value!r}")
                continue

            # Find approximate line number
            match_start = match.start()
            line_number = text[:match_start].count("\n") + 1

            # Get surrounding context for the snippet (up to 3 lines)
            snippet_start = max(0, line_number - 2)
            snippet_end = min(len(lines), line_number + 1)
            snippet = "\n".join(lines[snippet_start:snippet_end]).strip()

            evidence = Evidence(
                source_url=source_url,
                snippet=snippet[:300],
                line_hint=line_number,
                pattern=pattern_name,
            )

            # Resolve relative paths to absolute URLs
            if raw_value.startswith(("/", ".")):
                full_url = urljoin(base_url, raw_value)
            elif raw_value.startswith(("http://", "https://", "ws://", "wss://")):
                full_url = raw_value
            else:
                full_url = urljoin(base_url, "/" + raw_value)

            # Detect HTTP method from surrounding context window
            context_window = text[max(0, match.start() - 200): match.end() + 200]
            method = _extract_method_hint(context_window)

            finding = Finding(
                endpoint=raw_value,
                full_url=full_url,
                method=method,
                kind=endpoint_type,
                confidence=base_conf,
                evidence=[evidence],
            )
            raw_findings.append(finding)

    return raw_findings


class Extractor:
    """
    Main extraction interface.

    Usage:
        extractor = Extractor(base_url="https://example.com")
        findings = extractor.extract_from_html(page.html, page.url)
        findings += extractor.extract_from_js(js_text, js_url)
    """

    def __init__(self, base_url: str):
        self.base_url = base_url

    def extract_from_html(self, html: str, source_url: str) -> list[Finding]:
        """
        Extract findings from an HTML page.

        Two passes:
        1. Run all patterns on raw HTML (catches form actions, inline hints)
        2. Extract inline <script> blocks and run patterns on those too
           (better line numbers for embedded JS)
        """
        findings = _run_patterns(html, source_url, self.base_url)

        # Scan inline <script> blocks individually
        soup = BeautifulSoup(html, "html.parser")
        for script_tag in soup.find_all("script", src=False):
            js_content = script_tag.string
            if js_content and len(js_content) > 10:
                inline_findings = _run_patterns(
                    js_content,
                    source_url=f"{source_url}#inline-script",
                    base_url=self.base_url,
                )
                findings.extend(inline_findings)

        logger.debug(f"Extracted {len(findings)} raw hits from HTML: {source_url}")
        return findings

    def extract_from_js(self, js_text: str, source_url: str) -> list[Finding]:
        """
        Extract findings from a JavaScript file.
        Runs all patterns on the full JS text.
        """
        findings = _run_patterns(js_text, source_url, self.base_url)
        logger.debug(f"Extracted {len(findings)} raw hits from JS: {source_url}")
        return findings
