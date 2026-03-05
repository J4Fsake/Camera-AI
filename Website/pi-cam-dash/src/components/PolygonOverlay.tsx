import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import { Trash2 } from "lucide-react";

interface Point {
  x: number;
  y: number;
}

interface RestrictedZone {
  id: string;
  name: string;
  polygon_points: Point[];
}

interface PolygonOverlayProps {
  zones: RestrictedZone[];
  imageUrl: string;
  onDeleteZone: (zoneId: string) => void;
}

export const PolygonOverlay = ({
  zones,
  imageUrl,
  onDeleteZone,
}: PolygonOverlayProps) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const image = imageRef.current;

    if (!canvas || !image) return;

    const updateCanvasSize = () => {
      canvas.width = image.clientWidth;
      canvas.height = image.clientHeight;
      drawPolygons();
    };

    image.addEventListener("load", updateCanvasSize);
    window.addEventListener("resize", updateCanvasSize);

    // Initial draw
    if (image.complete) {
      updateCanvasSize();
    }

    return () => {
      image.removeEventListener("load", updateCanvasSize);
      window.removeEventListener("resize", updateCanvasSize);
    };
  }, [zones, imageUrl]);

  const drawPolygons = () => {
    const canvas = canvasRef.current;
    const image = imageRef.current;
    if (!canvas || !image) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.clearRect(0, 0, canvas.width, canvas.height);

    // Lấy kích thước hiện tại của video/image
    const currentWidth = canvas.width;
    const currentHeight = canvas.height;

    zones.forEach((zone, zoneIndex) => {
      const points = zone.polygon_points;
      if (points.length === 0) return;

      // Chuyển đổi từ tọa độ chuẩn hóa [0,1] sang tọa độ pixel thực tế
      const scaledPoints = points.map((p) => ({
        x: p.x * currentWidth,
        y: p.y * currentHeight,
      }));

      // Generate color based on zone index
      const hue = (zoneIndex * 137.5) % 360;
      const color = `hsl(${hue}, 70%, 50%)`;

      // Draw polygon
      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      ctx.fillStyle = `hsla(${hue}, 70%, 50%, 0.2)`;

      ctx.beginPath();
      ctx.moveTo(scaledPoints[0].x, scaledPoints[0].y);

      for (let i = 1; i < scaledPoints.length; i++) {
        ctx.lineTo(scaledPoints[i].x, scaledPoints[i].y);
      }

      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // Draw points
      scaledPoints.forEach((point, index) => {
        ctx.fillStyle = index === 0 ? "#22c55e" : color;
        ctx.beginPath();
        ctx.arc(point.x, point.y, 5, 0, 2 * Math.PI);
        ctx.fill();
      });

      // Draw zone label
      if (scaledPoints.length > 0) {
        const centerX =
          scaledPoints.reduce((sum, p) => sum + p.x, 0) / scaledPoints.length;
        const centerY =
          scaledPoints.reduce((sum, p) => sum + p.y, 0) / scaledPoints.length;

        ctx.fillStyle = "rgba(0, 0, 0, 0.7)";
        ctx.font = "14px sans-serif";
        const textWidth = ctx.measureText(zone.name).width;
        ctx.fillRect(
          centerX - textWidth / 2 - 8,
          centerY - 12,
          textWidth + 16,
          24
        );

        ctx.fillStyle = "#fff";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(zone.name, centerX, centerY);
      }
    });
  };

  return (
    <div className="relative">
      <img
        ref={imageRef}
        src={imageUrl}
        alt="Camera stream"
        className="w-full h-full object-contain"
        onError={(e) => {
          const target = e.target as HTMLImageElement;
          target.style.display = "none";
          const parent = target.parentElement;
          if (parent) {
            const errorDiv = document.createElement("div");
            errorDiv.className =
              "flex items-center justify-center h-full bg-secondary/10";
            errorDiv.innerHTML = `
              <div class="text-center">
                <svg class="h-16 w-16 mx-auto mb-4 text-muted-foreground" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" />
                </svg>
                <p class="text-muted-foreground font-medium">Không thể kết nối stream</p>
              </div>
            `;
            parent.appendChild(errorDiv);
          }
        }}
      />
      <canvas
        ref={canvasRef}
        className="absolute top-0 left-0 w-full h-full pointer-events-none"
      />
    </div>
  );
};
