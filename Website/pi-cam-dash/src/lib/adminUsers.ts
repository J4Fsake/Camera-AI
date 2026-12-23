import { supabase } from "@/integrations/supabase/client";

/**
 * Admin user management goes through the `admin-users` Edge Function (supabase/functions/admin-users),
 * which checks the caller is an admin and holds the service-role key. The browser must never call
 * the GoTrue admin API directly.
 */

export interface AdminUser {
  id: string;
  email: string | null;
  created_at: string;
  last_sign_in_at: string | null;
  user_metadata: Record<string, unknown>;
  roles: ("admin" | "user")[];
}

type Role = "admin" | "user";

async function invoke<T>(body: Record<string, unknown>): Promise<T> {
  const { data, error } = await supabase.functions.invoke("admin-users", { body });
  if (error) {
    // FunctionsHttpError keeps the Response in `context`; our function answers { error: "<message>" }.
    let message = error.message;
    const context = (error as { context?: unknown }).context;
    if (context instanceof Response) {
      try {
        const payload = await context.clone().json();
        if (typeof payload?.error === "string") message = payload.error;
      } catch {
        /* non-JSON error body: keep the generic message */
      }
    }
    throw new Error(message);
  }
  return data as T;
}

export async function listAdminUsers(): Promise<AdminUser[]> {
  const { users } = await invoke<{ users: AdminUser[] }>({ action: "list" });
  return users;
}

export async function createAdminUser(input: {
  email: string;
  password: string;
  metadata?: Record<string, unknown>;
  role?: Role;
}): Promise<AdminUser> {
  const { user } = await invoke<{ user: AdminUser }>({ action: "create", ...input });
  return user;
}

export async function updateAdminUser(
  userId: string,
  changes: {
    email?: string;
    password?: string;
    metadata?: Record<string, unknown>;
    role?: Role;
  }
): Promise<AdminUser> {
  const { user } = await invoke<{ user: AdminUser }>({ action: "update", userId, ...changes });
  return user;
}
