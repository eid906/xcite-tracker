"""Finds discounts that are not what they claim. Reads docs/data/products.json, writes docs/data/alerts.json.

Three kinds of alert, at most one of each per product:
  raise_then_sale  price went up >= alert_min_raise_pct, then "dropped" within alert_lookback_days.
                   fake=True when the "sale" price is not below the price before the raise.
  pricier_sale     shown as discounted now, but more expensive than a price we saw in the last 60 days.
  phantom_was      the "old price" shown now is higher than any price we have ever seen it sell for,
                   with at least 3 observations covering 30+ days.
"""
import datetime as dt
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "docs" / "data"))
LOOKBACK = CONFIG.get("alert_lookback_days", 30)
MIN_RAISE = CONFIG.get("alert_min_raise_pct", 5) / 100
RECENT_DAYS = 60


def d(s):
    return dt.date.fromisoformat(s)


def pct(a, b):
    return round((a - b) / a * 100, 1) if a else 0


def analyze_product(pid, p):
    # [[date, price, was, ("a" archive | "x" out of stock)], ...] change points only
    h = [x for x in p["history"] if not (len(x) > 3 and x[3] == "x")]
    alerts = []
    if not h:
        return alerts

    # 1) raise, then a "sale" soon after (latest occurrence only)
    latest = None
    for i in range(1, len(h)):
        date, price = h[i][0], h[i][1]
        prev_price = h[i - 1][1]
        if price < prev_price * (1 + MIN_RAISE):
            continue
        for j in range(i + 1, len(h)):
            d2, p2, w2 = h[j][0], h[j][1], h[j][2]
            if (d(d2) - d(date)).days > LOOKBACK:
                break
            if p2 < price:
                latest = {"type": "raise_then_sale", "date": d2, "raised_on": date, "sale_on": d2,
                          "before": prev_price, "raised": price, "sale": p2, "was_shown": w2,
                          "fake": p2 >= prev_price}
                break
    if latest:
        alerts.append(latest)

    date, price, was = h[-1][0], h[-1][1], h[-1][2]
    if p.get("in_stock") is False or not (was and was > price):
        return alerts

    # 2) discounted now, but dearer than a price seen in the last RECENT_DAYS days
    recent = [x for x in h[:-1] if (d(date) - d(x[0])).days <= RECENT_DAYS]
    if recent:
        low = min(recent, key=lambda x: x[1])
        if price > low[1] * 1.02:
            alerts.append({"type": "pricier_sale", "date": date, "sale": price, "was_shown": was,
                           "claimed_discount_pct": pct(was, price),
                           "lower_price": low[1], "lower_on": low[0]})

    # 3) "old price" never seen as the actual price, with enough evidence
    last_seen = p.get("last_seen") or date
    span = (d(last_seen) - d(h[0][0])).days
    live_days = (d(last_seen) - d(p.get("first_seen") or last_seen)).days
    if span >= 30 and (len(h) >= 3 or live_days >= 30):
        max_real = max(x[1] for x in h)
        if was > max_real * 1.01:
            alerts.append({"type": "phantom_was", "date": date, "was_shown": was, "sale": price,
                           "max_real": max_real, "since": h[0][0], "observations": len(h),
                           "claimed_discount_pct": pct(was, price),
                           "real_discount_pct": max(0, pct(max_real, price))})
    return alerts


def main():
    db = json.loads((DATA / "products.json").read_text(encoding="utf-8"))
    alerts = []
    for pid, p in db["products"].items():
        for a in analyze_product(pid, p):
            a.update({"id": pid, "name": p["name"], "category": p["category"], "url": p["url"]})
            alerts.append(a)
    alerts.sort(key=lambda a: a["date"], reverse=True)
    out = {"updated": db.get("updated"), "lookback_days": LOOKBACK, "recent_days": RECENT_DAYS, "alerts": alerts}
    (DATA / "alerts.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    kinds = {}
    for a in alerts:
        kinds[a["type"]] = kinds.get(a["type"], 0) + 1
    print(f"{len(alerts)} alerts on {len({a['id'] for a in alerts})} products: {kinds}")


if __name__ == "__main__":
    main()
