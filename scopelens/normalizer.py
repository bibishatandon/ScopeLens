"""
normalizer.py — Clean, normalize, and deduplicate findings.

After extraction we have a big messy pile of raw hits. Many are
duplicates (the same endpoint found on 5 different pages). Some have
query parameters we want to strip. Some are noise.

This file's job:
1. Normalize paths (lowercase, strip trailing slash, remove common params)
2. Merge duplicate findings (combine their evidence lists)
3. Filter out obvious junk (too short, data: URIs, library internals)

The key function is `normalize_findings(raw_list)` which takes a flat
list of Finding objects and returns a deduplicated, cleaned list.

FIXES in this version:
  - Added JS template literal filter: ${var} strings are rejected
  - Added more noise substrings for GitHub-style minified JS assets
"""

import logging
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from .models import EndpointType, Finding, HttpMethod

logger = logging.getLogger("scopelens.normalizer")


# ── Patterns we reject entirely ───────────────────────────────────────────────
REJECT_PATTERNS = [
    re.compile(r"^data:"),                   # data: URIs (inline images etc)
    re.compile(r"^javascript:"),            # javascript: pseudo-links
    re.compile(r"^#"),                      # bare fragment links
    re.compile(r"\.(png|jpg|jpeg|gif|svg|ico|woff|woff2|ttf|eot|mp4|mp3|webp|otf)$", re.IGNORECASE),
    re.compile(r"^(true|false|null|undefined)$", re.IGNORECASE),
    re.compile(r"^\d+$"),                   # pure numbers
    re.compile(r"\$\{"),                    # JS template literals: ${variable}
    re.compile(r"^query\s*\{"),             # raw GraphQL query text (not a URL)
    re.compile(r"^mutation\s*\{"),          # raw GraphQL mutation text
    re.compile(r"^subscription\s*\{"),      # raw GraphQL subscription text
]

# Query params that don't affect the endpoint identity (tracking, cache-bust)
STRIP_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "_ga", "fbclid", "ref", "source", "v", "ver", "version",
    "cache", "t", "ts", "timestamp", "cb", "nocache",
}

# Known library/framework paths that aren't real API endpoints
KNOWN_NOISE_SUBSTRINGS = [
    "node_modules", "webpack", "__webpack", "hot-update",
    "sockjs", "/__/", "/static/js/", "/static/css/",
    "polyfill", "chunk.", ".min.js", ".bundle.js",
    "cdn.jsdelivr", "cdnjs.cloudflare", "unpkg.com",
    "fonts.googleapis", "ajax.googleapis",
    # GitHub-specific minified asset paths
    "githubassets.com/assets/",
    "rspackchunk", "performance.mark",
]


def _is_noise(endpoint: str) -> bool:
    """
    Return True if this endpoint is clearly not a real API path.
    We check against our reject patterns and known-noise substrings.
    """
    if not endpoint or len(endpoint) < 3:
        return True

    for pat in REJECT_PATTERNS:
        if pat.search(endpoint):
            return True

    lower = endpoint.lower()
    for noise in KNOWN_NOISE_SUBSTRINGS:
        if noise in lower:
            return True

    return False


def _normalize_url(url: str) -> str:
    """
    Canonicalize a URL so duplicates with trivial differences collapse.

    Steps:
    - Lowercase scheme and host
    - Remove trailing slash from path (except root /)
    - Remove tracking query parameters
    - Sort remaining query parameters for stable comparison
    - Remove fragment
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return url

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path

    # Remove trailing slash unless it's the root path
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # Clean query params: strip tracking ones, sort the rest
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=False)
        cleaned = {k: v for k, v in params.items() if k.lower() not in STRIP_PARAMS}
        query = urlencode(sorted(cleaned.items()), doseq=True)
    else:
        query = ""

    return urlunparse((scheme, netloc, path, "", query, ""))


def _normalize_endpoint_key(endpoint: str) -> str:
    """
    Create a stable deduplication key for a raw endpoint string.

    - Strips whitespace
    - Lowercases
    - Normalizes URL structure if it looks like a URL or path
    - Collapses repeated slashes
    """
    ep = endpoint.strip().lower()

    # If it looks like a URL or path, run full URL normalization
    if ep.startswith("/") or ep.startswith("http"):
        try:
            normalized = _normalize_url(ep)
            return normalized
        except Exception:
            pass

    # For non-URL strings (RPC names etc), just clean up slashes
    ep = re.sub(r"/+", "/", ep)
    return ep


def _merge_method(a: HttpMethod, b: HttpMethod) -> HttpMethod:
    """
    When merging two findings for the same endpoint, pick the
    more specific HTTP method. UNKNOWN is always the weakest.
    """
    if a != HttpMethod.UNKNOWN:
        return a
    return b


def _merge_kind(a: EndpointType, b: EndpointType) -> EndpointType:
    """
    When merging two findings for the same endpoint, prefer the
    more specific classification. Priority: GraphQL > WS > RPC > REST > Unknown.
    """
    priority = {
        EndpointType.GRAPHQL: 5,
        EndpointType.WS: 4,
        EndpointType.RPC: 3,
        EndpointType.REST: 2,
        EndpointType.UNKNOWN: 1,
    }
    return a if priority.get(a, 0) >= priority.get(b, 0) else b


def normalize_findings(raw_findings: list[Finding]) -> list[Finding]:
    """
    Main normalization pipeline.

    1. Filter noise (template literals, images, CDN URLs, etc.)
    2. Normalize each endpoint to a canonical key
    3. Merge duplicates (combine evidence, keep best metadata)

    Returns a clean, deduplicated list of Finding objects.
    """
    # bucket: canonical_key → Finding
    merged: dict[str, Finding] = {}

    for finding in raw_findings:
        if _is_noise(finding.endpoint):
            logger.debug(f"Noise filtered: {finding.endpoint!r}")
            continue

        key = _normalize_endpoint_key(finding.endpoint)
        if not key or len(key) < 3:
            continue

        if key in merged:
            # Already seen — merge this finding's evidence into the existing one
            existing = merged[key]
            existing.evidence.extend(finding.evidence)
            # Keep the more specific method and type
            existing.method = _merge_method(existing.method, finding.method)
            existing.kind = _merge_kind(existing.kind, finding.kind)
            # Keep the highest confidence seen so far (scorer will refine later)
            existing.confidence = max(existing.confidence, finding.confidence)
        else:
            # First time seeing this endpoint
            finding.full_url = _normalize_url(finding.full_url) if finding.full_url else finding.full_url
            merged[key] = finding

    result = list(merged.values())
    logger.info(f"Normalization: {len(raw_findings)} raw → {len(result)} unique findings")
    return result
