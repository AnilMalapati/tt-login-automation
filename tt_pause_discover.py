#!/usr/bin/env python3
"""One-off discovery: which dashboard API routes pause/resume a deployment.
Prints ONLY route strings found in the site's public JS (no account data)."""
import os, re, sys
from dotenv import load_dotenv
from selenium.webdriver.support.ui import WebDriverWait
from tradetron_error_retry import build_driver
from tt_login import log, tradetron_login

load_dotenv()
d = build_driver(headless=True)
try:
    tradetron_login(d, WebDriverWait(d, 30), os.getenv("TRADETRON_EMAIL", ""), os.getenv("TRADETRON_PASSWORD", ""))
    d.get("https://tradetron.tech/deployed-strategies")
    import time; time.sleep(6)
    srcs = d.execute_script("return [...document.scripts].map(s=>s.src).filter(x=>x&&x.includes('tradetron'))")
    log(f"{len(srcs)} first-party scripts")
    pat = re.compile(r"""["'`](/?(?:api/)?[A-Za-z0-9_\-/\.{}$:]*(?:pause|resume|unpause|play|hold)[A-Za-z0-9_\-/\.{}$:?=]*)["'`]""", re.I)
    found = {}
    for s in srcs:
        r = d.execute_async_script("const done=arguments[1];fetch(arguments[0]).then(async r=>done(await r.text())).catch(e=>done(''))", s)
        for m in pat.finditer(r or ""):
            u = m.group(1)
            if len(u) < 90:
                ctx = re.sub(r"\s+", " ", r[max(0, m.start()-60):m.end()+80])
                found.setdefault(u, ctx)
    for s in srcs:
        r = d.execute_async_script("const done=arguments[1];fetch(arguments[0]).then(async r=>done(await r.text())).catch(e=>done(''))", s)
        for m in re.finditer(r"(?:canPauseRow|canResumeRow|canReactivateRow|canAct)\(?\)?\s*[\{:]|get(?:\s+)?canPauseRow|canPauseRow\(\)\{", r or ""):
            ctx = re.sub(r"\s+", " ", r[max(0, m.start()-50):m.end()+420])
            log(f"CAN {ctx}")
finally:
    d.quit()
