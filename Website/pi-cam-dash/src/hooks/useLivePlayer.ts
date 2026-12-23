import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import type { LiveSession } from "@/lib/liveSession";
import { connectWhep } from "@/lib/whep";

/**
 * Live video with a fallback chain (P2-4): WebRTC/WHEP → LL-HLS (hls.js) → MJPEG (legacy_ws servers).
 *
 * Every (re)connect fetches a fresh `LiveSession` (stream tokens only *open* connections for ~60 s), so a
 * reconnect after minutes never uses an expired token. A transport that never shows a first frame
 * falls through to the next one; a transport that played and then dropped restarts the chain from the
 * top (WebRTC again) after a short backoff. Backoff doubles from 1 s to 15 s while nothing plays.
 */

export type Transport = "webrtc" | "hls" | "mjpeg";

export interface LivePlayerState {
  transport: Transport | null;
  status: "idle" | "connecting" | "playing" | "retrying" | "unavailable";
  error: string | null;
}

const FIRST_FRAME_TIMEOUT_MS: Record<Transport, number> = { webrtc: 10000, hls: 20000, mjpeg: 10000 };
const STALL_TIMEOUT_MS = 8000;
const BACKOFF_MAX_MS = 15000;
// Refresh the session before a transport attempt if it would expire within this margin.
const TOKEN_MARGIN_MS = 15000;
// While HLS plays, every playlist/part request is authorized by MediaMTX: keep the token fresh.
const HLS_TOKEN_REFRESH_MS = 20000;

interface Attempt {
  /** Resolves with a reason when the playing transport stops. */
  ended: Promise<string>;
  stop: () => void;
}

function delay(ms: number, signal: AbortSignal, wake: { current: (() => void) | null }): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", done);
      if (wake.current === done) wake.current = null;
      resolve();
    };
    const timer = window.setTimeout(done, ms);
    signal.addEventListener("abort", done);
    wake.current = done;
  });
}

function once(fn: () => void): () => void {
  let done = false;
  return () => {
    if (done) return;
    done = true;
    fn();
  };
}

function backoffMs(attempt: number): number {
  const base = Math.min(BACKOFF_MAX_MS, 1000 * 2 ** attempt);
  return base * (0.8 + Math.random() * 0.4);
}

/** Resolves when the element shows a first frame, rejects after `timeoutMs` or on `error`. */
function waitFirstFrame(video: HTMLVideoElement, timeoutMs: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const cleanup = () => {
      window.clearTimeout(timer);
      video.removeEventListener("loadeddata", onData);
      video.removeEventListener("error", onError);
      signal.removeEventListener("abort", onAbort);
    };
    const onData = () => {
      cleanup();
      resolve();
    };
    const onError = () => {
      cleanup();
      reject(new Error("video error"));
    };
    const onAbort = () => {
      cleanup();
      reject(new DOMException("aborted", "AbortError"));
    };
    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("no video frame"));
    }, timeoutMs);
    if (video.readyState >= 2) {
      cleanup();
      resolve();
      return;
    }
    video.addEventListener("loadeddata", onData);
    video.addEventListener("error", onError);
    signal.addEventListener("abort", onAbort);
  });
}

/** Ends when `currentTime` stops advancing for STALL_TIMEOUT_MS (frozen stream, dead peer). */
function stallWatch(video: HTMLVideoElement, onStall: () => void): () => void {
  let last = video.currentTime;
  let lastChange = Date.now();
  const timer = window.setInterval(() => {
    if (video.currentTime !== last) {
      last = video.currentTime;
      lastChange = Date.now();
    } else if (Date.now() - lastChange > STALL_TIMEOUT_MS) {
      window.clearInterval(timer);
      onStall();
    }
  }, 1000);
  return () => window.clearInterval(timer);
}

export function useLivePlayer({
  getSession,
  videoRef,
  enabled = true,
}: {
  getSession: () => Promise<LiveSession>;
  videoRef: RefObject<HTMLVideoElement>;
  enabled?: boolean;
}) {
  const [state, setState] = useState<LivePlayerState>({ transport: null, status: "idle", error: null });
  const [mjpegUrl, setMjpegUrl] = useState<string | null>(null);
  const getSessionRef = useRef(getSession);
  getSessionRef.current = getSession;
  const wakeRef = useRef<(() => void) | null>(null);
  // <img> load/error callbacks for the MJPEG attempt (the element lives in LiveVideo).
  const mjpegWaiter = useRef<{ load: () => void; error: () => void } | null>(null);

  /** Skip the current backoff wait (e.g. the camera just came online). */
  const reconnectNow = useCallback(() => wakeRef.current?.(), []);

  const onMjpegLoad = useCallback(() => mjpegWaiter.current?.load(), []);
  const onMjpegError = useCallback(() => mjpegWaiter.current?.error(), []);

  useEffect(() => {
    if (!enabled) return;
    const ctrl = new AbortController();
    const signal = ctrl.signal;
    const mountedVideo = videoRef.current;
    let current: Attempt | null = null;

    const freshSession = async (session: LiveSession | null): Promise<LiveSession> =>
      session && session.expiresAt - Date.now() > TOKEN_MARGIN_MS ? session : getSessionRef.current();

    const tryWebrtc = async (session: LiveSession): Promise<Attempt> => {
      const video = videoRef.current;
      if (!video || !session.sources.whep_url) throw new Error("no WHEP source");
      let reportEnd: (reason: string) => void = () => undefined;
      const ended = new Promise<string>((resolve) => (reportEnd = resolve));
      const whep = await connectWhep(session.sources.whep_url, session.token, {
        signal,
        onFailure: (reason) => reportEnd(reason),
      });
      video.srcObject = whep.stream;
      video.muted = true;
      video.play().catch(() => undefined);
      let stopWatch = () => undefined as void;
      const stop = () => {
        stopWatch();
        whep.close();
        if (video.srcObject === whep.stream) video.srcObject = null;
      };
      try {
        await waitFirstFrame(video, FIRST_FRAME_TIMEOUT_MS.webrtc, signal);
      } catch (error) {
        stop();
        throw error;
      }
      stopWatch = stallWatch(video, () => reportEnd("stalled"));
      return { ended, stop };
    };

    const tryHls = async (session: LiveSession): Promise<Attempt> => {
      const video = videoRef.current;
      const url = session.sources.hls_url;
      if (!video || !url) throw new Error("no HLS source");
      let token = session.token;
      let reportEnd: (reason: string) => void = () => undefined;
      const ended = new Promise<string>((resolve) => (reportEnd = resolve));
      const { default: Hls } = await import("hls.js");
      let destroy: () => void;
      if (Hls.isSupported()) {
        const hls = new Hls({
          lowLatencyMode: true,
          backBufferLength: 10,
          // MediaMTX authorizes every request: send the newest token (refreshed below).
          xhrSetup: (xhr) => xhr.setRequestHeader("Authorization", `Bearer ${token}`),
        });
        hls.on(Hls.Events.ERROR, (_event, data) => {
          if (data.fatal) reportEnd(`hls ${data.type}: ${data.details}`);
        });
        hls.loadSource(url);
        hls.attachMedia(video);
        destroy = () => hls.destroy();
      } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
        // Safari's native HLS cannot send headers: token in the query (MediaMTX reads `?token=`).
        video.src = `${url}?token=${encodeURIComponent(token)}`;
        destroy = () => {
          video.removeAttribute("src");
          video.load();
        };
      } else {
        throw new Error("HLS not supported");
      }
      video.muted = true;
      video.play().catch(() => undefined);
      const refresh = window.setInterval(() => {
        getSessionRef
          .current()
          .then((s) => (token = s.token))
          .catch(() => undefined);
      }, HLS_TOKEN_REFRESH_MS);
      let stopWatch = () => undefined as void;
      const stop = () => {
        window.clearInterval(refresh);
        stopWatch();
        destroy();
      };
      try {
        await waitFirstFrame(video, FIRST_FRAME_TIMEOUT_MS.hls, signal);
      } catch (error) {
        stop();
        throw error;
      }
      stopWatch = stallWatch(video, () => reportEnd("stalled"));
      return { ended, stop };
    };

    const tryMjpeg = async (session: LiveSession): Promise<Attempt> => {
      const url = session.sources.mjpeg_url;
      if (!url) throw new Error("no MJPEG source");
      let reportEnd: (reason: string) => void = () => undefined;
      const ended = new Promise<string>((resolve) => (reportEnd = resolve));
      const first = new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => reject(new Error("no MJPEG frame")), FIRST_FRAME_TIMEOUT_MS.mjpeg);
        mjpegWaiter.current = {
          load: () => {
            window.clearTimeout(timer);
            resolve();
          },
          error: () => {
            window.clearTimeout(timer);
            reject(new Error("MJPEG error"));
          },
        };
      });
      setMjpegUrl(url);
      const stop = () => {
        mjpegWaiter.current = null;
        setMjpegUrl(null); // removing the <img> closes the HTTP stream
      };
      try {
        await first;
      } catch (error) {
        stop();
        throw error;
      }
      mjpegWaiter.current = { load: () => undefined, error: () => reportEnd("MJPEG stream ended") };
      return { ended, stop };
    };

    const attemptFns: Record<Transport, (s: LiveSession) => Promise<Attempt>> = {
      webrtc: tryWebrtc,
      hls: tryHls,
      mjpeg: tryMjpeg,
    };

    const run = async () => {
      let failures = 0;
      while (!signal.aborted) {
        let session: LiveSession | null = null;
        let lastError: string | null = null;
        try {
          session = await getSessionRef.current();
        } catch (error) {
          lastError = error instanceof Error ? error.message : String(error);
        }
        if (signal.aborted) return;
        let played = false;
        if (session) {
          const order: Transport[] = [];
          if (session.sources.whep_url && typeof RTCPeerConnection !== "undefined") order.push("webrtc");
          if (session.sources.hls_url) order.push("hls");
          if (session.sources.mjpeg_url) order.push("mjpeg");
          if (order.length === 0) {
            setState({ transport: null, status: "unavailable", error: "Server không cung cấp nguồn live" });
            return;
          }
          for (const transport of order) {
            if (signal.aborted) return;
            setState({ transport, status: "connecting", error: lastError });
            try {
              session = await freshSession(session);
              const attempt = await attemptFns[transport](session);
              current = { ended: attempt.ended, stop: once(attempt.stop) };
            } catch (error) {
              if (signal.aborted) return;
              lastError = `${transport}: ${error instanceof Error ? error.message : String(error)}`;
              console.warn("Live view:", lastError);
              continue;
            }
            played = true;
            failures = 0;
            setState({ transport, status: "playing", error: null });
            const reason = await Promise.race([
              current.ended,
              new Promise<string>((resolve) =>
                signal.addEventListener("abort", () => resolve("aborted"), { once: true })
              ),
            ]);
            current.stop();
            current = null;
            if (signal.aborted) return;
            lastError = `${transport}: ${reason}`;
            console.warn("Live view ended:", lastError);
            break; // restart from the top of the chain (WebRTC first)
          }
        }
        if (signal.aborted) return;
        setState((s) => ({ transport: s.transport, status: "retrying", error: lastError }));
        await delay(played ? 1000 : backoffMs(failures++), signal, wakeRef);
      }
    };

    run();
    return () => {
      ctrl.abort();
      current?.stop();
      current = null;
      if (mountedVideo) mountedVideo.srcObject = null;
      setMjpegUrl(null);
    };
  }, [enabled, videoRef]);

  return { state, mjpegUrl, onMjpegLoad, onMjpegError, reconnectNow };
}
