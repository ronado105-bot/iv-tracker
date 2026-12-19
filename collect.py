#!/usr/bin/env python3
"""每天 04:00 / 07:00（台北時間）抓 Deribit 當日到期選擇權的 ATM IV 與現價，寫入 history.json。
用法：python collect.py [04:00|07:00]   不帶參數時依目前台北時間自動判斷時段。"""
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://www.deribit.com/api/v2/public/"
OUT = Path(__file__).resolve().parent / "history.json"
TPE = timezone(timedelta(hours=8))
COINS = ("BTC", "ETH")
MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
RX = re.compile(r"^[A-Z]+-(\d{1,2})([A-Z]{3})(\d{2})-([\d.d]+)-([CP])$")


def get(method, **params):
    url = API + method + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "iv-tracker/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                j = json.load(r)
            if "error" in j:
                raise RuntimeError(j["error"])
            return j["result"]
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (i + 1))
    raise last


def atm_iv(book, now):
    """回傳 (到期時間, 到期對應期貨價, ATM IV%)。取最近一個尚未到期的到期日，
    以包夾期貨價的兩個履約價（Call/Put mark IV 平均）線性內插。"""
    rows = []
    for b in book:
        m = RX.match(b.get("instrument_name", ""))
        if not m or m.group(2) not in MON:
            continue
        exp = datetime(2000 + int(m.group(3)), MON[m.group(2)], int(m.group(1)), 8, tzinfo=timezone.utc)
        iv, f = b.get("mark_iv"), b.get("underlying_price")
        if exp > now + timedelta(minutes=1) and iv and iv > 0 and f and f > 0:
            rows.append((exp, float(m.group(4).replace("d", ".")), iv, f))
    if not rows:
        raise RuntimeError("找不到選擇權資料")
    exp = min(r[0] for r in rows)
    rows = [r for r in rows if r[0] == exp]
    f = rows[0][3]
    by = {}
    for _, k, iv, _ in rows:
        by.setdefault(k, []).append(iv)
    avg = {k: sum(v) / len(v) for k, v in by.items()}
    ks = sorted(avg)
    lo = max((k for k in ks if k <= f), default=None)
    hi = min((k for k in ks if k >= f), default=None)
    if lo is None:
        iv = avg[hi]
    elif hi is None or lo == hi:
        iv = avg[lo]
    else:
        iv = avg[lo] + (avg[hi] - avg[lo]) * (f - lo) / (hi - lo)
    return exp, f, iv


def snapshot(coin, now, slot):
    idx = get("get_index_price", index_name=coin.lower() + "_usd")["index_price"]
    book = get("get_book_summary_by_currency", currency=coin, kind="option")
    exp, f, iv = atm_iv(book, now)
    hours = (exp - now).total_seconds() / 3600
    sigma = f * iv / 100 * math.sqrt(hours / 8760)
    return {
        "ts": now.isoformat(timespec="seconds"),
        "date": now.astimezone(TPE).strftime("%Y-%m-%d"),
        "slot": slot,
        "coin": coin,
        "price": round(idx, 2),
        "fwd": round(f, 2),
        "iv": round(iv, 2),
        "hours": round(hours, 3),
        "sigma": round(sigma, 2),
        "expiry": exp.isoformat(timespec="seconds"),
    }


def pick_slot(tpe, arg):
    """auto：依台北時間判斷時段，不在 04:00 / 07:00 附近就回傳 None（避免延遲的排程把資料標錯時段）。
    force：手動測試用，不管時間一律記錄。"""
    if arg in ("04:00", "07:00"):
        return arg
    if arg == "force":
        return "04:00" if tpe.hour < 6 else "07:00"
    t = tpe.hour * 60 + tpe.minute
    if 3 * 60 + 30 <= t < 5 * 60 + 30:
        return "04:00"
    if 6 * 60 + 30 <= t < 8 * 60 + 30:
        return "07:00"
    return None


def main():
    now = datetime.now(timezone.utc)
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    slot = pick_slot(now.astimezone(TPE), arg)
    if slot is None:
        print("目前不在 04:00 / 07:00 的收集時段，略過")
        sys.exit(0)
    hist = json.loads(OUT.read_text("utf-8")) if OUT.exists() else []
    have = {(r["date"], r["slot"], r["coin"]) for r in hist}
    failed = []
    for coin in COINS:
        try:
            rec = snapshot(coin, now, slot)
        except Exception as e:  # noqa: BLE001
            failed.append(coin)
            print(f"{coin} 失敗: {e}", file=sys.stderr)
            continue
        if (rec["date"], rec["slot"], rec["coin"]) in have:
            print(f"{coin} {rec['date']} {slot} 已存在，略過")
            continue
        hist.append(rec)
        print(f"{coin} {rec['date']} {slot} 價={rec['price']} IV={rec['iv']}% ±{rec['sigma']}")
    hist.sort(key=lambda r: (r["date"], r["slot"], r["coin"]))
    OUT.write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in hist) + "\n]\n", "utf-8")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
