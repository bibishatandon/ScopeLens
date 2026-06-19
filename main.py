"""
main.py — Entry point for ScopeLens.

Run this file from your terminal:
    python main.py scan https://example.com
    python main.py diff output/scan_old.json output/scan_new.json
    python main.py --help
"""

from scopelens.cli import main

if __name__ == "__main__":
    main()