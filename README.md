# ScopeLens

ScopeLens is an authorized web application endpoint discovery and reconnaissance tool. It crawls target web applications, analyzes both HTML and JavaScript, and extracts hidden or undocumented API endpoints (REST, GraphQL, RPC, and WebSockets).

 **Disclaimer:** Only use this tool to scan systems you own or have explicit permission to test.

## Features

* **Deep Crawling:** Configurable depth, page limits, and rate-limiting.
* **Intelligent Extraction:** Uses regex to pull endpoints from inline scripts, external JavaScript bundles, and HTML.
* **Smart Normalization:** Deduplicates endpoints and filters out noise (e.g., images, CDN links, base64 strings).
* **Confidence Scoring:** Assigns a score based on the strength of the evidence found.
* **Diffing Engine:** Compare two scan reports to see what endpoints were added, removed, or changed.
* **Rich Reporting:** Outputs results in both JSON and Markdown.

## Use Cases

* **Security Auditing & Penetration Testing:** Security researchers can uncover hidden, forgotten, or undocumented API endpoints (such as internal admin routes) that may be vulnerable to attack.
* **Attack Surface Monitoring:** Security and DevOps teams can use the `diff` feature in CI/CD pipelines to monitor how the API surface changes over time, catching unintentional endpoint exposure before it becomes a problem.
* **Reverse Engineering & Integration:** Developers can map out the internal APIs of an application to understand its architecture or integrate with undocumented endpoints.

## Getting Started

### Prerequisites

Make sure you have Python 3.10 or later installed.

### Installation

Clone the repository and install the dependencies:

```bash
git clone https://github.com/bibishatandon/ScopeLens.git
cd ScopeLens

python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt
```

## Usage

### 1. Run a Scan

Crawl a website and extract endpoints:

```bash
python main.py scan https://example.com --depth 3 --pages 50 --rate 0.5 --output-prefix monday_scan
```

Generated reports will be saved to the `output/` directory in both JSON and Markdown formats.

**Pro tip:** Add headers to scan authenticated areas:

```bash
python main.py scan https://app.example.com --header "Authorization: Bearer YOUR_TOKEN"
```

### 2. Compare Scans (Diff)

Track API changes over time by comparing two scan reports:

```bash
python main.py diff output/monday_scan.json output/friday_scan.json --output-prefix api_diff
```

## Testing

The project includes a suite of unit tests to ensure the normalizer and endpoint extraction logic works correctly.

Run tests using pytest (recommended):

```bash
pip install pytest
pytest tests/ -v
```

Run tests natively:

```bash
python tests/test_normalizer.py
```

## License

This project is licensed under the MIT License.
