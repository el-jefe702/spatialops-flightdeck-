"""Unit tests for Telegram Mini App initData per-request authentication,
frontend X-Telegram-Init-Data header propagation, and n8n web_app launcher."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
NODE_BIN = shutil.which("node")

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend import app as flightdeck_app  # noqa: E402


def _sign_telegram_init_data(bot_token: str, fields: dict[str, str]) -> str:
    """Build a valid Telegram WebApp initData query string signed with HMAC-SHA256."""
    data_check_string = "\n".join(
        f"{k}={fields[k]}" for k in sorted(fields.keys()) if k != "hash"
    )
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    digest = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    params = dict(fields)
    params["hash"] = digest
    return urllib.parse.urlencode(params)


# ---------------------------------------------------------------------------
# 1. Backend verify_telegram_init_data & check_request_auth tests
# ---------------------------------------------------------------------------


def test_check_request_auth_accepts_valid_telegram_init_data_for_allowlisted_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot_token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    now = int(time.time())
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "1001, 424242, 9999")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    init_data = _sign_telegram_init_data(
        bot_token,
        {
            "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": 424242, "first_name": "Operator", "username": "spatialops_op"}),
            "auth_date": str(now),
        },
    )

    ok, code, err = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": init_data}, "/api/state"
    )
    assert (ok, code, err) == (True, 200, {})

    # Case-insensitive header lookup
    ok_ci, code_ci, err_ci = flightdeck_app.check_request_auth(
        {"x-telegram-init-data": init_data}, "/api/matters"
    )
    assert (ok_ci, code_ci, err_ci) == (True, 200, {})

    # Must also work when FLIGHTDECK_API_TOKEN is configured for automation callers
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "automation-secret-token")
    ok_coexist, code_coexist, err_coexist = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": init_data}, "/api/state"
    )
    assert (ok_coexist, code_coexist, err_coexist) == (True, 200, {})


def test_check_request_auth_rejects_tampered_hash_and_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot_token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    now = int(time.time())
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "424242")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    valid = _sign_telegram_init_data(
        bot_token,
        {
            "user": json.dumps({"id": 424242, "username": "op"}),
            "auth_date": str(now),
        },
    )

    # Tampered last hex character of hash
    tampered_hash = valid[:-1] + ("0" if valid[-1] != "0" else "1")
    ok, code, err = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": tampered_hash}, "/api/state"
    )
    assert ok is False
    assert code == 401
    assert err["error"] == "TELEGRAM_INIT_DATA_INVALID"

    # Tampered payload with original signature
    tampered_payload = valid.replace("424242", "999999")
    ok2, code2, err2 = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": tampered_payload}, "/api/state"
    )
    assert ok2 is False
    assert code2 == 401
    assert err2["error"] == "TELEGRAM_INIT_DATA_INVALID"

    # Missing hash parameter
    no_hash = urllib.parse.urlencode({"user": json.dumps({"id": 424242}), "auth_date": str(now)})
    ok3, code3, err3 = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": no_hash}, "/api/state"
    )
    assert (ok3, code3, err3["error"]) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")

    # Duplicate key smuggling
    dup = valid + "&auth_date=" + str(now)
    ok4, code4, err4 = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": dup}, "/api/state"
    )
    assert (ok4, code4, err4["error"]) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")


def test_check_request_auth_enforces_auth_date_replay_window_and_clock_skew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot_token = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    base_now = 1_700_000_000
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "424242")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "300")

    # Expired auth_date (older than 300s)
    expired = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 424242}), "auth_date": str(base_now - 301)},
    )
    ok_exp, code_exp, err_exp, _ = flightdeck_app.verify_telegram_init_data(expired, now=base_now)
    assert (ok_exp, code_exp, err_exp) == (False, 401, "TELEGRAM_INIT_DATA_EXPIRED")

    # Future auth_date beyond 60s skew
    future = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 424242}), "auth_date": str(base_now + 61)},
    )
    ok_fut, code_fut, err_fut, _ = flightdeck_app.verify_telegram_init_data(future, now=base_now)
    assert (ok_fut, code_fut, err_fut) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")

    # Future auth_date within 60s clock skew -> allowed
    slight_future = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 424242}), "auth_date": str(base_now + 30)},
    )
    ok_skew, code_skew, _, _ = flightdeck_app.verify_telegram_init_data(slight_future, now=base_now)
    assert (ok_skew, code_skew) == (True, 200)

    # Missing auth_date
    missing_date = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 424242})},
    )
    ok_miss, code_miss, err_miss, _ = flightdeck_app.verify_telegram_init_data(missing_date, now=base_now)
    assert (ok_miss, code_miss, err_miss) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")

    # Malformed auth_date
    bad_date = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 424242}), "auth_date": "not-a-timestamp"},
    )
    ok_bad, code_bad, err_bad, _ = flightdeck_app.verify_telegram_init_data(bad_date, now=base_now)
    assert (ok_bad, code_bad, err_bad) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")


def test_check_request_auth_rejects_non_allowlisted_user_and_unconfigured_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot_token = "123456:SECRET-BOT-TOKEN-DO-NOT-LEAK"
    now = int(time.time())
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "true")
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "111,222")
    monkeypatch.setenv("TELEGRAM_INIT_DATA_MAX_AGE_SECONDS", "3600")

    # Valid signature for user 333 (not in allowlist) -> 403
    unauth_user_data = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": 333, "username": "intruder"}), "auth_date": str(now)},
    )
    ok, code, err = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": unauth_user_data}, "/api/state"
    )
    assert (ok, code, err["error"]) == (False, 403, "TELEGRAM_USER_NOT_ALLOWED")
    assert bot_token not in json.dumps(err)
    assert unauth_user_data not in json.dumps(err)

    # Boolean user.id must be rejected (in Python isinstance(True, int) is True)
    bool_user_data = _sign_telegram_init_data(
        bot_token,
        {"user": json.dumps({"id": True}), "auth_date": str(now)},
    )
    ok_bool, code_bool, err_bool = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": bool_user_data}, "/api/state"
    )
    assert (ok_bool, code_bool, err_bool["error"]) == (False, 401, "TELEGRAM_INIT_DATA_INVALID")

    # Unconfigured bot token -> fail closed
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    ok_notok, code_notok, err_notok = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": unauth_user_data}, "/api/state"
    )
    assert (ok_notok, code_notok, err_notok["error"]) == (False, 401, "TELEGRAM_AUTH_NOT_CONFIGURED")

    # Unconfigured allowlist -> fail closed
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    ok_noallow, code_noallow, err_noallow = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": unauth_user_data}, "/api/state"
    )
    assert (ok_noallow, code_noallow, err_noallow["error"]) == (False, 401, "TELEGRAM_AUTH_NOT_CONFIGURED")

    # Even when loopback opt-out is enabled, an invalid X-Telegram-Init-Data header must fail closed
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")
    monkeypatch.setenv("FLIGHTDECK_ALLOW_LOCAL_DEV_ADMIN", "true")
    monkeypatch.setenv("FLIGHTDECK_API_HOST", "127.0.0.1")
    ok_loop, code_loop, err_loop = flightdeck_app.check_request_auth(
        {"X-Telegram-Init-Data": "tampered=1&hash=deadbeef"}, "/api/state"
    )
    assert ok_loop is False
    assert code_loop == 401


# ---------------------------------------------------------------------------
# 2. Static Infrastructure & n8n Workflow Checks
# ---------------------------------------------------------------------------


def test_docker_compose_and_nginx_telegram_auth_config() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN:-}" in compose
    assert "TELEGRAM_ALLOWED_USER_IDS=${TELEGRAM_ALLOWED_USER_IDS:-}" in compose
    assert "TELEGRAM_INIT_DATA_MAX_AGE_SECONDS=${TELEGRAM_INIT_DATA_MAX_AGE_SECONDS:-" in compose

    nginx_raw = (REPO_ROOT / "nginx.conf").read_text(encoding="utf-8")
    proxy_snippet = (REPO_ROOT / "nginx-proxy-headers.conf").read_text(encoding="utf-8")
    nginx = nginx_raw.replace("include /etc/nginx/snippets/proxy-api-headers.conf;", proxy_snippet)
    assert "proxy_set_header X-Telegram-Init-Data $http_x_telegram_init_data;" in nginx
    assert 'proxy_set_header Cf-Access-Authenticated-User-Email "";' in nginx
    assert "proxy_set_header Cf-Access-Jwt-Assertion $proxy_cf_access_jwt;" in nginx


def test_n8n_telegram_router_has_flightdeck_route_and_webapp_buttons() -> None:
    wf_path = REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Telegram_Router.json"
    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    nodes_by_name = {n["name"]: n for n in wf["nodes"]}

    # Command Router must include /flightdeck rule
    router = nodes_by_name["Command Router"]
    rules = router["parameters"]["rules"]["values"]
    flightdeck_rules = [
        r
        for r in rules
        if r.get("outputKey") == "flightdeck"
        and any(c.get("rightValue") == "/flightdeck" for c in r.get("conditions", {}).get("conditions", []))
    ]
    assert len(flightdeck_rules) == 1, "Command Router must define a /flightdeck rule"

    # Connections must wire /flightdeck -> Reply /flightdeck and keep Reply Fallback as the extra output
    router_conns = wf["connections"]["Command Router"]["main"]
    assert len(router_conns) == len(rules) + 1
    assert router_conns[-2][0]["node"] == "Reply /flightdeck"
    assert router_conns[-1][0]["node"] == "Reply Fallback"

    # Reply /flightdeck, Reply /help, and Reply Fallback must all attach a web_app inline keyboard button pointing to /tma
    expected_tma_url = "https://flightdeck.spatialops.llc/tma"
    checked_urls = 0
    for node_name in ("Reply /flightdeck", "Reply /help", "Reply Fallback"):
        assert node_name in nodes_by_name, f"Missing node {node_name}"
        params = nodes_by_name[node_name]["parameters"]
        reply_markup = params.get("additionalFields", {}).get("reply_markup", {})
        keyboard = reply_markup.get("inline_keyboard", [])
        assert keyboard and keyboard[0], f"{node_name} must define reply_markup.inline_keyboard"
        btn = keyboard[0][0]
        assert isinstance(btn.get("web_app"), dict), f"{node_name} button must define web_app"
        url = str(btn["web_app"].get("url") or "")
        assert url == expected_tma_url, f"{node_name} reply_markup web_app.url expected {expected_tma_url}, got {url}"
        checked_urls += 1

        rows = params.get("inlineKeyboard", {}).get("rows", [])
        assert rows and rows[0].get("row", {}).get("buttons"), f"{node_name} must define inlineKeyboard.rows"
        ik_btn = rows[0]["row"]["buttons"][0]
        ik_url = str(ik_btn.get("additionalFields", {}).get("web_app", {}).get("url") or "")
        assert ik_url == expected_tma_url, (
            f"{node_name} inlineKeyboard web_app.url expected {expected_tma_url}, got {ik_url}"
        )
        checked_urls += 1
    assert checked_urls == 6


# ---------------------------------------------------------------------------
# 3. Frontend X-Telegram-Init-Data Header Propagation Tests
# ---------------------------------------------------------------------------


def test_all_frontend_js_modules_route_api_calls_through_auth_helpers() -> None:
    js_files = [
        "flightdeck-core.js",
        "flightdeck-shell.js",
        "flightdeck-actions.js",
        "flightdeck-stage02.js",
        "flightdeck-stages.js",
    ]
    direct_api_fetch_re = re.compile(r"(?<![A-Za-z0-9_])fetch\(\s*['\"]/api/")
    for fname in js_files:
        src = (ASSETS_DIR / fname).read_text(encoding="utf-8")
        matches = direct_api_fetch_re.findall(src)
        assert not matches, f"{fname} contains unauthenticated direct fetch('/api/...') calls: {matches}"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_frontend_runtime_attaches_telegram_init_data_header_across_modules() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const ASSETS = {json.dumps(str(ASSETS_DIR))};

function makeClassList(el) {{
  return {{
    add(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.add(c));
      el.className = Array.from(set).join(' ');
    }},
    remove(...cls) {{
      const set = new Set((el.className || '').split(/\\s+/).filter(Boolean));
      cls.forEach(c => set.delete(c));
      el.className = Array.from(set).join(' ');
    }},
    contains(c) {{
      return (el.className || '').split(/\\s+/).includes(c);
    }},
    toggle(c, force) {{
      if (force) this.add(c); else this.remove(c);
    }}
  }};
}}

function createElement(tag) {{
  const el = {{
    tagName: String(tag).toUpperCase(),
    id: '',
    className: '',
    textContent: '',
    value: '',
    href: '',
    src: '',
    type: '',
    disabled: false,
    hidden: false,
    dataset: {{}},
    attributes: {{}},
    children: [],
    parentElement: null,
    listeners: {{}},
    setAttribute(k, v) {{ this.attributes[k] = String(v); }},
    getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
    appendChild(child) {{
      child.parentElement = this;
      this.children.push(child);
      return child;
    }},
    insertAdjacentElement(pos, child) {{
      child.parentElement = this.parentElement;
      if (this.parentElement) this.parentElement.children.push(child);
      return child;
    }},
    addEventListener(evt, fn) {{
      if (!this.listeners[evt]) this.listeners[evt] = [];
      this.listeners[evt].push(fn);
    }},
    dispatch(evt, eventObj) {{
      const fns = this.listeners[evt] || [];
      fns.forEach(fn => fn.call(this, Object.assign({{ currentTarget: this, target: this, preventDefault() {{}}, stopPropagation() {{}} }}, eventObj || {{}})));
    }},
    click() {{ this.dispatch('click'); }},
    focus() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    closest() {{ return null; }}
  }};
  el.classList = makeClassList(el);
  return el;
}}

function makeSandbox(initData, fetchResponder) {{
  const calls = [];
  const storage = {{}};
  const body = createElement('body');
  const main = createElement('main');
  body.appendChild(main);
  const byId = {{}};
  const doc = {{
    readyState: 'complete',
    body,
    createElement,
    getElementById(id) {{ return byId[id] || null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}},
    registerId(el) {{ byId[el.id] = el; }}
  }};
  const win = {{
    location: {{ pathname: '/', hash: '', href: 'http://localhost/' }},
    localStorage: {{
      getItem(k) {{ return Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null; }},
      setItem(k, v) {{ storage[k] = String(v); }},
      removeItem(k) {{ delete storage[k]; }}
    }},
    Telegram: initData ? {{ WebApp: {{ initData }} }} : undefined,
    addEventListener() {{}}
  }};
  const fetchImpl = async (url, opts) => {{
    calls.push({{ url, headers: (opts && opts.headers) || {{}} }});
    if (fetchResponder) return fetchResponder(url, opts);
    return {{ ok: true, status: 200, text: async () => '{{}}', json: async () => ({{}}) }};
  }};
  const sandbox = {{
    window: win,
    document: doc,
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    Promise,
    JSON,
    Object,
    Array,
    Number,
    String,
    Boolean,
    Math,
    Date,
    RegExp,
    Error,
    encodeURIComponent,
    URLSearchParams
  }};
  vm.createContext(sandbox);
  const load = (name) => vm.runInContext(fs.readFileSync(ASSETS + '/' + name, 'utf8'), sandbox, {{ filename: name }});
  return {{ sandbox, calls, doc, load }};
}}

(async () => {{
  const INIT = 'query_id=AAHdF6IQ&user=%7B%22id%22%3A424242%7D&auth_date=1700000000&hash=' + 'a'.repeat(64);

  // 1. With Telegram.WebApp.initData present -> header attached and Content-Type preserved
  const env1 = makeSandbox(INIT);
  env1.load('flightdeck-core.js');
  await env1.sandbox.apiFetch('/api/state');
  await env1.sandbox.authFetch('/api/matters', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{ entity: 'SpatialOps' }})
  }});
  await env1.sandbox.syncRemoteState({{ matter_id: 'MAT-20261225-001', selectedStage: '01' }}, 'test');

  // 2. Without Telegram.WebApp.initData -> header omitted
  const env2 = makeSandbox('');
  env2.load('flightdeck-core.js');
  await env2.sandbox.apiFetch('/api/state');
  await env2.sandbox.authFetch('/api/matters');

  // 3. Expired Telegram session (401 TELEGRAM_INIT_DATA_EXPIRED) -> actionable toast shown
  const env3 = makeSandbox(INIT, async () => ({{
    ok: false,
    status: 401,
    text: async () => JSON.stringify({{
      error: 'TELEGRAM_INIT_DATA_EXPIRED',
      message: 'Telegram Mini App session expired. Reopen FlightDeck from Telegram.'
    }}),
    json: async () => ({{
      error: 'TELEGRAM_INIT_DATA_EXPIRED',
      message: 'Telegram Mini App session expired. Reopen FlightDeck from Telegram.'
    }})
  }}));
  env3.load('flightdeck-core.js');
  const expiredRes = await env3.sandbox.syncRemoteState({{ matter_id: 'MAT-20261225-001', selectedStage: '01' }}, 'test');
  const toastEl = env3.doc.body.children.find(c => c.id === 'flightdeck-toast') || null;

  process.stdout.write(JSON.stringify({{
    withInitCalls: env1.calls,
    withoutInitCalls: env2.calls,
    expiredRes,
    toastText: toastEl ? toastEl.textContent : '',
    toastTone: toastEl ? toastEl.dataset.tone : ''
  }}) + '\\n');
}})();
"""
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])

    assert len(out["withInitCalls"]) == 3
    for call in out["withInitCalls"]:
        assert call["headers"].get("X-Telegram-Init-Data", "").startswith("query_id=AAHdF6IQ")
    assert out["withInitCalls"][1]["headers"].get("Content-Type") == "application/json"

    assert len(out["withoutInitCalls"]) == 2
    for call in out["withoutInitCalls"]:
        assert "X-Telegram-Init-Data" not in call["headers"]

    assert out["expiredRes"]["ok"] is False
    assert out["expiredRes"]["status"] == 401
    assert "Reopen FlightDeck from Telegram" in out["toastText"]
    assert out["toastTone"] == "error"


@pytest.mark.skipif(NODE_BIN is None, reason="node runtime not available")
def test_api_fetch_prefers_telegram_init_data_over_oidc() -> None:
    script = f"""
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');
const CORE_JS = fs.readFileSync({json.dumps(str(ASSETS_DIR / 'flightdeck-core.js'))}, 'utf8');

function makeEnv(initData, fetchResponder) {{
  const calls = [];
  const redirects = [];
  const storage = {{}};
  const session = {{}};
  const body = {{ children: [], appendChild(el) {{ this.children.push(el); return el; }} }};
  const doc = {{
    readyState: 'complete',
    body,
    createElement(tag) {{
      return {{
        tagName: String(tag).toUpperCase(),
        id: '',
        className: '',
        textContent: '',
        dataset: {{}},
        style: {{}},
        attributes: {{}},
        children: [],
        setAttribute(k, v) {{ this.attributes[k] = String(v); }},
        getAttribute(k) {{ return this.attributes[k] !== undefined ? this.attributes[k] : null; }},
        appendChild(c) {{ this.children.push(c); return c; }},
        addEventListener() {{}},
        classList: {{ add() {{}}, remove() {{}}, contains() {{ return false; }} }}
      }};
    }},
    getElementById() {{ return null; }},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
    addEventListener() {{}}
  }};
  const sandbox = {{
    console: {{ warn() {{}}, log() {{}}, error() {{}} }},
    setTimeout,
    clearTimeout,
    URL,
    URLSearchParams,
    TextEncoder,
    Uint8Array,
    btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    crypto: {{
      getRandomValues: (arr) => crypto.randomFillSync(arr),
      subtle: crypto.webcrypto.subtle,
    }},
    document: doc,
    localStorage: {{
      getItem: (k) => (Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null),
      setItem: (k, v) => {{ storage[k] = String(v); }},
      removeItem: (k) => {{ delete storage[k]; }}
    }},
    sessionStorage: {{
      getItem: (k) => (Object.prototype.hasOwnProperty.call(session, k) ? session[k] : null),
      setItem: (k, v) => {{ session[k] = String(v); }},
      removeItem: (k) => {{ delete session[k]; }}
    }},
    location: {{
      origin: 'https://flightdeck.spatialops.llc',
      pathname: '/tma',
      search: '',
      hash: '',
      href: 'https://flightdeck.spatialops.llc/tma',
      assign: (url) => {{ redirects.push(String(url)); }},
      replace: (url) => {{ redirects.push(String(url)); }}
    }},
    history: {{ replaceState() {{}} }},
    fetch: async (url, opts) => {{
      calls.push({{ url, headers: (opts && opts.headers) || {{}} }});
      return fetchResponder(url, opts || {{}});
    }}
  }};
  sandbox.window = sandbox;
  sandbox.window.__FLIGHTDECK_OIDC_CONFIG__ = {{
    enabled: true,
    client_id: 'flightdeck-web',
    authorize_url: 'https://auth.spatialops.test/auth',
    token_url: 'https://auth.spatialops.test/token',
    scopes: 'openid profile email',
    max_token_lifetime_seconds: 900
  }};
  if (initData) {{
    sandbox.window.Telegram = {{ WebApp: {{ initData }} }};
  }}
  vm.createContext(sandbox);
  vm.runInContext(CORE_JS, sandbox, {{ filename: 'flightdeck-core.js' }});
  return {{ sandbox, calls, redirects }};
}}

function jsonResp(status, obj) {{
  const raw = JSON.stringify(obj);
  return {{
    ok: status >= 200 && status < 300,
    status,
    text: async () => raw,
    json: async () => obj
  }};
}}

(async () => {{
  const INIT = 'query_id=AAHdF6IQ&user=%7B%22id%22%3A424242%7D&auth_date=1700000000&hash=' + 'b'.repeat(64);

  // 1. OIDC configured + Telegram initData present -> sends X-Telegram-Init-Data, no OIDC login redirect
  const tgOkEnv = makeEnv(INIT, async () => jsonResp(200, {{ authenticated: true, auth_mode: 'telegram_init_data' }}));
  const tgOkRes = await tgOkEnv.sandbox.apiFetch('/api/auth/whoami');

  // 2. OIDC configured + expired Telegram initData (401) -> surfaces Telegram auth error without OIDC redirect
  const tg401Env = makeEnv(INIT, async () => jsonResp(401, {{
    error: 'TELEGRAM_INIT_DATA_EXPIRED',
    message: 'Telegram Mini App session expired. Reopen FlightDeck from Telegram.'
  }}));
  const tg401Res = await tg401Env.sandbox.apiFetch('/api/auth/whoami');

  // 3. OIDC configured + unauthorized Telegram user (403) -> surfaces Telegram auth error without OIDC redirect
  const tg403Env = makeEnv(INIT, async () => jsonResp(403, {{
    error: 'TELEGRAM_USER_NOT_ALLOWED',
    message: 'Telegram user is not allowlisted.'
  }}));
  const tg403Res = await tg403Env.sandbox.apiFetch('/api/auth/whoami');

  // 4. OIDC configured + NO Telegram initData -> triggers OIDC login redirect
  const desktopEnv = makeEnv('', async () => jsonResp(200, {{ authenticated: true }}));
  const desktopRes = await desktopEnv.sandbox.apiFetch('/api/auth/whoami');
  await new Promise((resolve) => setTimeout(resolve, 25));

  process.stdout.write(JSON.stringify({{
    tgOkRes,
    tgOkCalls: tgOkEnv.calls,
    tgOkRedirects: tgOkEnv.redirects,
    tg401Res,
    tg401Redirects: tg401Env.redirects,
    tg403Res,
    tg403Redirects: tg403Env.redirects,
    desktopRes,
    desktopCalls: desktopEnv.calls,
    desktopRedirects: desktopEnv.redirects
  }}) + '\\n');
}})();
"""
    proc = subprocess.run([NODE_BIN, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Node OIDC+TMA test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])

    assert out["tgOkRes"]["ok"] is True
    assert out["tgOkRes"]["status"] == 200
    assert out["tgOkRedirects"] == []
    assert len(out["tgOkCalls"]) == 1
    assert out["tgOkCalls"][0]["headers"].get("X-Telegram-Init-Data") == (
        "query_id=AAHdF6IQ&user=%7B%22id%22%3A424242%7D&auth_date=1700000000&hash=" + "b" * 64
    )

    assert out["tg401Res"]["ok"] is False
    assert out["tg401Res"]["status"] == 401
    assert "Reopen FlightDeck from Telegram" in out["tg401Res"]["errorMessage"]
    assert out["tg401Redirects"] == []

    assert out["tg403Res"]["ok"] is False
    assert out["tg403Res"]["status"] == 403
    assert "not allowlisted" in out["tg403Res"]["errorMessage"]
    assert out["tg403Redirects"] == []

    assert out["desktopRes"]["ok"] is False
    assert out["desktopRes"]["status"] == 401
    assert out["desktopRes"]["data"]["error"] == "OIDC_LOGIN_REQUIRED"
    assert out["desktopCalls"] == []
    assert len(out["desktopRedirects"]) == 1
    assert out["desktopRedirects"][0].startswith("https://auth.spatialops.test/auth")

