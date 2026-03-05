import { useEffect, useState, useRef } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { supabase } from "@/integrations/supabase/client";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { useToast } from "@/hooks/use-toast";
import { ArrowLeft, Video, Plus, Trash2 } from "lucide-react";
import { PolygonOverlay } from "@/components/PolygonOverlay";
import { VideoPolygonEditor } from "@/components/VideoPolygonEditor";

interface Camera {
  id: string;
  name: string;
  stream_url: string;
  location: string | null;
  is_online: boolean;
  password: string | null;
}

interface Point {
  x: number;
  y: number;
}

interface RestrictedZone {
  id: string;
  name: string;
  polygon_points: Point[];
}

const CameraView = () => {
  const { id } = useParams();
  const navigate = useNavigate();
  const { toast } = useToast();
  const [camera, setCamera] = useState<Camera | null>(null);
  const [loading, setLoading] = useState(true);
  const [zones, setZones] = useState<RestrictedZone[]>([]);
  const [showEditor, setShowEditor] = useState(false);
  const [deleteZoneId, setDeleteZoneId] = useState<string | null>(null);
  const [streamToken, setStreamToken] = useState<string | null>(null);
  const [baseUrl, setBaseUrl] = useState<string>("");

  useEffect(() => {
    const checkAuth = async () => {
      const {
        data: { session },
      } = await supabase.auth.getSession();
      if (!session) {
        navigate("/auth");
      }
    };
    checkAuth();

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((event, session) => {
      if (!session) {
        navigate("/auth");
      }
    });

    return () => subscription.unsubscribe();
  }, [navigate]);

  useEffect(() => {
    fetchCamera();
    fetchZones();

    // Cleanup khi component unmount để đóng kết nối stream và cập nhật trạng thái
    return () => {
      if (id) {
        supabase.from("cameras").update({ is_online: false }).eq("id", id);
      }
      setCamera(null);
    };
  }, [id]);

  // Hàm hash SHA-256
  const hashPassword = async (password: string): Promise<string> => {
    const encoder = new TextEncoder();
    const data = encoder.encode(password);
    const hashBuffer = await crypto.subtle.digest("SHA-256", data);
    const hashArray = Array.from(new Uint8Array(hashBuffer));
    return hashArray.map((b) => b.toString(16).padStart(2, "0")).join("");
  };

  // Hàm tạo mã random
  const generateRandomPassword = (): string => {
    return (
      Math.random().toString(36).substring(2, 15) +
      Math.random().toString(36).substring(2, 15) +
      Date.now().toString(36)
    );
  };

  const fetchCamera = async () => {
    try {
      const { data, error } = await supabase
        .from("cameras")
        .select("*")
        .eq("id", id)
        .single();

      if (error) throw error;

      // Xác thực với camera và lấy stream URL
      if (data.stream_url) {
        try {
          // Extract BASE_URL từ stream_url
          const url = new URL(data.stream_url);
          const extractedBaseUrl = `${url.protocol}//${url.host}`;
          setBaseUrl(extractedBaseUrl);

          // 1. Tạo mã random và hash theo SHA-256
          const randomPassword = generateRandomPassword();
          const hashedPassword = await hashPassword(randomPassword);

          // Lưu mật khẩu đã hash vào database
          const { error: updateError } = await supabase
            .from("cameras")
            .update({ password: hashedPassword })
            .eq("id", id);

          if (updateError) {
            console.error("Error updating password:", updateError);
            throw updateError;
          }

          // 2. Gửi POST đến /auth_video với camera_id và password chưa hash
          const response = await fetch(`${extractedBaseUrl}/auth_video`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              camera_id: id,
              password: randomPassword,
            }),
          });

          if (response.status === 401) {
            toast({
              variant: "destructive",
              title: "Lỗi xác thực",
              description: "Mật khẩu không hợp lệ",
            });
            navigate("/dashboard");
            return;
          }

          if (!response.ok) {
            throw new Error("Authentication failed");
          }

          const authData = await response.json();

          // 3. Sử dụng stream_url từ API kèm camera_id
          if (authData.stream_url) {
            const authenticatedStreamUrl = `${extractedBaseUrl}${authData.stream_url}&camera_id=${id}`;
            setCamera({ ...data, stream_url: authenticatedStreamUrl });

            // Extract token từ stream_url
            const tokenMatch = authData.stream_url.match(/token=([^&]+)/);
            if (tokenMatch) {
              setStreamToken(tokenMatch[1]);
            }
          } else {
            setCamera(data);
          }

          // Cập nhật trạng thái trực tuyến trong database
          await supabase
            .from("cameras")
            .update({ is_online: true })
            .eq("id", id);
        } catch (err) {
          console.error("Error authenticating with camera:", err);
          toast({
            variant: "destructive",
            title: "Lỗi kết nối",
            description: "Không thể kết nối với camera",
          });
          navigate("/dashboard");
          return;
        }
      } else {
        setCamera(data);
      }
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể tải thông tin camera",
      });
      navigate("/dashboard");
    } finally {
      setLoading(false);
    }
  };

  const fetchZones = async () => {
    try {
      const { data, error } = await supabase
        .from("restricted_zones")
        .select("*")
        .eq("camera_id", id);

      if (error) throw error;
      setZones(
        (data || []).map((zone) => ({
          ...zone,
          polygon_points: zone.polygon_points as unknown as Point[],
        }))
      );
    } catch (error: any) {
      console.error("Error fetching zones:", error);
    }
  };

  const handleDeleteZone = async (zoneId: string) => {
    setDeleteZoneId(zoneId);
  };

  const confirmDeleteZone = async () => {
    if (!deleteZoneId) return;

    try {
      const { error } = await supabase
        .from("restricted_zones")
        .delete()
        .eq("id", deleteZoneId);

      if (error) throw error;

      // Send POST request to camera to update zones
      if (baseUrl && id) {
        try {
          const response = await fetch(`${baseUrl}/update_zone`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              camera_id: id,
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
      }

      toast({
        title: "Thành công",
        description: "Đã xóa vùng cấm",
      });

      fetchZones();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    } finally {
      setDeleteZoneId(null);
    }
  };

  const handleBack = async () => {
    if (streamToken && baseUrl) {
      try {
        await fetch(`${baseUrl}/close_stream`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            token: streamToken,
          }),
        });
      } catch (error) {
        console.error("Error closing stream:", error);
      }
    }

    // Cập nhật trạng thái ngoại tuyến trong database
    if (id) {
      await supabase.from("cameras").update({ is_online: false }).eq("id", id);
    }

    navigate("/dashboard");
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  if (!camera) {
    return null;
  }

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border bg-card">
        <div className="container mx-auto px-4 py-4 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Button onClick={handleBack} variant="ghost" size="sm">
              <ArrowLeft className="h-4 w-4 mr-2" />
              Quay lại
            </Button>
            <div className="h-6 w-px bg-border" />
            <div className="flex items-center gap-2">
              <Video className="h-5 w-5 text-primary" />
              <div>
                <h1 className="font-semibold">{camera.name}</h1>
                {camera.location && (
                  <p className="text-xs text-muted-foreground">
                    {camera.location}
                  </p>
                )}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <div
              className={`h-2 w-2 rounded-full ${
                camera.is_online ? "bg-accent animate-pulse" : "bg-muted"
              }`}
            />
            <span className="text-sm text-muted-foreground">
              {camera.is_online ? "Trực tuyến" : "Ngoại tuyến"}
            </span>
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-xl font-semibold">Camera Stream</h2>
          <Button onClick={() => setShowEditor(true)}>
            <Plus className="h-4 w-4 mr-2" />
            Thêm vùng cấm
          </Button>
        </div>

        <Card className="overflow-hidden bg-black">
          <div className="aspect-video relative">
            <PolygonOverlay
              zones={zones}
              imageUrl={camera.stream_url}
              onDeleteZone={handleDeleteZone}
            />
          </div>
        </Card>

        {zones.length > 0 && (
          <Card className="mt-4 p-4">
            <h3 className="font-semibold mb-3">
              Các vùng cấm ({zones.length})
            </h3>
            <div className="space-y-2">
              {zones.map((zone) => (
                <div
                  key={zone.id}
                  className="flex items-center justify-between p-3 bg-secondary/20 rounded-lg"
                >
                  <span className="font-medium">{zone.name}</span>
                  <Button
                    variant="destructive"
                    size="sm"
                    onClick={() => handleDeleteZone(zone.id)}
                  >
                    <Trash2 className="h-4 w-4 mr-2" />
                    Xóa
                  </Button>
                </div>
              ))}
            </div>
          </Card>
        )}

        <div className="mt-6 grid grid-cols-1 md:grid-cols-2 gap-4">
          <Card className="p-4">
            <h3 className="font-semibold mb-2">Thông tin Camera</h3>
            <dl className="space-y-2 text-sm">
              <div>
                <dt className="text-muted-foreground">Tên:</dt>
                <dd className="font-medium">{camera.name}</dd>
              </div>
              {camera.location && (
                <div>
                  <dt className="text-muted-foreground">Vị trí:</dt>
                  <dd className="font-medium">{camera.location}</dd>
                </div>
              )}
              <div>
                <dt className="text-muted-foreground">Stream URL:</dt>
                <dd className="font-mono text-xs break-all">
                  {camera.stream_url}
                </dd>
              </div>
            </dl>
          </Card>

          <Card className="p-4">
            <h3 className="font-semibold mb-2">Hướng dẫn</h3>
            <ul className="space-y-2 text-sm text-muted-foreground">
              <li>• Stream hỗ trợ định dạng MJPEG, HLS hoặc RTSP qua HTTP</li>
              <li>• Đảm bảo Raspberry Pi đang chạy streaming server</li>
              <li>• URL mẫu: http://IP:8000/stream</li>
              <li>• Kiểm tra firewall và port forwarding nếu cần</li>
            </ul>
          </Card>
        </div>
      </main>

      {showEditor && camera && (
        <VideoPolygonEditor
          imageUrl={camera.stream_url}
          cameraId={camera.id}
          onClose={() => setShowEditor(false)}
          onSaved={() => {
            fetchZones();
            setShowEditor(false);
          }}
        />
      )}

      <AlertDialog
        open={!!deleteZoneId}
        onOpenChange={(open) => !open && setDeleteZoneId(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Xác nhận xóa</AlertDialogTitle>
            <AlertDialogDescription>
              Bạn có chắc muốn xóa vùng cấm này? Hành động này không thể hoàn
              tác.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Hủy</AlertDialogCancel>
            <AlertDialogAction onClick={confirmDeleteZone}>
              Xóa
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

export default CameraView;
