// Pure input validation for the admin-users Edge Function. No Deno or network imports, so it can be
// unit-tested with plain Node (`node --experimental-strip-types --test`) as well as with Deno.

export type Role = "admin" | "user";

export type AdminRequest =
  | { action: "list"; page: number; perPage: number }
  | {
      action: "create";
      email: string;
      password: string;
      metadata: Record<string, unknown>;
      role: Role;
    }
  | {
      action: "update";
      userId: string;
      email?: string;
      password?: string;
      metadata?: Record<string, unknown>;
      role?: Role;
    };

export type ParseResult =
  | { ok: true; value: AdminRequest }
  | { ok: false; error: string };

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
export const MIN_PASSWORD_LENGTH = 8;
const MAX_PASSWORD_LENGTH = 72; // bcrypt limit used by GoTrue
const MAX_METADATA_BYTES = 4096;
const MAX_PER_PAGE = 200;

const fail = (error: string): ParseResult => ({ ok: false, error });

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function parseEmail(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const email = v.trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE.test(email) ? email : null;
}

function parsePassword(v: unknown): string | null {
  if (typeof v !== "string") return null;
  return v.length >= MIN_PASSWORD_LENGTH && v.length <= MAX_PASSWORD_LENGTH ? v : null;
}

function parseRole(v: unknown): Role | null {
  return v === "admin" || v === "user" ? v : null;
}

function parseMetadata(v: unknown): Record<string, unknown> | null {
  if (!isPlainObject(v)) return null;
  if (JSON.stringify(v).length > MAX_METADATA_BYTES) return null;
  return v;
}

function parsePositiveInt(v: unknown, fallback: number, max: number): number | null {
  if (v === undefined || v === null) return fallback;
  if (typeof v !== "number" || !Number.isInteger(v) || v < 1 || v > max) return null;
  return v;
}

export function parseRequest(body: unknown): ParseResult {
  if (!isPlainObject(body)) return fail("Body phải là một JSON object");

  switch (body.action) {
    case "list": {
      const page = parsePositiveInt(body.page, 1, 100000);
      const perPage = parsePositiveInt(body.perPage, 200, MAX_PER_PAGE);
      if (page === null) return fail("page phải là số nguyên dương");
      if (perPage === null) return fail(`perPage phải là số nguyên từ 1 đến ${MAX_PER_PAGE}`);
      return { ok: true, value: { action: "list", page, perPage } };
    }

    case "create": {
      const email = parseEmail(body.email);
      if (!email) return fail("Email không hợp lệ");
      const password = parsePassword(body.password);
      if (!password) {
        return fail(`Mật khẩu phải dài từ ${MIN_PASSWORD_LENGTH} đến ${MAX_PASSWORD_LENGTH} ký tự`);
      }
      let metadata: Record<string, unknown> = {};
      if (body.metadata !== undefined) {
        const m = parseMetadata(body.metadata);
        if (!m) return fail("metadata phải là object nhỏ hơn 4 KB");
        metadata = m;
      }
      let role: Role = "user";
      if (body.role !== undefined) {
        const r = parseRole(body.role);
        if (!r) return fail("role phải là 'admin' hoặc 'user'");
        role = r;
      }
      return { ok: true, value: { action: "create", email, password, metadata, role } };
    }

    case "update": {
      if (typeof body.userId !== "string" || !UUID_RE.test(body.userId)) {
        return fail("userId phải là UUID");
      }
      const value: AdminRequest = { action: "update", userId: body.userId.toLowerCase() };
      if (body.email !== undefined) {
        const email = parseEmail(body.email);
        if (!email) return fail("Email không hợp lệ");
        value.email = email;
      }
      if (body.password !== undefined) {
        const password = parsePassword(body.password);
        if (!password) {
          return fail(`Mật khẩu phải dài từ ${MIN_PASSWORD_LENGTH} đến ${MAX_PASSWORD_LENGTH} ký tự`);
        }
        value.password = password;
      }
      if (body.metadata !== undefined) {
        const m = parseMetadata(body.metadata);
        if (!m) return fail("metadata phải là object nhỏ hơn 4 KB");
        value.metadata = m;
      }
      if (body.role !== undefined) {
        const r = parseRole(body.role);
        if (!r) return fail("role phải là 'admin' hoặc 'user'");
        value.role = r;
      }
      if (
        value.email === undefined &&
        value.password === undefined &&
        value.metadata === undefined &&
        value.role === undefined
      ) {
        return fail("Không có trường nào để cập nhật");
      }
      return { ok: true, value };
    }

    default:
      return fail("action phải là 'list', 'create' hoặc 'update'");
  }
}
