"""bambu - Bambu Lab cloud from the command line: spool inventory, printers, print history.

The spool inventory is the Filament Manager that Bambu Studio and the Bambu Handy
app show; changes made here appear there immediately. Add --json to any command
for machine-readable output.
"""
import argparse
import getpass
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import api

TASK_STATUS = {1: "queued", 2: "done", 3: "aborted", 4: "running"}


def out_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=1))


def color_names(catalog: dict) -> dict:
    """Map (filamentId, colour) to the English colour name from the catalogue."""
    names = {}
    for c in catalog.values():
        name = c["fila_color_name"].get("en") or c["fila_color_code"]
        names[(c["fila_id"], api.normalize_color(c["fila_color"][0]))] = name
    return names


def _try_catalog() -> dict:
    try:
        return api.color_catalog()
    except api.ApiError as e:
        print(f"warning: {e}", file=sys.stderr)
        return {}


def _local(ts: str) -> str:
    """ISO UTC timestamp from the API as local 'YYYY-MM-DD HH:MM'."""
    if not ts:
        return ""
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}"


def _public_device(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != "dev_access_code"}


# --- account -----------------------------------------------------------------

def cmd_login(a):
    account = a.account or api.load_env().get("BAMBU_ACCOUNT") or input("Bambu account (email or phone): ").strip()
    region = a.region or api.load_env().get("BAMBU_REGION") or "global"
    password = getpass.getpass("Password (empty for Google/Apple accounts): ")

    def ask(kind):
        prompt = {"mail": "Code from the Bambu mail/SMS: ", "totp": "Authenticator code: "}[kind]
        return input(prompt).strip()

    token = api.login(account, password, ask, region)
    expires = int(time.time()) + int(token["expiresIn"]) if token.get("expiresIn") else ""
    api.save_env({
        "BAMBU_ACCOUNT": account,
        "BAMBU_REGION": region,
        "BAMBU_TOKEN": token["accessToken"],
        "BAMBU_REFRESH_TOKEN": token.get("refreshToken", ""),
        "BAMBU_TOKEN_EXPIRES": expires,
    })
    print(f"token saved to {api.env_file().resolve()}")


def cmd_doctor(a):
    """Check credentials, API access and the colour catalogue."""
    ok = True
    print(f"version      {api.VERSION}")
    print(f"credentials  {api.env_file().resolve()}")
    try:
        client = api.Client(warn=False)
        if client.expires:
            print(f"token        expires {datetime.fromtimestamp(client.expires):%Y-%m-%d} "
                  f"({int((client.expires - time.time()) / 86400)} days)")
        else:
            print("token        present, expiry unknown (stored by `bambu login` from now on)")
        p = client.profile()
        print(f"api          ok, account uid {p.get('uidStr') or p.get('uid')} ({client.api})")
        print(f"printers     {len(client.devices())}")
    except api.ApiError as e:
        ok = False
        print(f"api          FAIL: {e}")
    print(f"colours      {api.color_catalog_source()}")
    try:
        print(f"             {len(api.color_catalog())} colour codes")
    except api.ApiError as e:
        ok = False
        print(f"             FAIL: {e}")
    sys.exit(0 if ok else 1)


# --- spools ------------------------------------------------------------------

def cmd_spools(a):
    spools = api.Client().spools()
    if a.material:
        q = a.material.lower()
        spools = [s for s in spools if q in (s["filamentName"] + " " + s["filamentType"]).lower()]
    if a.low is not None:
        spools = [s for s in spools if s["netWeight"] <= a.low]
    if a.json:
        return out_json(spools)

    names = color_names(_try_catalog())

    def name(s):
        return s.get("displayName") or names.get((s["filamentId"], api.normalize_color(s["color"])),
                                                 api.normalize_color(s["color"]))

    if a.list or a.low is not None:
        for s in sorted(spools, key=lambda s: (s["filamentName"], name(s), s["id"])):
            where = api.slot_label(s)
            where = f"{(s.get('deviceName') or '').strip()} {where}".strip() if where else ""
            print(f"{s['id']:>10}  {s['filamentName']:<17} {name(s):<20} {api.normalize_color(s['color']):<10} "
                  f"{s['netWeight']:>5}/{s['totalNetWeight']} g  {s['createType']:<6} {where:<14} {s.get('note') or ''}")
        print(f"{len(spools)} spools")
        return

    groups = defaultdict(list)
    for s in spools:
        groups[(s["filamentName"], name(s))].append(s)
    for (filament, color), group in sorted(groups.items()):
        full = sum(1 for s in group if s["netWeight"] >= s["totalNetWeight"])
        grams = sum(max(s["netWeight"], 0) for s in group)
        loaded = sum(1 for s in group if s.get("inPrinter"))
        extra = f", {loaded} loaded" if loaded else ""
        plural = "s" if len(group) != 1 else " "
        print(f"{filament:<17} {color:<22} {len(group):>2} spool{plural} ({full} full{extra})  {grams / 1000:5.2f} kg")
    total = sum(max(s["netWeight"], 0) for s in spools)
    print(f"{len(spools)} spools, {total / 1000:.2f} kg")


def cmd_catalog(a):
    q = (a.query or "").lower()
    rows = []
    for code, c in sorted(api.color_catalog().items()):
        en = c["fila_color_name"].get("en") or ""
        line = f"{code}  {c['fila_id']}  {c['fila_type']:<20} {en:<24} {' '.join(c['fila_color'])}"
        if q in line.lower() or q in json.dumps(c["fila_color_name"], ensure_ascii=False).lower():
            rows.append((line, c))
    if a.json:
        return out_json([c for _, c in rows])
    for line, _ in rows:
        print(line)


def cmd_add(a):
    catalog = api.color_catalog()
    if a.code not in catalog:
        sys.exit(f"unknown colour code {a.code} - search with `bambu catalog <name>`")
    color = catalog[a.code]
    client = api.Client()
    settings = {s["filamentId"]: s for s in client.filament_config()["filamentSettings"]
                if s["filamentVendor"] == "Bambu Lab"}
    if color["fila_id"] not in settings:
        sys.exit(f"{color['fila_id']} is not in the cloud filament catalogue")
    body = api.spool_body(color, settings[color["fila_id"]], a.weight, a.note or "")
    extra_colors = [api.normalize_color(c) for c in color["fila_color"]] if len(color["fila_color"]) > 1 else []
    print(f"{a.qty}x {body['filamentName']} {color['fila_color_name'].get('en')} {' '.join(extra_colors) or body['color']} "
          f"{a.weight} g  note={body['note']!r}")
    if a.dry_run:
        return
    before = {s["id"] for s in client.spools()} if extra_colors else set()
    for _ in range(a.qty):
        client.create(body)
    if extra_colors:
        # Gradient/multi-colour spools: create accepts one colour, the rest is set afterwards.
        colour_type = 0 if color.get("fila_color_type") == "渐变色" else 1
        for s in client.spools():
            if s["id"] not in before:
                client.update(s["id"], s["filamentName"], colors=extra_colors, colorType=colour_type)
    print(f"created {a.qty}")


SET_FIELDS = {  # option -> API field
    "weight": "netWeight", "total": "totalNetWeight", "note": "note", "vendor": "filamentVendor",
    "type": "filamentType", "filament_id": "filamentId", "display_name": "displayName",
}


def cmd_set(a):
    client = api.Client()
    s = client.spool(a.id)
    if not s:
        sys.exit(f"spool {a.id} not found")
    if a.display_name == "":
        sys.exit("the API does not allow clearing a display name once set (it rejects empty values)")
    fields = {api_name: getattr(a, opt) for opt, api_name in SET_FIELDS.items() if getattr(a, opt) is not None}
    if a.empty:
        fields["netWeight"] = 0
    if a.color:
        fields.update(color=api.normalize_color(a.color), colors=[api.normalize_color(a.color)], colorType=2)
    if a.colors:
        cols = [api.normalize_color(c) for c in a.colors.split(",")]
        fields.update(color=cols[0], colors=cols, colorType=1 if len(cols) > 1 else 2)
    if not fields and not a.name:
        sys.exit("nothing to set")
    r = client.update(a.id, a.name or s["filamentName"], **fields)
    if a.json:
        return out_json(r)
    print(f"{a.id} {r.get('filamentName')} {r.get('color')} {r.get('netWeight')}/{r.get('totalNetWeight')} g "
          f"note={r.get('note')!r}")


def cmd_rm(a):
    client = api.Client()
    found = []
    for spool_id in a.ids:
        s = client.spool(spool_id)
        if not s:
            sys.exit(f"spool {spool_id} not found - nothing deleted")
        found.append(s)
        print(f"{s['id']} {s['filamentName']} {api.normalize_color(s['color'])} {s['netWeight']} g {s.get('note') or ''}")
    if a.dry_run:
        return
    client.delete([s["id"] for s in found])
    print(f"deleted {len(found)}")


def cmd_dedup(a):
    client = api.Client()
    pairs = api.find_twins(client.spools())
    if a.json:
        return out_json([{"rfid_spool": r["id"], "manual_spool": m["id"]} for r, m in pairs])
    for r, m in pairs:
        print(f"{m['id']} {m['filamentName']} {api.normalize_color(m['color'])} {m.get('note') or ''}"
              f"  -> registered by RFID as {r['id']}")
    if not pairs:
        print("no manual spools replaced by RFID spools")
        return
    if not a.apply:
        print(f"{len(pairs)} manual spools would be deleted; run with --apply")
        return
    client.delete([m["id"] for _, m in pairs])
    print(f"deleted {len(pairs)}")


def cmd_unslot(a):
    client = api.Client()
    s = client.spool(a.id)
    if not s:
        sys.exit(f"spool {a.id} not found")
    if not s.get("inPrinter") or not s.get("amsSn"):
        sys.exit(f"spool {a.id} is not assigned to an AMS slot")
    print(f"{s['id']} {s['filamentName']} {api.normalize_color(s['color'])}: release "
          f"{(s.get('deviceName') or '').strip()} {api.slot_label(s)}")
    if a.dry_run:
        return
    res = client.unbind_slot(s).get("results") or []
    codes = [r.get("code") for r in res]
    print("released" if codes and all(c == 0 for c in codes) else f"server answered {res}")


def _usage_state_file() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(base) / "bambu-cli" / "usage.json"


def cmd_usage(a):
    """Subtract the filament of finished print jobs from manual spools."""
    path = _usage_state_file()
    state = json.loads(path.read_text()) if path.exists() else {"since": None, "jobs": {}}
    if a.since:
        state["since"] = a.since
    if not state["since"]:
        sys.exit("first run: pass --since YYYY-MM-DD (jobs before that date are never booked)")
    since = datetime.fromisoformat(state["since"]).astimezone().timestamp()
    client = api.Client()
    tasks, spools = client.tasks(), client.spools()
    by_id = {s["id"]: s for s in spools}

    if a.job:
        task = next((t for t in tasks if str(t["id"]) == a.job), None)
        spool = next((s for s in spools if str(s["id"]) == str(a.spool)), None)
        if not task or not spool:
            sys.exit("job or spool not found")
        grams = sum(g for *_, g in api.task_usage(task))
        rows = [{"job": task, "tray": None, "grams": grams, "spool": spool, "reason": "assigned by hand"}]
        weights = {spool["id"]: max(0, round(spool["netWeight"] - grams))}
    else:
        rows, weights = api.plan_usage(tasks, spools, set(state["jobs"]), since)

    if a.json:
        out_json([{"job": r["job"]["id"], "tray": r["tray"], "grams": round(r["grams"], 1),
                   "spool": r["spool"]["id"] if r["spool"] else None, "reason": r["reason"]} for r in rows])
    else:
        for r in rows:
            t, sp = r["job"], r["spool"]
            tray = api.tray_label(r["tray"]) if r["tray"] is not None else "-"
            target = (f"-> {sp['id']} {sp['filamentName']} {api.normalize_color(sp['color'])}" if sp else r["reason"])
            print(f"{_local(t['startTime'])}  {tray:<4} {r['grams']:6.1f} g  {target}  [{(t.get('title') or '')[:40]}]")
        for sid, new in weights.items():
            print(f"spool {sid} {by_id[sid]['filamentName']}: {by_id[sid]['netWeight']} -> {new} g")
        if not rows:
            print(f"no new jobs since {state['since']}")
    if not a.apply:
        if rows and not a.json:
            print("dry run; --apply writes the weights and remembers the jobs")
        return
    for sid, new in weights.items():
        client.update(sid, by_id[sid]["filamentName"], netWeight=new)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    for r in rows:
        state["jobs"][str(r["job"]["id"])] = {"at": stamp, "spool": r["spool"]["id"] if r["spool"] else None,
                                              "grams": round(r["grams"], 1), "reason": r["reason"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1))
    print(f"updated {len(weights)} spools, {len({r['job']['id'] for r in rows})} jobs recorded in {path}")


# --- printers ----------------------------------------------------------------

def cmd_printers(a):
    devices = api.Client().devices()
    if a.json:
        return out_json([_public_device(d) for d in devices])
    for d in devices:
        state = d.get("print_status") or ("online" if d.get("online") else "offline")
        print(f"{d['dev_id']}  {d.get('name', '').strip():<16} {d.get('dev_product_name', ''):<6} "
              f"{'online ' if d.get('online') else 'offline'} {state:<9} nozzle {d.get('nozzle_diameter')} mm  "
              f"{(d.get('total_print_time') or 0) / 60:.0f} h printed")


def _status_rows(client):
    devices = client.devices()
    tasks = {t["id"]: t for t in client.tasks(limit=20)}
    rows = []
    for d in devices:
        row = {"device": d.get("name", "").strip(), "dev_id": d["dev_id"], "online": d.get("online"),
               "status": d.get("print_status")}
        t = tasks.get(d.get("print_job"))
        if t and t.get("status") == 4:
            done, left = api.task_progress(t)
            row.update(job=t.get("title"), started=t.get("startTime"), planned_s=t.get("costTime"),
                       progress_est=round(done, 3), remaining_est_s=int(left), grams=t.get("weight"),
                       plate=t.get("plateIndex"))
        rows.append(row)
    return rows


def _live_rows(client):
    rows = []
    for d in client.devices():
        row = {"device": d.get("name", "").strip(), "dev_id": d["dev_id"], "online": d.get("online"),
               "status": d.get("print_status")}
        if d.get("online"):
            st = client.live(d["dev_id"])
            row.update(status=st.get("gcode_state") or row["status"], job=st.get("subtask_name"),
                       progress=st.get("mc_percent"), remaining_min=st.get("mc_remaining_time"),
                       layer=st.get("layer_num"), layers=st.get("total_layer_num"),
                       nozzle=st.get("nozzle_temper"), nozzle_target=st.get("nozzle_target_temper"),
                       bed=st.get("bed_temper"), bed_target=st.get("bed_target_temper"),
                       error=st.get("print_error") or 0, hms=st.get("hms") or [])
        rows.append(row)
    return rows


def _print_live(r):
    print(f"{r['device']:<16} {'online' if r['online'] else 'offline':<8} {r['status'] or ''}")
    if r.get("job") and r["status"] in ("RUNNING", "PAUSE", "PREPARE"):
        eta = datetime.fromtimestamp(time.time() + (r["remaining_min"] or 0) * 60).strftime("%H:%M")
        print(f"  {r['job']}\n  {r['progress']}%, layer {r['layer']}/{r['layers']}, "
              f"{_duration((r['remaining_min'] or 0) * 60)} left (ETA {eta})")
    if "nozzle" in r:
        print(f"  nozzle {r['nozzle']:.0f}/{r['nozzle_target']:.0f} C, bed {r['bed']:.0f}/{r['bed_target']:.0f} C")
    if r.get("error") or r.get("hms"):
        print(f"  error {r['error']}, {len(r['hms'])} HMS messages")


def cmd_status(a):
    client = api.Client()
    while True:
        try:
            rows, live = _live_rows(client), True
        except api.ApiError as e:
            print(f"warning: {e}; falling back to the estimate from the print history", file=sys.stderr)
            rows, live = _status_rows(client), False
        if a.json:
            out_json(rows)
        else:
            if a.watch:
                print("\033[2J\033[H", end="")
            for r in rows:
                if live:
                    _print_live(r)
                elif "job" in r:
                    eta = datetime.fromtimestamp(time.time() + r["remaining_est_s"]).strftime("%H:%M")
                    print(f"{r['device']:<16} {r['status'] or ''}\n  {r['job']}\n  started {_local(r['started'])}, "
                          f"~{r['progress_est'] * 100:.0f}%, ~{_duration(r['remaining_est_s'])} left (ETA ~{eta})")
                else:
                    print(f"{r['device']:<16} {r['status'] or ''}")
            if a.watch:
                print(f"\n(refresh every {a.watch}s, Ctrl-C to stop)")
        if not a.watch:
            return
        time.sleep(a.watch)


def cmd_ams(a):
    """AMS trays as the printer reports them, matched to inventory spools."""
    client = api.Client()
    spools = client.spools()
    names = color_names(_try_catalog())
    result = []
    for d in client.devices():
        if not d.get("online"):
            continue
        ams = client.live(d["dev_id"]).get("ams") or {}
        for unit in ams.get("ams") or []:
            u = {"device": d.get("name", "").strip(), "unit": int(unit["id"]), "humidity_pct": unit.get("humidity_raw"),
                 "temp": unit.get("temp"), "trays": []}
            for t in unit.get("tray") or []:
                idx = int(unit["id"]) * 4 + int(t["id"])
                spool = next((s for s in spools if api.spool_tray(s) == idx and s.get("devId") == d["dev_id"]), None)
                color = api.normalize_color(t.get("tray_color") or "")
                u["trays"].append({
                    "tray": api.tray_label(idx), "type": t.get("tray_sub_brands") or t.get("tray_type") or "",
                    "color": color, "name": names.get((t.get("tray_info_idx"), color), ""),
                    "remain_pct": t.get("remain") if (t.get("remain") or -1) >= 0 else None,
                    "rfid": bool((t.get("tag_uid") or "").strip("0")), "filament_id": t.get("tray_info_idx"),
                    "spool": spool["id"] if spool else None, "spool_grams": spool["netWeight"] if spool else None})
            result.append(u)
    if a.json:
        return out_json(result)
    for u in result:
        print(f"{u['device']} AMS {chr(65 + u['unit'])}: {u['humidity_pct']}% humidity, {u['temp']} C")
        for t in u["trays"]:
            if not t["type"]:
                print(f"  {t['tray']}  empty")
                continue
            remain = f"{t['remain_pct']}%" if t["remain_pct"] is not None else "?"
            spool = f"spool {t['spool']} ({t['spool_grams']} g)" if t["spool"] else "no inventory spool"
            print(f"  {t['tray']}  {t['type']:<12} {t['name'] or t['color']:<16} {remain:>4}  "
                  f"{'RFID  ' if t['rfid'] else 'manual'}  {spool}")


def cmd_firmware(a):
    client = api.Client()
    result = []
    for d in client.devices():
        fw = client.firmware(d["dev_id"])
        latest = (fw.get("firmware") or [{}])[0]
        result.append({"device": d.get("name", "").strip(), "dev_id": d["dev_id"], "installed": fw.get("version"),
                       "latest": latest.get("version"), "notes": latest.get("description", ""),
                       "ams": fw.get("ams") or []})
    if a.json:
        return out_json(result)
    for r in result:
        state = "up to date" if r["installed"] == r["latest"] else f"update available: {r['latest']}"
        print(f"{r['device']:<16} {r['installed']}  {state}")
        for ams in r["ams"]:
            fw = (ams.get("firmware") or [{}])[0]
            print(f"  AMS {ams.get('dev_model_name', '')} {ams.get('version', '')}"
                  f"{'' if fw.get('version') in (None, ams.get('version')) else '  update: ' + fw['version']}")
        if a.notes and r["notes"]:
            print("\n" + r["notes"].strip() + "\n")


# --- history -----------------------------------------------------------------

def cmd_history(a):
    client = api.Client()
    if a.show:
        return _history_show(client, a)
    tasks = client.tasks()
    if a.month:
        tasks = [t for t in tasks if (t.get("startTime") or "").startswith(a.month)]
    if a.json:
        return out_json(tasks)
    if a.list:
        for t in tasks:
            grams = sum(g for *_, g in api.task_usage(t))
            print(f"{t['id']:>11}  {_local(t.get('startTime'))}  {TASK_STATUS.get(t['status'], t['status']):<8} "
                  f"{grams:7.1f} g  {(t.get('costTime') or 0) / 3600:5.1f} h  {t.get('title') or ''}")
        return

    catalog = _try_catalog()
    names = color_names(catalog)
    filaments = {c["fila_id"]: c["fila_type"] for c in catalog.values()}
    for s in client.filament_config().get("filamentSettings", []):
        filaments.setdefault(s["filamentId"], s["filamentName"])

    def filament_label(fid):
        # Ids starting with "P" belong to user presets, which may no longer exist.
        return filaments.get(fid) or (f"user preset {fid}" if fid.startswith("P") else fid or "unknown")

    months = defaultdict(lambda: {"jobs": 0, "aborted": 0, "grams": 0.0, "hours": 0.0})
    by_color = defaultdict(float)
    for t in tasks:
        m = months[(t.get("startTime") or "????-??")[:7]]
        m["jobs"] += 1
        m["aborted"] += t.get("status") == 3
        if t.get("status") == 2:
            m["hours"] += (t.get("costTime") or 0) / 3600
        for fid, color, grams in api.task_usage(t):
            m["grams"] += grams
            by_color[(filament_label(fid), names.get((fid, color), color))] += grams

    print("month      jobs  aborted  filament   print time")
    for key in sorted(months):
        m = months[key]
        print(f"{key}  {m['jobs']:>6}  {m['aborted']:>7}  {m['grams'] / 1000:6.2f} kg  {m['hours']:8.1f} h")
    print("\nfilament use by colour")
    for (filament, color), grams in sorted(by_color.items(), key=lambda x: -x[1]):
        print(f"{filament:<24} {color:<20} {grams / 1000:6.2f} kg")
    print(f"\n{len(tasks)} jobs, {sum(by_color.values()) / 1000:.2f} kg (aborted jobs estimated by runtime)")


def _history_show(client, a):
    task = next((t for t in client.tasks() if str(t["id"]) == str(a.show)), None)
    if not task:
        sys.exit(f"job {a.show} not found")
    if a.cover:
        if not task.get("cover"):
            sys.exit("job has no cover image")
        api.download(task["cover"], Path(a.cover))
        print(f"cover saved to {a.cover}", file=sys.stderr)
    if a.json:
        return out_json(task)
    names = color_names(_try_catalog())
    print(f"{task.get('title')}\n"
          f"  job {task['id']}, {TASK_STATUS.get(task['status'], task['status'])}, plate {task.get('plateIndex')}, "
          f"{(task.get('deviceName') or '').strip()} ({task.get('deviceModel')})\n"
          f"  {_local(task.get('startTime'))} - {_local(task.get('endTime'))}, sliced {_duration(task.get('costTime') or 0)}, "
          f"{task.get('weight')} g, {(task.get('length') or 0) / 100:.1f} m")
    for fid, color, grams in api.task_usage(task):
        print(f"  {fid:<9} {names.get((fid, color), color):<20} {grams:7.1f} g")
    if task.get("designTitle"):
        print(f"  MakerWorld design {task.get('designId')}: {task['designTitle']}")


# --- presets -----------------------------------------------------------------

def cmd_presets(a):
    client = api.Client()
    presets = client.presets()
    if a.action == "rm":
        found = [p for kind in presets.values() for p in kind if p.get("setting_id") in a.ids]
        missing = set(a.ids) - {p["setting_id"] for p in found}
        if missing:
            sys.exit(f"not found: {', '.join(sorted(missing))} - nothing deleted")
        for p in found:
            print(f"{p['setting_id']}  {p.get('name')}")
        if a.dry_run:
            return
        for p in found:
            client.delete_preset(p["setting_id"])
        print(f"deleted {len(found)} from the cloud; delete the local files in Bambu Studio too, "
              "or Studio uploads them again")
        return
    if a.json:
        return out_json(presets)
    for kind, items in presets.items():
        for p in sorted(items, key=lambda p: p.get("name") or ""):
            print(f"{kind:<9} {p.get('setting_id'):<20} {p.get('update_time', ''):<20} {p.get('name')}")
    print(f"{sum(len(v) for v in presets.values())} presets")


# --- argument parsing ------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")

    p = argparse.ArgumentParser(prog="bambu", description=__doc__, parents=[common],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"bambu {api.VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")

    def add(name, fn, help_text):
        s = sub.add_parser(name, help=help_text, parents=[common])
        s.set_defaults(fn=fn)
        return s

    s = add("login", cmd_login, "log in and store the token")
    s.add_argument("--account", help="email (or phone number in the China region)")
    s.add_argument("--region", choices=sorted(api.REGIONS), help="default: global")
    add("doctor", cmd_doctor, "check credentials, API access and colour catalogue")

    s = add("spools", cmd_spools, "inventory grouped by filament and colour")
    s.add_argument("material", nargs="?", help="filter, e.g. PETG or 'PLA Matte'")
    s.add_argument("--list", action="store_true", help="one line per spool, with AMS slot")
    s.add_argument("--low", type=int, metavar="GRAMS", help="only spools with at most this much left")

    s = add("catalog", cmd_catalog, "search Bambu colour codes")
    s.add_argument("query", nargs="?", help="colour name (any language), code or filament id")

    s = add("add", cmd_add, "add spools by colour code")
    s.add_argument("code", help="colour code, e.g. 10100 (printed on Bambu store invoices)")
    s.add_argument("-n", "--qty", type=int, default=1)
    s.add_argument("--weight", type=int, default=1000, help="net weight in grams (default 1000)")
    s.add_argument("--note")
    s.add_argument("--dry-run", action="store_true")

    s = add("set", cmd_set, "change fields of a spool")
    s.add_argument("id")
    s.add_argument("--weight", type=int, help="remaining grams")
    s.add_argument("--total", type=int, help="full net weight in grams")
    s.add_argument("--empty", action="store_true", help="set remaining weight to 0")
    s.add_argument("--note")
    s.add_argument("--color", help="#RRGGBB or #RRGGBBAA")
    s.add_argument("--colors", help="comma-separated colours of a multi-colour spool")
    s.add_argument("--name", help="filament name, e.g. 'PLA Matte'")
    s.add_argument("--vendor")
    s.add_argument("--type", help="filament type, e.g. PLA")
    s.add_argument("--filament-id", help="filament preset id, e.g. GFA01; empty string unlinks")
    s.add_argument("--display-name", help="custom name shown instead of the colour (cannot be cleared again)")

    s = add("rm", cmd_rm, "delete spools by id")
    s.add_argument("ids", nargs="+")
    s.add_argument("--dry-run", action="store_true")

    s = add("dedup", cmd_dedup, "delete manual entries of spools that later registered via RFID")
    s.add_argument("--apply", action="store_true", help="delete (default: only show)")

    s = add("unslot", cmd_unslot, "release the AMS slot a spool is assigned to")
    s.add_argument("id")
    s.add_argument("--dry-run", action="store_true")

    s = add("usage", cmd_usage, "subtract filament of finished print jobs from manual spools")
    s.add_argument("--since", metavar="YYYY-MM-DD", help="ignore older jobs (required once, then remembered)")
    s.add_argument("--apply", action="store_true", help="write weights (default: only show the plan)")
    s.add_argument("--job", help="book one job by hand, with --spool")
    s.add_argument("--spool", help="spool id for --job")

    add("printers", cmd_printers, "printers bound to the account")
    add("ams", cmd_ams, "AMS trays live from the printer, matched to inventory spools")
    s = add("status", cmd_status, "live printer state and current job")
    s.add_argument("--watch", type=int, metavar="SECONDS", help="refresh periodically")
    s = add("firmware", cmd_firmware, "installed and available firmware")
    s.add_argument("--notes", action="store_true", help="print release notes")

    s = add("history", cmd_history, "print jobs and filament use per month and colour")
    s.add_argument("--month", help="YYYY-MM or YYYY")
    s.add_argument("--list", action="store_true", help="one line per job")
    s.add_argument("--show", metavar="JOB_ID", help="details of one job")
    s.add_argument("--cover", metavar="FILE", help="with --show: save the plate image")

    s = add("presets", cmd_presets, "slicer presets synced to the cloud")
    s.add_argument("action", nargs="?", choices=["list", "rm"], default="list")
    s.add_argument("ids", nargs="*", help="setting ids for rm")
    s.add_argument("--dry-run", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.json = getattr(args, "json", False)
    try:
        args.fn(args)
    except api.ApiError as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
