"""
crawler.py — BFS web crawler for ScopeLens.

This file is responsible for visiting pages on the target website.
It uses a Breadth-First Search (BFS) strategy:
- Start at the seed URL (depth 0)
- Find all links on that page, add them to a queue (depth 1)
- Visit each of those, find their links (depth 2)
- Continue until max_depth or max_pages is reached

Scope enforcement: we ONLY follow links that stay within the
allowed domain. If target is example.com, we don't chase links
to google.com or cdn.jquery.com.

The crawler itself doesn't analyze content — it delegates that to
extractor.py. Its job is purely navigation + page collection.
"""

import logging
from collections import deque
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .client import HttpClient
from .models import Evidence

logger = logging.getLogger("scopelens.crawler")


def normalize_url(url: str) -> str:
    """
    Strip fragment (#section) from a URL since #section links
    point to the same page and would cause duplicate visits.
    """
    parsed = urlparse(url)
    # Remove fragment, keep everything else
    return parsed._replace(fragment="").geturl()


def is_in_scope(url: str, allowed_domain: str) -> bool:
    """
    Check whether a URL belongs to our target domain.

    'allowed_domain' is something like 'example.com'.
    We allow exact matches and subdomains (api.example.com is in scope).
    We reject external sites entirely.
    """
    try:
        host = urlparse(url).netloc.lower()
        allowed = allowed_domain.lower()
        return host == allowed or host.endswith("." + allowed)
    except Exception:
        return False


def is_crawlable_content_type(response) -> bool:
    """
    Only try to parse HTML pages. Skip images, PDFs, zip files, etc.
    We check the Content-Type header that the server sends back.
    """
    ct = response.headers.get("Content-Type", "")
    return "text/html" in ct or "application/xhtml" in ct


class CrawlPage:
    """
    Represents one page we've fetched: its URL, HTML, and depth.
    We pass these to the extractor for analysis.
    """
    def __init__(self, url: str, html: str, depth: int):
        self.url = url
        self.html = html
        self.depth = depth


class Crawler:
    """
    BFS crawler. Give it a seed URL and it returns a list of CrawlPage
    objects (one per visited page), plus any JavaScript file contents
    it picked up along the way.

    Usage:
        crawler = Crawler(client, allowed_domain="example.com",
                          max_depth=3, max_pages=50)
        pages, js_sources = crawler.crawl("https://example.com")
    """

    def __init__(
        self,
        client: HttpClient,
        allowed_domain: str,
        max_depth: int = 3,
        max_pages: int = 50,
    ):
        self.client = client
        self.allowed_domain = allowed_domain
        self.max_depth = max_depth
        self.max_pages = max_pages

    def crawl(self, seed_url: str) -> tuple[list[CrawlPage], list[tuple[str, str]]]:
        """
        Main entry point. Crawl from seed_url.

        Returns:
            pages      : list of CrawlPage (HTML pages visited)
            js_sources : list of (url, js_text) tuples for JS files found
        """
        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque()   # (url, depth)
        pages: list[CrawlPage] = []
        js_urls_seen: set[str] = set()
        js_sources: list[tuple[str, str]] = []

        seed = normalize_url(seed_url)
        queue.append((seed, 0))
        visited.add(seed)

        while queue and len(pages) < self.max_pages:
            url, depth = queue.popleft()

            logger.info(f"[depth={depth}] Crawling: {url}")
            response = self.client.get(url)

            if response is None:
                logger.debug(f"Skipping (no response): {url}")
                continue

            if not (200 <= response.status_code < 300):
                logger.debug(f"Skipping (status {response.status_code}): {url}")
                continue

            if not is_crawlable_content_type(response):
                logger.debug(f"Skipping (non-HTML): {url}")
                continue

            html = response.text
            page = CrawlPage(url=url, html=html, depth=depth)
            pages.append(page)

            # ── Collect JS files from this page ──────────────────────────
            js_links = self._extract_js_links(html, url)
            for js_url in js_links:
                if js_url not in js_urls_seen:
                    js_urls_seen.add(js_url)
                    js_text = self._fetch_js(js_url)
                    if js_text:
                        js_sources.append((js_url, js_text))

            # ── Enqueue new links if we haven't hit depth/page limits ─────
            if depth < self.max_depth:
                links = self._extract_links(html, url)
                for link in links:
                    norm = normalize_url(link)
                    if norm not in visited and is_in_scope(norm, self.allowed_domain):
                        visited.add(norm)
                        queue.append((norm, depth + 1))

        logger.info(
            f"Crawl complete. Pages: {len(pages)}, JS files: {len(js_sources)}"
        )
        return pages, js_sources

    # ── Private helpers ───────────────────────────────────────────────────

    def _extract_links(self, html: str, base_url: str) -> list[str]:
        """
        Parse all <a href="..."> links from an HTML page.
        Converts relative URLs to absolute using base_url.
        """
        soup = BeautifulSoup(html, "html.parser")
        links = []
        for tag in soup.find_all("a", href=True):
            href = tag["href"].strip()
            if not href or href.startswith("javascript:") or href.startswith("mailto:"):
                continue
            absolute = urljoin(base_url, href)
            # Only keep http/https
            if urlparse(absolute).scheme in ("http", "https"):
                links.append(absolute)
        return links

    def _extract_js_links(self, html: str, base_url: str) -> list[str]:
        """
        Find all <script src="..."> tags and return absolute URLs.
        We only want external JS files, not inline scripts.
        (Inline scripts are handled by the extractor directly from the HTML.)
        """
        soup = BeautifulSoup(html, "html.parser")
        js_links = []
        for tag in soup.find_all("script", src=True):
            src = tag["src"].strip()
            if not src:
                continue
            absolute = urljoin(base_url, src)
            if urlparse(absolute).scheme in ("http", "https"):
                js_links.append(absolute)
        return js_links

    def _fetch_js(self, url: str) -> Optional[str]:
        """
        Download a JavaScript file. Returns its text or None.
        We apply the same rate-limiting as page fetches.
        """
        resp = self.client.get(url)
        if resp is None:
            return None
        ct = resp.headers.get("Content-Type", "")
        # Accept JS content types (and text/plain, some CDNs use that)
        if any(t in ct for t in ("javascript", "text/plain", "application/json")):
            return resp.text
        # If no content-type, still try (some servers misconfigure headers)
        if not ct:
            return resp.text
        return resp.text   # be permissive — extractor will handle bad content