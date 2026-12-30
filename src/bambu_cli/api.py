"""Client for the Bambu Lab cloud API used by Bambu Studio and the Bambu Handy app.

Bambu Lab publishes no documentation for this API. The endpoints below were taken
from the open-bamboo-networking project (research/08.15-filament.md and
06.06-cloud-rest.md) and checked against Bambu Studio 02.09.02.65. They can change
with any Studio release.

Only the standard library is used.
"""
import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

API = "https://api.bambulab.com"
SPOOLS = API + "/v1/design-user-service/my/filament/v2"

# Cloudflare in front of the API rejects Python's default user agent (error 1010).
USER_AGENT = "BambuStudio/02.09.02.65"

DEFAULT_COLOR_CODES = "~/.config/BambuStudio/system/BBL/filament/filaments_color_codes.json"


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


# --- HTTP --------------------------------------------------------------------

def request(method: str, url: str, body=None, token: str | None = None):
    """Send one JSON request. Returns (status, parsed body, response headers).

    HTTP errors are returned, not raised, so callers can inspect the error body.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "X-BBL-Client-Name": "BambuStudio",
        "X-BBL-Client-Type": "slicer",
        "X-BBL-OS-Type": "linux",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else {}), resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw), e.headers
        except ValueError:
            return e.code, {"raw": raw[:300]}, e.headers


def login(account: str, password: str, ask_code) -> dict:
    """Log in with account and password and return the token response.

    Bambu usually answers a password login with `loginType: verifyCode` and mails a
    code; `ask_code("mail")` must return it. Accounts with an authenticator app get
    `loginType: tfa`; `ask_code("totp")` must return the current code. The TOTP path
    follows ha-bambulab's implementation and has not been tested here.

    Accounts created through Google/Apple sign-in have no password: leave it empty
    and enter the mailed code.
    """
    status, j, _ = request("POST", API + "/v1/user-service/user/login",
                           {"account": account, "password": password})
    if status == 200 and j.get("accessToken"):
        return j

    kind = j.get("loginType")
    if kind == "verifyCode":
        request("POST", API + "/v1/user-service/user/sendemail/code",
                {"email": account, "type": "codeLogin"})
        status, j, _ = request("POST", API + "/v1/user-service/user/login",
                               {"account": account, "code": ask_code("mail")})
    elif kind == "tfa":
        # The TFA step runs on the web sign-in endpoint and returns the token as a cookie.
        status, _, headers = request("POST", "https://bambulab.com/api/sign-in/tfa",
                                     {"tfaKey": j.get("tfaKey"), "tfaCode": ask_code("totp")})
        cookies = headers.get_all("Set-Cookie") or []
        token = next((c.split(";")[0].split("=", 1)[1] for c in cookies if c.startswith("token=")), None)
        j = {"accessToken": token} if token else {"error": "no token cookie"}
        status = 200 if token else status

    if status == 200 and j.get("accessToken"):
        return j
    safe = {k: v for k, v in j.items() if "token" not in k.lower()}
    raise ApiError(f"login failed: {status} {safe}")


class Client:
    """Authenticated access to the spool inventory, print history and filament catalogue."""

    def __init__(self, token: str | None = None):
        self.token = token or load_env().get("BAMBU_TOKEN")
        if not self.token:
            raise ApiError(f"no BAMBU_TOKEN in {env_file()} - run `bambu login`")

    def _call(self, method, url, body=None):
        status, j, _ = request(method, url, body, token=self.token)
        if status == 401:
            raise ApiError("token rejected (401) - run `bambu login`")
        if status != 200:
            raise ApiError(f"{method} {url} -> {status} {j}")
        return j

    def _paged(self, url, page=100):
        out, offset = [], 0
        sep = "&" if "?" in url else "?"
        while True:
            hits = self._call("GET", f"{url}{sep}offset={offset}&limit={page}").get("hits") or []
            out += hits
            if len(hits) < page:
                return out
            offset += page

    # Filament Manager (spool inventory)

    def spools(self) -> list[dict]:
        """All spools of the account."""
        return self._paged(SPOOLS)

    def spool(self, spool_id) -> dict | None:
        """One spool by id, or None."""
        hits = self._call("GET", f"{SPOOLS}?ids={spool_id}").get("hits") or []
        return hits[0] if hits else None

    def create(self, body: dict) -> dict:
        """Create a spool. The server answers `{}`; list again to learn the new id."""
        return self._call("POST", SPOOLS, body)

    def update(self, spool_id, filament_name: str, **fields) -> dict:
        """Change fields of a spool. The API requires `id` and `filamentName` on every update."""
        return self._call("PUT", SPOOLS, {"id": int(spool_id), "filamentName": filament_name, **fields})

    def delete(self, ids) -> dict:
        """Delete spools by id."""
        return self._call("DELETE", SPOOLS + "/batch", {"ids": [str(i) for i in ids]})

    def filament_config(self) -> dict:
        """Catalogue of filament products (vendor, type, name, filamentId) the inventory accepts."""
        return self._call("GET", API + "/v1/design-user-service/filament/config")

    # Print history

    def tasks(self) -> list[dict]:
        """All print jobs of the account, newest first."""
        return self._paged(API + "/v1/user-service/my/tasks")


# --- colour catalogue and spool records ------------------------------------------

def color_catalog(path: str | None = None) -> dict:
    """Bambu's colour catalogue, keyed by colour code (e.g. "10100" = PLA Basic Jade White).

    Bambu Studio downloads this file into its config directory. Set BAMBU_COLOR_CODES
    to use a copy elsewhere.
    """
    p = Path(os.path.expanduser(path or load_env().get("BAMBU_COLOR_CODES") or DEFAULT_COLOR_CODES))
    if not p.exists():
        raise ApiError(f"colour catalogue not found: {p} (install Bambu Studio or set BAMBU_COLOR_CODES)")
    return {c["fila_color_code"]: c for c in json.loads(p.read_text())["data"]}


def normalize_color(hexc: str) -> str:
    """Upper-case `#RRGGBB`; the alpha byte is kept only when the colour is not opaque."""
    hexc = (hexc or "").upper()
    return hexc[:7] if len(hexc) == 9 and hexc.endswith("FF") else hexc


def spool_body(color: dict, setting: dict, weight: int = 1000, note: str = "") -> dict:
    """Request body for a manually added spool.

    `color` is a colour catalogue entry, `setting` the matching entry from
    `Client.filament_config()`.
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
        "colorType": 2,  # 2 = solid colour
        "colors": [hexc],
        "netWeight": weight,
        "totalNetWeight": weight,
        "note": note,
    }


def task_usage(task: dict):
    """Yield (filamentId, colour, grams) for each filament a print job used.

    The API reports the sliced weight. For aborted jobs (status 3) the weight is
    scaled by elapsed time / planned time, so those numbers are estimates.
    """
    factor = 1.0
    if task.get("status") == 3 and task.get("costTime"):
        try:
            start = datetime.fromisoformat(task["startTime"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(task["endTime"].replace("Z", "+00:00"))
            factor = min(1.0, max(0.0, (end - start).total_seconds() / task["costTime"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            factor = 1.0
    for m in task.get("amsDetailMapping") or []:
        color = "#" + (m.get("sourceColor") or "")[:6].upper()
        yield m.get("filamentId", ""), color, (m.get("weight") or 0) * factor
