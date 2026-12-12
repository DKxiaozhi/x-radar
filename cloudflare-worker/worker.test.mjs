import assert from "node:assert/strict";
import test from "node:test";
import worker, { triggerWorkflow } from "./worker.js";

const env = { GITHUB_OWNER: "example-org", GITHUB_REPO: "x-radar", GITHUB_PAT: "fake-token" };
const base = "https://api.github.com/repos/example-org/x-radar/actions/workflows/";
const success = () => new Response(null, { status: 204 });

test("public requests always return 404 without dispatch", async (t) => {
  const transport = t.mock.method(globalThis, "fetch", success);
  for (const method of ["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"]) {
    const res = await worker.fetch(new Request("https://example.org/trigger", { method }), env);
    assert.equal(res.status, 404);
    assert.equal(await res.text(), "Not Found");
  }
  assert.equal(transport.mock.callCount(), 0);
});

test("dispatches monitor.yml on main and accepts 204", async (t) => {
  const transport = t.mock.fn(success);
  await triggerWorkflow(env, transport);
  assert.equal(transport.mock.callCount(), 1);
  const [url, options] = transport.mock.calls[0].arguments;
  assert.equal(url, base + "monitor.yml/dispatches");
  assert.equal(options.method, "POST");
  assert.deepEqual(options.headers, {
    Authorization: "Bearer fake-token",
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "x-radar-cron-worker",
    "Content-Type": "application/json",
  });
  assert.deepEqual(JSON.parse(options.body), { ref: "main" });
  assert.ok(options.signal instanceof AbortSignal);
  assert.equal(options.redirect, "manual");
});

test("supports custom workflow and ref", async (t) => {
  const transport = t.mock.fn(success);
  await triggerWorkflow({ ...env, GITHUB_WORKFLOW: "check.yaml", GITHUB_REF: "feat/test" }, transport);
  const [url, options] = transport.mock.calls[0].arguments;
  assert.equal(url, base + "check.yaml/dispatches");
  assert.deepEqual(JSON.parse(options.body), { ref: "feat/test" });
});

test("rejects missing settings and unsafe paths before sending", async (t) => {
  const transport = t.mock.fn(success);
  for (const key of Object.keys(env)) {
    await assert.rejects(triggerWorkflow({ ...env, [key]: undefined }, transport), new RegExp(key));
  }
  for (const key of ["GITHUB_OWNER", "GITHUB_REPO", "GITHUB_WORKFLOW"]) {
    for (const value of ["", ".", "..", "../other", "a?b", "a%2Fb"]) {
      await assert.rejects(triggerWorkflow({ ...env, [key]: value }, transport), new RegExp(key));
    }
  }
  assert.equal(transport.mock.callCount(), 0);
});

for (const status of [302, 401, 403, 500]) {
  test(`HTTP ${status} exposes only status`, async () => {
    const transport = () => new Response(env.GITHUB_PAT, { status });
    await assert.rejects(triggerWorkflow(env, transport), { message: `HTTP ${status}` });
  });
}

test("redacts transport errors", async () => {
  const transport = async () => { throw new TypeError(env.GITHUB_PAT); };
  await assert.rejects(triggerWorkflow(env, transport), { message: "GitHub request failed (TypeError)" });
  await assert.rejects(triggerWorkflow(env, transport), (error) =>
    !error.message.includes(env.GITHUB_PAT));
});

test("scheduled registers dispatch with waitUntil", async (t) => {
  const transport = t.mock.method(globalThis, "fetch", success);
  const waitUntil = t.mock.fn();
  await worker.scheduled({}, env, { waitUntil });
  assert.equal(waitUntil.mock.callCount(), 1);
  await waitUntil.mock.calls[0].arguments[0];
  assert.equal(transport.mock.callCount(), 1);
  assert.equal(transport.mock.calls[0].arguments[0], base + "monitor.yml/dispatches");
});
