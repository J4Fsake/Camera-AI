// Request handling for admin-users with every side effect injected (`Deps`), so the 401/403/400
// paths and CORS can be unit-tested without Supabase. index.ts wires the real implementation.

import { type AdminRequest, parseRequest, type Role } from "./validate.ts";

export interface AdminUser {
  id: string;
  email: string | null;
  created_at: string;
  last_sign_in_at: string | null;
  user_metadata: Record<string, unknown>;
  roles: Role[];
}

export interface Deps {
  /** Verify the caller's access token; return the user id, or null if invalid/expired. */
  getCallerId(jwt: string): Promise<string | null>;
  /** `public.has_role(uid, 'admin')`. */
  isAdmin(userId: string): Promise<boolean>;
  listUsers(page: number, perPage: number): Promise<AdminUser[]>;
  createUser(req: Extract<AdminRequest, { action: "create" }>): Promise<AdminUser>;
  updateUser(req: Extract<AdminRequest, { action: "update" }>): Promise<AdminUser>;
}

/** Thrown by Deps to surface a clean message/status to the caller (e.g. duplicate email). */
export class HttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const MAX_BODY_BYTES = 16 * 1024;

export function corsHeaders(allowedOrigin = "*"): Record<string, string> {
  return {
    "Access-Control-Allow-Origin": allowedOrigin,
    "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
}

export function createHandler(deps: Deps, allowedOrigin = "*") {
  const cors = corsHeaders(allowedOrigin);
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { ...cors, "Content-Type": "application/json" },
    });

  return async (req: Request): Promise<Response> => {
    // Preflight carries no Authorization header by design, so answer it before the auth check.
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (req.method !== "POST") return json(405, { error: "Chỉ hỗ trợ POST" });

    const match = /^Bearer\s+(\S+)$/i.exec(req.headers.get("Authorization") ?? "");
    if (!match) return json(401, { error: "Thiếu access token" });
    const callerId = await deps.getCallerId(match[1]);
    if (!callerId) return json(401, { error: "Access token không hợp lệ hoặc đã hết hạn" });
    if (!(await deps.isAdmin(callerId))) return json(403, { error: "Chỉ admin mới được dùng chức năng này" });

    const raw = await req.text();
    if (raw.length > MAX_BODY_BYTES) return json(413, { error: "Body quá lớn" });
    let body: unknown;
    try {
      body = JSON.parse(raw);
    } catch {
      return json(400, { error: "Body không phải JSON hợp lệ" });
    }
    const parsed = parseRequest(body);
    if (!parsed.ok) return json(400, { error: parsed.error });
    const request = parsed.value;

    // An admin demoting themselves could lock everyone out of the admin page.
    if (request.action === "update" && request.userId === callerId && request.role === "user") {
      return json(400, { error: "Không thể tự hạ quyền admin của chính mình" });
    }

    try {
      switch (request.action) {
        case "list":
          return json(200, { users: await deps.listUsers(request.page, request.perPage) });
        case "create":
          return json(201, { user: await deps.createUser(request) });
        case "update":
          return json(200, { user: await deps.updateUser(request) });
      }
    } catch (e) {
      if (e instanceof HttpError) return json(e.status, { error: e.message });
      console.error("admin-users failed", e);
      return json(500, { error: "Lỗi máy chủ nội bộ" });
    }
  };
}
