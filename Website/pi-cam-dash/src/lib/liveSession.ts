/**
 * Live-view session (P2-4): the answer of `POST /cameras/{id}/stream-token` turned into absolute URLs.
 * No Supabase import here, so the bench harness (bench/live.html) can use it with its own token.
 */

/** Where the browser can watch a camera (P2-4); absolute URLs, `null` = not offered by this server. */
export interface LiveSources {
  /** WebRTC/WHEP endpoint on MediaMTX (media_server mode). */
  whep_url: string | null;
  /** LL-HLS playlist on MediaMTX (media_server mode). */
  hls_url: string | null;
  /** MJPEG for `<img src>` (legacy_ws mode; boxes already drawn by the server). */
  mjpeg_url: string | null;
  /** Overlay websocket (`ws(s)://…/ws/detections/<id>?token=`), media_server mode with Redis only. */
  detections_ws: string | null;
}

export interface LiveSession {
  token: string;
  /** `Date.now()` value after which the token no longer opens new connections. */
  expiresAt: number;
  pipelineMode: "legacy_ws" | "media_server";
  sources: LiveSources;
}

export function absoluteUrl(base: string, path: string | null | undefined, ws = false): string | null {
  if (!path) return null;
  const url = new URL(path, `${base}/`);
  if (ws) url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}

export interface StreamTokenResponse {
  token: string;
  expires_in: number;
  stream_url: string;
  pipeline_mode?: "legacy_ws" | "media_server";
  live?: Partial<LiveSources>;
}

/** `POST /cameras/{id}/stream-token` answer → `LiveSession` (relative paths resolved against `base`). */
export function liveSessionFromResponse(base: string, data: StreamTokenResponse, requestedAt: number): LiveSession {
  // Servers older than P2-4 only know MJPEG.
  const live = data.live ?? { mjpeg_url: data.stream_url };
  return {
    token: data.token,
    expiresAt: requestedAt + data.expires_in * 1000,
    pipelineMode: data.pipeline_mode ?? "legacy_ws",
    sources: {
      whep_url: absoluteUrl(base, live.whep_url),
      hls_url: absoluteUrl(base, live.hls_url),
      mjpeg_url: absoluteUrl(base, live.mjpeg_url),
      detections_ws: absoluteUrl(base, live.detections_ws, true),
    },
  };
}

