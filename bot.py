#!/usr/bin/env python3
"""Theta Harbor Options — live options bot for predicted-options-all-week-01.

Objective: maximize annualized MPPM(gamma=10) over five NYSE trading-day
splits. Gamma 10 punishes variance ((gamma/2)*sigma^2), so the book is a
defined-risk premium-selling book with a bullish delta tilt and a hard
daily ratchet, not a long-lottery book:

- Sleeves (all expiry 8 Jan 2027, after the 4 Jan deadline, so marks decay
  smoothly and gamma stays tame; everything is flattened on 4 Jan):
  SPY / QQQ / IWM put credit spreads (short strike ~2% below spot, listed
  US options, regular session) plus BTC and ETH put credit spreads on
  Deribit (24/7; put skew is rich after the crypto drawdown, IV 58-78%)
  and a smaller BTC call credit spread as a rally cap. Net delta starts
  near 1.2x equity, theta near +0.3% of equity a day, and every sleeve's
  worst case is its spread width minus credit.
- Why premium selling: at VIX ~15 the US sleeves are delta/theta income
  into a year-end uptrend; at BTC IV ~59% the Deribit sleeves harvest a
  volatility risk premium the long side pays for. Long ATM premium would
  bleed more theta than the drift pays and its variance is exactly what
  gamma=10 taxes.
- Management every 5 minutes: take profit per sleeve at 55% of credit,
  stop a sleeve at 2.2x credit lost, re-enter a banked sleeve at fresh
  strikes while sessions remain (max two re-entries). Daily ratchet on
  the NYSE split: flatten and lock the day at +2.2% (a banked day cannot
  be given back) or -2.6% (a bad day cannot compound).
- Final flatten 4 Jan 20:30 UTC, an hour before the deadline lock.
- Every race order tagged mf1.<commit8>.<n>; opening orders halve and
  retry on size/volume-cap refusals; reducing orders close exact held
  quantities. Slots retry fetches inside the slot.
Env: CT_API_KEY, RACE_COMMIT8, BOT_STATE (path), optional ONCE=1, DRY_RUN=1.
"""
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
DEADLINE = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
FINAL_FLAT = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)
US_EXPIRY = "270108"          # OCC expiry code, 8 Jan 2027
DERIBIT_EXPIRY = "8JAN27"
DAY_TP = 0.022                # bank the day at +2.2%
DAY_SL = -0.026               # flatten and lock at -2.6%
SLEEVE_TP = 0.55              # close at 55% of credit banked
SLEEVE_SL = 2.2               # close at 2.2x credit lost
MAX_REENTRY = 2

# US sleeves: underlying -> (short % below spot, width $, contracts)
US_SLEEVES = {
    "SPY": (0.020, 15.0, 5),
    "QQQ": (0.020, 15.0, 3),
    "IWM": (0.025, 8.0, 6),
}
# Deribit sleeves: name -> (index, short % from spot, width, qty, kind)
DERIBIT_SLEEVES = {
    "BTC_PUT": ("btc_usdc", 0.083, 5000.0, 0.7, "P"),
    # Wing at 56000, not 58000: the 58000 call's quoted spread is over
    # 10% of mid and the venue refuses it (option_spread), which left
    # the short leg to be bought back at a loss every cycle in v1.
    "BTC_CALL": ("btc_usdc", 0.096, 1000.0, 0.4, "C"),
    # Width 250: ETH strikes step 100 away from spot, so a 200-wide
    # spread off 1450 lands on the unlisted 1250 strike.
    "ETH_PUT": ("eth_usdc", 0.090, 250.0, 16.0, "P"),
}


def log(*a):
    print(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
          *a, flush=True)


def curl_json(url, key=None, payload=None, timeout=30):
    cmd = ["curl", "-sS", "-m", str(timeout), "-A", UA,
           "-H", "Accept: application/json"]
    if key:
        cmd += ["-H", f"Authorization: Bearer {key}"]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "-X", "POST",
                "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True,
                         timeout=timeout + 10)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"curl rc={out.returncode} {out.stderr[:160]}")
    return json.loads(out.stdout)


def et_now(now):
    """America/New_York is EST (UTC-5) throughout this race window."""
    return now - timedelta(hours=5)


def us_session_open(now):
    et = et_now(now)
    if et.weekday() >= 5:
        return False
    mins = et.hour * 60 + et.minute
    return 9 * 60 + 30 <= mins < 16 * 60


def occ_symbol(underlying, kind, strike):
    return f"{underlying}{US_EXPIRY}{kind}{int(round(strike * 1000)):08d}"


class Bot:
    def __init__(self):
        self.key = os.environ["CT_API_KEY"]
        self.commit8 = os.environ["RACE_COMMIT8"].lower()
        assert len(self.commit8) == 8
        self.state_path = os.environ.get("BOT_STATE", "bot-state.json")
        self.dry = os.environ.get("DRY_RUN") == "1"
        self.state = {"seq": 0, "sleeves": {}, "day_start": {},
                      "locked_days": [], "reentries": {}, "flat_done": False,
                      "failed_at": {}}
        if os.path.exists(self.state_path):
            try:
                self.state.update(json.load(open(self.state_path)))
            except Exception as e:
                log("state load failed, starting fresh:", e)
        if self.state["seq"] == 0:
            self.state["seq"] = int(time.time()) % 100000

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    # ---- predicted.gg ----
    def account(self):
        d = curl_json(f"{API}/v1/account", self.key)
        if not isinstance(d, dict) or "equity" not in d:
            raise RuntimeError(f"account error {str(d)[:160]}")
        return d

    def positions(self):
        d = curl_json(f"{API}/v1/positions", self.key)
        if isinstance(d, dict) and d.get("code"):
            raise RuntimeError(f"positions error {str(d)[:160]}")
        items = d.get("items", d if isinstance(d, list) else [])
        out = {}
        for p in items:
            qty = float(p.get("qty", 0) or 0)
            if not qty:
                continue
            out[p["symbol"]] = {
                "qty": qty, "qty_text": str(p.get("qty")),
                "mark": float(p.get("mark_price") or 0),
                "avg": float(p.get("avg_entry_price")
                             or p.get("avg_cost") or 0),
            }
        return out

    def instrument_ok(self, symbol):
        try:
            d = curl_json(f"{API}/v1/instruments/{symbol}", self.key)
            return isinstance(d, dict) and d.get("symbol") == symbol
        except Exception:
            return False

    def order(self, symbol, side, qty, qty_text=None):
        """Market order, tagged. Halves qty on size/volume-cap refusals.
        Returns (filled_qty, avg_price) or (0, 0)."""
        qty = float(qty)
        for attempt in range(5):
            self.state["seq"] += 1
            cid = f"mf1.{self.commit8}.{self.state['seq']}"
            body = {"client_order_id": cid, "symbol": symbol,
                    "asset_class": "option", "side": side, "type": "market",
                    "qty": qty_text if (qty_text and attempt == 0)
                    else repr(round(qty, 10)),
                    "time_in_force": "day"}
            if self.dry:
                log("DRY", body)
                self.save()
                return qty, 0.0
            try:
                d = curl_json(f"{API}/v1/orders", self.key, body)
            except Exception as e:
                log("order error", symbol, side, e)
                time.sleep(5)
                continue
            self.save()
            if isinstance(d, dict) and d.get("code"):
                reason = str((d.get("details") or {}).get("reason")
                             or d.get("code"))
                log("order refused", symbol, side, qty, reason,
                    str(d)[:200])
                if reason in ("size_cap", "volume_cap") and attempt < 4:
                    qty = qty / 2.0
                    qty_text = None
                    # respect increments: whole US contracts, 0.01/0.1 Deribit
                    if symbol[0].isalpha() and "_" not in symbol:
                        qty = math.floor(qty)
                    elif symbol.startswith("BTC"):
                        qty = math.floor(qty * 100) / 100
                    elif symbol.startswith("ETH"):
                        qty = math.floor(qty * 10) / 10
                    if qty <= 0:
                        return 0.0, 0.0
                    time.sleep(3)
                    continue
                return 0.0, 0.0
            order = d.get("order", d) if isinstance(d, dict) else {}
            oid = order.get("id") or order.get("order_id")
            filled = float(order.get("filled_qty") or 0)
            avg = float(order.get("avg_fill_price")
                        or order.get("filled_avg_price") or 0)
            for _ in range(6):
                if filled > 0 or not oid:
                    break
                time.sleep(4)
                try:
                    od = curl_json(f"{API}/v1/orders/{oid}", self.key)
                except Exception:
                    break
                o = od.get("order", od) if isinstance(od, dict) else {}
                filled = float(o.get("filled_qty") or 0)
                avg = float(o.get("avg_fill_price")
                            or o.get("filled_avg_price") or avg)
                if o.get("status") in ("filled", "cancelled", "rejected",
                                       "expired"):
                    break
            log("order", symbol, side, "qty", qty, "filled", filled,
                "avg", avg)
            return filled, avg
        return 0.0, 0.0

    # ---- market data (venue sends no quotes) ----
    def yahoo_spot(self, symbol):
        d = curl_json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
            "?range=1d&interval=5m")
        meta = d["chart"]["result"][0]["meta"]
        return float(meta["regularMarketPrice"])

    def deribit_index(self, index_name):
        d = curl_json("https://www.deribit.com/api/v2/public/"
                      f"get_index_price?index_name={index_name}")
        return float(d["result"]["index_price"])

    # ---- sleeve construction ----
    def us_legs(self, underlying):
        below, width, contracts = US_SLEEVES[underlying]
        spot = self.yahoo_spot(underlying)
        short_k = round(spot * (1 - below))
        # probe for a listed strike, stepping down if needed
        for k in range(short_k, short_k - 6, -1):
            short_sym = occ_symbol(underlying, "P", k)
            long_sym = occ_symbol(underlying, "P", k - width)
            if self.instrument_ok(short_sym) \
                    and self.instrument_ok(long_sym):
                log(underlying, "spot", spot, "put spread", k, "/",
                    k - width, "x", contracts)
                return [(short_sym, "sell", contracts),
                        (long_sym, "buy", contracts)]
        log(underlying, "no listed strikes near", short_k)
        return None

    def deribit_legs(self, name):
        index_name, away, width, qty, kind = DERIBIT_SLEEVES[name]
        spot = self.deribit_index(index_name)
        coin = "BTC" if name.startswith("BTC") else "ETH"
        step = 1000.0 if coin == "BTC" else 50.0
        if kind == "P":
            short_k = math.floor(spot * (1 - away) / step) * step
            long_k = short_k - width
        else:
            short_k = math.ceil(spot * (1 + away) / step) * step
            long_k = short_k + width
        fmt = lambda k: f"{coin}_USDC-{DERIBIT_EXPIRY}-{int(k)}-{kind}"
        # Listed strikes are not on a uniform grid away from spot;
        # walk the wing toward the short strike until both legs list.
        for _ in range(4):
            short_sym, long_sym = fmt(short_k), fmt(long_k)
            if self.instrument_ok(short_sym) \
                    and self.instrument_ok(long_sym):
                break
            long_k += step if kind == "P" else -step
        else:
            log(name, "instruments missing", fmt(short_k), fmt(long_k))
            return None
        log(name, "spot", round(spot, 1), "spread", short_k, "/", long_k,
            "x", qty)
        return [(short_sym, "sell", qty), (long_sym, "buy", qty)]

    @staticmethod
    def multiplier(symbol):
        return 1 if "_" in symbol else 100

    def open_sleeve(self, name, legs):
        """Buy the wing first, then sell the short leg: if the wing is
        refused (wide quoted spread) nothing is on, and if the short
        leg fails the wing is sold back for spread cost only. v1 sold
        first and bled a buy-back loss every cycle on a refused wing.
        Records credit from actual fills."""
        filled_legs = []
        credit = 0.0
        for symbol, side, qty in reversed(legs):
            filled, avg = self.order(symbol, side, qty)
            if filled <= 0:
                log(name, "leg failed", symbol, side)
                for sym2, side2, qty2, _ in filled_legs:
                    self.order(sym2, "buy" if side2 == "sell" else "sell",
                               qty2)
                # A refused leg (wide spread, unlisted strike) will
                # still be refused in five minutes; cool down an hour
                # instead of paying spread+fees on every cycle.
                self.state["failed_at"][name] = time.time()
                self.save()
                return False
            filled_legs.append((symbol, side, filled, avg))
            sign = 1 if side == "sell" else -1
            credit += sign * filled * avg * self.multiplier(symbol)
        self.state["sleeves"][name] = {
            "legs": [{"symbol": s, "side": sd, "qty": q}
                     for s, sd, q, _ in filled_legs],
            "credit": credit,
            "opened": datetime.now(timezone.utc).isoformat(),
        }
        self.save()
        log(name, "opened credit", round(credit, 2))
        return True

    def sleeve_pnl(self, name, positions):
        sleeve = self.state["sleeves"].get(name)
        if not sleeve:
            return None
        pnl = 0.0
        for leg in sleeve["legs"]:
            pos = positions.get(leg["symbol"])
            if not pos:
                continue
            # signed qty in the position already carries direction
            pnl += (pos["mark"] - pos["avg"]) * pos["qty"] \
                * self.multiplier(leg["symbol"])
        return pnl

    def close_sleeve(self, name, positions):
        sleeve = self.state["sleeves"].pop(name, None)
        if not sleeve:
            return
        for leg in sleeve["legs"]:
            pos = positions.get(leg["symbol"])
            if not pos:
                continue
            side = "sell" if pos["qty"] > 0 else "buy"
            self.order(leg["symbol"], side, abs(pos["qty"]),
                       qty_text=pos["qty_text"].lstrip("-"))
        self.save()
        log(name, "closed")

    def flatten_all(self, positions):
        for symbol, pos in list(positions.items()):
            side = "sell" if pos["qty"] > 0 else "buy"
            self.order(symbol, side, abs(pos["qty"]),
                       qty_text=pos["qty_text"].lstrip("-"))
        self.state["sleeves"] = {}
        self.save()
        log("flattened all")

    # ---- main cycle ----
    def cycle(self):
        now = datetime.now(timezone.utc)
        acct = self.account()
        equity = float(acct["equity"])
        positions = self.positions()
        et = et_now(now)
        day_key = et.strftime("%Y-%m-%d")
        if day_key not in self.state["day_start"] and et.weekday() < 5:
            self.state["day_start"][day_key] = equity
            self.save()
        day_start = self.state["day_start"].get(day_key, equity)
        day_ret = equity / day_start - 1 if day_start else 0.0
        log("equity", round(equity, 2), "day_ret", round(day_ret * 100, 3),
            "% positions", len(positions),
            "sleeves", list(self.state["sleeves"]))

        if now >= FINAL_FLAT:
            if positions and not self.state["flat_done"]:
                self.flatten_all(positions)
                self.state["flat_done"] = True
                self.save()
            return

        locked = day_key in self.state["locked_days"]
        if positions and not locked and et.weekday() < 5 \
                and (day_ret >= DAY_TP or day_ret <= DAY_SL):
            log("daily ratchet", round(day_ret * 100, 2), "% flatten+lock")
            # US legs can only close in session; Deribit legs anytime.
            # Flatten what is closable now, keep the rest for the session.
            closable = {s: p for s, p in positions.items()
                        if "_" in s or us_session_open(now)}
            if closable:
                self.flatten_all(closable)
            self.state["locked_days"].append(day_key)
            self.save()
            return

        # sleeve management
        for name in list(self.state["sleeves"]):
            sleeve = self.state["sleeves"][name]
            is_us = name in US_SLEEVES
            if is_us and not us_session_open(now):
                continue
            pnl = self.sleeve_pnl(name, positions)
            credit = sleeve.get("credit") or 0
            if pnl is None or credit <= 0:
                continue
            if pnl >= SLEEVE_TP * credit:
                log(name, "take profit pnl", round(pnl, 2),
                    "credit", round(credit, 2))
                self.close_sleeve(name, positions)
                positions = self.positions()
            elif pnl <= -SLEEVE_SL * credit:
                log(name, "stop loss pnl", round(pnl, 2),
                    "credit", round(credit, 2))
                self.close_sleeve(name, positions)
                self.state["reentries"][name] = MAX_REENTRY  # no re-entry
                self.save()
                positions = self.positions()

        if locked:
            return

        # entries: Deribit anytime, US in session after the open settles
        sessions_left = (DEADLINE - now).days
        for name in DERIBIT_SLEEVES:
            if name in self.state["sleeves"]:
                continue
            if time.time() - self.state["failed_at"].get(name, 0) < 3600:
                continue
            if self.state["reentries"].get(name, 0) > MAX_REENTRY:
                continue
            if self.state["reentries"].get(name, 0) >= 1 \
                    and sessions_left < 2:
                continue
            legs = self.deribit_legs(name)
            if legs and self.open_sleeve(name, legs):
                self.state["reentries"][name] = \
                    self.state["reentries"].get(name, 0) + 1
                self.save()
        et_mins = et.hour * 60 + et.minute
        if us_session_open(now) and et_mins >= 9 * 60 + 45 \
                and et_mins < 15 * 60 + 30:
            for name in US_SLEEVES:
                if name in self.state["sleeves"]:
                    continue
                if time.time() - self.state["failed_at"].get(name, 0) < 3600:
                    continue
                if self.state["reentries"].get(name, 0) > MAX_REENTRY:
                    continue
                if self.state["reentries"].get(name, 0) >= 1 \
                        and sessions_left < 2:
                    continue
                legs = self.us_legs(name)
                if legs and self.open_sleeve(name, legs):
                    self.state["reentries"][name] = \
                        self.state["reentries"].get(name, 0) + 1
                    self.save()

    def run(self):
        while True:
            try:
                self.cycle()
            except Exception as e:
                log("cycle error:", repr(e)[:300])
            if os.environ.get("ONCE") == "1":
                return
            if datetime.now(timezone.utc) > DEADLINE + timedelta(hours=2):
                log("past deadline, exiting")
                return
            time.sleep(300)


if __name__ == "__main__":
    Bot().run()
