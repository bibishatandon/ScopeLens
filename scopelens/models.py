"""
models.py — Data structures for ScopeLens findings.

Think of this file as defining the "shape" of every piece of data
the tool collects. Using Python dataclasses means we get automatic
__init__, __repr__, and easy serialization without writing boilerplate.

Every discovered endpoint becomes a Finding object. The ScanResult
wraps all findings from one full crawl session.
"""

from dataclasses import dataclass, field
from typing import Optional
from enum import Enum


class EndpointType(str, Enum):
    """
    What kind of endpoint did we find?
    REST   = normal HTTP API  (/api/users, GET /products)
    GRAPHQL = GraphQL query/mutation
    RPC    = remote procedure call style
    WS     = WebSocket (ws:// or wss://)
    UNKNOWN = we found something but couldn't classify it
    """
    REST = "REST"
    GRAPHQL = "GraphQL"
    RPC = "RPC"
    WS = "WebSocket"
    UNKNOWN = "Unknown"


class HttpMethod(str, Enum):
    """
    The HTTP method we think this endpoint uses.
    UNKNOWN means we couldn't figure it out from the source.
    """
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"
    UNKNOWN = "UNKNOWN"


@dataclass
class Evidence:
    """
    A single piece of proof that an endpoint exists.

    source_url  : the page or JS file where we found this
    snippet     : the actual text that matched (e.g. 'fetch("/api/users")')
    line_hint   : approximate line number if we can figure it out
    pattern     : which regex pattern matched (e.g. "fetch_call")
    """
    source_url: str
    snippet: str
    line_hint: Optional[int] = None
    pattern: str = ""


@dataclass
class Finding:
    """
    One discovered endpoint. This is the core unit of ScopeLens output.

    endpoint    : the normalized URL or path (e.g. "/api/users")
    full_url    : absolute URL if we could resolve it
    method      : HTTP method (GET, POST, etc.)
    kind        : REST / GraphQL / RPC / WebSocket / Unknown
    confidence  : 0.0–1.0 score. Higher = more reliable evidence
    evidence    : list of Evidence objects (there may be multiple hits)
    """
    endpoint: str
    full_url: str = ""
    method: HttpMethod = HttpMethod.UNKNOWN
    kind: EndpointType = EndpointType.UNKNOWN
    confidence: float = 0.0
    evidence: list[Evidence] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert this finding to a plain dict for JSON serialization."""
        return {
            "endpoint": self.endpoint,
            "full_url": self.full_url,
            "method": self.method.value,
            "kind": self.kind.value,
            "confidence": round(self.confidence, 2),
            "evidence": [
                {
                    "source_url": e.source_url,
                    "snippet": e.snippet[:200],          # cap snippet length
                    "line_hint": e.line_hint,
                    "pattern": e.pattern,
                }
                for e in self.evidence
            ],
        }


@dataclass
class ScanResult:
    """
    The complete output of one ScopeLens run.

    target_url  : the URL we were asked to scan
    pages_crawled : how many pages we actually visited
    findings    : all deduplicated findings we discovered
    errors      : any URLs we tried but failed to fetch
    """
    target_url: str
    pages_crawled: int = 0
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize the whole scan to a dict."""
        return {
            "target_url": self.target_url,
            "pages_crawled": self.pages_crawled,
            "total_findings": len(self.findings),
            "errors": self.errors,
            "findings": [f.to_dict() for f in self.findings],
        }