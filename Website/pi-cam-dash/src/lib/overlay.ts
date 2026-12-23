/**
 * Canvas drawing shared by the live view: restricted-zone polygons (formerly PolygonOverlay.tsx) and
 * the AI worker's person boxes. Every coordinate is normalized (0–1) and mapped through the rectangle
 * the video actually occupies inside its element (`object-fit: contain` letterboxing).
 */

export interface Point {
  x: number;
  y: number;
}

export interface Zone {
  id: string;
  name: string;
  polygon_points: Point[];
}

export interface Track {
  id: number;
  /** [x1, y1, x2, y2], 0–1 of the frame. */
  bbox_norm: [number, number, number, number];
  score: number;
  label: string;
  identity: string | null;
  identity_score: number;
  /** Zone ids the person is currently inside. */
  zones: string[];
}

/** One `detections` message of `/ws/detections/{id}` (schema v1, see app/messaging/schemas.py). */
export interface DetectionsMessage {
  type: "detections";
  id: string;
  v: number;
  ts: number;
  w: number;
  h: number;
  seq: number;
  detect: boolean;
  fps: number;
  tracks: Track[];
  /** Server time minus frame time when the relay sent it. */
  age_ms: number;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Where a `contentWidth`×`contentHeight` picture lands in a box with `object-fit: contain`. */
export function containRect(
  boxWidth: number,
  boxHeight: number,
  contentWidth: number,
  contentHeight: number
): Rect {
  if (!contentWidth || !contentHeight) return { x: 0, y: 0, width: boxWidth, height: boxHeight };
  const scale = Math.min(boxWidth / contentWidth, boxHeight / contentHeight);
  const width = contentWidth * scale;
  const height = contentHeight * scale;
  return { x: (boxWidth - width) / 2, y: (boxHeight - height) / 2, width, height };
}

function zoneHue(index: number): number {
  return (index * 137.5) % 360;
}

export function drawZones(ctx: CanvasRenderingContext2D, zones: Zone[], rect: Rect): void {
  zones.forEach((zone, zoneIndex) => {
    const points = zone.polygon_points || [];
    if (points.length === 0) return;
    const scaled = points.map((p) => ({ x: rect.x + p.x * rect.width, y: rect.y + p.y * rect.height }));
    const hue = zoneHue(zoneIndex);
    const color = `hsl(${hue}, 70%, 50%)`;

    ctx.strokeStyle = color;
    ctx.lineWidth = 3;
    ctx.fillStyle = `hsla(${hue}, 70%, 50%, 0.2)`;
    ctx.beginPath();
    ctx.moveTo(scaled[0].x, scaled[0].y);
    for (let i = 1; i < scaled.length; i++) ctx.lineTo(scaled[i].x, scaled[i].y);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    scaled.forEach((point, index) => {
      ctx.fillStyle = index === 0 ? "#22c55e" : color;
      ctx.beginPath();
      ctx.arc(point.x, point.y, 5, 0, 2 * Math.PI);
      ctx.fill();
    });

    const cx = scaled.reduce((sum, p) => sum + p.x, 0) / scaled.length;
    const cy = scaled.reduce((sum, p) => sum + p.y, 0) / scaled.length;
    ctx.font = "14px sans-serif";
    const textWidth = ctx.measureText(zone.name).width;
    ctx.fillStyle = "rgba(0, 0, 0, 0.7)";
    ctx.fillRect(cx - textWidth / 2 - 8, cy - 12, textWidth + 16, 24);
    ctx.fillStyle = "#fff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(zone.name, cx, cy);
  });
}

function trackLabel(t: Track): string {
  if (t.identity) return `${t.identity} ${Math.round(t.identity_score * 100)}%`;
  return `${t.label === "person" ? "Người" : t.label} #${t.id}`;
}

export function drawTracks(ctx: CanvasRenderingContext2D, tracks: Track[], rect: Rect): void {
  ctx.font = "13px sans-serif";
  ctx.textAlign = "left";
  ctx.textBaseline = "top";
  for (const t of tracks) {
    const [x1, y1, x2, y2] = t.bbox_norm;
    const x = rect.x + x1 * rect.width;
    const y = rect.y + y1 * rect.height;
    const w = (x2 - x1) * rect.width;
    const h = (y2 - y1) * rect.height;
    const intruding = t.zones && t.zones.length > 0;
    const color = intruding ? "#ef4444" : t.identity ? "#22c55e" : "#facc15";

    ctx.lineWidth = 2;
    ctx.strokeStyle = color;
    ctx.strokeRect(x, y, w, h);

    const label = trackLabel(t);
    const tw = ctx.measureText(label).width + 8;
    const ty = y >= 18 ? y - 18 : y;
    ctx.fillStyle = color;
    ctx.fillRect(x, ty, tw, 18);
    ctx.fillStyle = "#000";
    ctx.fillText(label, x + 4, ty + 2);
  }
}
