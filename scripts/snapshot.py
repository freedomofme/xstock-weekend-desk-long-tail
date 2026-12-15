"""Write last-known-good snapshots of every view to data/snapshots/ (commit them).

Run:  .venv/bin/python scripts/snapshot.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from xdesk import service, snapshot  # noqa: E402


def main() -> None:
    ov = service.overview()
    snapshot.save("overview", service.json_safe(ov))
    print("overview", len(ov["assets"]), "assets")
    for a in ov["assets"]:
        try:
            v = service.asset_view(a["id"])
        except Exception as exc:  # noqa: BLE001
            print("skip", a["id"], exc)
            continue
        snapshot.save(f"asset_{a['id']}", service.json_safe(v))
        print("asset", a["id"])
    total = sum(f.stat().st_size for f in snapshot.SNAP_DIR.glob("*.json"))
    print(f"{total / 1e6:.2f} MB in {snapshot.SNAP_DIR}")


if __name__ == "__main__":
    main()
