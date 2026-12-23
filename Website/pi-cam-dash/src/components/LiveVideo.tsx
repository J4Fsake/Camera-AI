import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Eye, EyeOff, Loader2, VideoOff } from "lucide-react";
import type { LiveSession } from "@/lib/liveSession";
import { containRect, drawTracks, drawZones, type Zone } from "@/lib/overlay";
import { useLivePlayer, type LivePlayerState } from "@/hooks/useLivePlayer";
import { useDetections, type ReceivedDetections } from "@/hooks/useDetections";

/**
 * Live view (P2-4): `<video>` fed by WebRTC (WHEP) or LL-HLS, or an MJPEG `<img>` on legacy servers,
 * with a `<canvas>` on top that draws the restricted zones and the AI worker's boxes received over
 * `/ws/detections/{id}`. The canvas covers the element; drawing maps normalized coordinates through
 * the letterboxed picture rectangle (`object-fit: contain`), at the device pixel ratio.
 * Boxes are redrawn on every decoded video frame (`requestVideoFrameCallback`, rAF as fallback).
 */

export interface LiveVideoHandle {
  /** JPEG data URL of the frame on screen (for the zone editor), or null if nothing plays / tainted. */
  captureFrame: () => string | null;
  /** The element showing the picture (video or MJPEG img), for measurements. */
  mediaElement: () => HTMLVideoElement | HTMLImageElement | null;
}

interface LiveVideoProps {
  getSession: () => Promise<LiveSession>;
  zones?: Zone[];
  /** Camera online according to the server; a false → true change skips the reconnect backoff. */
  online?: boolean | null;
  onDetections?: (msg: ReceivedDetections) => void;
  onStateChange?: (state: LivePlayerState) => void;
  className?: string;
}

const DELAY_KEY = "liveOverlayDelayMs";
const OVERLAY_KEY = "liveOverlayOn";
const DELAY_CHOICES = [0, 100, 200, 300, 500, 800];

const TRANSPORT_LABEL = { webrtc: "WebRTC", hls: "LL-HLS", mjpeg: "MJPEG" } as const;

function readNumber(key: string, fallback: number): number {
  try {
    const v = Number(window.localStorage.getItem(key));
    return Number.isFinite(v) && window.localStorage.getItem(key) !== null ? v : fallback;
  } catch {
    return fallback;
  }
}

export const LiveVideo = forwardRef<LiveVideoHandle, LiveVideoProps>(function LiveVideo(
  { getSession, zones = [], online = null, onDetections, onStateChange, className },
  ref
) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [overlayOn, setOverlayOn] = useState(() => readNumber(OVERLAY_KEY, 1) !== 0);
  const [delayMs, setDelayMs] = useState(() => readNumber(DELAY_KEY, 0));

  const { state, mjpegUrl, onMjpegLoad, onMjpegError, reconnectNow } = useLivePlayer({ getSession, videoRef });
  const playingVideo = state.status === "playing" && (state.transport === "webrtc" || state.transport === "hls");
  // The overlay feed only makes sense over clean video (MJPEG frames already carry the server's boxes).
  const { stats, pick } = useDetections({
    getSession,
    enabled: overlayOn && state.transport !== "mjpeg" && state.status !== "unavailable",
    onMessage: onDetections,
  });

  useEffect(() => onStateChange?.(state), [state, onStateChange]);

  const prevOnline = useRef(online);
  useEffect(() => {
    if (online && prevOnline.current === false) reconnectNow();
    prevOnline.current = online;
  }, [online, reconnectNow]);

  useEffect(() => {
    try {
      window.localStorage.setItem(DELAY_KEY, String(delayMs));
      window.localStorage.setItem(OVERLAY_KEY, overlayOn ? "1" : "0");
    } catch {
      // storage disabled
    }
  }, [delayMs, overlayOn]);

  // Latest values for the draw loop without re-subscribing it.
  const drawState = useRef({ zones, overlayOn, delayMs, pick, transport: state.transport });
  drawState.current = { zones, overlayOn, delayMs, pick, transport: state.transport };

  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    const box = containerRef.current;
    if (!canvas || !box) return;
    const { zones, overlayOn, delayMs, pick, transport } = drawState.current;
    const dpr = window.devicePixelRatio || 1;
    const cssW = box.clientWidth;
    const cssH = box.clientHeight;
    if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
      canvas.width = Math.round(cssW * dpr);
      canvas.height = Math.round(cssH * dpr);
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    let contentW = 0;
    let contentH = 0;
    if (transport === "mjpeg") {
      contentW = imgRef.current?.naturalWidth ?? 0;
      contentH = imgRef.current?.naturalHeight ?? 0;
    } else {
      contentW = videoRef.current?.videoWidth ?? 0;
      contentH = videoRef.current?.videoHeight ?? 0;
    }
    if (!contentW || !contentH) return;
    const rect = containRect(cssW, cssH, contentW, contentH);
    drawZones(ctx, zones, rect);
    if (overlayOn && transport !== "mjpeg") {
      const msg = pick(delayMs);
      if (msg) drawTracks(ctx, msg.tracks, rect);
    }
  }, []);

  // Redraw on every decoded frame while video plays; on size / zone / setting changes otherwise.
  useEffect(() => {
    const video = videoRef.current;
    let stopped = false;
    let handle = 0;
    if (playingVideo && video) {
      if ("requestVideoFrameCallback" in video) {
        const onFrame = () => {
          if (stopped) return;
          draw();
          handle = video.requestVideoFrameCallback(onFrame);
        };
        handle = video.requestVideoFrameCallback(onFrame);
        return () => {
          stopped = true;
          video.cancelVideoFrameCallback(handle);
        };
      }
      const loop = () => {
        if (stopped) return;
        draw();
        handle = window.requestAnimationFrame(loop);
      };
      handle = window.requestAnimationFrame(loop);
      return () => {
        stopped = true;
        window.cancelAnimationFrame(handle);
      };
    }
    draw();
    return undefined;
  }, [playingVideo, draw]);

  useEffect(() => {
    draw();
  }, [zones, overlayOn, delayMs, mjpegUrl, draw]);

  useEffect(() => {
    const box = containerRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => draw());
    observer.observe(box);
    return () => observer.disconnect();
  }, [draw]);

  useImperativeHandle(
    ref,
    () => ({
      captureFrame: () => {
        const el: HTMLVideoElement | HTMLImageElement | null =
          drawState.current.transport === "mjpeg" ? imgRef.current : videoRef.current;
        if (!el) return null;
        const w = el instanceof HTMLVideoElement ? el.videoWidth : el.naturalWidth;
        const h = el instanceof HTMLVideoElement ? el.videoHeight : el.naturalHeight;
        if (!w || !h) return null;
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (!ctx) return null;
        try {
          ctx.drawImage(el, 0, 0, w, h);
          return canvas.toDataURL("image/jpeg", 0.9);
        } catch {
          return null; // cross-origin picture without CORS: canvas tainted
        }
      },
      mediaElement: () => (drawState.current.transport === "mjpeg" ? imgRef.current : videoRef.current),
    }),
    []
  );

  const showSpinner = state.status === "connecting" || state.status === "retrying" || state.status === "idle";

  return (
    <div ref={containerRef} className={`relative w-full h-full bg-black ${className ?? ""}`}>
      <video
        ref={videoRef}
        className={`absolute inset-0 w-full h-full object-contain ${state.transport === "mjpeg" ? "hidden" : ""}`}
        autoPlay
        muted
        playsInline
        disablePictureInPicture
      />
      {mjpegUrl && (
        <img
          ref={imgRef}
          src={mjpegUrl}
          // CORS so the zone editor can capture a still (the API already allows the site's origin).
          crossOrigin="anonymous"
          alt="Camera stream"
          className="absolute inset-0 w-full h-full object-contain"
          onLoad={onMjpegLoad}
          onError={onMjpegError}
        />
      )}
      <canvas ref={canvasRef} className="absolute inset-0 w-full h-full pointer-events-none" />

      {state.status !== "playing" && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-white/80 pointer-events-none">
          {showSpinner ? <Loader2 className="h-8 w-8 animate-spin" /> : <VideoOff className="h-10 w-10" />}
          <p className="text-sm">
            {state.status === "unavailable"
              ? "Không có nguồn live"
              : state.status === "retrying"
                ? "Mất kết nối, đang thử lại…"
                : `Đang kết nối${state.transport ? ` (${TRANSPORT_LABEL[state.transport]})` : ""}…`}
          </p>
          {state.error && <p className="text-xs text-white/50 max-w-md text-center px-4">{state.error}</p>}
        </div>
      )}

      <div className="absolute top-2 left-2 flex flex-wrap items-center gap-2 text-xs">
        {state.transport && state.status === "playing" && (
          <span className="rounded bg-black/60 px-2 py-0.5 text-white">{TRANSPORT_LABEL[state.transport]}</span>
        )}
        {state.transport !== "mjpeg" && overlayOn && (
          <span className="rounded bg-black/60 px-2 py-0.5 text-white" title="Độ trễ = lúc nhận − thời điểm frame">
            {stats.status === "live"
              ? `AI ${stats.rate.toFixed(1)}/s${stats.latencyMs !== null ? ` · trễ ${stats.latencyMs} ms` : ""}`
              : stats.status === "unavailable"
                ? "AI: overlay không khả dụng"
                : stats.status === "connecting"
                  ? "AI: đang kết nối…"
                  : "AI: không có dữ liệu"}
          </span>
        )}
      </div>

      {state.transport !== "mjpeg" && (
        <div className="absolute top-2 right-2 flex items-center gap-2 text-xs">
          {overlayOn && (
            <select
              aria-label="Bù trễ overlay"
              title="Giữ box lại (ms) nếu box chạy trước hình"
              className="rounded bg-black/60 px-1 py-0.5 text-white"
              value={delayMs}
              onChange={(e) => setDelayMs(Number(e.target.value))}
            >
              {DELAY_CHOICES.map((ms) => (
                <option key={ms} value={ms}>
                  Bù trễ {ms} ms
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            onClick={() => setOverlayOn((v) => !v)}
            className="flex items-center gap-1 rounded bg-black/60 px-2 py-0.5 text-white hover:bg-black/80"
            title={overlayOn ? "Ẩn khung nhận diện" : "Hiện khung nhận diện"}
          >
            {overlayOn ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
            Overlay
          </button>
        </div>
      )}
    </div>
  );
});
