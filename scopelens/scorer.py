"""
scorer.py — Confidence scoring for ScopeLens findings.

After normalization, every Finding has a rough confidence score from
its base pattern. This file refines those scores by looking at:

  1. Evidence count   — more sources = more confidence
  2. Pattern strength — fetch() is stronger than a bare string match
  3. Corroboration    — being found by multiple different patterns
  4. Endpoint shape   — /api/v1/users looks more real than /x

Scores are on a 0.0–1.0 scale:
  0.9–1.0 : almost certainly a real endpoint
  0.7–0.9 : strong evidence
  0.5–0.7 : moderate evidence (worth reviewing)
  0.3–0.5 : weak (pattern match with little context)
  < 0.3   : very weak (might be noise that slipped through)
"""

import re

from .models import EndpointType, Finding, HttpMethod

# ── Pattern strength weights ──────────────────────────────────────────────────
# Higher = stronger evidence. These modulate the base confidence.
PATTERN_WEIGHTS: dict[str, float] = {
    "fetch_call": 1.0,
    "axios_call": 1.0,
    "axios_config": 0.95,
    "xhr_open": 1.0,
    "websocket_new": 1.0,
    "graphql_endpoint": 0.95,
    "graphql_query": 0.70,
    "form_action": 0.85,
    "href_api_path": 0.70,
    "api_path_string": 0.60,
    "socketio": 0.80,
    "rpc_call": 0.55,
}

# Patterns that look like strong API paths
STRONG_PATH_RE = re.compile(
    r"^/api(?:/v\d+)?/[a-z0-9_-]{2,}", re.IGNORECASE
)
GRAPHQL_PATH_RE = re.compile(r"/graphql", re.IGNORECASE)
WS_SCHEME_RE = re.compile(r"^wss?://")


def _evidence_boost(evidence_count: int) -> float:
    """
    More independent pieces of evidence = more confidence.
    Returns a multiplier between 1.0 and 1.15.
    """
    if evidence_count >= 5:
        return 1.15
    if evidence_count >= 3:
        return 1.10
    if evidence_count >= 2:
        return 1.05
    return 1.0


def _pattern_diversity_boost(patterns_seen: set[str]) -> float:
    """
    If multiple DIFFERENT patterns all found the same endpoint,
    that's a strong corroboration signal.
    """
    count = len(patterns_seen)
    if count >= 3:
        return 1.10
    if count >= 2:
        return 1.05
    return 1.0


def _shape_boost(finding: Finding) -> float:
    """
    Endpoints with strong structural shapes get a small boost.
    e.g. /api/v1/users is more likely real than /x
    """
    ep = finding.endpoint
    if GRAPHQL_PATH_RE.search(ep):
        return 1.05
    if WS_SCHEME_RE.match(ep):
        return 1.05
    if STRONG_PATH_RE.match(ep):
        return 1.05
    if finding.kind == EndpointType.GRAPHQL:
        return 1.03
    return 1.0


def _method_boost(finding: Finding) -> float:
    """Knowing the HTTP method is a small positive signal."""
    if finding.method != HttpMethod.UNKNOWN:
        return 1.03
    return 1.0


def _best_pattern_weight(finding: Finding) -> float:
    """Get the highest pattern weight among all evidence items."""
    weight = 0.5   # default if pattern is unrecognized
    for ev in finding.evidence:
        w = PATTERN_WEIGHTS.get(ev.pattern, 0.5)
        if w > weight:
            weight = w
    return weight


def score_finding(finding: Finding) -> float:
    """
    Compute the final confidence score for a single finding.

    Steps:
    1. Start from the base pattern weight
    2. Apply evidence count boost
    3. Apply pattern diversity boost (corroboration)
    4. Apply structural shape boost
    5. Apply method-known boost
    6. Clamp to [0.0, 1.0]

    Modifies finding.confidence in place and also returns the value.
    """
    base = _best_pattern_weight(finding)

    patterns_seen = {ev.pattern for ev in finding.evidence}
    evidence_count = len(finding.evidence)

    score = base
    score *= _evidence_boost(evidence_count)
    score *= _pattern_diversity_boost(patterns_seen)
    score *= _shape_boost(finding)
    score *= _method_boost(finding)

    # Clamp
    score = min(1.0, max(0.0, score))
    finding.confidence = round(score, 3)
    return finding.confidence


def score_findings(findings: list[Finding]) -> list[Finding]:
    """
    Score all findings and sort them by confidence (highest first).
    This is the main entry point called from cli.py.
    """
    for f in findings:
        score_finding(f)
    findings.sort(key=lambda f: f.confidence, reverse=True)
    return findings