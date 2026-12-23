import { supabase } from "@/integrations/supabase/client";
import { liveSessionFromResponse, type LiveSession, type StreamTokenResponse } from "@/lib/liveSession";

export type { LiveSession, LiveSources } from "@/lib/liveSession";

/**
 * Client for the CameraServer API, and the only place that builds server URLs.
 *
 * The base URL is one global setting, `VITE_API_BASE_URL` (docs/adr/0004-api-base-url.md): one server
 * serves every camera. `cameras.stream_url` is no longer read.
 *
 * Every call carries the user's Supabase access token as `Authorization: Bearer`. `<img>`/`<video>`
 * cannot send headers, so they get short-lived tokens from `getStreamUrl` / `getPlaybackUrl`.
 */

/** What the API needs to know about a camera. */
export interface ServerCamera {
  id: string;
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const DEV_DEFAULT_API_BASE_URL = "http://localhost:8000";

/** `VITE_API_BASE_URL` without query, hash or trailing `/`; a path prefix (reverse proxy) is kept. */
export function apiBaseUrl(): string {
  let raw = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "").trim();
  if (!raw && import.meta.env.DEV) raw = DEV_DEFAULT_API_BASE_URL;
  if (!raw) throw new ApiError(0, "Chưa cấu hình VITE_API_BASE_URL (địa chỉ CameraServer)");
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new ApiError(0, `VITE_API_BASE_URL không hợp lệ: ${raw}`);
  }
  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}

/** Absolute URL of a server path (`/video_days`). Paths the server returns may already be absolute. */
export function apiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  return `${apiBaseUrl()}${path.startsWith("/") ? path : `/${path}`}`;
}

async function accessToken(): Promise<string> {
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (!session?.access_token) throw new ApiError(401, "Phiên đăng nhập đã hết hạn");
  return session.access_token;
}

/** `fetch` against the server with the user's bearer token. Throws ApiError on non-2xx. */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${await accessToken()}`);
  const response = await fetch(apiUrl(path), { ...init, headers });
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
export async function apiPost<T = unknown>(path: string, body?: unknown): Promise<T> {
  const response = await apiFetch(path, {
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
    `/cameras/${encodeURIComponent(camera.id)}/stream-token`
  );
  return { url: apiUrl(data.stream_url), token: data.token };
}

/**
 * Fresh live-view session (P2-4): one short-lived stream token (~60 s to *open* a connection; open ones
 * keep running) and the sources to try in order (WHEP → LL-HLS → MJPEG). Fetch a new one per reconnect.
 */
export async function getLiveSession(camera: ServerCamera): Promise<LiveSession> {
  const requestedAt = Date.now();
  const data = await apiPost<StreamTokenResponse>(`/cameras/${encodeURIComponent(camera.id)}/stream-token`);
  return liveSessionFromResponse(apiBaseUrl(), data, requestedAt);
}

export async function closeStream(token: string): Promise<void> {
  await apiPost("/close_stream", { token });
}

export type RecordingMode = "media_server" | "legacy_ws";

export interface RecordingRange {
  /** Epoch seconds. */
  start: number;
  end: number;
}

export interface Recordings {
  /** Where the server records: tells nothing the website must act on, except what it can delete. */
  mode: RecordingMode;
  ranges: RecordingRange[];
  /** Longest video one playback URL covers. */
  chunkMaxSeconds: number;
}

interface RecordingsResponse {
  mode: RecordingMode;
  ranges: { start: string; end: string }[];
  chunk_max_seconds: number;
}

/** Time spans with recorded video between `from` and `to` (both optional), oldest first. */
export async function getRecordings(
  camera: ServerCamera,
  from?: Date,
  to?: Date
): Promise<Recordings> {
  const params = new URLSearchParams();
  if (from) params.set("from", from.toISOString());
  if (to) params.set("to", to.toISOString());
  const qs = params.toString();
  const query = qs ? `?${qs}` : "";
  const response = await apiFetch(`/cameras/${encodeURIComponent(camera.id)}/recordings${query}`);
  const data = (await response.json()) as RecordingsResponse;
  return {
    mode: data.mode,
    chunkMaxSeconds: data.chunk_max_seconds,
    ranges: data.ranges.map((r) => ({ start: Date.parse(r.start) / 1000, end: Date.parse(r.end) / 1000 })),
  };
}

export interface PlaybackChunk {
  /** Absolute URL for `<video src>` (carries a short-lived playback token). */
  url: string;
  /** Epoch seconds the media at `offsetSeconds` corresponds to; later than asked when it fell in a gap. */
  start: number;
  /** Seconds of video the URL covers after `offsetSeconds`. */
  durationSeconds: number;
  /** Seek here after the video loads (0 when the server cuts the video at `start` itself). */
  offsetSeconds: number;
  /** Seconds until the URL's token expires. */
  expiresIn: number;
}

/**
 * URL that plays from `start` (epoch seconds). The server cuts the video there (or says where to seek),
 * so seeking is one call; when the video ends, ask again for `start + durationSeconds`.
 */
export async function getPlaybackUrl(
  camera: ServerCamera,
  start: number,
  durationSeconds?: number
): Promise<PlaybackChunk> {
  const params = new URLSearchParams({ start: new Date(start * 1000).toISOString() });
  if (durationSeconds !== undefined) params.set("duration", String(durationSeconds));
  const response = await apiFetch(
    `/cameras/${encodeURIComponent(camera.id)}/playback-url?${params.toString()}`
  );
  const data = (await response.json()) as {
    url: string;
    start: string;
    duration_seconds: number;
    offset_seconds: number;
    expires_in: number;
  };
  return {
    url: apiUrl(data.url),
    start: Date.parse(data.start) / 1000,
    durationSeconds: data.duration_seconds,
    offsetSeconds: data.offset_seconds,
    expiresIn: data.expires_in,
  };
}

/** Create or rotate the camera's device token. The plaintext is only returned this once. */
export async function createDeviceToken(camera: ServerCamera): Promise<string> {
  const data = await apiPost<{ device_token: string }>(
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
  /** media_server mode (P2-4): state comes from MediaMTX's path, `ai` from the newest detections entry. */
  source?: "mediamtx";
  bitrate_kbps?: number | null;
  ai?: { active: boolean; fps: number; last_detection_age_seconds: number | null } | null;
}

/** Live state of the camera as seen by the server (the camera websocket), not by this browser. */
export async function getCameraStatus(camera: ServerCamera): Promise<CameraStatus> {
  const response = await apiFetch(`/cameras/${encodeURIComponent(camera.id)}/status`);
  return (await response.json()) as CameraStatus;
}

export interface EventDescription {
  person_visible?: boolean;
  clothing?: string;
  carrying?: string;
  action?: string;
  description?: string;
}

export interface EventSearchFilter {
  camera_ids: string[];
  time_from: string | null;
  time_to: string | null;
  time_of_day_from: string | null;
  time_of_day_to: string | null;
  zone_names: string[];
  identity: string | null;
  text_terms: string[];
}

export interface EventSearchResult {
  id: string;
  camera_id: string;
  camera_name: string;
  started_at: string;
  zone_names: string[];
  identity_name: string | null;
  description: EventDescription | null;
  /** Absolute URL for `<img src>` (short-lived token), null when the event has no snapshot. */
  snapshotUrl: string | null;
  /** Epoch seconds of the event, for the playback page. */
  playbackAt: number | null;
}

export interface EventSearchResponse {
  query: string;
  timezone: string;
  /** What the model understood (times in the user's timezone): show it so the user can check. */
  filter: EventSearchFilter;
  notes: string[];
  results: EventSearchResult[];
  usage: { model: string; input_tokens: number; output_tokens: number; cost_usd: number };
}

/**
 * Natural-language search over the user's own events (`POST /events/search`, P5-1). The server turns the
 * question into a filter with Claude; the browser's timezone is sent so "hôm qua" / "sau 10 giờ tối" mean
 * the user's clock.
 */
export async function searchEvents(query: string, limit?: number): Promise<EventSearchResponse> {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const data = await apiPost<
    Omit<EventSearchResponse, "results"> & {
      results: (Omit<EventSearchResult, "snapshotUrl" | "playbackAt"> & {
        snapshot_url: string | null;
        playback: { at: number | null };
      })[];
    }
  >("/events/search", { query, timezone, limit });
  return {
    ...data,
    results: data.results.map(({ snapshot_url, playback, ...rest }) => ({
      ...rest,
      snapshotUrl: snapshot_url ? apiUrl(snapshot_url) : null,
      playbackAt: playback?.at ?? null,
    })),
  };
}

/** Tell the server the user's notification accounts changed (it caches them per user for ~60 s). */
export async function refreshNotificationAccounts(): Promise<void> {
  await apiPost("/notification-accounts/refresh");
}
