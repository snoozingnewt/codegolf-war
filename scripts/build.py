#!/usr/bin/env python3
"""Pull code.golf's full solutions feed and build the Humans-vs-AI datasets.

Writes JSON files ({"rows": [...]}) into the output folder (default: out/), once for
bytes scoring and once for chars scoring (the chars copies end in "_chars"):
  weekly.json      week, ai_leads, human_leads, tied, ai_only, human_only
  cells.json       hole, category, lang, status          (today)
  hole_month.json  hole, category, date, ai_lead_pct, human_lead_pct, tied_pct
  lang_month.json  lang, date, ai_held_pct, tied_pct, human_held_pct, holes_solved
  recent.json      latest changes of record holder: when, hole, lang, golfer, side, kind,
                   score, from, to, prev_score, prev_holder, prev_side, change
  meta.json        updated_at, solutions, ai_accounts   (shared by both scorings)

Only the Python standard library is used.
"""
import bisect
import datetime as dt
import json
import os
import sys
import urllib.request

BASE = "https://code.golf"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "out")
START = dt.date(2025, 1, 6)  # first week shown
RECENT_DAYS = 14             # how far back "recent changes" looks
RECENT_MAX = 300             # most rows kept in recent.json
SCORINGS = ("bytes", "chars")
UA = {"User-Agent": "codegolf-war-dashboard (github actions)"}


def get_json(path):
    with urllib.request.urlopen(urllib.request.Request(BASE + path, headers=UA), timeout=120) as r:
        return json.load(r)


def stream_feed():
    """Yield one solution dict at a time from the (very large) all-solutions feed."""
    req = urllib.request.Request(BASE + "/scores/all-holes/all-langs/all", headers=UA)
    with urllib.request.urlopen(req, timeout=600) as r:
        for raw in r:
            line = raw.decode("utf-8").strip().lstrip("[").rstrip(",]").strip()
            if line.startswith("{"):
                yield json.loads(line)


class Side:
    """Running-best (lowest score) over time for one side of one cell.

    `until` (a date ordinal) is set for archived solves of a deleted account: they
    count in the history up to that day and are gone from then on.
    """

    def __init__(self, until=None):
        self.subs = []
        self.until = until

    def finish(self):
        self.subs.sort()
        self.days, self.best = [], []
        m = None
        for d, b in self.subs:
            if m is None or b < m:
                m = b
                if self.days and self.days[-1] == d:
                    self.best[-1] = m
                else:
                    self.days.append(d)
                    self.best.append(m)

    def at(self, day):
        if self.until is not None and day >= self.until:
            return None
        i = bisect.bisect_right(self.days, day) - 1
        return self.best[i] if i >= 0 else None


def status(a, h):
    # 1 AI leads, 2 humans lead, 3 tied, 4 AI only, 5 humans only, 0 nothing
    if a is not None and h is not None:
        return 1 if a < h else 2 if a > h else 3
    if a is not None:
        return 4
    if h is not None:
        return 5
    return 0


def best_at(sides, day):
    vals = [v for v in (s.at(day) for s in sides) if v is not None]
    return min(vals) if vals else None


def analyze(cells, events, holes, hole_info, lang_name, ai, today, ranked):
    """Build every dataset for one scoring from its cells and submission events."""
    weeks = []
    d = START
    while d <= today:
        weeks.append(d)
        d += dt.timedelta(days=7)
    if weeks[-1] != today:
        weeks.append(today)
    months = weeks[::4] if (len(weeks) - 1) % 4 == 0 else weeks[::4] + [weeks[-1]]

    weekly = [[0] * 5 for _ in weeks]
    hole_m = {}  # (hole, i) -> [ai, human, tie]
    lang_m = {}  # (lang, i) -> [s1..s5]
    cells_rows = []
    for (hole, lang), (A, H) in cells.items():
        if lang in ranked:
            for i, w in enumerate(weeks):
                s = status(best_at(A, w.toordinal()), best_at(H, w.toordinal()))
                if s:
                    weekly[i][s - 1] += 1
        for i, w in enumerate(months):
            s = status(best_at(A, w.toordinal()), best_at(H, w.toordinal()))
            if 1 <= s <= 3:
                hole_m.setdefault((hole, i), [0, 0, 0])[s - 1] += 1
            if s:
                lang_m.setdefault((lang, i), [0] * 5)[s - 1] += 1
        s = status(best_at(A, 10**9), best_at(H, 10**9))
        if s:
            name, cat = hole_info[hole]
            cells_rows.append({"hole": name, "category": cat, "lang": lang_name.get(lang, lang),
                               "status": ["", "AI leads", "Humans lead", "Tied", "AI only", "Humans only"][s]})

    total_ranked = len(holes) * len(ranked)
    weekly_rows = [{"week": w.isoformat(), "ai_leads": c[0], "human_leads": c[1], "tied": c[2],
                    "ai_only": c[3], "human_only": c[4],
                    "unsolved": total_ranked - sum(c), "ranked_cells": total_ranked}
                   for w, c in zip(weeks, weekly)]

    hole_rows = []
    for h in holes:
        for i, w in enumerate(months):
            c = hole_m.get((h["id"], i))
            if not c:
                continue
            t = sum(c)
            a, hu = round(100 * c[0] / t), round(100 * c[1] / t)
            hole_rows.append({"hole": h["name"], "category": h["category"], "date": w.isoformat(),
                              "ai_lead_pct": a, "human_lead_pct": hu, "tied_pct": max(0, 100 - a - hu)})

    lang_rows = []
    for lang in sorted({k[0] for k in lang_m}):
        for i, w in enumerate(months):
            c = lang_m.get((lang, i))
            if not c:
                continue
            t = sum(c)
            a, ti = round(100 * (c[0] + c[3]) / t), round(100 * c[2] / t)
            lang_rows.append({"lang": lang_name.get(lang, lang), "date": w.isoformat(), "ai_held_pct": a,
                              "tied_pct": ti, "human_held_pct": max(0, 100 - a - ti), "holes_solved": t})

    # Most recent changes to who holds each record. A cell's holder is "AI", "Human" or "Tied"
    # (both sides share the best score). Listed:
    #   - a first solve (Unsolved -> side),
    #   - a new, lower record (whoever held it -> the new golfer's side),
    #   - a tie only when it changes the holder (Human -> Tied or AI -> Tied).
    # A tie of a record both sides already share (Tied -> Tied), or one more golfer
    # tying a record their own side already holds, is not a change and is left out.
    side = lambda login: "AI" if login in ai else "Human"
    holder_of = lambda sides: "Tied" if len(sides) == 2 else next(iter(sides))
    recent = []
    cutoff = (today - dt.timedelta(days=RECENT_DAYS)).isoformat()
    for (hole, lang), subs in events.items():
        subs.sort()
        best, sides, first = None, set(), None
        for ts, b, login in subs:
            s = side(login)
            if best is None or b < best:
                kind = "First solve" if best is None else "New record"
                before, prev = ("Unsolved" if best is None else holder_of(sides)), best
                prev_holder = first
                best, sides, first = b, {s}, login
            elif b == best and s not in sides:
                kind, before, prev, prev_holder = "Tied record", holder_of(sides), best, first
                sides = sides | {s}
            else:
                continue
            if ts[:10] >= cutoff:
                name, cat = hole_info[hole]
                recent.append({"when": ts + "Z", "hole": name, "lang": lang_name.get(lang, lang), "golfer": login,
                               "side": s, "kind": kind, "score": b, "bytes": b,
                               "from": before, "to": holder_of(sides),
                               "prev_score": prev, "prev_bytes": prev, "prev_holder": prev_holder,
                               "prev_side": side(prev_holder) if prev_holder else None,
                               "change": None if prev is None else b - prev})
    recent.sort(key=lambda r: r["when"], reverse=True)
    recent = recent[:RECENT_MAX]

    return {"weekly": weekly_rows, "cells": cells_rows, "hole_month": hole_rows,
            "lang_month": lang_rows, "recent": recent}


def main():
    with open(os.path.join(HERE, "..", "ai_accounts.txt")) as f:
        ai = {l.strip() for l in f if l.strip() and not l.startswith("#")}

    holes = [h for h in get_json("/api/holes") if not h.get("experiment")]
    hole_info = {h["id"]: (h["name"], h["category"]) for h in holes}
    langs = get_json("/api/langs")
    lang_name = {l["id"]: l["name"] for l in langs}
    # Ranked languages (not experimental on code.golf). The weekly totals behind the tiles and the
    # trend chart count only these; the hole and language grids keep every language.
    ranked = {l["id"] for l in langs if not l.get("experiment")}
    print(f"{len(holes)} holes, {len(ranked)} ranked languages; unranked: "
          + ", ".join(sorted(lang_name[i] for i in lang_name if i not in ranked)), file=sys.stderr)

    cells = {sc: {} for sc in SCORINGS}
    events = {sc: {} for sc in SCORINGS}
    n = 0
    seen = set()
    for e in stream_feed():
        n += 1
        sc = e.get("scoring")
        if sc not in cells or e["hole"] not in hole_info or e.get(sc) is None:
            continue
        key = (e["hole"], e["lang"])
        seen.add(e["login"])
        c = cells[sc].get(key)
        if c is None:
            c = cells[sc][key] = ([Side()], [Side()])
        day = dt.date.fromisoformat(e["submitted"][:10]).toordinal()
        score = e[sc]
        (c[0] if e["login"] in ai else c[1])[0].subs.append((day, score))
        events[sc].setdefault(key, []).append((e["submitted"][:19], score, e["login"]))

    # Deleted accounts: their solves are gone from code.golf's feed, so add them back from
    # archive/deleted_accounts.json. They count in the history up to the day the account was
    # removed, and not in anything "current" (today's grid, tiles and latest week).
    archive_path = os.path.join(HERE, "..", "archive", "deleted_accounts.json")
    archived = json.load(open(archive_path)) if os.path.exists(archive_path) else {}
    for login, info in archived.items():
        if login in seen:
            print(f"archive: {login} is still in the feed, archive not used", file=sys.stderr)
            continue
        until = dt.date.fromisoformat(info["removed"]).toordinal()
        n_used = 0
        for e in info["solutions"]:
            sc = e["scoring"]
            if sc not in cells or e["hole"] not in hole_info or e.get(sc) is None:
                continue
            key = (e["hole"], e["lang"])
            c = cells[sc].get(key)
            if c is None:
                c = cells[sc][key] = ([Side()], [Side()])
            arch = Side(until)
            arch.subs.append((dt.date.fromisoformat(e["submitted"][:10]).toordinal(), e[sc]))
            (c[0] if login in ai else c[1]).append(arch)
            events[sc].setdefault(key, []).append((e["submitted"][:19], e[sc], login))
            n_used += 1
        print(f"archive: added {n_used} solves of deleted account {login} (removed {info['removed']})", file=sys.stderr)

    for sc in SCORINGS:
        for a, h in cells[sc].values():
            for side_obj in a + h:
                side_obj.finish()
    print(f"read {n:,} solutions, " + ", ".join(f"{len(cells[sc]):,} {sc} cells" for sc in SCORINGS), file=sys.stderr)

    today = dt.date.today()
    os.makedirs(OUT, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    for sc in SCORINGS:
        # A language with no solutions at all under a scoring doesn't use it (e.g. Assembly has no
        # chars scoring), so it is left out of that scoring's totals.
        scored = {lang for (_, lang) in cells[sc]}
        ranked_sc = ranked & scored
        if ranked_sc != ranked:
            print(f"{sc}: left out (no {sc} scoring): "
                  + ", ".join(sorted(lang_name[l] for l in ranked - ranked_sc)), file=sys.stderr)
        out = analyze(cells[sc], events[sc], holes, hole_info, lang_name, ai, today, ranked_sc)
        suffix = "" if sc == "bytes" else "_" + sc
        for name, rows in out.items():
            with open(os.path.join(OUT, name + suffix + ".json"), "w") as f:
                json.dump({"rows": rows}, f, ensure_ascii=False, separators=(",", ":"))
        last = out["weekly"][-1]
        print(f"{sc} (ranked): AI leads {last['ai_leads']}+{last['ai_only']} only, humans {last['human_leads']}"
              f"+{last['human_only']} only, tied {last['tied']}, unsolved {last['unsolved']} of {last['ranked_cells']}",
              file=sys.stderr)
    with open(os.path.join(OUT, "meta.json"), "w") as f:
        json.dump({"rows": [{"updated_at": now, "solutions": n, "ai_accounts": len(ai)}]}, f)


if __name__ == "__main__":
    main()
