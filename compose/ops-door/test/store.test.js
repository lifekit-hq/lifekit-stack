// The transport against a fake runner: the argv it hands jobq.py and how it
// reads the script's answers. The script itself is exercised by
// scripts/tests/test_ops_door.py.
import assert from "node:assert/strict";
import { test } from "node:test";

import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { createJobqStore, execRunner } from "../store.js";

const ok = (stdout = "") => ({ code: 0, stdout, stderr: "" });

test("enqueue passes every value as --flag=value, so a leading dash is never a flag", async () => {
  let argv;
  const store = createJobqStore({ run: async (a) => ((argv = a), ok('{"id":"alert-k","url":"u","state":"submitted"}')) });
  const r = await store.enqueue("alert", "k", { origin: "grafana", label: "--evil" });
  assert.deepEqual(argv, ["enqueue", "alert", "k", "--origin=grafana", "--label=--evil"]);
  assert.equal(r.id, "alert-k");
});

test("status: an unknown item is null, a failure throws", async () => {
  const none = createJobqStore({ run: async () => ({ code: 1, stdout: "no job alert-k\n", stderr: "" }) });
  assert.equal(await none.status("alert-k"), null);
  const broken = createJobqStore({ run: async () => ({ code: 2, stdout: "", stderr: "usage" }) });
  await assert.rejects(broken.status("alert-k"), /exited 2/);
  const fault = createJobqStore({ run: async () => ({ code: 1, stdout: "", stderr: "jobq failed: [Errno 13] Permission denied" }) });
  await assert.rejects(fault.status("alert-k"), /jobq status exited 1: jobq failed/);
  const open = createJobqStore({ run: async () => ok('{"id":"alert-k","url":"u","state":"working"}') });
  assert.equal((await open.status("alert-k")).state, "working");
});

test("enqueue and close refuse on a non-zero exit or an unreadable receipt", async () => {
  const refuse = createJobqStore({ run: async () => ({ code: 1, stdout: "", stderr: "jobq failed: envelope missing: owner" }) });
  await assert.rejects(refuse.enqueue("alert", "k", {}), /envelope missing/);
  await assert.rejects(refuse.close("alert-k", "completed", "r"), /exited 1/);
  const garbled = createJobqStore({ run: async () => ok("not json") });
  await assert.rejects(garbled.enqueue("alert", "k", {}), /exited 0/);
});

test("probe needs a writable directory and a script that answers", async () => {
  const seen = [];
  const good = createJobqStore({ dir: "/d", writable: (d) => seen.push(d), run: async () => ok("{}") });
  await good.probe();
  assert.deepEqual(seen, ["/d"]);
  const readOnly = createJobqStore({
    dir: "/d",
    writable: () => {
      throw new Error("EACCES");
    },
    run: async () => ok("{}"),
  });
  await assert.rejects(readOnly.probe(), /EACCES/);
  const noScript = createJobqStore({ run: async () => ({ code: 2, stdout: "", stderr: "can't open file" }) });
  await assert.rejects(noScript.probe(), /exited 2/);
});

test("execRunner hands the script the store directory and the queue's retention, nothing else", async () => {
  const dir = mkdtempSync(join(tmpdir(), "ops-door-env-"));
  const script = join(dir, "env.js");
  writeFileSync(script, "console.log(JSON.stringify(process.env));");
  const saved = { ...process.env };
  process.env.JOBQ_KEEP_DAYS_NEEDS_YOU = "60";
  process.env.JOBQ_KEEP_DAYS = "30";
  process.env.OPS_DOOR_SECRET = "no";
  try {
    const out = await execRunner({ python: process.execPath, script, dir })([]);
    const env = JSON.parse(out.stdout);
    assert.equal(env.JOBQ_KEEP_DAYS_NEEDS_YOU, "60");
    assert.equal(env.JOBQ_KEEP_DAYS, "30");
    assert.equal(env.JOBQ_DIR, dir);
    assert.equal(env.OPS_DOOR_SECRET, undefined);
  } finally {
    for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
    Object.assign(process.env, saved);
  }
});
