"""Read xStock mints and wallet balances straight from Solana.

xStocks are Token-2022 mints. Two extensions matter for pricing and risk:
- scaledUiAmountConfig: each raw token stands for `multiplier` shares. Backed raises the
  multiplier when dividends are reinvested, and schedules changes ahead of time.
- freeze authority, permanentDelegate, pausableConfig: what the issuer can do to holders.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .config import SETTINGS
from .http import request_json

TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


def _rpc(method: str, params: list, ttl: float = 30.0) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    data = request_json("POST", SETTINGS.solana_rpc_url, body=body, ttl=ttl)
    if "error" in data:
        raise RuntimeError(f"Solana RPC {method}: {data['error']}")
    return data["result"]


@dataclass
class MintInfo:
    mint: str
    symbol: str
    name: str
    decimals: int
    supply_raw: int
    multiplier: float
    new_multiplier: float | None
    new_multiplier_at: datetime | None
    freeze_authority: str | None
    permanent_delegate: str | None
    pausable: bool
    paused: bool
    transfer_hook_program: str | None
    extensions: list[str] = field(default_factory=list)
    issuer_addresses: set[str] = field(default_factory=set)  # every authority named on the mint

    def multiplier_at(self, when: datetime) -> float:
        """Multiplier in force at `when` (the scheduled one once its time has passed)."""
        if self.new_multiplier is not None and self.new_multiplier_at is not None and when >= self.new_multiplier_at:
            return self.new_multiplier
        return self.multiplier

    @property
    def current_multiplier(self) -> float:
        """Shares per raw token right now.

        Token-2022 applies `newMultiplier` as soon as its timestamp passes, but the
        `multiplier` field keeps the old value until the next update. Reading only
        `multiplier` silently prices the token on stale corporate-action data.
        """
        return self.multiplier_at(datetime.now(timezone.utc))

    @property
    def supply_shares(self) -> float:
        return self.supply_raw / 10**self.decimals * self.current_multiplier

    def issuer_controls(self) -> list[str]:
        out = []
        if self.freeze_authority:
            out.append("freeze any holder's account")
        if self.pausable:
            out.append("pause all transfers" + (" (paused now)" if self.paused else ""))
        if self.permanent_delegate:
            out.append("move or burn tokens from any account (permanent delegate)")
        if self.transfer_hook_program:
            out.append("run custom code on every transfer (transfer hook)")
        return out


def parse_mint(mint: str, account: dict) -> MintInfo:
    """Turn a jsonParsed Token-2022 mint account into MintInfo."""
    info = account["data"]["parsed"]["info"]
    ext = {e.get("extension"): (e.get("state") or {}) for e in info.get("extensions", [])}
    scaled = ext.get("scaledUiAmountConfig", {})
    meta = ext.get("tokenMetadata", {})
    new_at = scaled.get("newMultiplierEffectiveTimestamp")
    new_mult = scaled.get("newMultiplier")
    hook = ext.get("transferHook", {}).get("programId")
    authorities = {
        info.get("mintAuthority"),
        info.get("freezeAuthority"),
        ext.get("permanentDelegate", {}).get("delegate"),
        scaled.get("authority"),
        ext.get("pausableConfig", {}).get("authority"),
        ext.get("metadataPointer", {}).get("authority"),
        meta.get("updateAuthority"),
    }
    return MintInfo(
        mint=mint,
        symbol=meta.get("symbol", ""),
        name=meta.get("name", ""),
        decimals=int(info["decimals"]),
        supply_raw=int(info["supply"]),
        multiplier=float(scaled.get("multiplier", 1.0)),
        new_multiplier=float(new_mult) if new_mult is not None else None,
        new_multiplier_at=datetime.fromtimestamp(int(new_at), tz=timezone.utc) if new_at else None,
        freeze_authority=info.get("freezeAuthority"),
        permanent_delegate=ext.get("permanentDelegate", {}).get("delegate"),
        pausable="pausableConfig" in ext,
        paused=bool(ext.get("pausableConfig", {}).get("paused", False)),
        transfer_hook_program=hook,
        extensions=sorted(k for k in ext if k),
        issuer_addresses={a for a in authorities if a},
    )


def get_mints(mints: list[str]) -> dict[str, MintInfo]:
    """Batch-read mint accounts (getMultipleAccounts, 100 per call)."""
    out: dict[str, MintInfo] = {}
    for i in range(0, len(mints), 100):
        chunk = mints[i : i + 100]
        result = _rpc("getMultipleAccounts", [chunk, {"encoding": "jsonParsed"}], ttl=300)
        for mint, acct in zip(chunk, result["value"]):
            if acct and acct.get("owner") == TOKEN_2022_PROGRAM:
                out[mint] = parse_mint(mint, acct)
    return out


@dataclass
class Holding:
    mint: str
    raw_amount: int
    decimals: int

    @property
    def tokens(self) -> float:
        return self.raw_amount / 10**self.decimals


ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"


def associated_token_address(owner: str, mint: str, token_program: str = TOKEN_2022_PROGRAM) -> str:
    """The owner's associated token account (ATA) for a mint: where wallets and Jupiter keep the balance."""
    from solders.pubkey import Pubkey

    seeds = [bytes(Pubkey.from_string(owner)), bytes(Pubkey.from_string(token_program)), bytes(Pubkey.from_string(mint))]
    pda, _ = Pubkey.find_program_address(seeds, Pubkey.from_string(ASSOCIATED_TOKEN_PROGRAM))
    return str(pda)


def ata_balance(owner: str, mint: str) -> tuple[int, int] | None:
    """(raw amount, decimals) in the owner's ATA for this mint, or None if it does not exist."""
    ata = associated_token_address(owner, mint)
    result = _rpc("getTokenAccountBalance", [ata], ttl=0)
    value = result.get("value") if isinstance(result, dict) else None
    if not value:
        return None
    return int(value["amount"]), int(value["decimals"])


def wallet_token2022_holdings(owner: str) -> list[Holding]:
    """All Token-2022 balances of a wallet, using raw amounts (we apply multipliers ourselves)."""
    result = _rpc(
        "getTokenAccountsByOwner",
        [owner, {"programId": TOKEN_2022_PROGRAM}, {"encoding": "jsonParsed"}],
        ttl=20,
    )
    holdings: dict[str, Holding] = {}
    for item in result.get("value", []):
        info = item["account"]["data"]["parsed"]["info"]
        amt = info["tokenAmount"]
        raw = int(amt["amount"])
        if raw == 0:
            continue
        mint = info["mint"]
        prev = holdings.get(mint)
        holdings[mint] = Holding(mint, raw + (prev.raw_amount if prev else 0), int(amt["decimals"]))
    return list(holdings.values())
