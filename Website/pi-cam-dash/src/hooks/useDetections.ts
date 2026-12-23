import { useEffect, useRef, useState } from "react";
import type { LiveSession } from "@/lib/liveSession";
import type { DetectionsMessage } from "@/lib/overlay";

/**
 * Overlay feed (P2-4): `/ws/detections/{camera_id}?token=` relays the AI worker's newest detections.
 *
 * Messages are kept in refs (≈10/s, no re-render per message); `stats` is refreshed once a second for
 * the badge. Reconnects with a fresh token and a 1 s → 15 s backoff. The video never depends on it:
 * without Redis/worker the socket just carries pings and the overlay draws nothing.
 *
 * Sync: WebRTC gives the page no capture timestamp (PTS) for a frame, so boxes cannot be matched to the
 * exact frame. `pick(delayMs)` returns the newest message received at least `delayMs` ago: a user
 * setting that holds boxes back when they run ahead of the picture.
 */

export interface ReceivedDetections extends DetectionsMessage {
  /** `performance.now()` when it arrived. */
  receivedAt: number;
}

export interface DetectionStats {
  status: "off" | "connecting" | "live" | "idle" | "unavailable";
  /** Detections messages per second received by this page. */
  rate: number;
  /** Worker pipeline fps reported in the newest message. */
  workerFps: number | null;
  /** Median of (receive time − frame time) over the last messages, ms (same-clock assumption). */
  latencyMs: number | null;
}

const HISTORY_MS = 3000;
const IDLE_AFTER_MS = 2000;
const BACKOFF_MAX_MS = 15000;

export function useDetections({
  getSession,
  enabled,
  onMessage,
}: {
  getSession: () => Promise<LiveSession>;
  enabled: boolean;
  onMessage?: (msg: ReceivedDetections) => void;
}) {
  const history = useRef<ReceivedDetections[]>([]);
  const latencies = useRef<number[]>([]);
  const received = useRef(0);
  const statusRef = useRef<DetectionStats["status"]>("off");
  const [stats, setStats] = useState<DetectionStats>({ status: "off", rate: 0, workerFps: null, latencyMs: null });
  const getSessionRef = useRef(getSession);
  getSessionRef.current = getSession;
  const onMessageRef = useRef(onMessage);
  onMessageRef.current = onMessage;

  useEffect(() => {
    if (!enabled) {
      statusRef.current = "off";
      history.current = [];
      setStats({ status: "off", rate: 0, workerFps: null, latencyMs: null });
      return;
    }
    let ws: WebSocket | null = null;
    let stopped = false;
    let failures = 0;
    let retryTimer: number | undefined;

    const scheduleReconnect = () => {
      if (stopped) return;
      const wait = Math.min(BACKOFF_MAX_MS, 1000 * 2 ** failures++) * (0.8 + Math.random() * 0.4);
      retryTimer = window.setTimeout(connect, wait);
    };

    const connect = async () => {
      if (stopped) return;
      statusRef.current = "connecting";
      let url: string | null = null;
      try {
        url = (await getSessionRef.current()).sources.detections_ws;
      } catch {
        scheduleReconnect();
        return;
      }
      if (stopped) return;
      if (!url) {
        statusRef.current = "unavailable";
        return;
      }
      const socket = new WebSocket(url);
      ws = socket;
      socket.onmessage = (ev) => {
        let msg: { type?: string; overlay?: boolean; redis?: boolean };
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "hello") {
          failures = 0;
          statusRef.current = msg.overlay ? "idle" : "unavailable";
        } else if (msg.type === "detections") {
          const now = performance.now();
          const item = { ...(msg as DetectionsMessage), receivedAt: now };
          const list = history.current;
          list.push(item);
          while (list.length > 1 && now - list[0].receivedAt > HISTORY_MS) list.shift();
          received.current += 1;
          latencies.current.push(Date.now() - item.ts * 1000);
          if (latencies.current.length > 50) latencies.current.shift();
          statusRef.current = "live";
          onMessageRef.current?.(item);
        } else if (msg.type === "status" && msg.redis === false) {
          statusRef.current = "idle";
        }
      };
      socket.onclose = () => {
        if (ws === socket) ws = null;
        if (stopped) return;
        statusRef.current = "connecting";
        scheduleReconnect();
      };
    };

    connect();
    let lastCount = 0;
    let lastTick = performance.now();
    const statsTimer = window.setInterval(() => {
      const now = performance.now();
      const rate = ((received.current - lastCount) * 1000) / Math.max(1, now - lastTick);
      lastCount = received.current;
      lastTick = now;
      const newest = history.current[history.current.length - 1];
      let status = statusRef.current;
      if (status === "live" && (!newest || now - newest.receivedAt > IDLE_AFTER_MS)) status = "idle";
      const sorted = [...latencies.current].sort((a, b) => a - b);
      setStats({
        status,
        rate: Math.round(rate * 10) / 10,
        workerFps: newest ? newest.fps : null,
        latencyMs: status === "live" && sorted.length ? Math.round(sorted[Math.floor(sorted.length / 2)]) : null,
      });
      if (status !== "live") latencies.current = [];
    }, 1000);

    return () => {
      stopped = true;
      window.clearTimeout(retryTimer);
      window.clearInterval(statsTimer);
      if (ws) {
        ws.onclose = null;
        ws.close();
        ws = null;
      }
      history.current = [];
    };
  }, [enabled]);

  /** Newest message received at least `delayMs` ago, or null if none / older than `staleMs`. */
  const pick = (delayMs: number, staleMs = 1500): ReceivedDetections | null => {
    const now = performance.now();
    const list = history.current;
    for (let i = list.length - 1; i >= 0; i--) {
      const age = now - list[i].receivedAt;
      if (age >= delayMs) return age - delayMs <= staleMs ? list[i] : null;
    }
    return null;
  };

  return { stats, pick };
}
