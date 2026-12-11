"""Flags products whose price went up shortly before a discount, and discounts whose
'old price' is higher than anything the product actually sold for recently.
Reads docs/data/products.json, writes docs/data/alerts.json."""
import datetime as dt
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "docs" / "data"))
LOOKBACK = CONFIG.get("alert_lookback_days", 30)
MIN_RAISE = CONFIG.get("alert_min_raise_pct", 5) / 100


def d(s):
    return dt.date.fromisoformat(s)


def analyze_product(pid, p):
    h = p["history"]  # [[date, price, was], ...] only when something changed
    alerts = []
    for i in range(1, len(h)):
        date, price, was = h[i][0], h[i][1], h[i][2]
        prev_price = h[i - 1][1]
        # 1) Price raised, then a discount within LOOKBACK days
        if price >= prev_price * (1 + MIN_RAISE):
            for j in range(i + 1, len(h)):
                d2, p2, w2 = h[j][0], h[j][1], h[j][2]
                if (d(d2) - d(date)).days > LOOKBACK:
                    break
                if p2 < price:  # discounted after the raise
                    alerts.append({
                        "id": pid, "type": "raise_then_sale",
                        "raised_on": date, "sale_on": d2,
                        "before": prev_price, "raised": price, "sale": p2, "was_shown": w2,
                        "fake": p2 >= prev_price,  # 'sale' is not below the pre-raise price
                    })
                    break
        # 2) Shown old price is higher than the real selling price in the last LOOKBACK days
        if was and was > price:
            window = [x[1] for x in h[:i] if 0 < (d(date) - d(x[0])).days <= LOOKBACK]
            # include the price that was in effect at the start of the window
            earlier = [x for x in h[:i] if (d(date) - d(x[0])).days > LOOKBACK]
            if earlier:
                window.append(earlier[-1][1])
            if window and was > max(window) * 1.01:
                alerts.append({
                    "id": pid, "type": "inflated_was", "on": date,
                    "was_shown": was, "max_real": max(window), "sale": price,
                    "real_discount_pct": round((max(window) - price) / max(window) * 100, 1) if max(window) > price else 0,
                    "claimed_discount_pct": round((was - price) / was * 100, 1),
                })
    return alerts


def main():
    db = json.loads((DATA / "products.json").read_text(encoding="utf-8"))
    alerts = []
    for pid, p in db["products"].items():
        for a in analyze_product(pid, p):
            a["name"], a["category"], a["url"] = p["name"], p["category"], p["url"]
            alerts.append(a)
    alerts.sort(key=lambda a: a.get("sale_on") or a.get("on"), reverse=True)
    out = {"updated": db.get("updated"), "lookback_days": LOOKBACK, "alerts": alerts}
    (DATA / "alerts.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(alerts)} alerts")


if __name__ == "__main__":
    main()
