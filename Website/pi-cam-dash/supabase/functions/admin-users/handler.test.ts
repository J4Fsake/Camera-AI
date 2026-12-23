// Run with Node 22.6+:  node --experimental-strip-types --test supabase/functions/admin-users/
// or with Deno:         deno test supabase/functions/admin-users/
import test from "node:test";
import assert from "node:assert/strict";
import { createHandler, HttpError, type AdminUser, type Deps } from "./handler.ts";
import { parseRequest } from "./validate.ts";

const ADMIN = "11111111-1111-4111-8111-111111111111";
const USER = "22222222-2222-4222-8222-222222222222";
const OTHER = "33333333-3333-4333-8333-333333333333";

const fakeUser = (id: string): AdminUser => ({
  id,
  email: "a@b.co",
  created_at: "2026-01-01T00:00:00Z",
  last_sign_in_at: null,
  user_metadata: {},
  roles: ["user"],
});

function makeDeps(calls: string[] = []): Deps {
  return {
    getCallerId: async (jwt) => ({ "admin-jwt": ADMIN, "user-jwt": USER }[jwt] ?? null),
    isAdmin: async (id) => id === ADMIN,
    listUsers: async () => (calls.push("list"), [fakeUser(OTHER)]),
    createUser: async () => (calls.push("create"), fakeUser(OTHER)),
    updateUser: async (r) => {
      calls.push("update");
      if (r.userId === "99999999-9999-4999-8999-999999999999") throw new HttpError(404, "nope");
      return fakeUser(r.userId);
    },
  };
}

const call = (handler: ReturnType<typeof createHandler>, body: unknown, jwt?: string, method = "POST") =>
  handler(
    new Request("http://f/admin-users", {
      method,
      headers: jwt ? { Authorization: `Bearer ${jwt}` } : {},
      body: method === "POST" ? (typeof body === "string" ? body : JSON.stringify(body)) : undefined,
    }),
  );

test("OPTIONS preflight answers 204 with CORS headers and needs no auth", async () => {
  const res = await call(createHandler(makeDeps()), undefined, undefined, "OPTIONS");
  assert.equal(res.status, 204);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
  assert.match(res.headers.get("Access-Control-Allow-Headers")!, /authorization/);
  assert.match(res.headers.get("Access-Control-Allow-Headers")!, /apikey/);
});

test("no token -> 401, bad token -> 401", async () => {
  const calls: string[] = [];
  const h = createHandler(makeDeps(calls));
  assert.equal((await call(h, { action: "list" })).status, 401);
  assert.equal((await call(h, { action: "list" }, "garbage")).status, 401);
  assert.deepEqual(calls, []);
});

test("non-admin gets 403 for every action and nothing is executed", async () => {
  const calls: string[] = [];
  const h = createHandler(makeDeps(calls));
  for (const body of [
    { action: "list" },
    { action: "create", email: "x@y.co", password: "password1" },
    { action: "update", userId: OTHER, role: "admin" },
  ]) {
    const res = await call(h, body, "user-jwt");
    assert.equal(res.status, 403);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
  }
  assert.deepEqual(calls, []);
});

test("admin can list / create / update", async () => {
  const calls: string[] = [];
  const h = createHandler(makeDeps(calls));
  const list = await call(h, { action: "list" }, "admin-jwt");
  assert.equal(list.status, 200);
  assert.equal((await list.json()).users.length, 1);
  assert.equal((await call(h, { action: "create", email: "X@Y.co", password: "password1" }, "admin-jwt")).status, 201);
  assert.equal((await call(h, { action: "update", userId: OTHER, password: "password2" }, "admin-jwt")).status, 200);
  assert.deepEqual(calls, ["list", "create", "update"]);
});

test("validation errors are 400 with a message; deps errors keep their status", async () => {
  const h = createHandler(makeDeps());
  assert.equal((await call(h, "{not json", "admin-jwt")).status, 400);
  assert.equal((await call(h, { action: "drop" }, "admin-jwt")).status, 400);
  const bad = await call(h, { action: "create", email: "nope", password: "password1" }, "admin-jwt");
  assert.equal(bad.status, 400);
  assert.match((await bad.json()).error, /Email/);
  const missing = await call(h, { action: "update", userId: "99999999-9999-4999-8999-999999999999", role: "user" }, "admin-jwt");
  assert.equal(missing.status, 404);
});

test("admin cannot demote themselves", async () => {
  const res = await call(createHandler(makeDeps()), { action: "update", userId: ADMIN, role: "user" }, "admin-jwt");
  assert.equal(res.status, 400);
});

test("only POST", async () => {
  assert.equal((await call(createHandler(makeDeps()), undefined, "admin-jwt", "GET")).status, 405);
});

test("parseRequest rules", () => {
  assert.equal(parseRequest(null).ok, false);
  assert.equal(parseRequest({ action: "create", email: "a@b.co", password: "short" }).ok, false);
  assert.equal(parseRequest({ action: "create", email: "a@b.co", password: "password1", role: "root" }).ok, false);
  assert.equal(parseRequest({ action: "update", userId: "not-a-uuid", role: "user" }).ok, false);
  assert.equal(parseRequest({ action: "update", userId: OTHER }).ok, false); // nothing to update
  assert.equal(parseRequest({ action: "list", perPage: 100000 }).ok, false);
  const ok = parseRequest({ action: "create", email: " A@B.co ", password: "password1", metadata: { full_name: "A" } });
  assert.ok(ok.ok && ok.value.action === "create" && ok.value.email === "a@b.co" && ok.value.role === "user");
});
