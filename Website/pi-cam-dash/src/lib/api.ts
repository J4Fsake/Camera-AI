import { supabase } from "@/integrations/supabase/client";

/**
 * Client for the CameraServer API.
 *
 * `cameras.stream_url` stores the server *base URL* (e.g. `http://192.168.1.10:8000`). Older rows may
 * still hold a full stream URL (`.../stream`, `.../video_stream?...`); `serverBaseUrl` strips that so
 * every page builds endpoint URLs the same way.
 *
 * Every call carries the user's Supabase access token as `Authorization: Bearer`. `<img>`/`<video>`
 * cannot send headers, so they get short-lived tokens from `getStreamUrl` / `getPlaybackToken`.
 */

export interface ServerCamera {
  id: string;
  stream_url: string;
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function serverBaseUrl(streamUrl: string): string {
  const raw = (streamUrl || "").trim();
  if (!raw) throw new ApiError(0, "Camera chưa có địa chỉ server");
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new ApiError(0, `Địa chỉ server không hợp lệ: ${raw}`);
  }
  // Drop a legacy stream path and any query/hash; keep a base path (reverse proxy under /api etc.).
  const path = url.pathname.replace(/\/(video_)?stream(\/.*)?$/, "").replace(/\/+$/, "");
  return `${url.origin}${path}`;
}

async function accessToken(): Promise<string> {
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session?.access_token) throw new ApiError(401, "Phiên đăng nhập đã hết hạn");
  return session.access_token;
}

/** `fetch` against the camera's server with the user's bearer token. Throws ApiError on non-2xx. */
export async function apiFetch(
  camera: Pick<ServerCamera, "stream_url">,
  path: string,
  init: RequestInit = {}
): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${await accessToken()}`);
  const url = `${serverBaseUrl(camera.stream_url)}${path.startsWith("/") ? path : `/${path}`}`;
  const response = await fetch(url, { ...init, headers });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.clone().json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // not JSON
    }
    throw new ApiError(response.status, `${response.status} ${detail}`.trim());
  }
  return response;
}

/** POST a JSON body and parse the JSON answer. */
export async function apiPost<T = unknown>(
  camera: Pick<ServerCamera, "stream_url">,
  path: string,
  body?: unknown
): Promise<T> {
  const response = await apiFetch(camera, path, {
    method: "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return (await response.json()) as T;
}

export interface StreamSession {
  /** Absolute URL for `<img src>`. */
  url: string;
  /** Pass to `closeStream` when leaving the page. */
  token: string;
}

/** Fresh live-view URL. The token only has to be used within ~60 s; an open stream keeps running. */
export async function getStreamUrl(camera: ServerCamera): Promise<StreamSession> {
  const data = await apiPost<{ token: string; stream_url: string }>(
    camera,
    `/cameras/${encodeURIComponent(camera.id)}/stream-token`
  );
  return { url: `${serverBaseUrl(camera.stream_url)}${data.stream_url}`, token: data.token };
}

export async function closeStream(camera: ServerCamera, token: string): Promise<void> {
  await apiPost(camera, "/close_stream", { token });
}

/** Token for `<video src=".../play_video?...&token=">`; `expires_in` is in seconds. */
export async function getPlaybackToken(
  camera: ServerCamera
): Promise<{ token: string; expires_in: number }> {
  return apiPost(camera, `/cameras/${encodeURIComponent(camera.id)}/playback-token`);
}

export function playVideoUrl(camera: ServerCamera, filename: string, token: string): string {
  const params = new URLSearchParams({ camera_id: camera.id, filename, token });
  return `${serverBaseUrl(camera.stream_url)}/play_video?${params.toString()}`;
}

/** Create or rotate the camera's device token. The plaintext is only returned this once. */
export async function createDeviceToken(camera: ServerCamera): Promise<string> {
  const data = await apiPost<{ device_token: string }>(
    camera,
    `/cameras/${encodeURIComponent(camera.id)}/device-token`
  );
  return data.device_token;
}

export interface CameraStatus {
  camera_id: string;
  /** `active`: frames arriving; `idle`: camera disconnected or silent; `offline`: server has no recorder. */
  state: "active" | "idle" | "offline";
  online: boolean;
  connected: boolean;
  last_frame_age_seconds: number | null;
  fps: number;
  viewers: number;
}

/** Live state of the camera as seen by the server (the camera websocket), not by this browser. */
export async function getCameraStatus(camera: ServerCamera): Promise<CameraStatus> {
  const response = await apiFetch(camera, `/cameras/${encodeURIComponent(camera.id)}/status`);
  return (await response.json()) as CameraStatus;
}

/**
 * Tell every server the user's cameras point to that their notification accounts changed (the server
 * caches them per user for ~60 s). One call per distinct server; returns how many servers succeeded.
 * Throws only if every server failed.
 */
export async function refreshNotificationAccounts(
  cameras: Pick<ServerCamera, "stream_url">[]
): Promise<number> {
  const servers = new Map<string, Pick<ServerCamera, "stream_url">>();
  for (const camera of cameras) {
    try {
      servers.set(serverBaseUrl(camera.stream_url), camera);
    } catch {
      // camera without a valid server URL: nothing to refresh
    }
  }
  if (servers.size === 0) return 0;
  const results = await Promise.allSettled(
    [...servers.values()].map((camera) => apiPost(camera, "/notification-accounts/refresh"))
  );
  const ok = results.filter((r) => r.status === "fulfilled").length;
  if (ok === 0) {
    const first = results.find((r): r is PromiseRejectedResult => r.status === "rejected");
    throw first?.reason instanceof Error ? first.reason : new ApiError(0, "Không gọi được server");
  }
  return ok;
}
