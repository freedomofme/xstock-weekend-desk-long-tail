"""Runtime settings, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    cg_api_key: str
    cg_plan: str  # "pro" (Analyst/Lite/Pro keys), "demo", or "none"
    solana_rpc_url: str
    jupiter_base: str
    cache_dir: Path
    max_assets: int

    @property
    def cg_base(self) -> str:
        if self.cg_plan == "pro":
            return "https://pro-api.coingecko.com/api/v3"
        return "https://api.coingecko.com/api/v3"

    @property
    def cg_headers(self) -> dict[str, str]:
        if not self.cg_api_key:
            return {}
        name = "x-cg-pro-api-key" if self.cg_plan == "pro" else "x-cg-demo-api-key"
        return {name: self.cg_api_key}

    @property
    def onchain_base(self) -> str:
        """Base URL for onchain (DEX) endpoints.

        With a key we use Coingecko's /onchain endpoints. Without one we fall back
        to GeckoTerminal's public API (Coingecko's own onchain data, same schema),
        which is only meant for local development.
        """
        if self.cg_api_key:
            return f"{self.cg_base}/onchain"
        return "https://api.geckoterminal.com/api/v2"


def load_settings() -> Settings:
    key = os.getenv("COINGECKO_API_KEY", "").strip()
    plan = os.getenv("COINGECKO_PLAN", "pro" if key else "none").strip().lower()
    return Settings(
        cg_api_key=key,
        cg_plan=plan,
        solana_rpc_url=os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        jupiter_base=os.getenv("JUPITER_BASE", "https://lite-api.jup.ag/swap/v1"),
        cache_dir=Path(os.getenv("CACHE_DIR", ROOT / "data" / "cache")),
        max_assets=int(os.getenv("MAX_ASSETS", "20")),
    )


SETTINGS = load_settings()
