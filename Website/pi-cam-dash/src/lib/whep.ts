/**
 * Minimal WHEP client (WebRTC-HTTP Egress Protocol) for MediaMTX, plain `RTCPeerConnection`, no library.
 *
 * Flow: recvonly video transceiver → createOffer → wait for ICE gathering (bounded, so no trickle PATCH
 * is needed on a LAN) → POST the SDP with `Authorization: Bearer <stream token>` → set the answer.
 * MediaMTX answers 201 with a `Location` (session URL) that we DELETE on close.
 *
 * No TURN server is configured: inside a LAN (or with MediaMTX's `webrtcAdditionalHosts` reachable)
 * host candidates are enough. Viewers behind symmetric NAT would need TURN (out of scope, see CLAUDE.md).
 */

export interface WhepSession {
  pc: RTCPeerConnection;
  stream: MediaStream;
  /** Close the peer connection and delete the server session (best effort). Idempotent. */
  close: () => void;
}

const ICE_GATHERING_TIMEOUT_MS = 1500;

export class WhepError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "WhepError";
    this.status = status;
  }
}

function waitForIceGathering(pc: RTCPeerConnection, signal: AbortSignal): Promise<void> {
  if (pc.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => {
      window.clearTimeout(timer);
      pc.removeEventListener("icegatheringstatechange", onChange);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const onChange = () => {
      if (pc.iceGatheringState === "complete") done();
    };
    // Host candidates arrive within milliseconds; srflx/relay may never come without STUN/TURN.
    const timer = window.setTimeout(done, ICE_GATHERING_TIMEOUT_MS);
    pc.addEventListener("icegatheringstatechange", onChange);
    signal.addEventListener("abort", done);
  });
}

/**
 * Open a WHEP session. Resolves once the answer is applied (media may still take a moment: wait for
 * the `<video>` to fire `loadeddata`). `onFailure` is called once if the connection later fails or
 * disconnects for good. Throws `WhepError` (HTTP status) or a DOMException on abort.
 */
export async function connectWhep(
  url: string,
  token: string,
  { signal, onFailure }: { signal: AbortSignal; onFailure: (reason: string) => void }
): Promise<WhepSession> {
  const pc = new RTCPeerConnection({ bundlePolicy: "max-bundle" });
  const stream = new MediaStream();
  let sessionUrl: string | null = null;
  let closed = false;
  let failed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    pc.ontrack = null;
    pc.onconnectionstatechange = null;
    pc.close();
    if (sessionUrl) {
      // keepalive: still sent when the page is being unloaded.
      fetch(sessionUrl, {
        method: "DELETE",
        headers: { Authorization: `Bearer ${token}` },
        keepalive: true,
      }).catch(() => undefined);
    }
  };
  const abort = () => close();
  signal.addEventListener("abort", abort, { once: true });

  pc.addTransceiver("video", { direction: "recvonly" });
  pc.ontrack = (ev) => {
    if (!stream.getTracks().includes(ev.track)) stream.addTrack(ev.track);
  };
  pc.onconnectionstatechange = () => {
    const state = pc.connectionState;
    // "disconnected" can recover by itself; give it a few seconds before giving up.
    if (state === "failed" || state === "closed") {
      if (!failed && !closed) {
        failed = true;
        onFailure(`connection ${state}`);
      }
    } else if (state === "disconnected") {
      window.setTimeout(() => {
        if (!failed && !closed && pc.connectionState === "disconnected") {
          failed = true;
          onFailure("connection lost");
        }
      }, 4000);
    }
  };

  try {
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitForIceGathering(pc, signal);
    if (signal.aborted) throw new DOMException("aborted", "AbortError");

    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/sdp", Authorization: `Bearer ${token}` },
      body: pc.localDescription?.sdp ?? offer.sdp,
      signal,
    });
    if (response.status !== 201 && response.status !== 200) {
      throw new WhepError(response.status, `WHEP ${response.status} ${response.statusText}`.trim());
    }
    const location = response.headers.get("Location");
    if (location) sessionUrl = new URL(location, url).toString();
    const answer = await response.text();
    if (signal.aborted) throw new DOMException("aborted", "AbortError");
    await pc.setRemoteDescription({ type: "answer", sdp: answer });
  } catch (error) {
    signal.removeEventListener("abort", abort);
    close();
    throw error;
  }

  return {
    pc,
    stream,
    close: () => {
      signal.removeEventListener("abort", abort);
      close();
    },
  };
}
