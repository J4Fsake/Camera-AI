// Edge Function `admin-users`: admin-only user management (list / create / update).
//
// The browser used to call `supabase.auth.admin.*`, which needs the service_role key and therefore
// cannot work (or is a leak) client-side. Now the browser sends its own session JWT here; the
// function verifies it, checks `has_role(uid, 'admin')`, and only then uses the service-role client
// that Supabase injects into the function environment. The key never leaves the function.
//
// Deploy / secrets: see "Admin Edge Function" in CLAUDE.md.

import { createClient } from "npm:@supabase/supabase-js@2";
import { createHandler, type AdminUser, HttpError } from "./handler.ts";
import type { Role } from "./validate.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
// Injected by the platform into every function; not a user-set secret.
const SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
// Optional: restrict CORS to the website origin (e.g. https://cam.example.com). Default "*" is safe
// here because auth is a bearer token, not a cookie.
const ALLOWED_ORIGIN = Deno.env.get("ADMIN_ALLOWED_ORIGIN") ?? "*";

const admin = createClient(SUPABASE_URL, SERVICE_ROLE_KEY, {
  auth: { persistSession: false, autoRefreshToken: false },
});

async function rolesOf(userIds: string[]): Promise<Map<string, Role[]>> {
  const map = new Map<string, Role[]>();
  if (userIds.length === 0) return map;
  const { data, error } = await admin.from("user_roles").select("user_id, role").in("user_id", userIds);
  if (error) throw error;
  for (const row of data ?? []) {
    map.set(row.user_id, [...(map.get(row.user_id) ?? []), row.role as Role]);
  }
  return map;
}

// deno-lint-ignore no-explicit-any
function toAdminUser(u: any, roles: Role[]): AdminUser {
  return {
    id: u.id,
    email: u.email ?? null,
    created_at: u.created_at,
    last_sign_in_at: u.last_sign_in_at ?? null,
    user_metadata: u.user_metadata ?? {},
    roles,
  };
}

// Replace the user's role set with exactly one role. Insert first so a failure never leaves the
// user with no role at all.
async function setRole(userId: string, role: Role) {
  const { error: insErr } = await admin
    .from("user_roles")
    .upsert({ user_id: userId, role }, { onConflict: "user_id,role" });
  if (insErr) throw insErr;
  const { error: delErr } = await admin.from("user_roles").delete().eq("user_id", userId).neq("role", role);
  if (delErr) throw delErr;
}

// deno-lint-ignore no-explicit-any
function authError(error: any): HttpError {
  const msg = String(error?.message ?? "");
  if (/already|registered|exists/i.test(msg)) return new HttpError(409, "Email đã được sử dụng");
  if (/not found/i.test(msg)) return new HttpError(404, "Không tìm thấy người dùng");
  if (/password/i.test(msg)) return new HttpError(400, msg);
  return new HttpError(400, "Không thể thực hiện yêu cầu");
}

const handler = createHandler(
  {
    async getCallerId(jwt) {
      const { data, error } = await admin.auth.getUser(jwt);
      return error || !data.user ? null : data.user.id;
    },

    async isAdmin(userId) {
      const { data, error } = await admin.rpc("has_role", { _user_id: userId, _role: "admin" });
      if (error) throw error;
      return data === true;
    },

    async listUsers(page, perPage) {
      const { data, error } = await admin.auth.admin.listUsers({ page, perPage });
      if (error) throw authError(error);
      const roles = await rolesOf(data.users.map((u) => u.id));
      return data.users.map((u) => toAdminUser(u, roles.get(u.id) ?? []));
    },

    async createUser(req) {
      const { data, error } = await admin.auth.admin.createUser({
        email: req.email,
        password: req.password,
        email_confirm: true,
        user_metadata: req.metadata,
      });
      if (error) throw authError(error);
      // The signup trigger already added the default 'user' role; adjust only if admin was asked for.
      try {
        if (req.role !== "user") await setRole(data.user.id, req.role);
      } catch (e) {
        // Don't leave a half-created account behind.
        await admin.auth.admin.deleteUser(data.user.id);
        throw e;
      }
      const roles = await rolesOf([data.user.id]);
      return toAdminUser(data.user, roles.get(data.user.id) ?? []);
    },

    async updateUser(req) {
      const attrs: Record<string, unknown> = {};
      if (req.email !== undefined) {
        attrs.email = req.email;
        attrs.email_confirm = true;
      }
      if (req.password !== undefined) attrs.password = req.password;
      if (req.metadata !== undefined) attrs.user_metadata = req.metadata;

      let user;
      if (Object.keys(attrs).length > 0) {
        const { data, error } = await admin.auth.admin.updateUserById(req.userId, attrs);
        if (error) throw authError(error);
        user = data.user;
      } else {
        const { data, error } = await admin.auth.admin.getUserById(req.userId);
        if (error) throw authError(error);
        user = data.user;
      }
      if (req.role !== undefined) await setRole(req.userId, req.role);
      const roles = await rolesOf([req.userId]);
      return toAdminUser(user, roles.get(req.userId) ?? []);
    },
  },
  ALLOWED_ORIGIN,
);

Deno.serve(handler);
