"""
cli.py — Command-line interface for ScopeLens.

This is the conductor: it reads the user's arguments and calls
every other module in the right order.

Two sub-commands:
  scan  : crawl a target and produce reports
  diff  : compare two previous scan JSON reports

Flow for 'scan':
  parse args → build HttpClient → build Crawler → crawl pages
  → extract findings from each page/JS → normalize → score → report
"""

import argparse
import logging
import os
import sys
from urllib.parse import urlparse

from .client import HttpClient
from .crawler import Crawler
from .differ import diff_reports, write_diff_report
from .extractor import Extractor
from .models import ScanResult
from .normalizer import normalize_findings
from .reporter import generate_reports
from .scorer import score_findings


def _setup_logging(verbose: bool) -> None:
    """
    Configure logging for the whole application.
    verbose=True → show DEBUG messages (very detailed)
    verbose=False → show INFO and above (normal)
    """
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
        level=level,
        stream=sys.stderr,
    )


def _make_arg_parser() -> argparse.ArgumentParser:
    """
    Build the argument parser with two sub-commands: scan and diff.
    argparse handles --help automatically for us.
    """
    parser = argparse.ArgumentParser(
        prog="scopelens",
        description=(
            "ScopeLens — Authorized web application endpoint discovery.\n"
            "Only scan systems you have explicit permission to test."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Basic scan with default settings
  python main.py scan https://example.com

  # Deeper scan with custom rate limiting
  python main.py scan https://example.com --depth 4 --pages 100 --rate 1.0

  # Scan with auth header
  python main.py scan https://app.example.com --header "Authorization: Bearer TOKEN"

  # Specify output file prefix
  python main.py scan https://example.com --output-prefix myapp

  # Diff two previous scans
  python main.py diff output/scan_monday.json output/scan_friday.json
        """,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ── scan sub-command ──────────────────────────────────────────────────
    scan_p = sub.add_parser("scan", help="Crawl a target and discover endpoints")
    scan_p.add_argument(
        "target_url",
        help="The seed URL to start crawling (e.g. https://example.com)",
    )
    scan_p.add_argument(
        "--depth", type=int, default=3, metavar="N",
        help="Maximum crawl depth from seed URL (default: 3)",
    )
    scan_p.add_argument(
        "--pages", type=int, default=50, metavar="N",
        help="Maximum number of pages to visit (default: 50)",
    )
    scan_p.add_argument(
        "--timeout", type=int, default=10, metavar="SEC",
        help="HTTP request timeout in seconds (default: 10)",
    )
    scan_p.add_argument(
        "--rate", type=float, default=0.5, metavar="SEC",
        help="Minimum delay between requests in seconds (default: 0.5)",
    )
    scan_p.add_argument(
        "--header", action="append", dest="headers", metavar="NAME:VALUE",
        help="Add a custom HTTP header (can be used multiple times)",
    )
    scan_p.add_argument(
        "--domain", metavar="example.com",
        help="Restrict crawl to this domain (default: inferred from target URL)",
    )
    scan_p.add_argument(
        "--output-dir", default="output", metavar="DIR",
        help="Directory to write reports (default: output/)",
    )
    scan_p.add_argument(
        "--output-prefix", default="scan", metavar="PREFIX",
        help="Filename prefix for reports (default: scan)",
    )
    scan_p.add_argument(
        "--min-confidence", type=float, default=0.0, metavar="0.0-1.0",
        help="Only report findings at or above this confidence (default: 0.0 = all)",
    )
    scan_p.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable verbose/debug logging",
    )

    # ── diff sub-command ──────────────────────────────────────────────────
    diff_p = sub.add_parser("diff", help="Compare two scan JSON reports")
    diff_p.add_argument("old_report", help="Path to the older JSON scan report")
    diff_p.add_argument("new_report", help="Path to the newer JSON scan report")
    diff_p.add_argument(
        "--output-dir", default="output", metavar="DIR",
        help="Directory to write diff report (default: output/)",
    )
    diff_p.add_argument(
        "--output-prefix", default="diff", metavar="PREFIX",
        help="Filename prefix for diff report (default: diff)",
    )
    diff_p.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable verbose/debug logging",
    )

    return parser


def _parse_headers(raw_headers: list[str] | None) -> dict:
    """
    Convert ['Authorization: Bearer TOKEN', 'X-Custom: value']
    into {'Authorization': 'Bearer TOKEN', 'X-Custom': 'value'}
    """
    result = {}
    if not raw_headers:
        return result
    for raw in raw_headers:
        if ":" in raw:
            name, _, value = raw.partition(":")
            result[name.strip()] = value.strip()
        else:
            print(f"[warn] Ignoring malformed header: {raw!r}", file=sys.stderr)
    return result


def _infer_domain(url: str) -> str:
    """
    Extract the domain from a URL. Raises ValueError on bad input.
    e.g. 'https://api.example.com/v1' → 'api.example.com'
    """
    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError(f"Could not parse domain from URL: {url!r}")
    return parsed.netloc


def run_scan(args) -> int:
    """
    Execute a full scan. Returns 0 on success, 1 on error.
    This function is called when the user runs: python main.py scan ...
    """
    _setup_logging(args.verbose)
    logger = logging.getLogger("scopelens.cli")

    # Determine scope domain
    try:
        allowed_domain = args.domain or _infer_domain(args.target_url)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    logger.info(f"Starting scan: {args.target_url}")
    logger.info(f"Scope: {allowed_domain} | Depth: {args.depth} | Pages: {args.pages}")

    headers = _parse_headers(args.headers)

    # ── Build components ──────────────────────────────────────────────────
    client = HttpClient(
        timeout=args.timeout,
        rate_limit=args.rate,
        headers=headers,
    )
    crawler = Crawler(
        client=client,
        allowed_domain=allowed_domain,
        max_depth=args.depth,
        max_pages=args.pages,
    )
    extractor = Extractor(base_url=args.target_url)

    # ── Crawl ─────────────────────────────────────────────────────────────
    try:
        pages, js_sources = crawler.crawl(args.target_url)
    except Exception as e:
        logger.error(f"Crawl failed: {e}")
        client.close()
        return 1

    # ── Extract ───────────────────────────────────────────────────────────
    all_raw_findings = []
    errors = []

    for page in pages:
        try:
            findings = extractor.extract_from_html(page.html, page.url)
            all_raw_findings.extend(findings)
        except Exception as e:
            logger.warning(f"Extraction error on {page.url}: {e}")
            errors.append(page.url)

    for js_url, js_text in js_sources:
        try:
            findings = extractor.extract_from_js(js_text, js_url)
            all_raw_findings.extend(findings)
        except Exception as e:
            logger.warning(f"JS extraction error on {js_url}: {e}")

    # ── Normalize + Score ─────────────────────────────────────────────────
    normalized = normalize_findings(all_raw_findings)
    scored = score_findings(normalized)

    # Apply minimum confidence filter
    if args.min_confidence > 0.0:
        before = len(scored)
        scored = [f for f in scored if f.confidence >= args.min_confidence]
        logger.info(f"Confidence filter (>={args.min_confidence}): {before} → {len(scored)}")

    # ── Assemble result ───────────────────────────────────────────────────
    result = ScanResult(
        target_url=args.target_url,
        pages_crawled=len(pages),
        findings=scored,
        errors=errors,
    )

    # ── Report ────────────────────────────────────────────────────────────
    paths = generate_reports(result, args.output_dir, args.output_prefix)

    # Print summary to stdout (stderr gets the logs)
    print(f"\n{'='*50}")
    print(f"[OK] Scan complete: {args.target_url}")
    print(f"   Pages crawled : {len(pages)}")
    print(f"   Findings      : {len(scored)}")
    print(f"   Markdown      : {paths['markdown']}")
    print(f"   JSON          : {paths['json']}")
    print(f"{'='*50}\n")

    client.close()
    return 0


def run_diff(args) -> int:
    """
    Execute a diff comparison. Returns 0 on success, 1 on error.
    Called when the user runs: python main.py diff old.json new.json
    """
    _setup_logging(args.verbose)
    logger = logging.getLogger("scopelens.cli")

    try:
        entries = diff_reports(args.old_report, args.new_report)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    new_c = sum(1 for e in entries if e.status == "NEW")
    removed_c = sum(1 for e in entries if e.status == "REMOVED")
    changed_c = sum(1 for e in entries if e.status == "CHANGED")

    out_path = os.path.join(args.output_dir, f"{args.output_prefix}.md")
    write_diff_report(entries, out_path, args.old_report, args.new_report)

    print(f"\n{'='*50}")
    print(f"[OK] Diff complete")
    print(f"   New findings      : {new_c}")
    print(f"   Removed findings  : {removed_c}")
    print(f"   Changed findings  : {changed_c}")
    print(f"   Report            : {out_path}")
    print(f"{'='*50}\n")
    return 0


def main() -> None:
    """Entry point. Parse args and dispatch to the right command."""
    parser = _make_arg_parser()
    args = parser.parse_args()

    if args.command == "scan":
        sys.exit(run_scan(args))
    elif args.command == "diff":
        sys.exit(run_diff(args))
    else:
        parser.print_help()
        sys.exit(1)