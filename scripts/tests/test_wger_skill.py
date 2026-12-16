"""Kit's wger client (skills/workout-log/wger.py, docs/runbook.md "Kit and wger").

A local HTTP server stands in for wger 2.7's API: it answers the shapes recorded from the
live read-only calls (version, profile, paginated lists) and records every request, so the
tests can assert what was written and that each call carried `Authorization: Token <token>`.
Every request it receives is checked against wger 2.7.0's own OpenAPI schema
(fixtures/wger-openapi-2.7.0.json, the subset of the live instance's /api/v2/schema the client
uses): a write body with an unknown field, a missing required field, a value outside its enum,
type, length or range, or a query parameter the endpoint does not declare is answered 400 and
fails the test. The same writer was also rehearsed against a throwaway wger/server:2.7.0
(docs/runbook.md, "Kit and wger"). The token below is a made-up placeholder.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fakeserver import serve, stop

WGER = Path(__file__).resolve().parents[2] / "skills/workout-log/wger.py"
SKILL_MD = WGER.parent / "SKILL.md"
SPEC = json.loads(
    (Path(__file__).parent / "fixtures/wger-openapi-2.7.0.json").read_text()
)
TOKEN = "fake-wger-token-for-tests"
TOKEN_ENV = (
    "WGER_API_TOKEN"  # SKILL.md's primaryEnv; the client reads the token from it
)

EXERCISES = {  # English translation name -> wger exercise (base) id
    "Barbell Row": 101,
    "Squats": 615,
    "Bench Press": 192,
    "Hack Squat": 300,
    "Biceps Curls With Dumbbell": 92,
    "Dumbbell Curl": 1931,
}
NAMES = {v: k for k, v in EXERCISES.items()}
LOGS = [
    # id, exercise, date, reps, weight, weight_unit
    (1, 192, "2026-11-10T18:00:00+00:00", 8, "60.00", 1),
    (2, 192, "2026-11-10T18:04:00+00:00", 8, "60.00", 1),
    (3, 192, "2026-11-10T18:08:00+00:00", 6, "60.00", 1),
    (4, 615, "2026-11-12T18:00:00+00:00", 5, "100.00", 1),
    (5, 615, "2026-11-12T18:05:00+00:00", 5, "100.00", 1),
    (6, 192, "2026-10-01T18:00:00+00:00", 10, "50.00", 1),  # outside the range
    (7, 101, "2026-11-20T18:00:00+00:00", 8, None, 1),  # weight is nullable in wger
    (8, 101, "2026-11-20T18:05:00+00:00", 8, "60.00", 1),
    (9, 101, "2026-11-21T18:00:00+00:00", 10, None, 1),
    (10, 101, "2026-11-21T18:05:00+00:00", 9, None, 1),
]


def _resolve(schema: dict) -> dict:
    while "$ref" in schema:
        schema = SPEC["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    return schema


def validate(schema: dict, value: object, where: str = "body") -> list[str]:
    """The slice of OpenAPI 3.0 the wger writes use: nullable, type, enum, length, range,
    pattern, required, and (as wger's docs warn it silently drops them) unknown fields."""
    schema = _resolve(schema)
    if value is None:
        return (
            [] if schema.get("nullable") or "type" not in schema else [f"{where}: null"]
        )
    errs: list[str] = []
    kind = schema.get("type")
    checks = {
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "object": lambda v: isinstance(v, dict),
    }
    if kind and not checks[kind](value):
        return [f"{where}: {value!r} is not {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{where}: {value!r} not in {schema['enum']}")
    if kind == "string":
        if len(value) > schema.get("maxLength", len(value)):
            errs.append(f"{where}: longer than {schema['maxLength']}")
        if "pattern" in schema and not re.match(schema["pattern"], value):
            errs.append(f"{where}: {value!r} does not match {schema['pattern']}")
        if schema.get("format") == "date" and not re.fullmatch(
            r"\d{4}-\d\d-\d\d", value
        ):
            errs.append(f"{where}: {value!r} is not a date")
    if kind == "integer":
        if value > schema.get("maximum", value) or value < schema.get("minimum", value):
            errs.append(f"{where}: {value} outside the allowed range")
    if kind == "object":
        props = schema["properties"]
        for key in value:
            if key not in props or props[key].get("readOnly"):
                errs.append(f"{where}: unknown or read-only field {key!r}")
        errs += [
            f"{where}: {k} is required"
            for k in schema.get("required", [])
            if k not in value
        ]
        for key, sub in props.items():
            if key in value:
                errs += validate(sub, value[key], f"{where}.{key}")
    return errs


def operation(method: str, path: str) -> dict | None:
    """The schema operation for a request path like routine/ or routine/5/."""
    for spec_path, ops in SPEC["paths"].items():
        pattern = re.sub(r"\{id\}", r"[^/]+", spec_path.removeprefix("/api/v2/"))
        if (
            re.fullmatch(pattern, path.removeprefix("/api/v2/"))
            and method.lower() in ops
        ):
            return ops[method.lower()]
    return None


def schema_errors(method: str, path: str, query: dict, body: object) -> list[str]:
    op = operation(method, path)
    if op is None:
        return [f"{method} {path}: not an endpoint wger 2.7 declares"]
    declared = {p["name"] for p in op.get("parameters", []) if p["in"] == "query"}
    errs = [f"query {k!r} is not declared" for k in query if k not in declared]
    if method in ("POST", "PATCH"):
        body_schema = op["requestBody"]["content"]["application/json"]["schema"]
        errs += validate(body_schema, body)
    return errs


LISTS = ("nutritionplan", "weightentry", "day", "slot", "slot-entry")


class FakeWger(BaseHTTPRequestHandler):
    log: list[dict] = []
    mode = "ok"  # ok | revoked
    next_id = 1000
    routines: list[dict] = []
    rejected: list[str] = []  # schema violations in what the client sent
    attached: set[int] = set()  # routine ids that hold workout logs or sessions
    fail_on: tuple[str, int] | None = None  # (endpoint, nth POST to it) answered 500
    posted: dict[str, int] = {}
    store: dict[str, list[dict]] = {}  # what POSTs created, per endpoint
    profile: dict = {}
    logs: list[dict] = []
    sessions: list[dict] = []  # wger makes one per day when the first log of it lands
    foods: list[dict] = []  # the ingredient table
    diary: list[dict] = []

    def _food_diary(self, method: str, path: str, query: dict, body: dict) -> bool:
        """The ingredient and nutrition-diary endpoints; False when the path is neither."""
        cls = type(self)
        kind, _, rid = path.partition("/")
        if path == "lifekit-ingredient" and method == "POST":
            cls.next_id += 1
            row = {**body, "id": cls.next_id}
            cls.foods.append({**row, "source_name": "lifekit", "weight_units": []})
            self._send(201, row)
        elif kind == "ingredient" and method == "GET" and rid:
            self._send(200, next(r for r in cls.foods if str(r["id"]) == rid))
        elif path == "ingredient" and method == "GET":
            rows = [
                r for r in cls.foods if r["source_name"] == query.get("source_name")
            ]
            self._send(200, {"count": len(rows), "next": None, "results": rows})
        elif path == "nutritiondiary" and method == "GET":
            low = datetime.fromisoformat(query["datetime__gte"])
            high = datetime.fromisoformat(query["datetime__lt"])
            rows = [
                r
                for r in cls.diary
                if low <= datetime.fromisoformat(r["datetime"]) < high
            ]
            self._send(200, {"count": len(rows), "next": None, "results": rows})
        elif path == "nutritiondiary" and method == "POST":
            cls.next_id += 1
            row = {**body, "id": f"uuid-{cls.next_id}", "weight_unit": None}
            cls.diary.append(row)
            self._send(201, row)
        elif kind == "nutritiondiary" and method == "DELETE" and rid:
            cls.diary = [r for r in cls.diary if r["id"] != rid]
            self._send(204, None)
        else:
            return False
        return True

    def _send(self, code: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self, method: str) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        auth = self.headers.get("Authorization")
        type(self).log.append(
            {
                "method": method,
                "path": url.path,
                "query": query,
                "body": body,
                "auth": auth,
            }
        )
        path = url.path.removeprefix("/api/v2/").strip("/")
        problems = schema_errors(method, url.path.removeprefix("/api/v2/"), query, body)
        if problems:
            type(self).rejected += problems
            return self._send(400, {"detail": problems})
        if path == "version":
            return self._send(200, "2.7.0")
        if type(self).mode == "revoked" or auth != f"Token {TOKEN}":
            return self._send(401, {"detail": "Invalid token."})
        if self._food_diary(method, path, query, body):
            return None
        if path == "userprofile" and method == "PATCH":
            if type(self).fail_on == (path, 1):
                return self._send(500, {"detail": "boom"})
            type(self).profile.update(body)
            return self._send(200, type(self).profile)
        if path == "userprofile":
            return self._send(200, type(self).profile)
        if path.split("/")[0] in LISTS and method == "PATCH":
            kind, rid = path.split("/")
            row = next(r for r in type(self).store[kind] if str(r["id"]) == rid)
            row.update(body)
            return self._send(200, row)
        if path in LISTS and method == "GET":
            rows = type(self).store.get(path, [])
            rows = [
                r
                for r in rows
                if all(
                    str(r.get(k)) == v
                    for k, v in query.items()
                    if k in ("description", "routine", "day", "slot")
                )
            ]
            return self._send(200, {"count": len(rows), "next": None, "results": rows})
        if path == "exercise-translation" and method == "GET":
            if "exercise" in query:
                n = NAMES.get(int(query["exercise"]))
                rows = (
                    [{"exercise": int(query["exercise"]), "name": n, "language": 2}]
                    if n
                    else []
                )
                # wger has the exercise in other languages too; the client wants English
                rows.insert(
                    0,
                    {
                        "exercise": int(query["exercise"]),
                        "name": "Autre",
                        "language": 12,
                    },
                )
            else:
                eid = EXERCISES.get(query.get("name", ""))
                rows = (
                    [{"exercise": eid, "name": query["name"], "language": 2}]
                    if eid
                    else []
                )
                if eid:  # the same name in another language must not match
                    rows.insert(
                        0, {"exercise": 9999, "name": query["name"], "language": 12}
                    )
            return self._send(200, {"count": len(rows), "next": None, "results": rows})
        if path == "routine" and method == "GET":
            rows = type(self).routines
            return self._send(200, {"count": len(rows), "next": None, "results": rows})
        if path.startswith("routine/") and method == "DELETE":
            type(self).routines = [
                r for r in type(self).routines if str(r["id"]) != path.split("/")[1]
            ]
            return self._send(204, None)
        if method == "DELETE" and path.split("/")[0] in (
            "workoutlog",
            "workoutsession",
        ):
            kind, rid = path.split("/")
            if kind == "workoutlog":
                type(self).logs = [r for r in type(self).logs if str(r["id"]) != rid]
            else:
                type(self).sessions = [
                    r for r in type(self).sessions if str(r["id"]) != rid
                ]
            return self._send(204, None)
        if path == "workoutsession" and method == "GET":
            rows = [
                r
                for r in type(self).sessions
                if r["datetime_start"][:10] == query.get("datetime_start__date")
            ]
            return self._send(200, {"count": len(rows), "next": None, "results": rows})
        if method == "POST":
            n = type(self).posted[path] = type(self).posted.get(path, 0) + 1
            if type(self).fail_on == (path, n):
                return self._send(500, {"detail": "boom"})
            type(self).next_id += 1
            created = {**body, "id": type(self).next_id}
            if path == "nutritionplan":  # a UUID in wger 2.7
                created["id"] = f"plan-{type(self).next_id}"
            if path == "routine":
                type(self).routines.append(created)
            if path in LISTS:
                type(self).store.setdefault(path, []).append(created)
            if path == "workoutlog":
                day = body["date"][:10]
                session = next(
                    (x for x in type(self).sessions if x["datetime_start"][:10] == day),
                    None,
                )
                if session is None:
                    session = {
                        "id": f"uuid-{len(type(self).sessions) + 1}",
                        "datetime_start": f"{day}T12:00:00+00:00",
                    }
                    type(self).sessions.append(session)
                created["session"] = session["id"]
                type(self).logs.append(created)
            return self._send(201, created)
        if path in ("workoutlog", "workoutsession") and "routine" in query:
            hit = int(query["routine"]) in type(self).attached
            return self._send(
                200, {"count": int(hit), "next": None, "results": [{}] * int(hit)}
            )
        if path == "workoutlog":
            rows = list(type(self).logs)
            if "exercise" in query:
                rows = [r for r in rows if r["exercise"] == int(query["exercise"])]
            if "session" in query:
                rows = [r for r in rows if r.get("session") == query["session"]]
            # Page the answer so the client has to follow `next`.
            offset = int(query.get("offset", 0))
            page = rows[offset : offset + 4]
            more = offset + 4 < len(rows)
            nxt = (
                f"http://127.0.0.1:{self.server.server_port}/api/v2/workoutlog/?{url.query.split('&offset')[0]}&offset={offset + 4}"
                if more
                else None
            )
            return self._send(200, {"count": len(rows), "next": nxt, "results": page})
        return self._send(404, {"detail": "Not found."})

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def log_message(self, *args: object) -> None:  # keep test output quiet
        pass


@pytest.fixture
def wger():
    FakeWger.log, FakeWger.mode, FakeWger.routines, FakeWger.next_id = (
        [],
        "ok",
        [],
        1000,
    )
    FakeWger.rejected, FakeWger.attached = [], set()
    FakeWger.fail_on, FakeWger.posted = None, {}
    FakeWger.store = {}
    FakeWger.profile = {"username": "owner", "weight_unit": "kg", "height": None}
    FakeWger.sessions = []
    FakeWger.foods, FakeWger.diary = [], []
    FakeWger.logs = [
        {
            "id": i,
            "exercise": e,
            "date": d,
            "repetitions": r,
            "weight": w,
            "weight_unit": u,
        }
        for (i, e, d, r, w, u) in LOGS
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeWger)
    serve(server)
    base = f"http://127.0.0.1:{server.server_port}"

    def run(*args: str, token: str | None = TOKEN):
        # The gateway's zone: meals are logged and read back in local time.
        env = {
            "PATH": os.environ["PATH"],
            "WGER_BASE_URL": base,
            "TZ": "Europe/Dublin",
        }
        if token is not None:
            env[TOKEN_ENV] = token
        return subprocess.run(
            [sys.executable, str(WGER), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    yield run
    stop(server)
    assert FakeWger.rejected == [], "the client sent what wger 2.7's schema rejects"


@pytest.fixture
def gym(tmp_path):
    p = tmp_path / "gym.json"
    p.write_text(
        json.dumps(
            {
                "name": "Gym",
                "days": [
                    {
                        "day": "mon",
                        "name": "back",
                        "exercises": [
                            {
                                "name": "barbell-row",
                                "sets": 3,
                                "reps": "8-12",
                                "weight": 60,
                            }
                        ],
                    },
                    {
                        "day": "wed",
                        "name": "legs",
                        "exercises": [
                            {
                                "name": "squat",
                                "aliases": ["squats"],
                                "sets": 5,
                                "reps": 5,
                            }
                        ],
                    },
                ],
            }
        )
    )
    return p


def writes():
    return [r for r in FakeWger.log if r["method"] in ("POST", "PATCH", "DELETE")]


# --- write a routine ---------------------------------------------------------


def test_routine_is_written_with_days_slots_entries_and_configs(wger, gym):
    r = wger("routine", str(gym), "--start", "2026-11-23", "--weeks", "8")
    assert r.returncode == 0, r.stderr
    assert (
        "routine 'Gym' written to wger" in r.stdout
        and "2 days, 2 exercises" in r.stdout
    )
    posts = [(w["path"].removeprefix("/api/v2/"), w["body"]) for w in writes()]
    by = {}
    for path, body in posts:
        by.setdefault(path.strip("/"), []).append(body)
    assert by["routine"][0]["name"] == "Gym"
    assert (by["routine"][0]["start"], by["routine"][0]["end"]) == (
        "2026-11-23",
        "2027-01-18",
    )
    assert [d["name"] for d in by["day"]] == ["Mon - back", "Wed - legs"]
    assert [d["order"] for d in by["day"]] == [1, 2]
    assert [e["exercise"] for e in by["slot-entry"]] == [
        101,
        615,
    ]  # name and alias resolved
    assert {c["value"] for c in by["sets-config"]} == {3, 5}
    # wger's decimal fields travel as strings (the schema's `type: string, format: decimal`)
    assert [c["value"] for c in by["repetitions-config"]] == ["8", "5"]
    assert [c["value"] for c in by["max-repetitions-config"]] == [
        "12"
    ]  # only the range has a max
    assert [c["value"] for c in by["weight-config"]] == [
        "60"
    ]  # only the weighted exercise
    assert all(
        w["auth"] == f"Token {TOKEN}"
        for w in FakeWger.log
        if w["path"] != "/api/v2/version/"
    )


def test_routine_dry_run_writes_nothing(wger, gym):
    r = wger("routine", str(gym), "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "barbell-row 3x8-12" in r.stdout
    assert writes() == []


def test_routine_refuses_an_existing_name_unless_replaced(wger, gym):
    assert wger("routine", str(gym)).returncode == 0
    n = len(writes())
    again = wger("routine", str(gym))
    assert again.returncode == 1 and "already has a routine named 'Gym'" in again.stderr
    assert len(writes()) == n
    replaced = wger("routine", str(gym), "--replace")
    assert replaced.returncode == 0, replaced.stderr
    assert any(w["method"] == "DELETE" for w in writes())
    assert [r["name"] for r in FakeWger.routines] == ["Gym"]


def test_replace_deletes_the_old_routine_only_after_the_new_one_is_built(wger, gym):
    assert wger("routine", str(gym)).returncode == 0
    old = FakeWger.routines[0]["id"]
    FakeWger.log.clear()
    assert wger("routine", str(gym), "--replace").returncode == 0
    methods = [(w["method"], w["path"]) for w in writes()]
    assert methods[-1] == ("DELETE", f"/api/v2/routine/{old}/")
    assert [m for m, _ in methods[:-1]] == ["POST"] * (len(methods) - 1)
    assert [r["id"] for r in FakeWger.routines] != [old]


def test_a_failed_write_deletes_the_half_built_routine(wger, gym):
    FakeWger.fail_on = ("slot-entry", 2)
    r = wger("routine", str(gym))
    assert r.returncode == 4 and "HTTP 500" in r.stderr
    assert FakeWger.routines == []
    assert writes()[-1]["method"] == "DELETE"


def test_a_failed_replace_keeps_the_old_routine(wger, gym):
    assert wger("routine", str(gym)).returncode == 0
    old = [r["id"] for r in FakeWger.routines]
    FakeWger.posted = {}
    FakeWger.fail_on = ("slot-entry", 2)
    r = wger("routine", str(gym), "--replace")
    assert r.returncode == 4 and "HTTP 500" in r.stderr
    assert [r["id"] for r in FakeWger.routines] == old
    assert [w["method"] for w in writes()].count("DELETE") == 1  # the half-built one


def test_replace_refuses_a_routine_with_logs_or_sessions(wger, gym):
    assert wger("routine", str(gym)).returncode == 0
    FakeWger.attached = {FakeWger.routines[0]["id"]}
    FakeWger.log.clear()
    r = wger("routine", str(gym), "--replace")
    assert r.returncode == 1 and "has workout logs or sessions" in r.stderr
    assert "--name" in r.stderr
    assert writes() == [] and len(FakeWger.routines) == 1


def test_a_routine_name_wger_would_reject_stops_the_run_before_any_write(wger, gym):
    r = wger("routine", str(gym), "--name", "x" * 26)
    assert r.returncode == 1 and "25 characters" in r.stderr
    assert writes() == []


@pytest.mark.parametrize(
    "day,exercise,needle",
    [
        ({"day": "Mon", "name": "y" * 20}, {}, "20-character day name"),
        ({}, {"sets": 51}, "sets must be"),
        ({}, {"weight": 10000}, "weight must be"),
        ({}, {"weight": -5}, "weight must be"),
        ({}, {"reps": 10000}, "reps are above"),
    ],
)
def test_values_wger_would_reject_stop_the_run_before_any_write(
    wger, tmp_path, day, exercise, needle
):
    ex = {"name": "barbell-row", "sets": 3, "reps": 8, "weight": 60, **exercise}
    p = tmp_path / "gym.json"
    p.write_text(
        json.dumps({"days": [{"day": "Mon", "name": "a", **day, "exercises": [ex]}]})
    )
    r = wger("routine", str(p))
    assert r.returncode == 1 and needle in r.stderr
    assert writes() == []


def test_routine_with_an_unknown_exercise_writes_nothing(wger, tmp_path):
    p = tmp_path / "gym.json"
    p.write_text(
        json.dumps(
            {
                "days": [
                    {
                        "day": "Fri",
                        "exercises": [
                            {"name": "cable-fly", "sets": 3, "reps": "10-15"}
                        ],
                    }
                ]
            }
        )
    )
    r = wger("routine", str(p))
    assert r.returncode == 1
    assert "cable-fly" in r.stderr and "wger_exercise" in r.stderr
    assert writes() == []


def test_routine_takes_an_explicit_wger_exercise_id(wger, tmp_path):
    p = tmp_path / "gym.json"
    p.write_text(
        json.dumps(
            {
                "days": [
                    {
                        "day": "Fri",
                        "exercises": [
                            {
                                "name": "cable-fly",
                                "wger_exercise": 77,
                                "sets": 3,
                                "reps": [10, 15],
                            }
                        ],
                    }
                ]
            }
        )
    )
    assert wger("routine", str(p)).returncode == 0
    assert [
        w["body"]["exercise"] for w in writes() if w["path"].endswith("/slot-entry/")
    ] == [77]


def test_routine_ignores_fields_it_does_not_know(wger, tmp_path):
    p = tmp_path / "gym.json"
    p.write_text(
        json.dumps(
            {
                "version": 3,
                "deload": {"after": 3, "factor": 0.9},
                "cardio": {"name": "incline-walk"},
                "days": {
                    "Mon": {
                        "name": "back",
                        "muscle": "back",
                        "exercises": [
                            {
                                "name": "barbell-row",
                                "sets": 3,
                                "reps": [8, 12],
                                "step": 2.5,
                                "progression": "double",
                                "note": "x",
                            }
                        ],
                    },
                },
            }
        )
    )
    r = wger("routine", str(p))
    assert r.returncode == 0, r.stderr
    assert [w["body"]["name"] for w in writes() if w["path"].endswith("/day/")] == [
        "Mon - back"
    ]


@pytest.mark.parametrize(
    "doc,needle",
    [
        ({"days": []}, "no days"),
        ({"days": [{"day": "Mon", "exercises": [{"name": "x", "sets": 3}]}]}, "reps"),
        (
            {
                "days": [
                    {"day": "Mon", "exercises": [{"name": "x", "sets": 0, "reps": 5}]}
                ]
            },
            "sets",
        ),
    ],
)
def test_routine_rejects_a_malformed_program(wger, tmp_path, doc, needle):
    p = tmp_path / "gym.json"
    p.write_text(json.dumps(doc))
    r = wger("routine", str(p))
    assert r.returncode == 1 and needle in r.stderr
    assert writes() == []


# --- read the logs back ------------------------------------------------------


def test_logs_group_sets_by_day_and_exercise_within_the_range(wger):
    r = wger("logs", "--from", "2026-11-01", "--to", "2026-11-30")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "2026-11-10 bench-press: 8,8,6@60kg",  # three sets over a paged answer
        "2026-11-12 squats: 5,5@100kg",
        "2026-11-20 barbell-row: 8, 8@60kg",
        "2026-11-21 barbell-row: 10,9",
    ]
    q = [x["query"] for x in FakeWger.log if x["path"] == "/api/v2/workoutlog/"][0]
    assert (q["date__gte"], q["date__lte"]) == ("2026-11-01", "2026-11-30T23:59:59")


def test_logs_filter_by_exercise(wger):
    r = wger(
        "logs",
        "--from",
        "2026-10-01",
        "--to",
        "2026-11-30",
        "--exercise",
        "bench press",
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "2026-10-01 bench-press: 10@50kg",
        "2026-11-10 bench-press: 8,8,6@60kg",
    ]


def test_logs_json_carries_reps_weight_and_unit(wger):
    r = wger("logs", "--from", "2026-11-12", "--to", "2026-11-12", "--json")
    assert json.loads(r.stdout) == [
        {
            "date": "2026-11-12",
            "exercise": "squats",
            "sets": [{"reps": 5, "weight": "100.00", "unit": "kg"}] * 2,
        }
    ]


def test_logs_with_a_null_weight_next_to_a_weighted_set_do_not_crash(wger):
    r = wger("logs", "--from", "2026-11-20", "--to", "2026-11-20")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["2026-11-20 barbell-row: 8, 8@60kg"]
    assert json.loads(
        wger("logs", "--from", "2026-11-20", "--to", "2026-11-20", "--json").stdout
    ) == [
        {
            "date": "2026-11-20",
            "exercise": "barbell-row",
            "sets": [
                {"reps": 8, "weight": None, "unit": "kg"},
                {"reps": 8, "weight": "60.00", "unit": "kg"},
            ],
        }
    ]


def test_logs_with_no_weight_on_any_set_print_just_the_reps(wger):
    r = wger("logs", "--from", "2026-11-21", "--to", "2026-11-21")
    assert r.stdout.splitlines() == ["2026-11-21 barbell-row: 10,9"]


def test_logs_with_nothing_in_range_say_so(wger):
    r = wger("logs", "--from", "2025-01-01", "--to", "2025-01-31")
    assert r.returncode == 0 and "no workout logs" in r.stdout


def test_logs_reject_bad_dates(wger):
    assert wger("logs", "--from", "11/01", "--to", "2026-11-30").returncode == 1
    assert wger("logs", "--from", "2026-12-01", "--to", "2026-11-30").returncode == 1


# --- nutrition ---------------------------------------------------------------

CUT = {
    "name": "Cut 85 kg",
    "kcal": 2300,
    "protein": 190,
    "carbs": 220,
    "fat": 70,
}


@pytest.fixture
def plan(tmp_path):
    def make(**over):
        p = tmp_path / "plan.json"
        p.write_text(json.dumps({**CUT, **over}))
        return str(p)

    return make


def test_nutrition_creates_the_plan_with_its_goals(wger, plan):
    r = wger("nutrition", plan(start="2026-11-25"))
    assert r.returncode == 0, r.stderr
    assert "'Cut 85 kg' created" in r.stdout and "2300 kcal" in r.stdout
    (post,) = writes()
    assert post["path"] == "/api/v2/nutritionplan/"
    assert post["body"] == {
        "description": "Cut 85 kg",
        "goal_energy": 2300,
        "goal_protein": 190,
        "goal_carbohydrates": 220,
        "goal_fat": 70,
        "start": "2026-11-25",
        "only_logging": False,
    }
    assert post["auth"] == f"Token {TOKEN}"


def test_nutrition_run_twice_writes_once(wger, plan):
    assert wger("nutrition", plan()).returncode == 0
    n = len(writes())
    again = wger("nutrition", plan())
    assert again.returncode == 0 and "already as asked" in again.stdout
    assert len(writes()) == n and len(FakeWger.store["nutritionplan"]) == 1


def test_nutrition_updates_only_what_changed_on_the_same_name(wger, plan):
    assert wger("nutrition", plan()).returncode == 0
    r = wger("nutrition", plan(kcal=2200, fiber=35))
    assert r.returncode == 0, r.stderr
    assert "updated" in r.stdout
    patch = writes()[-1]
    assert patch["method"] == "PATCH"
    assert (
        patch["path"]
        == f"/api/v2/nutritionplan/{FakeWger.store['nutritionplan'][0]['id']}/"
    )
    assert patch["body"] == {"goal_energy": 2200, "goal_fiber": 35}
    assert len(FakeWger.store["nutritionplan"]) == 1


def test_nutrition_another_name_is_another_plan(wger, plan):
    assert wger("nutrition", plan()).returncode == 0
    assert wger("nutrition", plan(name="Maintain")).returncode == 0
    assert len(FakeWger.store["nutritionplan"]) == 2


def test_nutrition_dry_run_writes_nothing(wger, plan):
    r = wger("nutrition", plan(), "--dry-run")
    assert r.returncode == 0 and "would create" in r.stdout
    assert writes() == []
    assert wger("nutrition", plan()).returncode == 0
    r = wger("nutrition", plan(kcal=2000), "--dry-run")
    assert "would update" in r.stdout and len(writes()) == 1


@pytest.mark.parametrize(
    "over,needle",
    [
        ({"name": ""}, 'needs a "name"'),
        ({"name": "n" * 81}, "80 characters"),
        ({"kcal": None}, 'needs "kcal"'),
        ({"protein": "190"}, "whole number"),
        ({"fat": -1}, "whole number"),
        ({"start": "soon"}, "YYYY-MM-DD"),
    ],
)
def test_nutrition_rejects_a_bad_plan_before_any_call(wger, plan, over, needle):
    r = wger("nutrition", plan(**over))
    assert r.returncode == 1 and needle in r.stderr
    assert [x for x in FakeWger.log] == []


def test_nutrition_with_an_unreadable_file_is_a_data_error(wger, tmp_path):
    assert wger("nutrition", str(tmp_path / "nope.json")).returncode == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert "not valid JSON" in wger("nutrition", str(bad)).stderr


def test_nutrition_names_a_wger_error(wger, plan):
    FakeWger.fail_on = ("nutritionplan", 1)
    r = wger("nutrition", plan())
    assert r.returncode == 4 and "HTTP 500" in r.stderr


# --- profile -----------------------------------------------------------------


def test_profile_sets_birthdate_height_and_adds_a_weight_entry(wger):
    r = wger(
        "profile",
        *("--birthdate", "1990-05-17", "--height", "182", "--weight", "86.4"),
        *("--date", "2026-11-25"),
    )
    assert r.returncode == 0, r.stderr
    patch, post = writes()
    assert (patch["method"], patch["path"]) == ("PATCH", "/api/v2/userprofile/")
    assert patch["body"] == {"birthdate": "1990-05-17", "height": 182}
    assert (post["method"], post["path"]) == ("POST", "/api/v2/weightentry/")
    assert post["body"] == {"date": "2026-11-25T12:00:00+00:00", "weight": "86.4"}
    assert FakeWger.profile["height"] == 182


def test_profile_run_twice_writes_once(wger):
    args = ("profile", "--birthdate", "1990-05-17", "--height", "182", "--weight", "86")
    assert wger(*args, "--date", "2026-11-25").returncode == 0
    n = len(writes())
    again = wger(*args, "--date", "2026-11-25")
    assert again.returncode == 0, again.stderr
    assert "already" in again.stdout and len(writes()) == n


def test_profile_corrects_the_days_weight_instead_of_adding_a_second(wger):
    day = ("--weight", "86", "--date", "2026-11-25")
    assert wger("profile", *day).returncode == 0
    r = wger("profile", "--weight", "85.5", "--date", "2026-11-25")
    assert r.returncode == 0 and "was 86" in r.stdout
    assert writes()[-1]["method"] == "PATCH"
    assert [e["weight"] for e in FakeWger.store["weightentry"]] == ["85.5"]
    # another day is a new entry
    assert wger("profile", "--weight", "85", "--date", "2026-11-26").returncode == 0
    assert len(FakeWger.store["weightentry"]) == 2


def test_profile_weight_alone_leaves_the_profile_fields_alone(wger):
    assert wger("profile", "--weight", "86").returncode == 0
    assert [w["path"] for w in writes()] == ["/api/v2/weightentry/"]


def test_profile_dry_run_writes_nothing(wger):
    r = wger(
        "profile", *("--birthdate", "1990-05-17", "--height", "182", "--weight", "86"),
        "--dry-run",
    )  # fmt: skip
    assert r.returncode == 0 and "would set" in r.stdout
    assert writes() == []


@pytest.mark.parametrize(
    "args,needle",
    [
        ((), "at least one"),
        (("--height", "300"), "140-230"),
        (("--height", "100"), "140-230"),
        (("--birthdate", "1990-13-01"), "YYYY-MM-DD"),
        (("--birthdate", "2999-01-01"), "in the past"),
        (("--weight", "0"), "above 0"),
        (("--weight", "86", "--date", "yesterday"), "YYYY-MM-DD"),
    ],
)
def test_profile_rejects_bad_values_before_any_call(wger, args, needle):
    r = wger("profile", *args)
    assert r.returncode == 1 and needle in r.stderr
    assert FakeWger.log == []


def test_profile_names_a_wger_error(wger):
    FakeWger.fail_on = ("userprofile", 1)
    r = wger("profile", "--height", "182")
    assert r.returncode == 4 and "HTTP 500" in r.stderr
    FakeWger.fail_on = ("weightentry", 1)
    r = wger("profile", "--weight", "86")
    assert r.returncode == 4 and "HTTP 500" in r.stderr


# --- log-write ---------------------------------------------------------------


@pytest.fixture
def legs(tmp_path):
    """A routine covering 2026-11-25 with hack squat (explicit wger id) and squat."""
    p = tmp_path / "legs.json"
    p.write_text(
        json.dumps(
            {
                "name": "Legs",
                "days": [
                    {
                        "day": "Wed",
                        "name": "legs",
                        "exercises": [
                            {
                                "name": "hack-squat",
                                "wger_exercise": 300,
                                "sets": 3,
                                "reps": 10,
                            },
                            {
                                "name": "squat",
                                "aliases": ["squats"],
                                "sets": 5,
                                "reps": 5,
                            },
                        ],
                    }
                ],
            }
        )
    )
    return p


def make_routine(wger, legs):
    r = wger("routine", str(legs), "--start", "2026-11-23")
    assert r.returncode == 0, r.stderr
    FakeWger.log.clear()


def logs_on(day):
    return [b for b in FakeWger.logs if b["date"].startswith(day)]


def log_posts():
    return [w["body"] for w in writes() if w["path"] == "/api/v2/workoutlog/"]


def test_a_hack_squat_line_lands_in_wger_logs_against_the_routine(wger, legs):
    make_routine(wger, legs)
    r = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25")
    assert r.returncode == 0, r.stderr
    assert "hack-squat: 3 set(s) written" in r.stdout and "in the routine" in r.stdout
    posts = log_posts()
    assert len(posts) == 3
    entry = next(e for e in FakeWger.store["slot-entry"] if e["exercise"] == 300)
    assert all(
        b["exercise"] == 300
        and b["repetitions"] == "10"
        and b["weight"] == "60"
        and (b["weight_unit"], b["repetitions_unit"]) == (1, 1)
        and b["routine"] == FakeWger.routines[0]["id"]
        and b["slot_entry"] == entry["id"]
        and b["date"].startswith("2026-11-25T")
        for b in posts
    )
    assert len({b["date"] for b in posts}) == 3  # sets keep their order
    # and the owner sees it where the skill reads wger back
    back = wger("logs", "--from", "2026-11-25", "--to", "2026-11-25")
    assert back.stdout.splitlines() == ["2026-11-25 hack-squat: 10,10,10@60kg"]


def test_log_write_twice_writes_once(wger, legs):
    make_routine(wger, legs)
    assert (
        wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25").returncode
        == 0
    )
    n = len(writes())
    again = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25")
    assert again.returncode == 0, again.stderr
    assert "unchanged" in again.stdout and len(writes()) == n
    # another date is a new session
    assert (
        wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-26").returncode
        == 0
    )
    assert len(log_posts()) == 6


def test_log_write_never_overwrites_different_sets_for_the_day(wger, legs):
    make_routine(wger, legs)
    assert (
        wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25").returncode
        == 0
    )
    n = len(writes())
    r = wger("log-write", "hack squat 3x8@70kg", "--date", "2026-11-25")
    assert r.returncode == 1 and "differ" in r.stderr
    assert len(writes()) == n


def test_log_write_takes_several_exercises_and_uneven_sets(wger, legs):
    make_routine(wger, legs)
    r = wger("log-write", "hack squat 10,10,8@60kg, bench press 8,8,6@60kg, squat 5x5@bw",
             "--date", "2026-11-25")  # fmt: skip
    assert r.returncode == 0, r.stderr
    by = {}
    for b in log_posts():
        by.setdefault(b["exercise"], []).append(b)
    assert [b["repetitions"] for b in by[300]] == ["10", "10", "8"]
    assert [b["repetitions"] for b in by[192]] == ["8", "8", "6"]
    assert "routine" not in by[192][0]  # bench press is not in this routine
    assert "not in the routine" in r.stdout
    assert all("weight" not in b and b["weight_unit"] == 3 for b in by[615])  # @bw


def test_log_write_without_a_covering_routine_still_logs(wger, legs):
    make_routine(wger, legs)
    r = wger("log-write", "hack squat 1x5@40kg", "--date", "2027-06-01")
    assert r.returncode == 0, r.stderr
    (b,) = log_posts()
    assert "routine" not in b and "slot_entry" not in b


def test_log_write_pounds_are_sent_as_pounds(wger):
    assert wger("log-write", "squat 5@135lb", "--date", "2026-11-25").returncode == 0
    (b,) = log_posts()
    assert (b["weight"], b["weight_unit"]) == ("135", 2)


def test_log_write_an_unknown_exercise_fails_that_one_and_writes_the_rest(wger):
    r = wger(
        "log-write", "cable fly 3x12@20kg, hack squat 3x10@60kg", "--date", "2026-11-25"
    )
    assert r.returncode == 1
    assert "cable-fly" in r.stderr and "wger_exercise" in r.stderr
    assert [b["exercise"] for b in log_posts()] == [300, 300, 300]


def test_log_write_dry_run_writes_nothing(wger, legs):
    make_routine(wger, legs)
    r = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25", "--dry-run")
    assert r.returncode == 0 and "would write hack-squat 3 set(s)" in r.stdout
    assert writes() == []


@pytest.mark.parametrize(
    "line",
    ["", "hack squat", "hack squat 3x@60kg", "3x10@60kg", "hack squat 3x10@sixty",
     "hack squat 0x10@60kg", "hack squat 3x10000@60kg", "hack squat 3x10@6kg@7"],
)  # fmt: skip
def test_log_write_rejects_a_line_it_cannot_read_before_any_call(wger, line):
    r = wger("log-write", line, "--date", "2026-11-25")
    assert r.returncode == 1 and "wger:" in r.stderr
    assert FakeWger.log == []


def test_log_write_rejects_a_bad_date(wger):
    assert wger("log-write", "squat 5x5@100kg", "--date", "11/25").returncode == 1


def test_log_write_names_a_wger_error_and_stops(wger, legs):
    make_routine(wger, legs)
    FakeWger.fail_on = ("workoutlog", 2)
    r = wger(
        "log-write", "hack squat 3x10@60kg, squat 5x5@100kg", "--date", "2026-11-25"
    )
    assert r.returncode == 4 and "HTTP 500" in r.stderr
    assert len(log_posts()) == 2  # the first set, and the one that was refused


def test_log_write_resumes_after_a_wger_error_to_exactly_the_requested_sets(wger, legs):
    make_routine(wger, legs)
    FakeWger.fail_on = ("workoutlog", 2)
    r = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25")
    assert r.returncode == 4
    assert len(logs_on("2026-11-25")) == 1
    FakeWger.fail_on = None
    again = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25")
    assert again.returncode == 0, again.stderr
    assert "2 set(s) written" in again.stdout
    back = wger("logs", "--from", "2026-11-25", "--to", "2026-11-25")
    assert back.stdout.splitlines() == ["2026-11-25 hack-squat: 10,10,10@60kg"]
    assert len({b["date"] for b in logs_on("2026-11-25")}) == 3
    third = wger("log-write", "hack squat 3x10@60kg", "--date", "2026-11-25")
    assert "unchanged" in third.stdout and len(logs_on("2026-11-25")) == 3


def test_log_write_a_different_unit_is_a_different_set(wger):
    assert wger("log-write", "squat 5@135lb", "--date", "2026-11-25").returncode == 0
    r = wger("log-write", "squat 5@135kg", "--date", "2026-11-25")
    assert r.returncode == 1 and "differ" in r.stderr
    assert len(logs_on("2026-11-25")) == 1


def test_log_write_more_sets_than_wger_holds_in_a_different_shape_still_fails(
    wger, legs
):
    make_routine(wger, legs)
    assert (
        wger("log-write", "hack squat 2x10@60kg", "--date", "2026-11-25").returncode
        == 0
    )
    r = wger("log-write", "hack squat 3x8@60kg", "--date", "2026-11-25")
    assert r.returncode == 1 and "differ" in r.stderr
    assert len(logs_on("2026-11-25")) == 2


def test_a_logged_session_reaches_wger_with_no_workout_claw_call(wger, tmp_path):
    # wger is the one workout record (issue 848): a session lands in wger and the retired
    # workout-claw CLI, even if one is still on PATH, is never run.
    marker = tmp_path / "ran"
    stub = tmp_path / "bin" / "workout-claw"
    stub.parent.mkdir()
    stub.write_text(f"#!/bin/sh\ntouch {marker}\n")
    stub.chmod(0o755)
    os.environ["PATH"] = f"{stub.parent}:{os.environ['PATH']}"
    try:
        assert (
            wger("log-write", "squat 5x5@100kg", "--date", "2026-11-25").returncode == 0
        )
        read_back = wger("logs", "--from", "2026-11-25", "--to", "2026-11-25")
    finally:
        os.environ["PATH"] = os.environ["PATH"].split(":", 1)[1]
    assert len(logs_on("2026-11-25")) == 5
    assert read_back.returncode == 0
    assert "2026-11-25" in read_back.stdout and "5,5,5,5,5@100kg" in read_back.stdout
    assert not marker.exists()


# --- the token paths ---------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "   "])
def test_a_missing_token_stops_before_any_call(wger, gym, token):
    plan = gym.parent / "plan.json"
    plan.write_text(json.dumps(CUT))
    for args in (
        ("logs", "--from", "2026-11-01", "--to", "2026-11-30"),
        ("routine", str(gym)),
        ("check",),
        ("nutrition", str(plan)),
        ("profile", "--weight", "86"),
        ("log-write", "squat 5x5@100kg"),
    ):
        r = wger(*args, token=token)
        assert r.returncode == 2, args
        assert "WGER_API_TOKEN is not set" in r.stderr
    assert [x for x in FakeWger.log if x["path"] != "/api/v2/version/"] == []


def test_a_revoked_token_is_named_and_writes_nothing(wger, gym):
    FakeWger.mode = "revoked"
    plan = gym.parent / "plan.json"
    plan.write_text(json.dumps(CUT))
    for args in (
        ("logs", "--from", "2026-11-01", "--to", "2026-11-30"),
        ("routine", str(gym)),
        ("check",),
        ("nutrition", str(plan)),
        ("profile", "--weight", "86"),
        ("log-write", "squat 5x5@100kg"),
    ):
        r = wger(*args)
        assert r.returncode == 3, args
        assert "rejected the token" in r.stderr and "revoked" in r.stderr
    assert writes() == []


def test_a_wrong_token_is_rejected_the_same_way(wger):
    r = wger("logs", "--from", "2026-11-01", "--to", "2026-11-30", token="f" * 40)
    assert r.returncode == 3


def test_the_token_never_appears_in_output(wger, gym):
    FakeWger.mode = "ok"
    outs = []
    plan = gym.parent / "plan.json"
    plan.write_text(json.dumps(CUT))
    for args in (
        ("check",),
        ("routine", str(gym)),
        ("logs", "--from", "2026-11-01", "--to", "2026-11-30"),
        ("nutrition", str(plan)),
        ("profile", "--weight", "86"),
        ("log-write", "squat 5x5@100kg"),
    ):
        r = wger(*args)
        outs += [r.stdout, r.stderr]
    FakeWger.mode = "revoked"
    r = wger("check")
    outs += [r.stdout, r.stderr]
    assert TOKEN not in "".join(outs)


def test_check_reads_the_version_then_the_profile(wger):
    r = wger("check")
    assert r.returncode == 0, r.stderr
    assert "wger 2.7.0" in r.stdout and "token: accepted" in r.stdout
    assert [x["path"] for x in FakeWger.log] == [
        "/api/v2/version/",
        "/api/v2/userprofile/",
    ]
    assert FakeWger.log[0]["auth"] is None  # the version probe is anonymous


def test_an_unreachable_wger_is_exit_4(tmp_path):
    env = {
        "PATH": os.environ["PATH"],
        TOKEN_ENV: TOKEN,
        "WGER_BASE_URL": "http://127.0.0.1:9",
    }
    r = subprocess.run(
        [
            sys.executable,
            str(WGER),
            "logs",
            "--from",
            "2026-11-01",
            "--to",
            "2026-11-30",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 4 and "unreachable" in r.stderr


# --- the wiring --------------------------------------------------------------


def skill_frontmatter() -> dict:
    """SKILL.md's YAML frontmatter: `key: value` lines, the metadata value being JSON."""
    block = SKILL_MD.read_text().split("---\n")[1]
    fields = dict(line.split(": ", 1) for line in block.strip().splitlines())
    fields["metadata"] = json.loads(fields["metadata"])
    return fields


def test_the_platform_patch_wires_the_token_as_the_skills_api_key():
    patch = json.loads(
        (WGER.parents[2] / "compose/openclaw-gateway/platform.patch.json").read_text()
    )
    skill = skill_frontmatter()
    ref = patch["skills"]["entries"][skill["name"]]["apiKey"]
    assert ref == {"source": "exec", "provider": "sops", "id": "wger-api-token"}
    # OpenClaw hands the apiKey to the skill's run as the env var its primaryEnv names;
    # wger.py reads that same variable.
    assert skill["metadata"]["openclaw"]["primaryEnv"] == TOKEN_ENV


def test_the_schema_check_rejects_what_wger_would_not_accept():
    post = lambda path, body: schema_errors("POST", path, {}, body)  # noqa: E731
    day = {"routine": 1, "name": "Mon", "order": 1, "is_rest": False, "type": "custom"}
    assert post("day/", day) == []
    assert post("day/", {**day, "type": "bogus"})
    assert post("day/", {**day, "extra": 1})
    assert post("day/", {**day, "name": "n" * 21})
    assert post("day/", {"name": "x"})  # routine is required
    cfg = {
        "slot_entry": 1,
        "iteration": 1,
        "value": "8",
        "operation": "r",
        "step": "na",
    }
    assert post("repetitions-config/", cfg) == []
    assert post("repetitions-config/", {**cfg, "value": 8})  # a decimal is a string
    assert post("sets-config/", {**cfg, "value": 51})
    assert schema_errors("GET", "exercise-translation/", {"language": "2"}, None)


# --- biceps curl spellings and log-delete -------------------------------------


@pytest.mark.parametrize(
    "line", ["bicep curl 3x10@12kg", "biceps curl 3x10@12kg", "Biceps Curls 3x10@12kg"]
)
def test_a_biceps_curl_line_falls_back_to_the_dumbbell_curl_without_a_routine(
    wger, line
):
    r = wger("log-write", line, "--date", "2026-11-25")
    assert r.returncode == 0, r.stderr
    assert "3 set(s) written" in r.stdout
    assert [b["exercise"] for b in log_posts()] == [1931, 1931, 1931]
    assert not FakeWger.rejected


@pytest.fixture
def curl_routine(tmp_path):
    p = tmp_path / "curl.json"
    p.write_text(
        json.dumps(
            {
                "name": "Curls",
                "days": [
                    {
                        "day": "wed",
                        "name": "arms",
                        "exercises": [
                            {"name": "dumbbell curl", "sets": 3, "reps": 10},
                            {"name": "squat", "sets": 5, "reps": 5},
                        ],
                    }
                ],
            }
        )
    )
    return p


def test_a_biceps_curl_line_logs_to_the_routines_curl_slot(wger, curl_routine):
    make_routine(wger, curl_routine)
    entry = next(e for e in FakeWger.store["slot-entry"] if e["exercise"] == 1931)
    r = wger("log-write", "biceps curl 3x10@12kg", "--date", "2026-11-25")
    assert r.returncode == 0, r.stderr
    assert "exercise 1931, in the routine" in r.stdout
    posts = log_posts()
    assert [b["exercise"] for b in posts] == [1931] * 3
    assert all(b["slot_entry"] == entry["id"] for b in posts)


def test_a_name_the_routine_uses_is_not_rerouted_by_the_alias_map(wger, tmp_path):
    p = tmp_path / "old.json"
    p.write_text(
        json.dumps(
            {
                "name": "Old",
                "days": [
                    {
                        "day": "wed",
                        "name": "arms",
                        "exercises": [
                            {
                                "name": "biceps-curls-with-dumbbell",
                                "sets": 3,
                                "reps": 10,
                            }
                        ],
                    }
                ],
            }
        )
    )
    make_routine(wger, p)
    r = wger(
        "log-write", "biceps curls with dumbbell 3x10@12kg", "--date", "2026-11-25"
    )
    assert r.returncode == 0, r.stderr
    assert [b["exercise"] for b in log_posts()] == [92, 92, 92]
    assert all(b.get("slot_entry") for b in log_posts())


def test_log_write_dry_run_names_the_exercise_and_whether_it_is_a_routine_slot(
    wger, curl_routine
):
    make_routine(wger, curl_routine)
    r = wger(
        "log-write",
        "biceps curl 3x10@12kg, bench press 3x8@60kg",
        "--date",
        "2026-11-25",
        "--dry-run",
    )
    assert r.returncode == 0, r.stderr
    assert "exercise 1931 (a routine slot;" in r.stdout
    assert "exercise 192 (not a routine slot;" in r.stdout
    assert not writes()


def write_curl(wger, day="2026-11-25"):
    r = wger("log-write", "biceps curl 3x10@12kg", "--date", day)
    assert r.returncode == 0, r.stderr
    FakeWger.log.clear()


def deletes():
    return [w for w in FakeWger.log if w["method"] == "DELETE"]


def test_log_delete_removes_the_logs_and_the_empty_session(wger):
    write_curl(wger)
    assert len(logs_on("2026-11-25")) == 3 and len(FakeWger.sessions) == 1
    r = wger("log-delete", "2026-11-25", "biceps curl")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == (
        "2026-11-25 biceps-curl: removed 3 log(s) and 1 empty workout session(s)"
    )
    assert logs_on("2026-11-25") == [] and FakeWger.sessions == []
    assert not FakeWger.rejected
    assert len(FakeWger.logs) == len(LOGS)  # other days untouched


def test_log_delete_twice_is_a_no_op(wger):
    write_curl(wger)
    wger("log-delete", "2026-11-25", "biceps curl")
    FakeWger.log.clear()
    r = wger("log-delete", "2026-11-25", "biceps curl")
    assert r.returncode == 0 and "nothing to remove" in r.stdout
    assert deletes() == []


def test_log_delete_dry_run_removes_nothing(wger):
    write_curl(wger)
    r = wger("log-delete", "2026-11-25", "biceps curl", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "dry-run" in r.stdout and "would remove 3 log(s) and 1 empty" in r.stdout
    assert len(logs_on("2026-11-25")) == 3 and len(FakeWger.sessions) == 1
    assert deletes() == []


def test_log_delete_keeps_a_session_that_still_holds_another_exercises_logs(wger):
    wger(
        "log-write",
        "biceps curl 2x10@12kg, hack squat 3x10@60kg",
        "--date",
        "2026-11-25",
    )
    r = wger("log-delete", "2026-11-25", "biceps curl")
    assert r.returncode == 0, r.stderr
    assert "removed 2 log(s) and 0 empty" in r.stdout
    assert {b["exercise"] for b in logs_on("2026-11-25")} == {300}
    assert len(FakeWger.sessions) == 1


def test_log_delete_leaves_a_session_that_held_none_of_the_deleted_logs(wger):
    write_curl(wger)
    FakeWger.logs = [b for b in FakeWger.logs if not b["date"].startswith("2026-11-25")]
    r = wger("log-delete", "2026-11-25", "biceps curl")
    assert r.returncode == 0, r.stderr
    assert "nothing to remove" in r.stdout and len(FakeWger.sessions) == 1
    assert deletes() == []


def test_log_delete_keeps_an_app_made_session_with_a_note(wger):
    write_curl(wger)
    FakeWger.sessions.append(
        {
            "id": "uuid-app",
            "datetime_start": "2026-11-25T18:00:00+00:00",
            "notes": "felt strong",
        }
    )
    r = wger("log-delete", "2026-11-25", "biceps curl")
    assert r.returncode == 0, r.stderr
    assert "removed 3 log(s) and 1 empty" in r.stdout
    assert [s["id"] for s in FakeWger.sessions] == ["uuid-app"]


def test_log_delete_an_unknown_exercise_or_bad_date_fails_before_deleting(wger):
    write_curl(wger)
    r = wger("log-delete", "2026-11-25", "zercher squat")
    assert r.returncode == 1 and "no wger exercise named" in r.stderr
    assert wger("log-delete", "25-11-2026", "biceps curl").returncode == 1
    assert len(logs_on("2026-11-25")) == 3


# --- food diary --------------------------------------------------------------
# Intent of everything below: Kit logs and reads meals in wger instead of nutrition-claw
# (the ask that retires nutrition-claw), and the meals logged before that can be brought over.

OATS = {
    "name": "rolled oats",
    "g": 60,
    "kcal": 228,
    "protein": 8,
    "carbs": 39,
    "fat": 4,
}
MILK = {"name": "whole milk", "g": 200, "kcal": 128, "protein": 7, "carbs": 9, "fat": 7}


def meal(wger, items, day="2026-12-16", at="08:30", *extra):
    return wger("meal-log", json.dumps(items), "--date", day, "--time", at, *extra)


def test_a_meal_is_logged_per_food_and_read_back_with_the_days_total(wger):
    res = meal(wger, [OATS, MILK])
    assert res.returncode == 0, res.stderr
    assert res.stdout == "2026-12-16 08:30: 2 food(s) logged in wger\n"
    assert [(f["name"], f["energy"], f["protein"]) for f in FakeWger.foods] == [
        ("rolled oats", 380, "13.333"),
        ("whole milk", 64, "3.500"),
    ]
    assert [r["amount"] for r in FakeWger.diary] == ["60", "200"]
    res = wger("meals", "--from", "2026-12-16")
    assert res.stdout.splitlines() == [
        "2026-12-16 08:30  rolled oats 60 g - 228 kcal, 8 g protein",
        "2026-12-16 08:30  whole milk 200 g - 128 kcal, 7 g protein",
        "2026-12-16 total: 356 kcal, protein 15 g, carbs 48 g, fat 11 g",
    ]


def test_a_day_with_no_food_says_so(wger):
    res = wger("meals", "--from", "2026-12-16")
    assert (res.returncode, res.stdout) == (0, "no food logged in wger on 2026-12-16\n")


def test_the_same_meal_sent_again_writes_nothing(wger):
    assert meal(wger, [OATS, MILK]).returncode == 0
    before = writes()
    res = meal(wger, [OATS, MILK])
    assert res.stdout == "2026-12-16 08:30: wger already has this meal, unchanged\n"
    assert writes() == before


def test_a_forgotten_food_is_added_by_sending_the_meal_whole(wger):
    assert meal(wger, [OATS]).returncode == 0
    res = meal(wger, [OATS, MILK])
    assert res.stdout == "2026-12-16 08:30: 1 food(s) logged in wger\n"
    assert len(FakeWger.diary) == 2


def test_the_same_food_twice_in_one_meal_is_two_rows(wger):
    assert meal(wger, [OATS]).returncode == 0
    assert meal(wger, [OATS, OATS]).returncode == 0
    assert [r["amount"] for r in FakeWger.diary] == ["60", "60"]
    assert len(FakeWger.foods) == 1


def test_a_meal_that_differs_from_what_wger_holds_at_that_minute_writes_nothing(wger):
    assert meal(wger, [OATS, MILK]).returncode == 0
    before = writes()
    res = meal(
        wger, [{**OATS, "g": 90, "kcal": 342, "protein": 12, "carbs": 58, "fat": 6}]
    )
    assert res.returncode == 1
    assert "not all in this meal: nothing was written" in res.stderr
    assert writes() == before


@pytest.mark.parametrize(
    ("bad", "needle"),
    [
        ({**MILK, "protein": 250}, "125 g per 100 g"),
        ({**MILK, "g": 1500}, "1-1000 g"),
        ({**MILK, "g": "a glass"}, "g must be a number"),
        ({**MILK, "fat": -1}, "fat must be a number, 0 or more"),
        ({"name": "whole milk", "g": 200, "kcal": 128}, "needs protein"),
        ({"name": "whole milk", "g": 200}, "wger has no food named 'whole milk'"),
        ({**MILK, "name": "ox"}, "3-200 characters"),
    ],
)
def test_one_bad_food_leaves_no_half_meal(wger, bad, needle):
    res = meal(wger, [OATS, bad])
    assert res.returncode == 1
    assert needle in res.stderr
    assert writes() == []


@pytest.mark.parametrize(
    ("day", "at"),
    [("16/12/2026", "08:30"), ("2026-12-16", "8am"), ("2026-12-16", "25:10")],
)
def test_a_bad_date_or_time_stops_before_any_call(wger, day, at):
    res = meal(wger, [OATS], day, at)
    assert res.returncode == 1
    assert FakeWger.log == []


def test_meal_log_dry_run_writes_nothing(wger):
    res = meal(wger, [OATS], "2026-12-16", "08:30", "--dry-run")
    assert (
        res.stdout
        == "dry-run: would log 1 food(s) at 2026-12-16 08:30: rolled oats 60 g\n"
    )
    assert writes() == []


def test_a_known_food_needs_only_its_name_and_grams(wger):
    assert meal(wger, [OATS]).returncode == 0
    res = meal(wger, [{"name": "Rolled Oats", "g": 90}], "2026-12-17")
    assert res.returncode == 0, res.stderr
    assert len(FakeWger.foods) == 1
    res = wger("meals", "--from", "2026-12-17")
    assert "rolled oats 90 g - 342 kcal, 12 g protein" in res.stdout


def test_a_corrected_food_is_a_new_row_and_past_days_keep_their_numbers(wger):
    assert meal(wger, [OATS]).returncode == 0
    assert meal(wger, [{**OATS, "kcal": 216}], "2026-12-17").returncode == 0
    assert [f["energy"] for f in FakeWger.foods] == [380, 360]
    assert "228 kcal" in wger("meals", "--from", "2026-12-16").stdout
    assert meal(wger, [{"name": "rolled oats", "g": 100}], "2026-12-18").returncode == 0
    assert "360 kcal" in wger("meals", "--from", "2026-12-18").stdout
    res = wger("foods", "oats")
    assert res.stdout == (
        "rolled oats - per 100 g: 360 kcal, 13.333 g protein, 65 g carbs, 6.667 g fat\n"
    )


def test_foods_says_when_there_is_none(wger):
    assert wger("foods").stdout == "wger has no foods yet\n"
    assert meal(wger, [OATS]).returncode == 0
    assert wger("foods", "salmon").stdout == "no such food in wger\n"


@pytest.mark.parametrize(
    ("day", "stored"),
    [
        ("2026-07-16", "2026-07-16T23:50:00+01:00"),
        ("2026-12-16", "2026-12-16T23:50:00+00:00"),
    ],
    ids=["summer time", "winter time"],
)
def test_a_late_meal_belongs_to_the_local_day_it_was_eaten_on(wger, day, stored):
    assert meal(wger, [MILK], day, "23:50").returncode == 0
    assert [r["datetime"] for r in FakeWger.diary] == [stored]
    assert f"{day} 23:50  whole milk" in wger("meals", "--from", day).stdout
    after = day.replace("-16", "-17")
    assert "no food logged" in wger("meals", "--from", after).stdout


def test_a_row_wger_returns_in_utc_is_read_back_in_local_time(wger):
    assert meal(wger, [MILK], "2026-07-17", "00:20").returncode == 0
    FakeWger.diary[0]["datetime"] = "2026-07-16T23:20:00Z"
    assert (
        "2026-07-17 00:20  whole milk" in wger("meals", "--from", "2026-07-17").stdout
    )


def test_a_serving_logged_in_the_app_counts_its_grams(wger):
    assert meal(wger, [MILK]).returncode == 0
    FakeWger.foods[0]["weight_units"] = [{"id": 7, "gram": 250, "name": "glass"}]
    FakeWger.diary[0] |= {"weight_unit": 7, "amount": "2.00"}
    res = wger("meals", "--from", "2026-12-16")
    assert "whole milk 500 g - 320 kcal" in res.stdout


def test_food_goes_into_the_current_plan_with_targets(wger):
    plans = [
        {
            "id": "old",
            "description": "Bulk",
            "start": "2026-01-01",
            "end": "2026-06-30",
            "goal_energy": 3000,
        },
        {
            "id": "cut",
            "description": "Cut",
            "start": "2026-07-01",
            "end": None,
            "goal_energy": 2300,
        },
        {
            "id": "diary",
            "description": "Food diary",
            "start": "2026-12-01",
            "end": None,
        },
    ]
    FakeWger.store["nutritionplan"] = plans
    assert meal(wger, [OATS]).returncode == 0
    assert meal(wger, [MILK], "2026-03-10").returncode == 0
    assert [r["plan"] for r in FakeWger.diary] == ["cut", "old"]


def test_with_no_plan_at_all_a_logging_only_one_is_made_once(wger):
    assert meal(wger, [OATS]).returncode == 0
    assert meal(wger, [MILK], "2026-12-17").returncode == 0
    [plan] = FakeWger.store["nutritionplan"]
    assert (plan["description"], plan["only_logging"]) == ("Food diary", True)
    assert {r["plan"] for r in FakeWger.diary} == {plan["id"]}


def test_meal_delete_takes_one_food_or_the_whole_meal(wger):
    assert meal(wger, [OATS, MILK]).returncode == 0
    assert meal(wger, [MILK], "2026-12-16", "13:05").returncode == 0
    res = wger("meal-delete", "2026-12-16", "08:30", "--item", "whole milk")
    assert res.stdout == "2026-12-16 08:30: removed 1 food(s): whole milk\n"
    assert len(FakeWger.diary) == 2
    res = wger("meal-delete", "2026-12-16", "08:30")
    assert res.stdout == "2026-12-16 08:30: removed 1 food(s): rolled oats\n"
    res = wger("meal-delete", "2026-12-16", "08:30")
    assert res.stdout == "2026-12-16 08:30: nothing to remove\n"
    assert [r["datetime"] for r in FakeWger.diary] == ["2026-12-16T13:05:00+00:00"]


def test_meal_delete_dry_run_removes_nothing(wger):
    assert meal(wger, [OATS]).returncode == 0
    res = wger("meal-delete", "2026-12-16", "08:30", "--dry-run")
    assert (
        res.stdout == "dry-run: 2026-12-16 08:30: would remove 1 food(s): rolled oats\n"
    )
    assert len(FakeWger.diary) == 1


@pytest.fixture
def claw(tmp_path):
    """A store in nutrition-claw's own layout: per-day logs whose ingredients hold the
    numbers for the amount eaten, and a food library per amount and unit."""
    (tmp_path / "logs").mkdir()
    day = [
        {
            "id": "a1",
            "name": "breakfast",
            "time": "08:15",
            "ingredients": [
                {
                    "name": "rolled oats 60 g",
                    "calories_kcal": 228,
                    "protein_g": 8,
                    "carbs_g": 39,
                    "fat_g": 4,
                    "fiber_g": 6,
                },
                {
                    "name": "~flat white",
                    "calories_kcal": 120,
                    "protein_g": 7,
                    "carbs_g": 10,
                    "fat_g": 6,
                },
            ],
        },
        {"id": "a2", "name": "empty", "time": "11:00", "ingredients": []},
    ]
    (tmp_path / "logs" / "2026-10-09.json").write_text(json.dumps(day))
    (tmp_path / "foods.json").write_text(
        json.dumps(
            {
                "whey": {
                    "per_amount": 30,
                    "per_unit": "g",
                    "calories_kcal": 120,
                    "protein_g": 24,
                    "carbs_g": 3,
                    "fat_g": 2,
                },
                "whole milk": {
                    "per_amount": 1,
                    "per_unit": "L",
                    "calories_kcal": 640,
                    "protein_g": 35,
                    "carbs_g": 45,
                    "fat_g": 35,
                },
            }
        )
    )
    return str(tmp_path)


def test_import_brings_over_meals_and_the_food_library(wger, claw):
    res = wger("meals-import", claw)
    assert res.returncode == 0, res.stderr
    assert (
        res.stdout.splitlines()[-1]
        == "imported: 1 meal(s) checked or written, 2 food(s) added"
    )
    assert wger("meals", "--from", "2026-10-09").stdout.splitlines() == [
        "2026-10-09 08:15  rolled oats 60 g - 228 kcal, 8 g protein",
        "2026-10-09 08:15  ~flat white 100 g - 120 kcal, 7 g protein",
        "2026-10-09 total: 348 kcal, protein 15 g, carbs 49 g, fat 10 g, fiber 6 g",
    ]
    foods = wger("foods").stdout.splitlines()
    assert "whey - per 100 g: 400 kcal, 80 g protein, 10 g carbs, 6.667 g fat" in foods
    assert (
        "whole milk - per 100 g: 64 kcal, 3.5 g protein, 4.5 g carbs, 3.5 g fat"
        in foods
    )


def test_import_run_again_writes_nothing(wger, claw):
    assert wger("meals-import", claw).returncode == 0
    before = writes()
    res = wger("meals-import", claw)
    assert res.returncode == 0, res.stderr
    assert writes() == before


def test_import_run_again_keeps_a_food_corrected_since(wger, claw):
    assert wger("meals-import", claw).returncode == 0
    fixed = {"name": "whey", "g": 100, "kcal": 380, "protein": 75, "carbs": 8, "fat": 5}
    assert meal(wger, [fixed]).returncode == 0
    assert wger("meals-import", claw).returncode == 0
    assert "whey - per 100 g: 380 kcal" in wger("foods", "whey").stdout


def test_import_dry_run_writes_nothing(wger, claw):
    res = wger("meals-import", claw, "--dry-run")
    assert res.returncode == 0, res.stderr
    assert writes() == []


def test_import_leaves_the_nutrition_claw_store_as_it_was(wger, claw):
    def snapshot():
        return {p: p.read_bytes() for p in Path(claw).rglob("*.json")}

    before = snapshot()
    assert wger("meals-import", claw).returncode == 0
    assert snapshot() == before


def test_import_names_a_food_it_could_not_bring_over_and_brings_the_rest(wger, claw):
    path = Path(claw) / "foods.json"
    foods = json.loads(path.read_text())
    foods["mystery powder"] = {
        "per_amount": 1,
        "per_unit": "scoop",
        "calories_kcal": 90,
    }
    path.write_text(json.dumps(foods))
    res = wger("meals-import", claw)
    assert res.returncode == 1
    assert "skipped food 'mystery powder'" in res.stderr
    assert "imported: 1 meal(s) checked or written, 2 food(s) added" in res.stdout
