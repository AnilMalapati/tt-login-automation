#!/usr/bin/env python3
"""
Tradetron - pause / resume a fixed list of your own deployments (Telegram confirm).

  python tradetron_pause_resume.py --action pause --ids 123,456          # DRY RUN
  python tradetron_pause_resume.py --action pause --ids 123,456 --apply  # really pauses
  python tradetron_pause_resume.py --action resume --ids 123,456 --apply

Uses the dashboard's own call: POST api/deployments/{id}/status
  pause  -> {"status": "Paused", "exchange": <row exchange>}
  resume -> {"status": "Start",  "exchange": <row exchange>}
Open positions are left untouched (Tradetron Pause only stops the strategy).

Only deployments that are yours (not shared), not archived, whose template_name
has an id passed via --ids (kept in the cron-job.org job, not in the repo). Pause skips only ones already Paused (Exited ones ARE paused, on request); resume
only touches ones currently Paused.

PRIVACY: public repo -> logs show counts only. Names go to Telegram only.
"""
import argparse, datetime, json, os, sys

import pytz, requests
from dotenv import load_dotenv
from selenium.webdriver.support.ui import WebDriverWait

from tradetron_error_retry import build_driver
from tt_login import log, tradetron_login

_HERE = os.path.dirname(os.path.abspath(__file__))
IST = pytz.timezone("Asia/Kolkata")


def js_fetch(driver, path, method="GET", body=None):
    return driver.execute_async_script(
        "const done=arguments[arguments.length-1];"
        "const m=document.querySelector('meta[name=\"csrf-token\"]');"
        "const h={'Accept':'application/json','X-Requested-With':'XMLHttpRequest'};"
        "if(m)h['X-CSRF-TOKEN']=m.content;"
        "const o={method:arguments[1],credentials:'include',headers:h};"
        "if(arguments[2]){h['Content-Type']='application/json';o.body=JSON.stringify(arguments[2]);}"
        "fetch(arguments[0],o).then(async r=>done({status:r.status,body:await r.text()}))"
        ".catch(e=>done({status:-1,body:String(e)}));", path, method, body)


def all_deployments(driver):
    rows, page, last = [], 1, 1
    while page <= min(last, 20):
        res = js_fetch(driver, f"/api/deployments?page={page}")
        if res["status"] != 200:
            raise RuntimeError(f"/api/deployments page {page} HTTP {res['status']}")
        data = json.loads(res["body"])
        rows += data.get("data", [])
        last = int((data.get("paginate") or {}).get("last_page") or 1)
        page += 1
    return rows


def telegram(token, chat, text):
    for i in range(0, len(text), 3800):
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text[i:i + 3800]}, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(f"Telegram error HTTP {r.status_code}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", choices=["pause", "resume"], required=True)
    ap.add_argument("--ids", required=True, help="comma-separated deployment ids")
    ap.add_argument("--apply", action="store_true", help="really change status (default: dry run)")
    args = ap.parse_args()
    load_dotenv(os.path.join(_HERE, ".env"))
    email = os.getenv("TRADETRON_EMAIL", "").strip()
    password = os.getenv("TRADETRON_PASSWORD", "").strip()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    names = {x.strip() for x in args.ids.replace("\n", ",").split(",") if x.strip()}
    if not names:
        log("No deployment ids given - nothing to do.")
        sys.exit(0)

    driver = build_driver(headless=True)
    code = 0
    try:
        tradetron_login(driver, WebDriverWait(driver, 30), email, password)
        rows = all_deployments(driver)
        mine = [d for d in rows if not d.get("is_shared")
                and str(d.get("status", "")).lower() != "archived"
                and str(d.get("id")) in names]
        found = {str(d["id"]) for d in mine}
        missing = sorted(names - found)
        want = "Paused" if args.action == "pause" else "Start"
        todo, skipped = [], []
        for d in mine:
            st = str(d.get("status", ""))
            if args.action == "pause" and st.lower() == "paused":
                skipped.append(d)
            elif args.action == "resume" and st.lower() != "paused":
                skipped.append(d)
            else:
                todo.append(d)
        log(f"{len(rows)} deployments read, {len(mine)} on list, {len(todo)} to {args.action}, "
            f"{len(skipped)} skipped, {len(missing)} list names not found "
            f"({'APPLY' if args.apply else 'DRY RUN'}).")
        ok, bad = [], []
        for d in todo:
            if not args.apply:
                continue
            body = {"status": want}
            if d.get("exchange"):
                body["exchange"] = d["exchange"]
            res = js_fetch(driver, f"/api/deployments/{d['id']}/status", "POST", body)
            (ok if res["status"] == 200 else bad).append((d, res["status"]))
        now = datetime.datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        verb = "Paused" if args.action == "pause" else "Resumed"
        lines = [f"{'⏸' if args.action == 'pause' else '▶️'} Strategy {args.action} - {now}",
                 "" if args.apply else "DRY RUN (nothing changed)"]
        if args.apply:
            lines += [f"{verb}: {len(ok)}"] + [f"  ✅ {d['template_name']} (open positions: {d.get('open_position_count', 0)})" for d, _ in ok]
            if bad:
                lines += [f"Failed: {len(bad)}"] + [f"  ❌ {d['template_name']} (HTTP {s})" for d, s in bad]
                code = 1
        else:
            lines += [f"Would {args.action}: {len(todo)}"] + [f"  • {d['template_name']} [{d.get('status')}]" for d in todo]
        if skipped:
            lines += [f"Skipped (already in target state): {len(skipped)}"] + [f"  - {d['template_name']} [{d.get('status')}]" for d in skipped]
        if missing:
            lines += ["Ids not found (or archived/shared): " + ", ".join(missing)]
            code = 1
        if token and chat:
            telegram(token, chat, "\n".join(l for l in lines if l is not None))
    except Exception as e:
        log(f"Error: {str(e)[:200]}")
        if token and chat:
            try:
                telegram(token, chat, f"❌ Tradetron {args.action} failed\n{str(e)[:300]}")
            except Exception:
                pass
        code = 1
    finally:
        driver.quit()
        sys.exit(code)


if __name__ == "__main__":
    main()
