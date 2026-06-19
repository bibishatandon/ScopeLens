"""
tests/test_normalizer.py — Unit tests for the normalization layer.

Run with:  python -m pytest tests/ -v
Or simply: python tests/test_normalizer.py
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from scopelens.normalizer import (
    _is_noise,
    _normalize_url,
    _normalize_endpoint_key,
    normalize_findings,
)
from scopelens.models import Evidence, Finding, EndpointType, HttpMethod


def make_finding(endpoint: str, kind=EndpointType.REST) -> Finding:
    """Helper: create a minimal Finding for testing."""
    return Finding(
        endpoint=endpoint,
        full_url=f"https://example.com{endpoint}" if endpoint.startswith("/") else endpoint,
        method=HttpMethod.GET,
        kind=kind,
        confidence=0.8,
        evidence=[Evidence(source_url="https://example.com", snippet="test", pattern="test_pat")],
    )


# ── Noise detection tests ─────────────────────────────────────────────────────

def test_noise_data_uri():
    assert _is_noise("data:image/png;base64,abc") is True

def test_noise_pure_number():
    assert _is_noise("12345") is True

def test_noise_too_short():
    assert _is_noise("x") is True

def test_noise_image_extension():
    assert _is_noise("/assets/logo.png") is True

def test_noise_cdn():
    assert _is_noise("https://cdn.jsdelivr.net/something.js") is True

def test_not_noise_api_path():
    assert _is_noise("/api/v1/users") is False

def test_not_noise_full_url():
    assert _is_noise("https://example.com/api/data") is False


# ── URL normalization tests ───────────────────────────────────────────────────

def test_normalize_strips_fragment():
    url = "https://example.com/page#section"
    result = _normalize_url(url)
    assert "#section" not in result

def test_normalize_strips_trailing_slash():
    url = "https://example.com/api/users/"
    result = _normalize_url(url)
    assert result == "https://example.com/api/users"

def test_normalize_keeps_root_slash():
    url = "https://example.com/"
    result = _normalize_url(url)
    assert result.endswith("/")

def test_normalize_strips_utm_params():
    url = "https://example.com/page?utm_source=google&id=5"
    result = _normalize_url(url)
    assert "utm_source" not in result
    assert "id=5" in result

def test_normalize_lowercases_host():
    url = "HTTPS://EXAMPLE.COM/api"
    result = _normalize_url(url)
    assert "example.com" in result


# ── Deduplication tests ───────────────────────────────────────────────────────

def test_deduplication_merges_same_endpoint():
    f1 = make_finding("/api/users")
    f2 = make_finding("/api/users")
    f2.evidence = [Evidence(source_url="https://example.com/page2", snippet="other", pattern="fetch_call")]

    result = normalize_findings([f1, f2])
    assert len(result) == 1
    # Should have merged evidence from both
    assert len(result[0].evidence) == 2

def test_deduplication_keeps_distinct_endpoints():
    f1 = make_finding("/api/users")
    f2 = make_finding("/api/products")

    result = normalize_findings([f1, f2])
    assert len(result) == 2

def test_noise_is_filtered():
    f1 = make_finding("/api/users")
    f_noise = make_finding("data:image/png;base64,abc")

    result = normalize_findings([f1, f_noise])
    assert len(result) == 1
    assert result[0].endpoint == "/api/users"


# ── Run tests manually if not using pytest ────────────────────────────────────

if __name__ == "__main__":
    tests = [
        test_noise_data_uri,
        test_noise_pure_number,
        test_noise_too_short,
        test_noise_image_extension,
        test_noise_cdn,
        test_not_noise_api_path,
        test_not_noise_full_url,
        test_normalize_strips_fragment,
        test_normalize_strips_trailing_slash,
        test_normalize_keeps_root_slash,
        test_normalize_strips_utm_params,
        test_normalize_lowercases_host,
        test_deduplication_merges_same_endpoint,
        test_deduplication_keeps_distinct_endpoints,
        test_noise_is_filtered,
    ]

    passed = 0
    failed = 0
    for test_fn in tests:
        try:
            test_fn()
            print(f"  ✅ {test_fn.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ❌ {test_fn.__name__}: {e}")
            failed += 1

    print(f"\n{passed}/{passed+failed} tests passed")
    if failed:
        sys.exit(1)