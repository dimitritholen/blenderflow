#!/usr/bin/env python3
"""blenderflow OpenRouter client. Standard library only.

Run it with Blender's own Python, as a separate process (never inside the
running Blender, so Blender does not freeze while you log in):

    "<blender python>" bf_openrouter.py <command> [options]

The orchestrator gets "<blender python>" from ``sys.executable`` inside Blender.
Every command prints one JSON object on stdout. The API key is never printed:
agents only ever see file paths and model names.

Commands
  status                      config, login state, budget default
  set <key> <value>           use_openrouter true|false, max_images_per_run N
  login --prepare             make a PKCE challenge, print the URL to show the user
  login --wait [--timeout S]  open the browser, wait for the callback, store the key
  logout                      delete the stored key
  models --task T             rank image models for a task (capabilities, then preference list)
  generate --run-dir D --task T --plan P --out PATH [--ref IMG] [--extra TEXT] [--seed N]
  generate --run-dir D --task redraw_*|detail_closeup --subject S --ref IMG --out PATH
           [--ref-kind photo|design] [--original-design] [--aspect A] [--detail D] [--extra TEXT]
  usage --run-dir D           images generated in this run and the remaining budget

Tasks: reference_front (text to image), reference_side (needs a reference image
input, so the side view matches the front), redraw_side / redraw_front / redraw_top
(turn images given with --ref into clean orthographic views; no plan needed),
detail_closeup (a close-up of one detail, default the face, for the critic and the
modeler; never imported as a silhouette), concept_shot (a perspective concept image
from the plan camera, for scenes and for the look of a final shot).

The redraw tasks and detail_closeup take --ref-kind: "photo" (default; real photos
of a real animal or object, redrawn in a neutral pose) or "design" (the first --ref
is the user's own image of the subject, from any angle such as a 3/4 render: the
result keeps that exact design, gesture, proportions, colours and style, and only
the viewpoint changes). Further --ref images are earlier accepted views of the same
subject, kept consistent. --original-design (with design references showing a
copyrighted or trademarked character) asks for an original character instead: the
reference's style, proportions and gesture, and only the subject's generic traits.

Files
  config dir: Windows %APPDATA%/blenderflow, macOS ~/Library/Application Support/blenderflow,
              Linux $XDG_CONFIG_HOME/blenderflow (default ~/.config/blenderflow)
  config.json       choices and model preference lists (edit freely)
  credentials.json  the key (owner-only permissions where the OS supports it)
  <run dir>/openrouter_usage.json   per-run image count and cost

OPENROUTER_API_KEY in the environment overrides the stored key.
"""

import argparse
import base64
import hashlib
import http.server
import json
import math
import os
import secrets
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

API = os.environ.get("BLENDERFLOW_OPENROUTER_BASE", "https://openrouter.ai")  # override for tests only
APP_URL = "https://github.com/dimitritholen/blenderflow"
APP_TITLE = "blenderflow"
UA = "blenderflow-openrouter/0.2"

DEFAULT_CONFIG = {
    "use_openrouter": None,
    "max_images_per_run": 10,
    "model_preferences": {
        "reference_front": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "google/gemini-3.1-flash-image",
            "black-forest-labs/flux-3-image",
            "bytedance-seed/seedream-5-0-pro",
        ],
        "reference_side": [
            "google/gemini-3-pro-image",
            "bytedance-seed/seedream-5-0-pro",
            "openai/gpt-image-2",
            "black-forest-labs/flux-3-image",
            "google/gemini-3.1-flash-image",
        ],
        "redraw_side": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "bytedance-seed/seedream-5-0-pro",
            "black-forest-labs/flux-3-image",
        ],
        "redraw_front": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "bytedance-seed/seedream-5-0-pro",
            "black-forest-labs/flux-3-image",
        ],
        "redraw_top": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "bytedance-seed/seedream-5-0-pro",
            "black-forest-labs/flux-3-image",
        ],
        "detail_closeup": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "bytedance-seed/seedream-5-0-pro",
            "black-forest-labs/flux-3-image",
        ],
        "concept_shot": [
            "google/gemini-3-pro-image",
            "openai/gpt-image-2",
            "black-forest-labs/flux-3-image",
            "bytedance-seed/seedream-5-0-pro",
        ],
    },
}

TASKS = {
    "reference_front": {"needs_reference_input": False},
    "reference_side": {"needs_reference_input": True},
    "concept_shot": {"needs_reference_input": False},
    "redraw_side": {"needs_reference_input": True},
    "redraw_front": {"needs_reference_input": True},
    "redraw_top": {"needs_reference_input": True},
    "detail_closeup": {"needs_reference_input": True},
}
REDRAWS = ("redraw_side", "redraw_front", "redraw_top", "detail_closeup")  # --subject, no plan
DEFAULT_ASPECT = {"redraw_side": 1.4, "redraw_front": 0.6, "redraw_top": 1.0, "detail_closeup": 1.0}


# --------------------------------------------------------------------------
# output and files
# --------------------------------------------------------------------------

def out(obj, code=0):
    sys.stdout.write(json.dumps(obj, indent=2) + "\n")
    sys.stdout.flush()
    sys.exit(code)


def fail(msg, code=1, **extra):
    out({"ok": False, "error": msg, **extra}, code)


def config_dir():
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    d = os.path.join(base, "blenderflow")
    os.makedirs(d, exist_ok=True)
    return d


def _p(path):
    return path.replace("\\", "/")


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write_private(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_config():
    path = os.path.join(config_dir(), "config.json")
    cfg = _read_json(path, None)
    if cfg is None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        _write_private(path, cfg)
    for k, v in DEFAULT_CONFIG.items():
        cfg.setdefault(k, json.loads(json.dumps(v)))
    for t, lst in DEFAULT_CONFIG["model_preferences"].items():
        cfg["model_preferences"].setdefault(t, list(lst))
    return cfg


def save_config(cfg):
    _write_private(os.path.join(config_dir(), "config.json"), cfg)


def _cred_path():
    return os.path.join(config_dir(), "credentials.json")


def get_key():
    env = os.environ.get("OPENROUTER_API_KEY")
    if env:
        return env, "env"
    cred = _read_json(_cred_path(), {})
    return cred.get("key"), ("stored" if cred.get("key") else None)


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _ssl_context():
    try:
        import certifi  # Blender bundles certifi with requests
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def api(method, path, body=None, key=None, timeout=60):
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("HTTP-Referer", APP_URL)
    req.add_header("X-Title", APP_TITLE)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    ctx = _ssl_context() if url.startswith("https") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode() or "{}")
        except ValueError:
            payload = {}
        return e.code, payload
    except (urllib.error.URLError, socket.timeout, TimeoutError) as e:
        return 0, {"error": {"message": str(e)}}


def _err_msg(payload):
    e = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(e, dict):
        return e.get("message") or json.dumps(e)
    return str(e or payload)[:300]


# --------------------------------------------------------------------------
# status / set
# --------------------------------------------------------------------------

def cmd_status(args):
    cfg = load_config()
    key, source = get_key()
    res = {"ok": True, "use_openrouter": cfg["use_openrouter"], "has_key": bool(key), "key_source": source,
           "max_images_per_run": cfg["max_images_per_run"], "config_dir": _p(config_dir()),
           "first_run": cfg["use_openrouter"] is None}
    if args.check and key:
        code, payload = api("GET", "/api/v1/key", key=key, timeout=20)
        if code == 404:
            code, payload = api("GET", "/api/v1/auth/key", key=key, timeout=20)
        res["key_valid"] = code == 200
        if code == 200:
            d = payload.get("data", {})
            res["key_info"] = {k: d.get(k) for k in ("label", "limit", "limit_remaining", "usage", "is_free_tier")
                               if k in d}
        else:
            res["key_error"] = f"HTTP {code}: {_err_msg(payload)}"
    out(res)


def cmd_set(args):
    cfg = load_config()
    if args.name == "use_openrouter":
        v = args.value.lower()
        if v not in ("true", "false"):
            fail("use_openrouter takes true or false")
        cfg["use_openrouter"] = v == "true"
    elif args.name == "max_images_per_run":
        try:
            n = int(args.value)
        except ValueError:
            fail("max_images_per_run takes a whole number")
        if n < 0:
            fail("max_images_per_run must be 0 or more")
        cfg["max_images_per_run"] = n
    else:
        fail("settable: use_openrouter, max_images_per_run (edit config.json for model_preferences)")
    save_config(cfg)
    out({"ok": True, args.name: cfg[args.name]})


# --------------------------------------------------------------------------
# login (OAuth PKCE)
# --------------------------------------------------------------------------

def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def pkce_pair():
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _login_state_path():
    return os.path.join(config_dir(), "login_state.json")


def auth_url(port, challenge):
    cb = f"http://127.0.0.1:{port}/callback"
    q = urllib.parse.urlencode({"callback_url": cb, "code_challenge": challenge, "code_challenge_method": "S256"})
    return f"{API}/auth?{q}"


def cmd_login(args):
    if args.prepare:
        verifier, challenge = pkce_pair()
        port = _free_port()
        _write_private(_login_state_path(), {"verifier": verifier, "port": port, "created": time.time()})
        out({"ok": True, "url": auth_url(port, challenge), "port": port,
             "next": "show the url to the user, then run: login --wait"})

    st = _read_json(_login_state_path(), None)
    if not st or time.time() - st.get("created", 0) > 1800:
        fail("no fresh login state: run login --prepare first")
    verifier, port = st["verifier"], st["port"]
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    result = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(u.query)
            result["code"] = (q.get("code") or [None])[0]
            result["error"] = (q.get("error") or [None])[0]
            ok = bool(result["code"])
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("blenderflow is connected to OpenRouter. You can close this tab."
                   if ok else "OpenRouter login did not complete. You can close this tab and try again.")
            self.wfile.write(f"<html><body style='font-family:sans-serif'><p>{msg}</p></body></html>".encode())
            done.set()

        def log_message(self, *a):
            pass

    try:
        srv = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        fail(f"could not listen on 127.0.0.1:{port} ({e}): run login --prepare again")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = auth_url(port, challenge)
    opened = False
    if not args.no_browser:
        try:
            opened = webbrowser.open(url)
        except Exception:
            opened = False
    finished = done.wait(args.timeout)
    srv.shutdown()
    try:
        os.remove(_login_state_path())
    except OSError:
        pass
    if not finished:
        fail("timed out waiting for the OpenRouter login", browser_opened=opened)
    if not result.get("code"):
        fail(f"login was not completed: {result.get('error') or 'no code in the callback'}")
    code, payload = api("POST", "/api/v1/auth/keys",
                         {"code": result["code"], "code_verifier": verifier, "code_challenge_method": "S256"})
    if code != 200 or not payload.get("key"):
        fail(f"key exchange failed: HTTP {code}: {_err_msg(payload)}")
    _write_private(_cred_path(), {"key": payload["key"], "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                  "source": "oauth_pkce", "user_id": payload.get("user_id")})
    cfg = load_config()
    cfg["use_openrouter"] = True
    save_config(cfg)
    out({"ok": True, "logged_in": True, "browser_opened": opened, "use_openrouter": True})


def cmd_logout(args):
    try:
        os.remove(_cred_path())
        removed = True
    except OSError:
        removed = False
    out({"ok": True, "removed": removed,
         "note": "the key still exists in your OpenRouter account; revoke it at openrouter.ai/settings/keys"})


# --------------------------------------------------------------------------
# model ranking
# --------------------------------------------------------------------------

def fetch_models():
    code, payload = api("GET", "/api/v1/images/models", timeout=30)
    if code != 200:
        fail(f"could not list image models: HTTP {code}: {_err_msg(payload)}")
    return payload.get("data", [])


def capable(model, task):
    """Can this model do the task? Returns (ok, reason)."""
    sp = model.get("supported_parameters") or {}
    arch = model.get("architecture") or {}
    if "image" not in (arch.get("output_modalities") or []):
        return False, "no image output"
    of = sp.get("output_format")
    if of and of.get("type") == "enum" and set(of.get("values", [])) <= {"svg"}:
        return False, "vector output only"
    refs = sp.get("input_references")
    if refs and refs.get("type") == "range":
        ref_min, ref_max = refs.get("min", 0), refs.get("max", 0)
    else:  # not described: trust the input modalities
        ref_min, ref_max = 0, (1 if "image" in (arch.get("input_modalities") or []) else 0)
    if TASKS[task]["needs_reference_input"]:
        if ref_max < 1:
            return False, "no reference image input"
    elif ref_min > 0:
        return False, "requires a reference image"
    return True, ""


def endpoint_cost(model_id):
    code, payload = api("GET", f"/api/v1/images/models/{model_id}/endpoints", timeout=30)
    if code != 200:
        return None
    best = None
    for ep in payload.get("endpoints", []):
        for line in ep.get("pricing", []):
            if line.get("billable") != "output_image":
                continue
            c = line.get("cost_usd")
            if c is None:
                continue
            if line.get("unit") not in ("image", "megapixel"):  # a ~1 MP reference costs about one megapixel
                continue
            if line.get("variant") not in (None, "1k", "1K"):
                continue
            best = c if best is None else min(best, c)
    return best


def rank(task, models, cfg, with_costs=False, fallback_limit=12):
    prefs = cfg["model_preferences"].get(task, [])
    by_id = {m["id"]: m for m in models}
    preferred, skipped = [], []
    for mid in prefs:
        m = by_id.get(mid)
        if m is None:
            skipped.append({"id": mid, "reason": "not listed by OpenRouter"})
            continue
        ok, why = capable(m, task)
        if ok:
            preferred.append(m)
        else:
            skipped.append({"id": mid, "reason": why})
    ranked = [{"id": m["id"], "via": "preference"} for m in preferred]
    if not preferred or with_costs:
        rest = [m for m in models if m["id"] not in prefs and capable(m, task)[0]]
        rest.sort(key=lambda m: -(m.get("created") or 0))
        rest = rest[:fallback_limit]
        costed = [(endpoint_cost(m["id"]), m) for m in rest]
        costed.sort(key=lambda cm: (cm[0] is None, cm[0] if cm[0] is not None else 0))
        ranked += [{"id": m["id"], "via": "fallback_cheapest", "cost_usd": c} for c, m in costed]
    if with_costs:
        for r in ranked:
            if r["via"] == "preference":
                r["cost_usd"] = endpoint_cost(r["id"])
    return ranked, skipped


def cmd_models(args):
    cfg = load_config()
    ranked, skipped = rank(args.task, fetch_models(), cfg, with_costs=args.costs)
    if not ranked:
        fail(f"no image model on OpenRouter can do {args.task}", skipped=skipped)
    out({"ok": True, "task": args.task, "chosen": ranked[0]["id"], "ranking": ranked[:10], "skipped": skipped})


# --------------------------------------------------------------------------
# prompts
# --------------------------------------------------------------------------

def _ratio_value(r):
    a, b = r.split(":")
    return float(a) / float(b)


def pick_aspect(model, subject_aspect, margin=1.15):
    """Closest supported aspect ratio for a subject of width/height subject_aspect, with margin."""
    sp = (model.get("supported_parameters") or {}).get("aspect_ratio")
    if not sp or sp.get("type") != "enum":
        return None
    target = max(0.25, min(4.0, subject_aspect * margin))
    best, bd = None, None
    for r in sp.get("values", []):
        if r == "auto" or ":" not in r:
            continue
        try:
            d = abs(math.log(_ratio_value(r)) - math.log(target))
        except (ValueError, ZeroDivisionError):
            continue
        if bd is None or d < bd:
            best, bd = r, d
    return best


def build_redraw_prompt(task, subject, aspect, extra=None, ref_kind="photo", detail=None, original=False):
    common = ("Pure white background, flat even shadowless lighting, no cast shadow, no ground, orthographic "
              "projection with no perspective, the whole body visible with a wide empty margin, one single view, "
              "no text, no labels, no watermark.")
    if ref_kind == "design" or original or task in ("redraw_top", "detail_closeup"):
        return _build_design_prompt(task, subject, aspect, extra, "design" if original else ref_kind, detail,
                                    common, original)
    if task == "redraw_side":
        p = (f"Redraw the {subject} from the reference photo(s) as an exact orthographic SIDE view (true profile), "
             "facing the RIGHT edge of the image. Keep the real anatomy and proportions of the photographed animal "
             "or object exactly: limb lengths, body depth, neck angle, head shape. Neutral standing pose, all legs "
             "visible and straight under the body, nothing overlapping that hides the shape.")
    else:
        p = (f"Redraw the {subject} from the reference images as an exact orthographic FRONT view, looking straight "
             "at its front, symmetrical neutral standing pose. The first reference is a clean side view of the same "
             "subject: keep its proportions exactly; use the other references for the anatomy.")
    if aspect:
        p += f" Its length or width to height is about {aspect:.2f}."
    p += " " + common
    if extra:
        p += f" {extra}"
    return p


def _build_design_prompt(task, subject, aspect, extra, ref_kind, detail, common, original=False):
    """Redraw the subject of the first reference in another view. ref_kind "design": the first
    reference is the user's own image (any angle), whose exact design, gesture and proportions the
    result keeps; "photo": real photos (only reached for redraw_top and detail_closeup).
    original: the reference shows a copyrighted or trademarked character, so the result is an
    original character that keeps only the style, proportions and generic traits."""
    if original:
        src = (f"The first reference image is the user's picture of a {subject}. Draw an ORIGINAL character, "
               "not the one in the picture: keep its art style, its proportions, the gesture and curves of its "
               f"body and its colour scheme, and only the generic traits of a {subject}. Do not reproduce the "
               "distinctive markings, logo, costume or any other feature that identifies that specific "
               "character. Any further reference images are views of this original design already drawn: "
               "stay consistent with them.")
    elif ref_kind == "design":
        src = (f"The first reference image is the user's own picture of this {subject}, seen from any angle. "
               "Draw the very same subject: the same design, the same proportions and relative size of every "
               "part, the same gesture and curves of the body, the same colours, materials and style. Change only "
               "the viewpoint; do not straighten, simplify or genericise it. Any further reference images are "
               "views of the same subject already drawn: stay consistent with them.")
    else:
        src = (f"The reference photos show a real {subject}: keep its real anatomy and proportions exactly. "
               "Any further reference images are views of the same subject already drawn: stay consistent "
               "with them.")
    if task == "detail_closeup":
        what = detail or "face"
        p = (f"{src} Draw a close-up of its {what}, seen straight from the front, filling most of the image, "
             f"with every shape, marking and expression of the {what} exactly as in the first reference. "
             "Pure white background, flat even shadowless lighting, one single view, no text, no labels, "
             "no watermark.")
        if extra:
            p += f" {extra}"
        return p
    view = {"redraw_side": "an exact orthographic SIDE view (true profile), facing the RIGHT edge of the image",
            "redraw_front": "an exact orthographic FRONT view, looking straight at its front",
            "redraw_top": "an exact orthographic TOP view, looking straight down from above, its front towards "
                          "the BOTTOM edge of the image"}[task]
    p = f"{src} Draw it as {view}."
    if ref_kind == "design":
        p += (" Keep the pose of the first reference as it would look from this direction: the curve of the "
              "body, the tilt of the head and the angle of every part.")
    if aspect:
        ratio = "length to width" if task == "redraw_top" else "length or width to height"
        p += f" Its {ratio} is about {aspect:.2f}."
    p += " " + common
    if extra:
        p += f" {extra}"
    return p


def build_prompt(task, plan, extra=None):
    d = plan["dimensions_m"]
    subject = " ".join(x for x in (plan.get("style", ""), plan.get("subject", "object")) if x)
    traits = ", ".join(plan.get("identity_traits", {}).keys())
    look = plan.get("reference_notes", "")
    common = (
        "Full subject visible with a wide empty margin on every side, nothing cropped. Plain pure white background. "
        "Flat, even, shadowless studio lighting. No cast shadow, no floor, no horizon line. Orthographic projection, "
        "no perspective distortion, camera exactly level with the subject's centre. One single view only: not a "
        "turnaround sheet, no extra views, no text, no labels, no measurement lines, no watermark."
    )
    if task == "concept_shot":
        cam = plan.get("camera", {})
        hero = next((e["name"] for e in plan.get("elements", []) if e.get("hero")), subject)
        others = [e["name"] for e in plan.get("elements", []) if not e.get("hero")]
        lens = cam.get("lens_mm", 35)
        loc, at = cam.get("location"), cam.get("look_at")
        height = f" The camera stands about {loc[2] - at[2]:.0f} m above the point it looks at." if loc and at else ""
        p = (f"Cinematic concept art of {subject}. The main subject is the {hero}"
             + (f", with {', '.join(others)} around it" if others else "") + ". "
             f"Shot with a {lens} mm lens.{height} Mood and light: {plan.get('mood', look or 'as described')}. "
             "One single coherent image, no text, no frame, no watermark, no split panels.")
        if look and plan.get("mood"):
            p += f" Look: {look}."
        if extra:
            p += f" {extra}"
        return p
    if task == "reference_front":
        w, h = d["width"] * 100, d["height"] * 100
        p = (f"Orthographic FRONT view of a {subject}, looking straight at its front. Symmetrical, neutral "
             f"pose. Proportions: about {w:.0f} cm wide and {h:.0f} cm tall (width to height {d['width'] / d['height']:.2f}). "
             f"These features must be clearly readable: {traits}. {common}")
    else:
        dd, h = d["depth"] * 100, d["height"] * 100
        p = (f"Orthographic SIDE view (exact profile) of the very same {subject} shown in the reference image: same "
             f"design, same proportions, same colours, same style. The subject faces to the RIGHT edge of the image. "
             f"Proportions: about {dd:.0f} cm long front to back and {h:.0f} cm tall (length to height "
             f"{d['depth'] / d['height']:.2f}). These features must be clearly readable in profile: {traits}. {common}")
    if look:
        p += f" Look: {look}."
    if extra:
        p += f" {extra}"
    return p



# --------------------------------------------------------------------------
# generate (budgeted)
# --------------------------------------------------------------------------

def _usage_path(run_dir):
    return os.path.join(run_dir, "openrouter_usage.json")


def _usage(run_dir):
    return _read_json(_usage_path(run_dir), {"images": 0, "cost_usd": 0.0, "calls": []})


def cmd_usage(args):
    cfg = load_config()
    u = _usage(args.run_dir)
    out({"ok": True, "images": u["images"], "cost_usd": round(u["cost_usd"], 4),
         "max_images_per_run": cfg["max_images_per_run"],
         "remaining": max(0, cfg["max_images_per_run"] - u["images"]), "calls": u["calls"]})


def _data_url(path):
    ext = os.path.splitext(path)[1].lower()
    mt = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
    with open(path, "rb") as fh:
        return f"data:{mt};base64,{base64.b64encode(fh.read()).decode()}"


def cmd_generate(args):
    cfg = load_config()
    if cfg["use_openrouter"] is not True:
        fail("OpenRouter is not enabled (set use_openrouter true)", code=4)
    key, _ = get_key()
    if not key:
        fail("not logged in: run login --prepare and login --wait", code=5)
    os.makedirs(args.run_dir, exist_ok=True)
    u = _usage(args.run_dir)
    limit = cfg["max_images_per_run"]
    if u["images"] + 1 > limit:
        fail("image budget for this run is used up", code=3, images=u["images"], max_images_per_run=limit)
    task = args.task
    if TASKS[task]["needs_reference_input"] and not args.ref:
        fail(f"{task} needs --ref <front image>")

    redraw = task in REDRAWS
    plan = None
    if redraw:
        if not args.subject:
            fail(f"{task} needs --subject (e.g. 'adult white-tailed deer buck')")
    else:
        plan = _read_json(args.plan, None) if args.plan else None
        if not plan or "dimensions_m" not in plan:
            fail(f"cannot read a plan with dimensions_m from {args.plan}")
    if redraw:
        prompt = build_redraw_prompt(task, args.subject, args.aspect, args.extra, args.ref_kind, args.detail,
                                     args.original_design)
    else:
        prompt = build_prompt(task, plan, args.extra)

    models = fetch_models()
    ranked, skipped = rank(task, models, cfg)
    if not ranked:
        fail(f"no image model on OpenRouter can do {task}", skipped=skipped)
    chosen = next(x for x in models if x["id"] == ranked[0]["id"])

    if redraw:
        ar = pick_aspect(chosen, args.aspect or DEFAULT_ASPECT[task],
                         margin=1.0 if task == "detail_closeup" else 1.15)
    elif task == "concept_shot":
        rx, ry = plan.get("camera", {}).get("resolution", [1920, 1080])
        ar = pick_aspect(chosen, rx / ry, margin=1.0)
    else:
        d = plan["dimensions_m"]
        if plan.get("kind") == "scene":
            fail("orthographic reference views are for single objects; use --task concept_shot for a scene")
        subj_aspect = (d["width"] if task == "reference_front" else d["depth"]) / d["height"]
        ar = pick_aspect(chosen, subj_aspect)
    body = {"model": chosen["id"], "prompt": prompt, "n": 1}
    if ar:
        body["aspect_ratio"] = ar
    sp = chosen.get("supported_parameters") or {}
    if args.seed is not None and "seed" in sp:
        body["seed"] = args.seed
    if "background" in sp:
        vals = sp["background"].get("values", [])
        if "opaque" in vals:
            body["background"] = "opaque"
    if args.ref:
        body["input_references"] = [{"type": "image_url", "image_url": {"url": _data_url(r)}} for r in args.ref]

    t0 = time.time()
    code, payload = 0, {}
    for attempt in range(2):
        code, payload = api("POST", "/api/v1/images", body, key=key, timeout=args.timeout)
        if code == 200 or code not in (0, 429, 500, 502, 503, 504):
            break
        time.sleep(6)
    if code != 200:
        # failed generations are not billed, so the budget is untouched
        fail(f"generation failed: HTTP {code}: {_err_msg(payload)}", model=chosen["id"])
    items = payload.get("data") or []
    if not items or not items[0].get("b64_json"):
        fail("generation returned no image", model=chosen["id"])
    mt = items[0].get("media_type") or "image/png"
    if "svg" in mt:
        fail("model returned a vector image; choose a raster model", model=chosen["id"])
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(mt, ".png")
    path = os.path.splitext(args.out)[0] + ext
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(base64.b64decode(items[0]["b64_json"]))
    cost = (payload.get("usage") or {}).get("cost") or 0.0
    u = _usage(args.run_dir)
    u["images"] += 1
    u["cost_usd"] += float(cost)
    u["calls"].append({"task": task, "model": chosen["id"], "path": _p(path), "cost_usd": cost,
                       "aspect_ratio": ar, "seconds": round(time.time() - t0, 1),
                       "time": time.strftime("%H:%M:%S")})
    _write_private(_usage_path(args.run_dir), u)
    prompt_path = os.path.splitext(path)[0] + ".prompt.txt"
    with open(prompt_path, "w", encoding="utf-8") as fh:
        fh.write(prompt)
    out({"ok": True, "path": _p(path), "model": chosen["id"], "aspect_ratio": ar, "cost_usd": cost,
         "images_used": u["images"], "images_left": max(0, limit - u["images"]), "prompt_file": _p(prompt_path)})


# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(prog="bf_openrouter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--check", action="store_true", help="also verify the key with OpenRouter")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("set")
    s.add_argument("name")
    s.add_argument("value")
    s.set_defaults(fn=cmd_set)
    s = sub.add_parser("login")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--prepare", action="store_true")
    g.add_argument("--wait", action="store_true")
    s.add_argument("--timeout", type=float, default=300)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_login)
    s = sub.add_parser("logout")
    s.set_defaults(fn=cmd_logout)
    s = sub.add_parser("models")
    s.add_argument("--task", choices=sorted(TASKS), required=True)
    s.add_argument("--costs", action="store_true", help="also look up prices (one request per model)")
    s.set_defaults(fn=cmd_models)
    s = sub.add_parser("generate")
    s.add_argument("--run-dir", required=True)
    s.add_argument("--task", choices=sorted(TASKS), required=True)
    s.add_argument("--plan", help="the run's plan.json (not used by redraw tasks)")
    s.add_argument("--subject", help="redraw tasks: what the photos show, e.g. 'adult red deer stag'")
    s.add_argument("--aspect", type=float,
                   help="redraw tasks: length (side) or width (front) over height; top: length over width")
    s.add_argument("--ref-kind", choices=("photo", "design"), default="photo",
                   help="redraw tasks: photo = real photos (neutral pose); design = the first --ref is the user's "
                        "own image to match (any angle): keep its design, gesture and proportions")
    s.add_argument("--detail", help="detail_closeup: the detail to show (default: face)")
    s.add_argument("--original-design", action="store_true",
                   help="redraw tasks: the reference shows a copyrighted or trademarked character; draw an "
                        "original one with only its style, proportions and the subject's generic traits")
    s.add_argument("--out", required=True, help="output path; the extension follows the returned format")
    s.add_argument("--ref", action="append", help="reference image (repeatable)")
    s.add_argument("--extra", help="extra prompt text, e.g. a correction after a failed consistency check")
    s.add_argument("--seed", type=int)
    s.add_argument("--timeout", type=float, default=240)
    s.set_defaults(fn=cmd_generate)
    s = sub.add_parser("usage")
    s.add_argument("--run-dir", required=True)
    s.set_defaults(fn=cmd_usage)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
