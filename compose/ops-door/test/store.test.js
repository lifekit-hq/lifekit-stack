// The transport against a fake runner: the argv it hands jobq.py and how it
// reads the script's answers. The script itself is exercised by
// scripts/tests/test_ops_door.py.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createJobqStore } from "../store.js";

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
