import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { supabase } from "@/integrations/supabase/client";
import { useToast } from "@/hooks/use-toast";
import { X, Check } from "lucide-react";

interface Point {
  x: number;
  y: number;
}

interface VideoPolygonEditorProps {
  imageUrl: string;
  cameraId: string;
  onClose: () => void;
  onSaved: () => void;
}

export const VideoPolygonEditor = ({
  imageUrl,
  cameraId,
  onClose,
  onSaved,
}: VideoPolygonEditorProps) => {
  const imageRef = useRef<HTMLImageElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [points, setPoints] = useState<Point[]>([]);
  const [zoneName, setZoneName] = useState("");
  const [isDrawing, setIsDrawing] = useState(false);
  const { toast } = useToast();

  useEffect(() => {
    const image = imageRef.current;
    const canvas = canvasRef.current;

    if (!image || !canvas) return;

    const updateCanvasSize = () => {
      canvas.width = image.clientWidth;
      canvas.height = image.clientHeight;
      drawPolygon();
    };

    image.addEventListener("load", updateCanvasSize);
    window.addEventListener("resize", updateCanvasSize);

    // Initial update if image already loaded
    if (image.complete) {
      updateCanvasSize();
    }

    return () => {
      image.removeEventListener("load", updateCanvasSize);
      window.removeEventListener("resize", updateCanvasSize);
    };
  }, []);

  useEffect(() => {
    drawPolygon();
  }, [points]);

  const drawPolygon = () => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    ctx.clearRect(0, 0, canvas.width, canvas.height);

    if (points.length === 0) return;

    // Draw polygon lines
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 3;
    ctx.fillStyle = "rgba(239, 68, 68, 0.2)";

    ctx.beginPath();
    ctx.moveTo(points[0].x, points[0].y);

    for (let i = 1; i < points.length; i++) {
      ctx.lineTo(points[i].x, points[i].y);
    }

    if (points.length > 2) {
      ctx.closePath();
      ctx.fill();
    }

    ctx.stroke();

    // Draw points
    points.forEach((point, index) => {
      ctx.fillStyle = index === 0 ? "#22c55e" : "#ef4444";
      ctx.beginPath();
      ctx.arc(point.x, point.y, 6, 0, 2 * Math.PI);
      ctx.fill();

      // Draw point number
      ctx.fillStyle = "#fff";
      ctx.font = "12px sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText((index + 1).toString(), point.x, point.y);
    });
  };

  const handleCanvasClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!isDrawing) return;

    const canvas = canvasRef.current;
    if (!canvas) return;

    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;

    setPoints([...points, { x, y }]);
  };

  const handleComplete = async () => {
    if (points.length < 3) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vùng cấm phải có ít nhất 3 điểm",
      });
      return;
    }

    if (!zoneName.trim()) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng nhập tên vùng cấm",
      });
      return;
    }

    // Close polygon if first and last points don't match
    const finalPoints = [...points];
    const firstPoint = finalPoints[0];
    const lastPoint = finalPoints[finalPoints.length - 1];

    const distance = Math.sqrt(
      Math.pow(firstPoint.x - lastPoint.x, 2) +
        Math.pow(firstPoint.y - lastPoint.y, 2)
    );

    if (distance > 10) {
      finalPoints.push({ ...firstPoint });
    }

    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();
      if (!user) throw new Error("Không tìm thấy người dùng");

      // Lấy kích thước canvas hiện tại để chuẩn hóa tọa độ
      const canvas = canvasRef.current;
      if (!canvas) throw new Error("Canvas không tồn tại");

      const canvasWidth = canvas.width;
      const canvasHeight = canvas.height;

      // Chuẩn hóa tọa độ về [0, 1]
      const normalizedPoints = finalPoints.map((point) => ({
        x: point.x / canvasWidth,
        y: point.y / canvasHeight,
      }));

      const { data, error } = await supabase
        .from("restricted_zones")
        .insert([
          {
            user_id: user.id,
            camera_id: cameraId,
            name: zoneName,
            polygon_points: normalizedPoints as any,
          },
        ])
        .select()
        .single();

      if (error) throw error;

      // Get camera stream_url to send update to camera
      const { data: camera, error: cameraError } = await supabase
        .from("cameras")
        .select("stream_url")
        .eq("id", cameraId)
        .single();

      if (cameraError) throw cameraError;

      // Send POST request to camera to update zones
      try {
        const response = await fetch(`${camera.stream_url}/update_zone`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            camera_id: cameraId,
          }),
        });

        if (!response.ok) {
          console.error("Failed to notify camera about zone update");
        }
      } catch (fetchError) {
        console.error(
          "Error sending update_zone request to camera:",
          fetchError
        );
      }

      toast({
        title: "Thành công",
        description: "Vùng cấm đã được lưu",
      });

      onSaved();
      onClose();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    }
  };

  const handleStartDrawing = () => {
    setIsDrawing(true);
    setPoints([]);
  };

  const handleClearPoints = () => {
    setPoints([]);
  };

  return (
    <div className="fixed inset-0 bg-background/80 backdrop-blur-sm z-50 flex items-center justify-center p-4">
      <div className="bg-card rounded-lg shadow-lg max-w-4xl w-full max-h-[90vh] overflow-auto">
        <div className="p-6 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-2xl font-bold">Tạo vùng cấm</h2>
            <Button variant="ghost" size="icon" onClick={onClose}>
              <X className="h-4 w-4" />
            </Button>
          </div>

          <div className="space-y-4">
            <div>
              <Label htmlFor="zoneName">Tên vùng cấm</Label>
              <Input
                id="zoneName"
                value={zoneName}
                onChange={(e) => setZoneName(e.target.value)}
                placeholder="Ví dụ: Khu vực nhạy cảm"
              />
            </div>

            <div
              ref={containerRef}
              className="relative bg-black rounded-lg overflow-hidden"
            >
              <img
                ref={imageRef}
                src={imageUrl}
                alt="Camera snapshot"
                className="w-full"
              />
              <canvas
                ref={canvasRef}
                onClick={handleCanvasClick}
                className={`absolute top-0 left-0 w-full h-full ${
                  isDrawing ? "cursor-crosshair" : ""
                }`}
                style={{ pointerEvents: isDrawing ? "auto" : "none" }}
              />
            </div>

            <div className="flex gap-2">
              {!isDrawing ? (
                <Button onClick={handleStartDrawing} className="flex-1">
                  Bắt đầu vẽ vùng cấm
                </Button>
              ) : (
                <>
                  <Button
                    onClick={handleClearPoints}
                    variant="outline"
                    className="flex-1"
                  >
                    Xóa điểm ({points.length})
                  </Button>
                  <Button
                    onClick={handleComplete}
                    className="flex-1"
                    disabled={points.length < 3}
                  >
                    <Check className="h-4 w-4 mr-2" />
                    Hoàn thành
                  </Button>
                </>
              )}
            </div>

            <p className="text-sm text-muted-foreground text-center">
              {isDrawing
                ? "Click trên ảnh để thêm điểm. Điểm xanh lá là điểm bắt đầu."
                : "Nhấn 'Bắt đầu vẽ vùng cấm' để tạo polygon trên ảnh"}
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};
