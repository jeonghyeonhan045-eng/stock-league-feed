"""Keeps a dated record of the live star ratings, so they can be judged later on prices that came after
(no hindsight possible). Run after the daily build: reads dossiers.json from the daily branch and commits
starslog/YYYY-MM-DD.json.gz to the `starslog` branch (one small file a day, never rewritten)."""
import gzip, json, os, subprocess, sys
from datetime import datetime, timezone
import requests

REPO = os.environ.get("GITHUB_REPOSITORY", "jeonghyeonhan045-eng/stock-league-feed")
TOK = os.environ["GITHUB_TOKEN"]
dos = requests.get(f"https://raw.githubusercontent.com/{REPO}/daily/dossiers.json", timeout=120).json()
day = (dos.get("updated") or datetime.now(timezone.utc).isoformat())[:10]
rows = {}
for t, d in (dos.get("dossiers") or {}).items():
    sc = d.get("scores") or {}
    if sc.get("total") is None:
        continue
    rows[t] = {"s": d.get("stars"), "r": d.get("rating"), "c": d.get("cycle"), "px": d.get("price"),
               **{k: sc.get(k) for k in ("total", "growth", "value", "quality", "earnings", "stability", "momentum", "entry")}}
url = f"https://x-access-token:{TOK}@github.com/{REPO}.git"
run = lambda c: subprocess.run(c, shell=True, check=False)
if run(f"git clone -q --depth 1 -b starslog {url} sl").returncode != 0:
    os.makedirs("sl", exist_ok=True)
    run("git -C sl init -q -b starslog && git -C sl remote add origin " + url)
os.makedirs("sl/starslog", exist_ok=True)
path = f"sl/starslog/{day}.json.gz"
with gzip.open(path, "wt") as fh:
    json.dump({"date": day, "updated": dos.get("updated"), "n": len(rows), "rows": rows}, fh, separators=(",", ":"))
for c in ['git -C sl config user.name "league-feed"', 'git -C sl config user.email "feed@users.noreply.github.com"',
          "git -C sl add -A", f'git -C sl commit -q -m "stars {day} ({len(rows)})"', "git -C sl push -q origin HEAD:starslog"]:
    run(c)
print("stars log", day, len(rows))
