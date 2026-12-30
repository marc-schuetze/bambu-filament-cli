"""bambu - manage the Bambu Lab Filament Manager inventory from the command line.

The inventory is the one Bambu Studio and the Bambu Handy app show; changes made
here appear there immediately.
"""
import argparse
import getpass
import json
import sys
from collections import defaultdict

from . import api

TASK_STATUS = {2: "done", 3: "aborted", 4: "running"}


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
    except api.ApiError:
        return {}


# --- commands ----------------------------------------------------------------

def cmd_login(a):
    account = a.account or api.load_env().get("BAMBU_ACCOUNT") or input("Bambu account (email): ").strip()
    password = getpass.getpass("Password (empty for Google/Apple accounts): ")

    def ask(kind):
        return input("Code from the Bambu mail: " if kind == "mail" else "Authenticator code: ").strip()

    token = api.login(account, password, ask)
    api.save_env({
        "BAMBU_ACCOUNT": account,
        "BAMBU_TOKEN": token["accessToken"],
        "BAMBU_REFRESH_TOKEN": token.get("refreshToken", ""),
    })
    print(f"token saved to {api.env_file().resolve()}")


def cmd_spools(a):
    spools = api.Client().spools()
    if a.material:
        q = a.material.lower()
        spools = [s for s in spools if q in (s["filamentName"] + " " + s["filamentType"]).lower()]
    if a.json:
        print(json.dumps(spools, ensure_ascii=False, indent=1))
        return

    names = color_names(_try_catalog())

    def name(s):
        color = api.normalize_color(s["color"])
        return names.get((s["filamentId"], color), color)

    if a.list:
        for s in sorted(spools, key=lambda s: (s["filamentName"], api.normalize_color(s["color"]))):
            print(f"{s['id']:>10}  {s['filamentName']:<17} {name(s):<20} {api.normalize_color(s['color']):<10} "
                  f"{s['netWeight']:>5}/{s['totalNetWeight']} g  {s['createType']:<6} {s.get('note') or ''}")
        print(f"{len(spools)} spools")
        return

    groups = defaultdict(list)
    for s in spools:
        groups[(s["filamentName"], name(s))].append(s)
    for (filament, color), group in sorted(groups.items()):
        full = sum(1 for s in group if s["netWeight"] >= s["totalNetWeight"])
        grams = sum(max(s["netWeight"], 0) for s in group)
        print(f"{filament:<17} {color:<22} {len(group):>2} spool{"s" if len(group) != 1 else " "} ({full} full)  {grams / 1000:5.2f} kg")
    total = sum(max(s["netWeight"], 0) for s in spools)
    print(f"{len(spools)} spools, {total / 1000:.2f} kg")


def cmd_history(a):
    client = api.Client()
    tasks = client.tasks()
    if a.month:
        tasks = [t for t in tasks if (t.get("startTime") or "").startswith(a.month)]
    if a.json:
        print(json.dumps(tasks, ensure_ascii=False, indent=1))
        return
    if a.list:
        for t in tasks:
            grams = sum(g for *_, g in api.task_usage(t))
            print(f"{(t.get('startTime') or '')[:16].replace('T', ' ')}  {TASK_STATUS.get(t['status'], t['status']):<8} "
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


def cmd_catalog(a):
    q = (a.query or "").lower()
    for code, c in sorted(api.color_catalog().items()):
        en = c["fila_color_name"].get("en") or ""
        line = f"{code}  {c['fila_id']}  {c['fila_type']:<20} {en:<24} {c['fila_color'][0]}"
        all_names = json.dumps(c["fila_color_name"], ensure_ascii=False).lower()
        if q in line.lower() or q in all_names:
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
    print(f"{a.qty}x {body['filamentName']} {color['fila_color_name'].get('en')} {body['color']} "
          f"{a.weight} g  note={body['note']!r}")
    if a.dry_run:
        return
    for _ in range(a.qty):
        client.create(body)
    print(f"created {a.qty}")


def cmd_set(a):
    client = api.Client()
    s = client.spool(a.id)
    if not s:
        sys.exit(f"spool {a.id} not found")
    fields = {k: v for k, v in {"netWeight": a.weight, "note": a.note}.items() if v is not None}
    if a.color:
        fields.update(color=a.color.upper(), colors=[a.color.upper()])
    if not fields:
        sys.exit("nothing to set")
    r = client.update(a.id, s["filamentName"], **fields).get("filamentV2", {})
    print(f"{a.id} {r.get('filamentName')} {r.get('color')} {r.get('netWeight')} g note={r.get('note')!r}")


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


# --- argument parsing ------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bambu", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="log in and store the token")
    s.add_argument("--account", help="email of the Bambu account")
    s.set_defaults(fn=cmd_login)

    s = sub.add_parser("spools", help="inventory grouped by filament and colour")
    s.add_argument("material", nargs="?", help="filter, e.g. PETG or 'PLA Matte'")
    s.add_argument("--list", action="store_true", help="one line per spool")
    s.add_argument("--json", action="store_true", help="raw API records")
    s.set_defaults(fn=cmd_spools)

    s = sub.add_parser("history", help="print jobs and filament use per month and colour")
    s.add_argument("--month", help="YYYY-MM or YYYY")
    s.add_argument("--list", action="store_true", help="one line per job")
    s.add_argument("--json", action="store_true", help="raw API records")
    s.set_defaults(fn=cmd_history)

    s = sub.add_parser("catalog", help="search Bambu colour codes")
    s.add_argument("query", nargs="?", help="colour name, code or filament id, e.g. jade, 10100, GFA01")
    s.set_defaults(fn=cmd_catalog)

    s = sub.add_parser("add", help="add spools by colour code")
    s.add_argument("code", help="colour code, e.g. 10100 (printed on Bambu store invoices)")
    s.add_argument("-n", "--qty", type=int, default=1)
    s.add_argument("--weight", type=int, default=1000, help="net weight in grams (default 1000)")
    s.add_argument("--note")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("set", help="change remaining weight, note or colour of a spool")
    s.add_argument("id")
    s.add_argument("--weight", type=int, help="remaining grams")
    s.add_argument("--note")
    s.add_argument("--color", help="#RRGGBB or #RRGGBBAA")
    s.set_defaults(fn=cmd_set)

    s = sub.add_parser("rm", help="delete spools by id")
    s.add_argument("ids", nargs="+")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_rm)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except api.ApiError as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
