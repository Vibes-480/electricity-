"""Print all-in price stats for the last N days, to pick warning limits.

Usage: python stats.py [days]   (default 60)
"""
import sys
from datetime import datetime, timedelta, timezone

import elpris as E


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100 * len(xs)))]


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    cfg = E.load_config()
    today = E.local(datetime.now(timezone.utc)).date()
    first = today - timedelta(days=days)
    slots = E.all_in(cfg, E.fetch_spot(cfg, first, today), E.Tariffs(cfg))
    hours = E.hourly(slots)
    ks = [h["kr"] for h in hours]
    print(f"{days} days, {len(hours)} hours, {first} .. {today}, all-in kr/kWh incl. VAT"
          f" (supplier markup {cfg['supplier_markup_kr']})")
    for p in (5, 25, 50, 75, 90, 95, 99):
        print(f"  p{p:<3} {pct(ks, p):.2f}")
    print(f"  min  {min(ks):.2f}   max {max(ks):.2f}")
    for lim in (3, 3.5, 4, 5, 6, 8):
        n = sum(k >= lim for k in ks)
        d = len({E.local(h['t']).date() for h in hours if h['kr'] >= lim})
        print(f"  >= {lim:<4} {n:4d} hours on {d:3d} days")
    print("\nBy local hour (avg / max):")
    for hr in range(24):
        hk = [h["kr"] for h in hours if E.local(h["t"]).hour == hr]
        print(f"  {hr:02d}  {sum(hk) / len(hk):.2f} / {max(hk):.2f}")
    print("\nTop 10 hours:")
    for h in sorted(hours, key=lambda h: -h["kr"])[:10]:
        print(f"  {E.local(h['t']):%a %d %b %H:%M}  {h['kr']:.2f}  (spot {h['spot']:.2f})")


if __name__ == "__main__":
    main()
