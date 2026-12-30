"""Entry point: starts the scanner at boot (before any visitor), then Streamlit."""

import logging
import os
import sys
from pathlib import Path

from streamlit.web import cli

from scanner.engine import get_engine

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.chdir(Path(__file__).resolve().parent)  # so .streamlit/config.toml is picked up
    get_engine()
    sys.argv = [
        "streamlit", "run", "app.py",
        "--server.port", os.environ.get("PORT", "8501"),
        "--server.address", "0.0.0.0",
    ]
    sys.exit(cli.main())
