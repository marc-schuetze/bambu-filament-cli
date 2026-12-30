"""Client for the Bambu Lab cloud API used by Bambu Studio and the Bambu Handy app.

Bambu Lab publishes no documentation for this API. The endpoints come from the
open-bamboo-networking research notes (research/08.15-filament.md,
06.06-cloud-rest.md) and OpenBambuAPI (cloud-http.md), and were checked against a
live account with Bambu Studio 02.09.02.65. They can change with any Studio release.

Only the standard library is used.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from importlib import metadata
from pathlib import Path

try:
    VERSION = metadata.version("bambu-cli")
except metadata.PackageNotFoundError:
    VERSION = "dev"

# Bambu asked third-party clients to identify themselves instead of copying the
# Studio/Orca identity (ha-bambulab issue #2244, 2026-11). Cloudflare in front of
# the API blocks Python's default user agent, so one has to be set anyway.
USER_AGENT = f"bambu-filament-cli/{VERSION} (+https://github.com/marc-schuetze/bambu-filament-cli)"

REGIONS = {
    "global": ("https://api.bambulab.com", "https://bambulab.com"),
    "china": ("https://api.bambulab.cn", "https://bambulab.cn"),
}

COLOR_CODES_LOCAL = "~/.config/BambuStudio/system/BBL/filament/filaments_color_codes.json"
COLOR_CODES_URL = ("https://raw.githubusercontent.com/bambulab/BambuStudio/master/"
                   "resources/profiles/BBL/filament/filaments_color_codes.json")
CACHE_DIR = Path(os.path.expanduser("~/.cache/bambu-cli"))

MAX_PAGES = 50


class ApiError(Exception):
    """Raised for failed logins and non-200 API answers."""


# --- credentials -------------------------------------------------------------

def env_file() -> Path:
    """Location of the credentials file.

    Order: $BAMBU_ENV_FILE, ~/.config/bambu-cli/.env, then `.env` in the source
    checkout (for editable installs). The first existing file wins; if none exists,
    ~/.config/bambu-cli/.env is used for writing.
    """
    candidates = [
        os.environ.get("BAMBU_ENV_FILE"),
        "~/.config/bambu-cli/.env",
        Path(__file__).resolve().parents[2] / ".env",
    ]
    for c in candidates:
        if c and Path(os.path.expanduser(c)).exists():
            return Path(os.path.expanduser(c))
    return Path(os.path.expanduser(candidates[0] or candidates[1]))


def load_env(path: Path | None = None) -> dict:
    """Read KEY=value lines; comments and blank lines are skipped."""
    path = path or env_file()
    env = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def save_env(updates: dict, path: Path | None = None) -> None:
    """Merge `updates` into the credentials file and write it with mode 600.

    The file is rewritten in place, so a symlinked .env keeps pointing at its target.
    """
    path = path or env_file()
    env = load_env(path)
    env.update(updates)
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in env.items()))
    os.chmod(target, 0o600)


def hosts(region: str | None = None) -> tuple[str, str]:
    """(API host, web host) for a region; defaults to BAMBU_REGION or global."""
    region = region or os.environ.get("BAMBU_REGION") or load_env().get("BAMBU_REGION") or "global"
    if region not in REGIONS:
        raise ApiError(f"unknown region {region!r}, use one of {', '.join(REGIONS)}")
    return REGIONS[region]


# --- HTTP --------------------------------------------------------------------

def request(method: str, url: str, body=None, token: str | None = None, headers: dict | None = None):
    """Send one JSON request. Returns (status, parsed body, response headers).

    HTTP errors are returned, not raised, so callers can inspect the error body.
    """
    h = {"User-Agent": USER_AGENT, "Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else {}), resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw), e.headers
        except ValueError:
            return e.code, {"raw": raw[:300]}, e.headers
    except urllib.error.URLError as e:
        raise ApiError(f"{method} {url}: {e.reason}") from e


def _cookie(headers, name: str) -> str | None:
    for c in headers.get_all("Set-Cookie") or []:
        if c.startswith(name + "="):
            return c.split(";")[0].split("=", 1)[1]
    return None


# --- login -------------------------------------------------------------------

def request_code(account: str, region: str | None = None) -> None:
    """Ask Bambu to send a login code: by mail for email accounts, by SMS for phone numbers (China)."""
    api, web = hosts(region)
    if "@" in account:
        request("POST", api + "/v1/user-service/user/sendemail/code", {"email": account, "type": "codeLogin"})
    else:
        request("POST", web + "/api/v1/user-service/user/sendsmscode", {"phone": account, "type": "codeLogin"})


def login(account: str, password: str, ask_code, region: str | None = None) -> dict:
    """Log in and return the token response (accessToken, refreshToken, expiresIn, ...).

    - Password accounts: Bambu usually answers `loginType: verifyCode` and has already
      mailed a code at that point; `ask_code("mail")` must return it.
    - Accounts created with Google/Apple sign-in have no password: pass an empty
      password, a code is requested explicitly.
    - Authenticator accounts get `loginType: tfa`; `ask_code("totp")` must return the
      current code. This path follows ha-bambulab / ha-bambu-filaments and is untested.
    - Phone numbers (China region) receive the code by SMS; untested.
    """
    api, web = hosts(region)
    url = api + "/v1/user-service/user/login"

    if not password:
        request_code(account, region)
        status, j, _ = request("POST", url, {"account": account, "code": ask_code("mail")})
    else:
        status, j, _ = request("POST", url, {"account": account, "password": password})
        kind = j.get("loginType")
        if status == 200 and kind == "verifyCode":
            status, j, _ = request("POST", url, {"account": account, "code": ask_code("mail")})
        elif status == 200 and kind == "tfa":
            # The TFA step runs on the web sign-in endpoint behind a CSRF token and
            # returns the access token as a cookie.
            _, _, h = request("GET", web + "/api/csrf")
            csrf = _cookie(h, "bbl_csrf_token") or ""
            status, _, h = request("POST", web + "/api/sign-in/tfa",
                                   {"tfaKey": j.get("tfaKey"), "tfaCode": ask_code("totp")},
                                   headers={"x-bbl-csrf-token": csrf, "Cookie": f"bbl_csrf_token={csrf}"})
            token = _cookie(h, "token")
            j = {"accessToken": token} if token else {"error": "no token cookie"}
            status = 200 if token else status

    if status == 200 and j.get("accessToken"):
        return j
    safe = {k: v for k, v in j.items() if "token" not in k.lower()}
    raise ApiError(f"login failed: {status} {safe}")


# --- client ------------------------------------------------------------------

class Client:
    """Authenticated access to spools, printers, print history and slicer presets."""

    def __init__(self, token: str | None = None, region: str | None = None, warn=True):
        env = load_env()
        self.token = token or env.get("BAMBU_TOKEN")
        if not self.token:
            raise ApiError(f"no BAMBU_TOKEN in {env_file()} - run `bambu login`")
        self.api, self.web = hosts(region)
        self.expires = int(env.get("BAMBU_TOKEN_EXPIRES") or 0) or None
        if warn and self.expires and self.expires - time.time() < 14 * 86400:
            days = max(0, int((self.expires - time.time()) / 86400))
            print(f"warning: token expires in {days} days - run `bambu login`", file=sys.stderr)

    def _call(self, method, path, body=None):
        url = path if path.startswith("http") else self.api + path
        status, j, _ = request(method, url, body, token=self.token)
        if status == 401:
            raise ApiError("token rejected (401) - run `bambu login`")
        if status == 403 and "cloudflare" in json.dumps(j).lower():
            raise ApiError("blocked by Cloudflare (403) - try again later")
        if status != 200:
            raise ApiError(f"{method} {path} -> {status} {j}")
        return j

    def _paged(self, path, page=100):
        """Collect `hits` page by page, de-duplicated by id.

        The endpoints differ: the task list pages properly and sends `total`, the spool
        list ignores offset/limit and returns everything every time. Advancing by the
        number of hits returned and stopping when a page brings no new ids handles
        both, and a server-side cap on `limit` cannot truncate the result.
        """
        out, seen, offset = [], set(), 0
        sep = "&" if "?" in path else "?"
        for _ in range(MAX_PAGES):
            j = self._call("GET", f"{path}{sep}offset={offset}&limit={page}")
            hits = j.get("hits") or []
            new = [h for h in hits if h.get("id") not in seen]
            seen.update(h.get("id") for h in new)
            out += new
            offset += len(hits)
            if not new or (j.get("total") is not None and offset >= j["total"]):
                break
        return out

    def profile(self) -> dict:
        """Account profile (uid, name, ...)."""
        return self._call("GET", "/v1/user-service/my/profile")

    def uid(self) -> str:
        """Numeric account id; the MQTT broker expects it as user name `u_<uid>`."""
        p = self.profile()
        return str(p.get("uidStr") or p["uid"])

    def live(self, dev_id: str, wait: float = 8) -> dict:
        """Live printer report (progress, temperatures, AMS trays) through the cloud MQTT broker."""
        from . import mqtt
        region = "china" if "bambulab.cn" in self.api else "global"
        try:
            return mqtt.printer_state(self.uid(), self.token, dev_id, region, wait)
        except (OSError, ConnectionError) as e:
            raise ApiError(f"MQTT: {e}") from e

    # Filament Manager (spool inventory)

    def spools(self) -> list[dict]:
        """All spools of the account."""
        return self._paged("/v1/design-user-service/my/filament/v2")

    def spool(self, spool_id) -> dict | None:
        """One spool by id, or None."""
        hits = self._call("GET", f"/v1/design-user-service/my/filament/v2?ids={spool_id}").get("hits") or []
        return hits[0] if hits else None

    def create(self, body: dict) -> dict:
        """Create a spool. The server answers `{}`; list again to learn the new id."""
        return self._call("POST", "/v1/design-user-service/my/filament/v2", body)

    def update(self, spool_id, filament_name: str, **fields) -> dict:
        """Change fields of a spool and return the updated record.

        The API requires `id` and `filamentName` on every update; fields not sent stay
        unchanged. Verified fields: netWeight, totalNetWeight, note, color, colors,
        filamentVendor, filamentType, filamentName, filamentId, displayName.
        """
        body = {"id": int(spool_id), "filamentName": filament_name, **fields}
        return self._call("PUT", "/v1/design-user-service/my/filament/v2", body).get("filamentV2", {})

    def delete(self, ids) -> dict:
        """Delete spools by id."""
        return self._call("DELETE", "/v1/design-user-service/my/filament/v2/batch", {"ids": [str(i) for i in ids]})

    def unbind_slot(self, spool: dict) -> dict:
        """Release the AMS slot a spool is assigned to (the spool itself stays)."""
        mapping = {"amsId": spool.get("amsId") or 0, "amsSn": spool["amsSn"], "amsType": spool.get("amsType") or 0,
                   "rfid": None, "slotId": str(spool["slotId"]), "spoolId": None}
        return self._call("POST", "/v1/design-user-service/my/filament/v2/slot-mappings/sync",
                          {"devId": spool["devId"], "mappings": [mapping]})

    def filament_config(self) -> dict:
        """Catalogue of filament products (vendor, type, name, filamentId) the inventory accepts."""
        return self._call("GET", "/v1/design-user-service/filament/config")

    # Printers

    def devices(self) -> list[dict]:
        """Printers bound to the account. Records contain `dev_access_code`; do not print it."""
        return self._call("GET", "/v1/iot-service/api/user/bind").get("devices") or []

    def firmware(self, dev_id: str) -> dict:
        """Installed firmware and available updates (with release notes) of one printer."""
        devices = self._call("GET", f"/v1/iot-service/api/user/device/version?dev_id={dev_id}").get("devices") or []
        return devices[0] if devices else {}

    # Print history

    def tasks(self, limit: int | None = None) -> list[dict]:
        """Print jobs of the account, newest first; all of them unless `limit` is given."""
        if limit:
            return self._call("GET", f"/v1/user-service/my/tasks?offset=0&limit={limit}").get("hits") or []
        return self._paged("/v1/user-service/my/tasks")

    # Slicer presets synced from Bambu Studio

    def presets(self) -> dict:
        """User presets by kind: {"filament": [...], "print": [...], "printer": [...]}."""
        j = self._call("GET", "/v1/iot-service/api/slicer/setting?version=02.09.02.65&public=false")
        return {kind: ((j.get(kind) or {}).get("private") or []) for kind in ("filament", "print", "printer")}

    def delete_preset(self, setting_id: str) -> dict:
        """Delete one synced preset from the cloud (local Bambu Studio files stay)."""
        return self._call("DELETE", f"/v1/iot-service/api/slicer/setting/{setting_id}")


# --- colour catalogue and records ----------------------------------------------

def color_catalog(path: str | None = None) -> dict:
    """Bambu's colour catalogue, keyed by colour code (e.g. "10100" = PLA Basic Jade White).

    Sources in order: `path` / BAMBU_COLOR_CODES, the copy Bambu Studio keeps in its
    config directory, a cached download (refreshed weekly), the file in the Bambu
    Studio repository on GitHub.
    """
    explicit = path or os.environ.get("BAMBU_COLOR_CODES") or load_env().get("BAMBU_COLOR_CODES")
    if explicit:
        p = Path(os.path.expanduser(explicit))
        if not p.exists():
            raise ApiError(f"colour catalogue not found: {p}")
        return _parse_catalog(p.read_text())
    local = Path(os.path.expanduser(COLOR_CODES_LOCAL))
    if local.exists():
        return _parse_catalog(local.read_text())
    cached = CACHE_DIR / "filaments_color_codes.json"
    if cached.exists() and time.time() - cached.stat().st_mtime < 7 * 86400:
        return _parse_catalog(cached.read_text())
    try:
        req = urllib.request.Request(COLOR_CODES_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode()
        _parse_catalog(text)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cached.write_text(text)
        return _parse_catalog(text)
    except (urllib.error.URLError, ValueError, KeyError) as e:
        if cached.exists():
            return _parse_catalog(cached.read_text())
        raise ApiError(f"colour catalogue unavailable ({e}); set BAMBU_COLOR_CODES") from e


def color_catalog_source() -> str:
    """Where `color_catalog()` would read from, for `bambu doctor`."""
    if os.environ.get("BAMBU_COLOR_CODES") or load_env().get("BAMBU_COLOR_CODES"):
        return "BAMBU_COLOR_CODES"
    if Path(os.path.expanduser(COLOR_CODES_LOCAL)).exists():
        return COLOR_CODES_LOCAL
    return f"download ({COLOR_CODES_URL}), cached in {CACHE_DIR}"


def _parse_catalog(text: str) -> dict:
    return {c["fila_color_code"]: c for c in json.loads(text)["data"]}


def normalize_color(hexc: str) -> str:
    """Upper-case `#RRGGBB`; the alpha byte is kept only when the colour is not opaque."""
    hexc = (hexc or "").upper()
    if hexc and not hexc.startswith("#"):
        hexc = "#" + hexc
    return hexc[:7] if len(hexc) == 9 and hexc.endswith("FF") else hexc


def spool_body(color: dict, setting: dict, weight: int = 1000, note: str = "") -> dict:
    """Request body for a manually added spool.

    `color` is a colour catalogue entry, `setting` the matching entry from
    `Client.filament_config()`. Additional colours of gradient spools are not
    accepted on create; set them afterwards with `Client.update(..., colors=[...])`.
    """
    hexc = normalize_color(color["fila_color"][0])
    return {
        "createType": "manual",
        "filamentVendor": setting["filamentVendor"],
        "filamentType": setting["filamentType"],
        "filamentName": setting["filamentName"],
        "filamentId": setting["filamentId"],
        "isSupport": setting["isSupport"],
        "color": hexc,
        "colorType": 2,  # 0 gradient, 1 multi-colour, 2 solid
        "colors": [hexc],
        "netWeight": weight,
        "totalNetWeight": weight,
        "note": note,
    }


def slot_label(spool: dict) -> str:
    """Human label of the AMS slot a spool sits in, e.g. "A1"; "" when not in a printer."""
    if not spool.get("inPrinter"):
        return ""
    ams, slot = spool.get("amsId"), spool.get("slotId")
    if ams in (254, 255) or slot in (None, ""):
        return "ext"
    try:
        ams, slot = int(ams or 0), int(slot)
    except ValueError:
        return "?"
    return f"{chr(65 + ams)}{slot + 1}" if ams < 16 else f"HT{ams - 127}" if ams >= 128 else f"{ams}/{slot + 1}"


def find_twins(spools: list[dict]) -> list[tuple[dict, dict]]:
    """Pairs (rfid_spool, manual_spool) where a manual entry was a placeholder for a spool
    that later registered itself through its RFID tag.

    A manual spool counts as twin when it has the same filamentId and colour, is still
    full, and was created *before* the RFID spool. Each manual spool is used once;
    spools without note are preferred, then the oldest.
    """
    manual = [s for s in spools if not _has_rfid(s) and s["netWeight"] >= s["totalNetWeight"]]
    used, pairs = set(), []
    for r in sorted((s for s in spools if _has_rfid(s)), key=lambda s: s["createdAt"]):
        candidates = [m for m in manual if m["id"] not in used
                      and m["filamentId"] == r["filamentId"]
                      and normalize_color(m["color"]) == normalize_color(r["color"])
                      and m["createdAt"] < r["createdAt"]]
        if candidates:
            m = sorted(candidates, key=lambda m: (bool(m.get("note")), m["id"]))[0]
            used.add(m["id"])
            pairs.append((r, m))
    return pairs


def _has_rfid(spool: dict) -> bool:
    # AMS 3H/3P register RFID spools as createType "manual", so look at the RFID itself.
    rfid = spool.get("RFID") or ""
    return bool(rfid.strip("0"))


def _abort_factor(task: dict) -> float:
    """1.0 for finished jobs; elapsed / planned time for aborted ones (status 3)."""
    if task.get("status") == 3 and task.get("costTime"):
        try:
            return min(1.0, max(0.0, (_ts(task["endTime"]) - _ts(task["startTime"])) / task["costTime"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass
    return 1.0


def task_usage(task: dict):
    """Yield (filamentId, colour, grams) for each filament a print job used.

    The API reports the sliced weight. For aborted jobs (status 3) the weight is
    scaled by elapsed time / planned time, so those numbers are estimates.
    """
    factor = _abort_factor(task)
    for m in task.get("amsDetailMapping") or []:
        yield m.get("filamentId", ""), normalize_color((m.get("sourceColor") or "")[:6]), (m.get("weight") or 0) * factor


def tray_label(tray) -> str:
    """AMS tray index as used in print jobs (0-15, 255 = external holder) to "A1".."D4" / "ext"."""
    tray = int(tray)
    return "ext" if tray >= 254 else f"{chr(65 + tray // 4)}{tray % 4 + 1}" if tray < 16 else str(tray)


def spool_tray(spool: dict) -> int | None:
    """Tray index of the slot a spool is assigned to, in the numbering of print jobs."""
    if not spool.get("inPrinter") or spool.get("slotId") in (None, ""):
        return None
    ams = int(spool.get("amsId") or 0)
    # AMS HT units (ids >= 128) map to their own id; unverified, no such unit at hand.
    return 255 if ams >= 254 else ams * 4 + int(spool["slotId"]) if ams < 16 else ams


def plan_usage(tasks: list[dict], spools: list[dict], done: set, since: float):
    """Decide which spool each finished print job consumed filament from.

    Returns (rows, weights): one row per job and tray with keys job, tray, grams,
    spool (or None) and reason; `weights` maps spool id to its new remaining weight.

    - Jobs before `since`, still running, or already in `done` are skipped.
    - A spool with RFID in the used tray is tracked by the printer itself: no booking.
    - A manual spool assigned to that tray takes the filament.
    - Otherwise a manual spool with the tray colour (and the same filamentId when the
      job names a Bambu one): an opened spool if
      exactly one matches, else the oldest full one if all candidates are the same
      product. Anything else is reported as ambiguous and not booked.

    Slot assignments are only known as they are now, so a spool swapped since the
    job ran can be matched wrongly; review the plan before applying it.
    """
    weights = {s["id"]: s["netWeight"] for s in spools}
    rows = []
    jobs = [t for t in tasks if t.get("status") in (2, 3) and str(t["id"]) not in done
            and t.get("startTime") and _ts(t["startTime"]) >= since]
    for t in sorted(jobs, key=lambda t: t["startTime"]):
        factor = _abort_factor(t)
        for m in t.get("amsDetailMapping") or []:
            tray, fid = m.get("ams"), m.get("filamentId") or ""
            color = normalize_color((m.get("targetColor") or m.get("sourceColor") or "")[:8])
            row = {"job": t, "tray": tray, "grams": (m.get("weight") or 0) * factor, "spool": None, "reason": ""}
            rows.append(row)
            if not row["grams"]:
                row["reason"] = "no filament used"
                continue
            in_tray = [s for s in spools if spool_tray(s) == tray and s.get("devId") == t.get("deviceId")]
            if in_tray and _has_rfid(in_tray[0]):
                row["reason"] = "RFID spool, tracked by the printer"
                continue
            if in_tray:
                spool = in_tray[0]
            else:
                cands = [s for s in spools if not _has_rfid(s) and weights[s["id"]] > 0
                         and _same_color(s["color"], color)
                         and (not fid.startswith("GF") or s["filamentId"] == fid)]
                opened = [s for s in cands if weights[s["id"]] < s["totalNetWeight"]]
                if len(opened) == 1:
                    spool = opened[0]
                elif not opened and cands and len({s["filamentId"] for s in cands}) == 1:
                    spool = min(cands, key=lambda s: s["id"])
                else:
                    row["reason"] = (f"ambiguous: {len(opened) or len(cands)} matching spools" if cands
                                     else f"no manual spool with colour {color}")
                    continue
            row["spool"] = spool
            weights[spool["id"]] = max(0, weights[spool["id"]] - row["grams"])
    changed = {s["id"]: round(weights[s["id"]]) for s in spools if round(weights[s["id"]]) != s["netWeight"]}
    return rows, changed


def _same_color(a: str, b: str) -> bool:
    return normalize_color(a) == normalize_color(b)


def _ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def task_progress(task: dict, now: float | None = None) -> tuple[float, float]:
    """(fraction done, seconds left) of a running job, estimated from start time and
    the sliced print time; the cloud API does not report live progress."""
    now = now or time.time()
    planned = task.get("costTime") or 0
    if not planned or not task.get("startTime"):
        return 0.0, 0.0
    elapsed = now - _ts(task["startTime"])
    return min(1.0, max(0.0, elapsed / planned)), max(0.0, planned - elapsed)


def download(url: str, target: Path) -> None:
    """Fetch a URL (e.g. a job cover image) to a file."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        target.write_bytes(resp.read())
