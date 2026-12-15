"""Paste your Coingecko API key into .env without it showing on screen or in shell history.

Run from the project folder:  .venv/bin/python scripts/setup_key.py
"""
from __future__ import annotations

import getpass
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env"


def main() -> None:
    key = getpass.getpass("Coingecko API key (input hidden): ").strip()
    if not key:
        print("No key entered; nothing changed.")
        return
    plan = input("Plan [pro/demo] (hackathon Analyst key = pro) [pro]: ").strip().lower() or "pro"
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    keep = [l for l in lines if not l.startswith(("COINGECKO_API_KEY=", "COINGECKO_PLAN="))]
    keep += [f"COINGECKO_API_KEY={key}", f"COINGECKO_PLAN={plan}"]
    ENV.write_text("\n".join(keep) + "\n")
    ENV.chmod(0o600)
    print(f"Saved to {ENV} (readable only by you). .env is git-ignored.")


if __name__ == "__main__":
    main()
