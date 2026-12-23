/**
 * Bench harness for the live view (P2-4), served by the Vite dev server at /bench/live.html (never built
 * into the site). Renders the real `LiveVideo` and measures glass-to-glass latency from the timestamp
 * that tools/bench/sim_cameras.py burns into every frame (32 black/white 12 px blocks along the bottom
 * left, low 32 bits of the send time in ms; bench_common.burn_stamp), against this page's clock (the
 * simulator runs on the same machine).
 *
 * Query: server (API base URL), camera (uuid), jwt (user access token for POST /stream-token),
 * only=webrtc|hls|mjpeg (drop the other sources, to test one transport), overlay=0 (no overlay feed).
 * Results: `window.__bench` (read by tools/bench/live_latency.mjs).
 */
/* eslint-disable react-refresh/only-export-components -- entry module, no HMR boundary needed */
import { createRoot } from "react-dom/client";
import { useCallback, useEffect, useRef } from "react";
import "@/index.css";
import { LiveVideo, type LiveVideoHandle } from "@/components/LiveVideo";
import { liveSessionFromResponse, type LiveSession } from "@/lib/liveSession";
import type { LivePlayerState } from "@/hooks/useLivePlayer";
import type { ReceivedDetections } from "@/hooks/useDetections";

const STAMP_BITS = 32;
const BLOCK = 12;
const MASK = 2 ** 32;

interface BenchState {
  state: LivePlayerState | null;
  /** [present time ms (epoch), latency ms] per decoded frame with a new stamp. */
  samples: [number, number][];
  frames: number;
  overlay: { count: number; latencies: number[] };
  errors: string[];
}

const bench: BenchState = { state: null, samples: [], frames: 0, overlay: { count: 0, latencies: [] }, errors: [] };
(window as unknown as { __bench: BenchState }).__bench = bench;

const params = new URLSearchParams(window.location.search);
const server = (params.get("server") || "http://127.0.0.1:8000").replace(/\/+$/, "");
const camera = params.get("camera") || "";
const jwt = params.get("jwt") || "";
const only = params.get("only");
const overlay = params.get("overlay") !== "0";

function readStamp(ctx: CanvasRenderingContext2D, el: CanvasImageSource, w: number, h: number): number | null {
  if (w < STAMP_BITS * BLOCK || h < BLOCK) return null;
  ctx.drawImage(el, 0, h - BLOCK, STAMP_BITS * BLOCK, BLOCK, 0, 0, STAMP_BITS * BLOCK, BLOCK);
  const data = ctx.getImageData(0, 0, STAMP_BITS * BLOCK, BLOCK).data;
  let value = 0;
  for (let i = 0; i < STAMP_BITS; i++) {
    const cx = i * BLOCK + BLOCK / 2;
    let sum = 0;
    let n = 0;
    for (let y = BLOCK / 2 - 2; y <= BLOCK / 2 + 2; y++) {
      for (let x = cx - 2; x <= cx + 2; x++) {
        const o = (y * STAMP_BITS * BLOCK + x) * 4;
        sum += (data[o] + data[o + 1] + data[o + 2]) / 3;
        n++;
      }
    }
    value = value * 2 + (sum / n > 127 ? 1 : 0);
  }
  return value;
}

function latency(presentEpochMs: number, stamp: number): number {
  return (((Math.floor(presentEpochMs) - stamp) % MASK) + MASK) % MASK;
}

function Bench() {
  const live = useRef<LiveVideoHandle>(null);

  const getSession = useCallback(async (): Promise<LiveSession> => {
    const requestedAt = Date.now();
    const res = await fetch(`${server}/cameras/${encodeURIComponent(camera)}/stream-token`, {
      method: "POST",
      headers: { Authorization: `Bearer ${jwt}` },
    });
    if (!res.ok) throw new Error(`stream-token ${res.status}`);
    const session = liveSessionFromResponse(server, await res.json(), requestedAt);
    if (only) {
      const s = session.sources;
      if (only !== "webrtc") s.whep_url = null;
      if (only !== "hls") s.hls_url = null;
      if (only !== "mjpeg") s.mjpeg_url = null;
    }
    if (!overlay) session.sources.detections_ws = null;
    return session;
  }, []);

  const onState = useCallback((s: LivePlayerState) => {
    bench.state = s;
    if (s.error) bench.errors.push(s.error);
  }, []);

  const onDetections = useCallback((msg: ReceivedDetections) => {
    bench.overlay.count += 1;
    bench.overlay.latencies.push(Date.now() - msg.ts * 1000);
  }, []);

  // Sample every presented frame: rVFC for <video> (exact presentation time), rAF for the MJPEG <img>.
  useEffect(() => {
    const canvas = document.createElement("canvas");
    canvas.width = STAMP_BITS * BLOCK;
    canvas.height = BLOCK;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    let stopped = false;
    let lastStamp = -1;
    let boundVideo: HTMLVideoElement | null = null;

    const record = (el: HTMLVideoElement | HTMLImageElement, presentEpoch: number) => {
      const w = el instanceof HTMLVideoElement ? el.videoWidth : el.naturalWidth;
      const h = el instanceof HTMLVideoElement ? el.videoHeight : el.naturalHeight;
      let stamp: number | null = null;
      try {
        stamp = readStamp(ctx, el, w, h);
      } catch (e) {
        bench.errors.push(`sample: ${e}`);
        return;
      }
      if (stamp === null || stamp === lastStamp) return;
      // A compression artefact can flip a bit: only count stamps that move forward by < 2 s. A bigger
      // jump (reconnect after an outage, or a corrupted stamp) re-anchors without being counted.
      const step = lastStamp < 0 ? -1 : (((stamp - lastStamp) % MASK) + MASK) % MASK;
      lastStamp = stamp;
      if (step === 0 || step > 2000) return;
      bench.frames += 1;
      const l = latency(presentEpoch, stamp);
      if (l < 60000) bench.samples.push([presentEpoch, l]);
    };

    // A new srcObject (reconnect) may drop pending callbacks: re-arm when none came for 1 s. The
    // generation counter ends the old chain if it was only delayed.
    let generation = 0;
    let lastCallback = 0;
    const arm = (video: HTMLVideoElement) => {
      const gen = ++generation;
      lastCallback = performance.now();
      const onVideoFrame = (_now: number, meta: VideoFrameCallbackMetadata) => {
        if (stopped || gen !== generation) return;
        lastCallback = performance.now();
        record(video, performance.timeOrigin + meta.expectedDisplayTime);
        video.requestVideoFrameCallback(onVideoFrame);
      };
      video.requestVideoFrameCallback(onVideoFrame);
    };

    const tick = (t: number) => {
      if (stopped) return;
      const el = live.current?.mediaElement() ?? null;
      if (el instanceof HTMLVideoElement) {
        if ((boundVideo !== el || performance.now() - lastCallback > 1000) && "requestVideoFrameCallback" in el) {
          boundVideo = el;
          arm(el);
        }
      } else if (el instanceof HTMLImageElement && el.complete && el.naturalWidth) {
        boundVideo = null;
        record(el, performance.timeOrigin + t);
      }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
    return () => {
      stopped = true;
    };
  }, []);

  return (
    <div style={{ width: 640, height: 360 }}>
      <LiveVideo ref={live} getSession={getSession} onStateChange={onState} onDetections={onDetections} />
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<Bench />);
