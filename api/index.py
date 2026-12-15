"""Vercel entry point: the FastAPI app, with writable paths moved to /tmp."""
import os
import sys
from pathlib import Path

os.environ.setdefault("CACHE_DIR", "/tmp/xdesk-cache")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/xdg-cache")  # yfinance and friends cache here
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yfinance as yf  # noqa: E402

yf.set_tz_cache_location("/tmp/yf-tz")

from xdesk.api import app  # noqa: E402,F401
