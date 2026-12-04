"""Electricity prices for one Danish price area, all-in per kWh.

All-in price = (spot + grid tariff + Energinet tariffs + elafgift + supplier markup) * (1 + VAT)

Data: Energi Data Service (Energinet), no key needed.
  - DayAheadPrices: spot prices in 15-minute slots (DKK/MWh), from 2025-10-01.
  - DatahubPricelist: grid tariffs, Energinet tariffs and elafgift (DKK/kWh, ex VAT).
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Copenhagen")
API = "https://api.energidataservice.dk/dataset/"
HERE = Path(__file__).resolve().parent


def load_config():
    return json.loads((HERE / "config.json").read_text(encoding="utf-8"))


def _get(dataset, params):
    url = API + dataset + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "electricity-alerts/1.0"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))["records"]
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 5:
                raise
            wait = int(e.headers.get("Retry-After") or 0) or 10 * (attempt + 1)
            print(f"{dataset}: HTTP {e.code}, retrying in {wait}s")
            time.sleep(min(wait, 90))


def _utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- spot prices

def fetch_spot(cfg, first: date, last: date):
    """15-minute spot prices (DKK/kWh) for local days first..last, keyed by UTC start."""
    recs = _get("DayAheadPrices", {
        "start": (first - timedelta(days=1)).isoformat(),
        "end": (last + timedelta(days=2)).isoformat(),
        "filter": json.dumps({"PriceArea": [cfg["price_area"]]}),
        "sort": "TimeUTC asc",
        "limit": 0,
    })
    out = {}
    for r in recs:
        if r.get("DayAheadPriceDKK") is None:
            continue
        t = _utc(r["TimeUTC"])
        if first <= t.astimezone(TZ).date() <= last:
            out[t] = r["DayAheadPriceDKK"] / 1000.0
    return out


# ---------------------------------------------------------------- tariffs

class Tariffs:
    """Per-hour fixed charges (DKK/kWh ex VAT), looked up by local date + hour."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.grid = _get("DatahubPricelist", {
            "filter": json.dumps({"GLN_Number": [cfg["grid_company_gln"]],
                                  "ChargeTypeCode": [cfg["grid_tariff_code"]]}),
            "sort": "ValidFrom desc", "limit": 200,
        })
        self.energinet = _get("DatahubPricelist", {
            "filter": json.dumps({"GLN_Number": [cfg["energinet_gln"]],
                                  "ChargeTypeCode": cfg["energinet_codes"]}),
            "sort": "ValidFrom desc", "limit": 200,
        })
        if not self.grid:
            raise RuntimeError("No grid tariff found, check grid_company_gln / grid_tariff_code")

    @staticmethod
    def _pick(records, day: date):
        best = None
        for r in records:
            vf = datetime.fromisoformat(r["ValidFrom"]).date()
            vt = datetime.fromisoformat(r["ValidTo"]).date() if r.get("ValidTo") else date.max
            if vf <= day < vt and (best is None or vf > datetime.fromisoformat(best["ValidFrom"]).date()):
                best = r
        return best

    @staticmethod
    def _hour_price(r, hour):
        if r is None:
            return 0.0
        p = r.get(f"Price{hour + 1}")
        return p if p is not None else (r.get("Price1") or 0.0)

    def fixed(self, day: date, hour: int):
        grid = self._hour_price(self._pick(self.grid, day), hour)
        other = 0.0
        for code in self.cfg["energinet_codes"]:
            recs = [r for r in self.energinet if r["ChargeTypeCode"] == code]
            other += self._hour_price(self._pick(recs, day), hour)
        return grid + other + self.cfg["supplier_markup_kr"]


# ---------------------------------------------------------------- all-in

def all_in(cfg, spot, tariffs):
    """15-min slots -> list of dicts sorted by time: {t (UTC), spot, kr} (kr incl. VAT)."""
    out = []
    for t in sorted(spot):
        loc = t.astimezone(TZ)
        kr = (spot[t] + tariffs.fixed(loc.date(), loc.hour)) * (1 + cfg["vat"])
        out.append({"t": t, "spot": spot[t] * (1 + cfg["vat"]), "kr": kr})
    return out


def hourly(slots):
    """Average 15-min slots into hours (keyed by UTC hour, so DST days work)."""
    groups = {}
    for s in slots:
        h = s["t"].replace(minute=0, second=0, microsecond=0)
        groups.setdefault(h, []).append(s)
    return [{"t": h,
             "kr": sum(x["kr"] for x in g) / len(g),
             "spot": sum(x["spot"] for x in g) / len(g)}
            for h, g in sorted(groups.items())]


def categorize(hours):
    """Per local day: cheapest third 'cheap', top third 'expensive', rest 'normal'."""
    by_day = {}
    for h in hours:
        by_day.setdefault(h["t"].astimezone(TZ).date(), []).append(h)
    for day_hours in by_day.values():
        ranked = sorted(day_hours, key=lambda h: h["kr"])
        n = len(ranked)
        third = n // 3
        for i, h in enumerate(ranked):
            h["cat"] = "cheap" if i < third else ("expensive" if i >= n - third else "normal")
    return hours


def runs(hours, pred):
    """Consecutive hours where pred(h) is true -> list of lists."""
    out, cur = [], []
    for h in hours:
        if pred(h) and (not cur or h["t"] - cur[-1]["t"] == timedelta(hours=1)):
            cur.append(h)
        elif pred(h):
            out.append(cur)
            cur = [h]
        else:
            if cur:
                out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def best_start(slots, duration_h, earliest=None, latest_end=None):
    """Cheapest start on the 15-min grid for a run of duration_h hours.
    Returns (start_utc, avg_kr, worst_start_utc, worst_avg_kr) or None."""
    n = max(1, round(duration_h * 4))
    cand = []
    for i in range(len(slots) - n + 1):
        win = slots[i:i + n]
        if win[-1]["t"] - win[0]["t"] != timedelta(minutes=15 * (n - 1)):
            continue  # gap in data
        if earliest and win[0]["t"] < earliest:
            continue
        if latest_end and win[-1]["t"] + timedelta(minutes=15) > latest_end:
            continue
        cand.append((sum(s["kr"] for s in win) / n, win[0]["t"]))
    if not cand:
        return None
    lo = min(cand)
    hi = max(cand)
    return lo[1], lo[0], hi[1], hi[0]


def local(t):
    return t.astimezone(TZ)


def hhmm(t):
    return local(t).strftime("%H:%M")


def span(run):
    """'17–21' style label for a run of hours."""
    a = local(run[0]["t"]).strftime("%H")
    b = (local(run[-1]["t"]) + timedelta(hours=1)).strftime("%H")
    return f"{a}–{b}"
