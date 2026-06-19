"""
client.py — HTTP client for ScopeLens.

This file handles ALL network requests. The rest of the code
never imports 'requests' directly — it always goes through here.

Why isolate the HTTP layer?
- Easy to swap requests → httpx later
- One place to configure headers, retries, timeouts
- Cleaner error handling

Key idea: HttpClient is initialized once in cli.py and passed down.
"""

import logging
import time
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger("scopelens.client")


class HttpClient:
    """
    A thin wrapper around requests.Session that adds:
    - Automatic retries with backoff
    - A default User-Agent header (looks like a real browser)
    - Configurable timeout
    - Rate limiting (sleep between requests)
    - Optional custom headers
    """

    DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (compatible; ScopeLens/1.0; "
        "+https://github.com/you/scopelens)"
    )

    def __init__(
        self,
        timeout: int = 10,
        rate_limit: float = 0.5,
        max_retries: int = 3,
        headers: Optional[dict] = None,
    ):
        """
        timeout     : seconds to wait for a response before giving up
        rate_limit  : minimum seconds between requests (be polite!)
        max_retries : how many times to retry a failed request
        headers     : extra headers to send (e.g. Authorization tokens)
        """
        self.timeout = timeout
        self.rate_limit = rate_limit
        self._last_request_time: float = 0.0

        # Build a requests Session with retry logic baked in
        self.session = requests.Session()

        retry_strategy = Retry(
            total=max_retries,
            backoff_factor=1,                     # wait 1s, 2s, 4s between retries
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "HEAD"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        # Set default headers; merge with any custom ones
        default_headers = {"User-Agent": self.DEFAULT_USER_AGENT}
        if headers:
            default_headers.update(headers)
        self.session.headers.update(default_headers)

    def _enforce_rate_limit(self) -> None:
        """
        Sleep if we're making requests too quickly.
        This prevents hammering the server and is good citizenship.
        """
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < self.rate_limit:
            sleep_time = self.rate_limit - elapsed
            logger.debug(f"Rate limiting: sleeping {sleep_time:.2f}s")
            time.sleep(sleep_time)
        self._last_request_time = time.monotonic()

    def get(self, url: str, **kwargs) -> Optional[requests.Response]:
        """
        Fetch a URL with GET. Returns the Response or None on failure.

        We return None (instead of raising) so the crawler can skip
        bad URLs without crashing the whole scan.
        """
        self._enforce_rate_limit()
        try:
            response = self.session.get(
                url,
                timeout=self.timeout,
                allow_redirects=True,
                **kwargs,
            )
            logger.debug(f"GET {url} → {response.status_code}")
            return response
        except requests.exceptions.Timeout:
            logger.warning(f"Timeout fetching {url}")
        except requests.exceptions.TooManyRedirects:
            logger.warning(f"Too many redirects: {url}")
        except requests.exceptions.ConnectionError as e:
            logger.warning(f"Connection error {url}: {e}")
        except requests.exceptions.RequestException as e:
            logger.warning(f"Request failed {url}: {e}")
        return None

    def close(self) -> None:
        """Clean up the underlying connection pool."""
        self.session.close()