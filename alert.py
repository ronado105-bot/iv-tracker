#!/usr/bin/env python3
"""每 5 分鐘檢查一次：現價相對於「今天 04:00 / 07:00 快照」的價位，達到條件就用 ntfy 推播到手機。
用法：python alert.py        正常檢查
      python alert.py test   發一則測試通知，並回報目前狀態
需要環境變數 NTFY_TOPIC（ntfy 主題名稱，放在 GitHub Secrets）。"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import collect

HERE = Path(__file__).resolve().parent
HIST = HERE / "history.json"
STATE = HERE / "alert_state.json"
COINS = ("BTC", "ETH")
LIMIT_MULT = 2            # 「上、下限」＝快照的 2× 價位
EARLY_REMAIN = 0.35       # 預警：現價離上/下限只剩 35% 距離（已走完 65%）時發動
MULTS = (2, 3, 4, 5)      # 碰到這些倍數價位就警報
EARLY = LIMIT_MULT * (1 - EARLY_REMAIN)   # 換算成 σ 倍數（= 1.3）
IV_STEPS = (25, 50)       # IV 比快照上升這些 % 時警報
IV_MIN_HOURS = 1.5        # 距結算不到這麼多小時就不看 IV（接近結算時 IV 會劇烈跳動）


def load(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return default


def f(coin, x):
    return f"{x:,.1f}" if coin == "ETH" else f"{x:,.0f}"


def live(coin, now):
    idx = collect.get("get_index_price", index_name=coin.lower() + "_usd")["index_price"]
    book = collect.get("get_book_summary_by_currency", currency=coin, kind="option")
    exp, _, iv = collect.atm_iv(book, now)
    return idx, iv, (exp - now).total_seconds() / 3600


def notify(title, message, priority=3, tags=None):
    body = json.dumps({
        "topic": os.environ["NTFY_TOPIC"],
        "title": title,
        "message": message,
        "priority": priority,
        "tags": tags or [],
    }).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()


def evaluate(coin, snaps, price, iv, hours, sent):
    """回傳 (要發的通知列表, 這次新觸發的 key 列表)。同一條件一天只發一次。"""
    out, new_keys = [], []
    levels = [("early", EARLY)] + [(f"{k}x", k) for k in MULTS]
    for s in snaps:
        sg, c = s.get("sigma") or 0, s.get("price") or 0
        if sg <= 0 or c <= 0:
            continue
        d = price - c
        side, name, sign = ("up", "上方", 1) if d >= 0 else ("dn", "下方", -1)
        ratio = abs(d) / sg
        new = [(n, m) for n, m in levels if ratio >= m and f"{coin}|{s['slot']}|{n}|{side}" not in sent]
        if not new:
            continue
        new_keys += [f"{coin}|{s['slot']}|{n}|{side}" for n, _ in new]
        n, m = new[-1]
        if n == "early":
            head = f"預警：逼近 {s['slot']} 快照的 {LIMIT_MULT}× {name}限"
            left = LIMIT_MULT * sg - abs(d)
            ref = f"{LIMIT_MULT}× {name}價位 {f(coin, c + sign * LIMIT_MULT * sg)}（還差 {f(coin, left)}）"
            pri, tags = 5, ["warning"]
        else:
            head = f"碰到 {s['slot']} 快照的 {m}× {name}價位"
            ref = f"{m}× {name}價位 {f(coin, c + sign * m * sg)}"
            pri, tags = 5, ["rotating_light"]
        body = (f"現價 {f(coin, price)}（{s['slot']} 快照 {f(coin, c)}，已偏{name} {ratio:.2f}×）\n"
                f"{ref}\n距結算 {hours:.1f} 小時，ATM IV {iv:.1f}%")
        out.append((f"{coin} {head}", body, pri, tags))
    base = snaps[-1] if snaps else None
    if base and base.get("iv") and hours >= IV_MIN_HOURS:
        rise = (iv / base["iv"] - 1) * 100
        new = [x for x in IV_STEPS if rise >= x and f"{coin}|iv|{x}" not in sent]
        if new:
            new_keys += [f"{coin}|iv|{x}" for x in new]
            out.append((f"{coin} IV 急升 +{rise:.0f}%",
                        f"{base['slot']} 快照 IV {base['iv']:.1f}% → 現在 {iv:.1f}%\n"
                        f"現價 {f(coin, price)}，距結算 {hours:.1f} 小時",
                        5 if new[-1] >= 50 else 4, ["chart_with_upwards_trend"]))
    return out, new_keys


def main():
    test = len(sys.argv) > 1 and sys.argv[1] == "test"
    now = datetime.now(timezone.utc)
    tpe = now.astimezone(collect.TPE)
    today = tpe.strftime("%Y-%m-%d")
    hist = load(HIST, [])
    st = load(STATE, {})
    if st.get("date") != today:
        st = {"date": today, "sent": []}
    sent = set(st["sent"])
    status, failed = [], False

    if test or 4 <= tpe.hour < 16:   # 04:00–16:00（台北）才檢查，結算後不用看
        for coin in COINS:
            snaps = sorted([r for r in hist if r.get("coin") == coin and r.get("date") == today],
                           key=lambda r: r["slot"])
            if not snaps and not test:
                continue
            try:
                price, iv, hours = live(coin, now)
            except Exception as e:  # noqa: BLE001
                print(f"{coin} 取得即時資料失敗: {e}", file=sys.stderr)
                continue
            for s in snaps:
                if s.get("sigma"):
                    r = (price - s["price"]) / s["sigma"]
                    status.append(f"{coin} 現價 {f(coin, price)}｜{s['slot']} 快照 {f(coin, s['price'])}，目前 {r:+.2f}×")
            if not snaps:
                status.append(f"{coin} 現價 {f(coin, price)}｜今天還沒有快照")
            msgs, keys = evaluate(coin, snaps, price, iv, hours, sent)
            try:
                for title, body, pri, tags in msgs:
                    print("通知:", title)
                    notify(title, body, pri, tags)
                sent.update(keys)
            except Exception as e:  # noqa: BLE001
                failed = True
                print(f"{coin} 通知失敗: {e}", file=sys.stderr)

    if test:
        try:
            notify("IV 警報測試", "通知管道正常。\n" + ("\n".join(status) or "目前沒有今天的快照可比較"), 3, ["white_check_mark"])
        except Exception as e:  # noqa: BLE001
            failed = True
            print(f"測試通知失敗: {e}", file=sys.stderr)

    new_state = {"date": today, "sent": sorted(sent)}
    if not STATE.exists() or load(STATE, None) != new_state:
        STATE.write_text(json.dumps(new_state, ensure_ascii=False, indent=1) + "\n", "utf-8")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
