"""The edge's Traefik routes (compose/edge/traefik/dynamic.yml and
openclaw.yml) and the compose environment they read: the dashboard gets the
sign-in identity and the edge's proof, and the
OpenClaw gateway gets the identity from the sign-in, none from the phone app,
a node host or the Windows desktop app, and a fixed service identity for each
service client.

Both files are Go templates, but their only actions sit inside YAML strings,
so they parse as plain YAML. Traefik's file provider merges every file in the
directory, as the tests below do.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
TRAEFIK = REPO / "compose/edge/traefik"
FILES = {
    p.name: yaml.safe_load(p.read_text())["http"] for p in sorted(TRAEFIK.glob("*.yml"))
}
HTTP = {
    kind: {k: v for f in FILES.values() for k, v in f.get(kind, {}).items()}
    for kind in ("routers", "middlewares", "services")
}
ROUTERS, MIDDLEWARES = HTTP["routers"], HTTP["middlewares"]
COMPOSE = yaml.safe_load((REPO / "compose/edge/docker-compose.yml").read_text())


def test_dashboard_router_runs_the_sign_in_check_then_adds_the_proof():
    assert ROUTERS["dashboard"]["middlewares"] == ["sso", "dashboard-edge-proof"]


def test_sso_forwards_only_the_signed_in_email():
    # authResponseHeaders copies these from oauth2-proxy's answer onto the
    # request, replacing any value the client sent; nothing else is forwarded.
    assert MIDDLEWARES["sso"]["forwardAuth"]["authResponseHeaders"] == [
        "X-Auth-Request-Email"
    ]


def test_sso_check_itself_is_unchanged():
    fa = MIDDLEWARES["sso"]["forwardAuth"]
    assert fa["address"] == "http://oauth2-proxy:4180/"
    assert fa["trustForwardHeader"] is True


def test_proof_middleware_sets_exactly_the_proof_header_from_the_environment():
    # A headers middleware overwrites a client-sent copy of the same name.
    assert MIDDLEWARES["dashboard-edge-proof"] == {
        "headers": {
            "customRequestHeaders": {
                "X-Lifekit-Edge-Proof": '{{ env "RELAY_EDGE_PROOF" }}'
            }
        }
    }


def test_proof_value_reaches_traefik_from_the_rendered_env():
    env = COMPOSE["services"]["traefik"]["environment"]
    assert env["RELAY_EDGE_PROOF"] == "${RELAY_EDGE_PROOF:-}"


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def test_every_template_env_var_is_passed_to_traefik():
    used = {
        name
        for value in _strings(HTTP)
        for name in re.findall(r"\{\{\s*env\s+\"(\w+)\"\s*\}\}", value)
    }
    assert {"RELAY_EDGE_PROOF", "OPENCLAW_GATEWAY_TOKEN"} <= used
    assert used <= set(COMPOSE["services"]["traefik"]["environment"])


def test_oauth2_proxy_answers_the_check_with_the_email_header():
    env = COMPOSE["services"]["oauth2-proxy"]["environment"]
    assert env["OAUTH2_PROXY_SET_XAUTHREQUEST"] == "true"


def test_the_proof_is_added_to_the_dashboard_only():
    users = {
        name
        for name, r in ROUTERS.items()
        if "dashboard-edge-proof" in r.get("middlewares", [])
    }
    assert users == {"dashboard"}


FLEET_PATHS = ("/api/fleet", "/api/fleet/metrics", "/api/fleet/quota")


def test_dashboard_machine_door_takes_a_get_with_a_bearer_on_the_three_fleet_paths_only():
    r = ROUTERS["dashboard-machine"]
    assert r["entryPoints"] == ["dashboard"]
    rule = re.sub(r"\s+", " ", r["rule"])
    assert "Method(`GET`)" in rule
    assert "HeaderRegexp(`Authorization`, `^Bearer .+`)" in rule
    # Exact paths: no prefix, so nothing under /api/fleet/ is added by accident.
    assert sorted(re.findall(r"Path\(`([^`]+)`\)", rule)) == sorted(FLEET_PATHS)
    assert "PathPrefix" not in rule
    assert r["service"] == ROUTERS["dashboard"]["service"]


def test_dashboard_machine_door_outranks_the_gate_and_skips_the_sign_in_check():
    r = ROUTERS["dashboard-machine"]
    assert r["priority"] > ROUTERS["dashboard"]["priority"]
    assert "sso" not in r["middlewares"]
    assert "dashboard-edge-proof" not in r["middlewares"]
    assert r["middlewares"] == ["dashboard-machine-headers"]


def test_dashboard_machine_door_strips_the_proof_and_the_email():
    # An empty value removes the header, so a client cannot supply either.
    assert MIDDLEWARES["dashboard-machine-headers"] == {
        "headers": {
            "customRequestHeaders": {
                "X-Lifekit-Edge-Proof": "",
                "X-Auth-Request-Email": "",
            }
        }
    }


def test_dashboard_machine_door_is_the_only_dashboard_route_without_the_gate():
    open_routes = {
        n
        for n, r in _entrypoint_routers("dashboard").items()
        if "sso" not in r.get("middlewares", [])
    }
    assert open_routes == {"dashboard-oauth2", "dashboard-machine"}


def test_the_sign_in_routes_stay_outside_the_gate():
    for name in ("dashboard-oauth2",):
        assert "middlewares" not in ROUTERS[name]


def test_no_name_is_defined_in_two_route_files():
    # The file provider would keep one silently.
    for kind in ("routers", "middlewares", "services"):
        names = [n for f in FILES.values() for n in f.get(kind, {})]
        assert len(names) == len(set(names)), kind


def _entrypoint_routers(entrypoint):
    return {n: r for n, r in ROUTERS.items() if r["entryPoints"] == [entrypoint]}


def test_openclaw_browsers_sign_in_and_reach_the_gateway_with_the_email():
    r = ROUTERS["openclaw"]
    assert r["rule"] == "PathPrefix(`/`)"
    # Strip any client-sent identity, then the check sets the real one.
    assert r["middlewares"] == ["openclaw-no-identity", "sso"]
    assert r["service"] == "openclaw"


def test_openclaw_sign_in_callback_stays_outside_the_gate():
    r = ROUTERS["openclaw-oauth2"]
    assert "middlewares" not in r
    assert r["service"] == "oauth2-proxy"
    assert (
        r["priority"]
        > ROUTERS["openclaw-app"]["priority"]
        > ROUTERS["openclaw"]["priority"]
    )


def test_openclaw_app_route_carries_no_identity():
    assert ROUTERS["openclaw-app"]["middlewares"] == ["openclaw-no-identity"]
    assert MIDDLEWARES["openclaw-no-identity"] == {
        "headers": {
            "customRequestHeaders": {
                "X-Auth-Request-Email": "",
                "X-Openclaw-Scopes": "",
            }
        }
    }


def test_openclaw_internal_routes_each_match_one_path_and_the_bearer():
    routes = _entrypoint_routers("openclaw-internal")
    assert set(routes) == {
        "openclaw-prometheus",
        "openclaw-finance-sentry",
    }
    bearer = 'Header(`Authorization`, `Bearer {{ env "OPENCLAW_GATEWAY_TOKEN" }}`)'
    assert routes["openclaw-prometheus"]["rule"] == (
        f"Path(`/api/diagnostics/prometheus`) && {bearer}"
    )
    assert (
        routes["openclaw-finance-sentry"]["rule"] == f"PathPrefix(`/v1/`) && {bearer}"
    )


@pytest.mark.parametrize(
    ("router", "identity", "scopes"),
    [
        ("openclaw-prometheus", "service:prometheus", "operator.read"),
        ("openclaw-finance-sentry", "service:finance-sentry", "operator.write"),
    ],
)
def test_openclaw_service_identities_carry_only_the_scope_they_need(
    router, identity, scopes
):
    (mw,) = ROUTERS[router]["middlewares"]
    assert MIDDLEWARES[mw] == {
        "headers": {
            "customRequestHeaders": {
                "X-Auth-Request-Email": identity,
                "X-Openclaw-Scopes": scopes,
            }
        }
    }


def test_every_openclaw_route_reaches_the_gateway_on_its_ingress_alias_only():
    for name, r in ROUTERS.items():
        if r["entryPoints"][0].startswith("openclaw") and name != "openclaw-oauth2":
            assert r["service"] == "openclaw"
    assert HTTP["services"]["openclaw"] == {
        "loadBalancer": {"servers": [{"url": "http://openclaw-gateway-edge:18789"}]}
    }


def test_openclaw_entrypoints_and_only_the_public_one_is_published():
    traefik = COMPOSE["services"]["traefik"]
    cmd = traefik["command"]
    assert "--entrypoints.openclaw.address=:18892" in cmd
    assert "--entrypoints.openclaw-internal.address=:18893" in cmd
    ports = [p for p in traefik["ports"] if "1889" in p]
    assert "127.0.0.1:18892:18892" in ports
    assert not any("18893" in p for p in traefik["ports"])


def test_learn_mcp_route_passes_only_the_mcp_path_to_the_service():
    r = ROUTERS["learn-mcp"]
    assert r["entryPoints"] == ["learn-mcp"]
    assert _rule("learn-mcp") == (
        "Path(`/mcp`) && (Method(`POST`) || Method(`GET`) || Method(`DELETE`))"
    )
    # No sign-in, no identity: the service's bearer and range check are the gate.
    assert r["middlewares"] == ["learn-mcp-no-identity"]
    assert MIDDLEWARES["learn-mcp-no-identity"] == {
        "headers": {
            "customRequestHeaders": {
                "X-Auth-Request-Email": "",
                "X-Openclaw-Scopes": "",
            }
        }
    }
    assert HTTP["services"]["learn-mcp"] == {
        "loadBalancer": {"servers": [{"url": "http://learn-mcp:8099"}]}
    }
    assert set(_entrypoint_routers("learn-mcp")) == {"learn-mcp"}


def test_learn_mcp_entrypoint_is_loopback_published_and_keeps_funnels_client_address():
    traefik = COMPOSE["services"]["traefik"]
    cmd = traefik["command"]
    assert "--entrypoints.learn-mcp.address=:18896" in cmd
    assert "--entrypoints.learn-mcp.http.aliasHeadersStrategy=delete" in cmd
    # Funnel sets X-Forwarded-For to the connecting address; the service's
    # range check reads it, so this loopback-only entrypoint keeps it.
    assert "--entrypoints.learn-mcp.forwardedHeaders.insecure=true" in cmd
    assert [p for p in traefik["ports"] if "18896" in p] == ["127.0.0.1:18896:18896"]


def test_memory_mcp_route_passes_only_the_mcp_path_to_the_service():
    r = ROUTERS["memory-mcp"]
    assert r["entryPoints"] == ["memory-mcp"]
    assert _rule("memory-mcp") == (
        "Path(`/mcp`) && (Method(`POST`) || Method(`GET`) || Method(`DELETE`))"
    )
    assert r["middlewares"] == ["memory-mcp-no-identity"]
    assert MIDDLEWARES["memory-mcp-no-identity"] == MIDDLEWARES["learn-mcp-no-identity"]
    assert HTTP["services"]["memory-mcp"] == {
        "loadBalancer": {"servers": [{"url": "http://memory-mcp:8098"}]}
    }
    assert set(_entrypoint_routers("memory-mcp")) == {"memory-mcp"}


def test_memory_mcp_entrypoint_is_loopback_published_and_keeps_funnels_client_address():
    traefik = COMPOSE["services"]["traefik"]
    cmd = traefik["command"]
    assert "--entrypoints.memory-mcp.address=:18897" in cmd
    assert "--entrypoints.memory-mcp.http.aliasHeadersStrategy=delete" in cmd
    assert "--entrypoints.memory-mcp.forwardedHeaders.insecure=true" in cmd
    assert [p for p in traefik["ports"] if "18897" in p] == ["127.0.0.1:18897:18897"]


# --- node-host enrolment (#558) ------------------------------------------

NODE_ROUTES = ("openclaw-node-join", "openclaw-node-socket", "openclaw-node-worker")
# The OpenClaw Windows desktop app's socket, which cannot follow a browser
# sign-in either (the owner's ask: connect that app with a setup code).
DESKTOP_ROUTE = "openclaw-desktop-socket"
GATEWAY_AUTH_ROUTES = (*NODE_ROUTES, DESKTOP_ROUTE)


def _rule(name):
    return re.sub(r"\s+", " ", ROUTERS[name]["rule"])


def test_node_host_and_desktop_routes_carry_no_identity_and_reach_the_gateway():
    for name in GATEWAY_AUTH_ROUTES:
        r = ROUTERS[name]
        assert r["entryPoints"] == ["openclaw"]
        # Strip any client-sent identity; the gateway's own join code or
        # device token is the only gate, as on the phone app's route.
        assert r["middlewares"] == ["openclaw-no-identity"], name
        assert "sso" not in r["middlewares"]
        assert r["service"] == "openclaw"


def test_node_host_and_desktop_routes_rank_below_the_sign_in_callback_and_above_the_gate():
    for name in GATEWAY_AUTH_ROUTES:
        assert (
            ROUTERS["openclaw-oauth2"]["priority"]
            > ROUTERS[name]["priority"]
            > ROUTERS["openclaw"]["priority"]
        )


def test_only_the_known_openclaw_routes_skip_the_sign_in_check():
    open_routes = {
        n
        for n, r in _entrypoint_routers("openclaw").items()
        if "sso" not in r.get("middlewares", [])
    }
    assert open_routes == {"openclaw-oauth2", "openclaw-app", *GATEWAY_AUTH_ROUTES}


_TOKEN = re.compile(r"\s*(&&|\|\||!|\(|\)|,|\w+|`[^`]*`)")


def _tokens(rule):
    pos, out = 0, []
    rule = rule.strip()
    while pos < len(rule):
        m = _TOKEN.match(rule, pos)
        assert m, f"cannot tokenise {rule!r} at {pos}"
        out.append(m.group(1))
        pos = m.end()
    return out


def _compile(rule):
    """Compile a Traefik v3 rule into a predicate over (method, path, headers).

    Covers the grammar these routes use: && and || (&& binds tighter), !,
    parentheses, Method, Path, PathPrefix, PathRegexp, Header, HeaderRegexp.
    Header names are case-insensitive; a missing header matches nothing, so
    `!HeaderRegexp(...)` is true for it. Regexps are Go RE2 searches (unanchored
    unless the pattern anchors itself); the (?i) prefix works the same in Python.
    """
    toks = _tokens(rule)
    pos = 0

    def peek():
        return toks[pos] if pos < len(toks) else None

    def take(expected=None):
        nonlocal pos
        tok = toks[pos]
        assert expected is None or tok == expected, (tok, expected)
        pos += 1
        return tok

    def parse_or():
        parts = [parse_and()]
        while peek() == "||":
            take()
            parts.append(parse_and())
        return lambda r: any(p(r) for p in parts)

    def parse_and():
        parts = [parse_not()]
        while peek() == "&&":
            take()
            parts.append(parse_not())
        return lambda r: all(p(r) for p in parts)

    def parse_not():
        if peek() == "!":
            take()
            inner = parse_not()
            return lambda r: not inner(r)
        if peek() == "(":
            take()
            inner = parse_or()
            take(")")
            return inner
        return parse_call()

    def parse_call():
        name = take()
        take("(")
        args = [take()[1:-1]]
        while peek() == ",":
            take()
            args.append(take()[1:-1])
        take(")")
        return _matcher(name, args)

    predicate = parse_or()
    assert pos == len(toks), f"trailing tokens in {rule!r}"
    return predicate


def _header_values(request, name):
    return [v for k, v in request["headers"].items() if k.lower() == name.lower()]


def _matcher(name, args):
    if name == "Method":
        return lambda r: r["method"] == args[0]
    if name == "Path":
        return lambda r: r["path"] == args[0]
    if name == "PathPrefix":
        return lambda r: r["path"].startswith(args[0])
    if name == "PathRegexp":
        return lambda r: re.search(args[0], r["path"]) is not None
    if name == "Header":
        return lambda r: args[1] in _header_values(r, args[0])
    if name == "HeaderRegexp":
        return lambda r: any(re.search(args[1], v) for v in _header_values(r, args[0]))
    raise AssertionError(f"rule matcher {name} is not modelled")


OPENCLAW_ROUTES = {
    name: (r["priority"], _compile(r["rule"]))
    for name, r in _entrypoint_routers("openclaw").items()
}


def _winner(path, *, method="GET", **headers):
    request = {"method": method, "path": path, "headers": headers}
    matched = sorted(
        (
            (prio, name)
            for name, (prio, rule) in OPENCLAW_ROUTES.items()
            if rule(request)
        ),
        reverse=True,
    )
    assert matched, "no router matches"
    # Traefik breaks a priority tie by rule length; the tests demand none.
    assert len(matched) == 1 or matched[0][0] > matched[1][0], matched
    return matched[0][1]


WS = {"Upgrade": "websocket"}
CODE = "A" * 22
IPHONE_WEBVIEW = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148"
)
MOBILE_SAFARI = IPHONE_WEBVIEW.replace(
    "Mobile/15E148", "Version/18.7 Mobile/15E148 Safari/604.1"
)
# The OpenClaw Windows desktop app's socket handshake: openclaw-windows-node's
# WebSocketClientBase sets Origin to the gateway's own address, and .NET's
# ClientWebSocket adds no User-Agent and, with no cookie container, no Cookie.
# Sec-WebSocket-Key is left out: no route reads it, and gitleaks takes any
# sample nonce for a key.
GATEWAY_ORIGIN = "https://gateway.example.ts.net:18789"
DESKTOP_APP_SOCKET = {
    "Connection": "Upgrade",
    "Upgrade": "websocket",
    "Sec-WebSocket-Version": "13",
    "Origin": GATEWAY_ORIGIN,
}
# Real browser User-Agents, Windows' WebView2 (Edge) among them. The phone
# app's WKWebView is not here: its route is open on purpose (openclaw-app).
BROWSERS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) Gecko/20100101 Firefox/146.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/26.1 Safari/605.1.15",
    MOBILE_SAFARI,
)
BROWSER_WS = {**WS, "User-Agent": BROWSERS[0]}


@pytest.mark.parametrize(
    ("request_", "router"),
    [
        # Node host: the join request, then its two sockets, carry no browser marks.
        ({"path": f"/j/{CODE}"}, "openclaw-node-join"),
        ({"path": "/j/" + "a_-" * 7 + "Z"}, "openclaw-node-join"),
        ({"path": "/", "headers": WS}, "openclaw-node-socket"),
        ({"path": "/", "headers": {"upgrade": "WebSocket"}}, "openclaw-node-socket"),
        ({"path": "/__openclaw__/worker", "headers": WS}, "openclaw-node-worker"),
        # The Windows desktop app's socket: Origin, no User-Agent, no Cookie.
        ({"path": "/", "headers": DESKTOP_APP_SOCKET}, "openclaw-desktop-socket"),
        # The same handshake with a browser mark, a cookie or a User-Agent,
        # signs in, and so does its shape on another path or without Upgrade.
        (
            {"path": "/", "headers": {**DESKTOP_APP_SOCKET, "Cookie": "a=b"}},
            "openclaw",
        ),
        (
            {"path": "/", "headers": {**DESKTOP_APP_SOCKET, "User-Agent": BROWSERS[1]}},
            "openclaw",
        ),
        ({"path": "/chat", "headers": DESKTOP_APP_SOCKET}, "openclaw"),
        ({"path": "/__openclaw__/worker", "headers": DESKTOP_APP_SOCKET}, "openclaw"),
        ({"path": "/", "headers": {"Origin": GATEWAY_ORIGIN}}, "openclaw"),
        # A browser WebSocket always sends Origin, and a signed-in one a cookie.
        (
            {"path": "/", "headers": {**BROWSER_WS, "Origin": "https://x.example"}},
            "openclaw",
        ),
        (
            {"path": "/", "headers": {**BROWSER_WS, "Cookie": "_oauth2_proxy=abc"}},
            "openclaw",
        ),
        (
            {
                "path": "/__openclaw__/worker",
                "headers": {**BROWSER_WS, "Origin": "https://x.example"},
            },
            "openclaw",
        ),
        (
            {
                "path": "/__openclaw__/worker",
                "headers": {**BROWSER_WS, "Cookie": "a=b"},
            },
            "openclaw",
        ),
        # Without an Upgrade these are ordinary page loads.
        ({"path": "/"}, "openclaw"),
        ({"path": "/__openclaw__/worker"}, "openclaw"),
        ({"path": "/", "headers": {"Upgrade": "h2c"}}, "openclaw"),
        # The socket routes answer one path each.
        ({"path": "/chat", "headers": WS}, "openclaw"),
        ({"path": "/__openclaw__/worker/x", "headers": WS}, "openclaw"),
        # Join: GET on exactly one 22-character code, nothing beside or under it.
        ({"path": f"/j/{CODE}", "method": "POST"}, "openclaw"),
        ({"path": "/j/" + "A" * 21}, "openclaw"),
        ({"path": "/j/" + "A" * 23}, "openclaw"),
        ({"path": f"/j/{CODE}/"}, "openclaw"),
        ({"path": f"/j/{CODE}/x"}, "openclaw"),
        ({"path": "/j/" + "A" * 21 + "."}, "openclaw"),
        ({"path": "/j/"}, "openclaw"),
        ({"path": "/j"}, "openclaw"),
        ({"path": f"/x/j/{CODE}"}, "openclaw"),
        # Cloud-worker artifacts stay behind the sign-in.
        ({"path": "/__openclaw__/worker-bundle", "headers": WS}, "openclaw"),
        ({"path": "/__openclaw__/worker-bootstrap/abc", "headers": WS}, "openclaw"),
        ({"path": "/__openclaw__/worker-bundle"}, "openclaw"),
        ({"path": "/__openclaw__/worker-transfer/abc", "method": "POST"}, "openclaw"),
        # The sign-in callback and the phone app keep their routes.
        ({"path": "/oauth2/callback", "headers": WS}, "openclaw-oauth2"),
        ({"path": "/oauth2/sign_in"}, "openclaw-oauth2"),
        (
            {
                "path": "/",
                "headers": {"User-Agent": "OpenClaw/3 CFNetwork/3896 Darwin/27.0"},
            },
            "openclaw-app",
        ),
        ({"path": "/", "headers": {"User-Agent": IPHONE_WEBVIEW}}, "openclaw-app"),
        (
            {
                "path": "/",
                "headers": {"User-Agent": IPHONE_WEBVIEW.replace("iPhone;", "iPad;")},
            },
            "openclaw-app",
        ),
        # Mobile Safari, desktop browsers and anything else sign in.
        ({"path": "/", "headers": {"User-Agent": MOBILE_SAFARI}}, "openclaw"),
        ({"path": "/", "headers": {"User-Agent": "curl/8.14.1"}}, "openclaw"),
        ({"path": "/", "headers": {"User-Agent": ""}}, "openclaw"),
    ],
)
def test_openclaw_requests_take_the_expected_router(request_, router):
    request_ = {"method": "GET", "headers": {}, **request_}
    assert (
        _winner(request_["path"], method=request_["method"], **request_["headers"])
        == router
    )


@pytest.mark.parametrize(
    "user_agent", BROWSERS, ids=["chrome", "edge", "firefox", "safari", "mobile-safari"]
)
@pytest.mark.parametrize("path", ["/", "/__openclaw__/worker", "/chat"])
@pytest.mark.parametrize(
    "shape",
    [
        {},
        {**WS, "Origin": GATEWAY_ORIGIN},
        {**WS, "Origin": "https://elsewhere.example"},
    ],
    ids=["page", "same-origin-socket", "cross-site-socket"],
)
def test_a_browser_that_has_not_signed_in_is_sent_to_the_sign_in(
    user_agent, path, shape
):
    # The owner's ask: the desktop app skips the sign-in, but a browser that
    # has not signed in is still redirected to it. A browser sends a
    # User-Agent on every request and Origin on every WebSocket, so the only
    # router it can reach is `openclaw`, whose `sso` check redirects a request
    # without a session.
    assert _winner(path, **shape, **{"User-Agent": user_agent}) == "openclaw"
