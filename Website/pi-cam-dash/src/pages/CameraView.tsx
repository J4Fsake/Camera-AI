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
import {
  apiBaseUrl,
  apiPost,
  closeStream,
  getCameraStatus,
  getStreamUrl,
} from "@/lib/api";

// How often the online indicator asks the server (GET /cameras/{id}/status).
const STATUS_POLL_MS = 5000;

interface Camera {
  id: string;
  name: string;
  location: string | null;
  is_online: boolean;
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
  // Live view: short-lived token URL for <img src>; the token is kept to close the stream on leave.
  const [streamUrl, setStreamUrl] = useState<string>("");
  const [editorUrl, setEditorUrl] = useState<string>("");
  const streamTokenRef = useRef<string | null>(null);
  const cameraRef = useRef<Camera | null>(null);
  // Online = the server receives frames from the camera (null until the first answer).
  const [online, setOnline] = useState<boolean | null>(null);
  const onlineRef = useRef<boolean | null>(null);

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

    // Cleanup khi component unmount để đóng kết nối stream
    return () => {
      releaseStream();
      setCamera(null);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  // Trạng thái trực tuyến do server báo (camera có đang gửi hình không). `cameras.is_online` cũng do
  // server ghi; trình duyệt không ghi nữa.
  useEffect(() => {
    if (!camera?.id) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const status = await getCameraStatus(camera);
        if (cancelled) return;
        const wasOnline = onlineRef.current;
        onlineRef.current = status.online;
        setOnline(status.online);
        // The camera came (back) online: the <img> may have failed while it was offline (404).
        if (status.online && wasOnline === false) {
          refreshStream();
        }
      } catch (error) {
        if (!cancelled) console.error("Error fetching camera status:", error);
      }
    };
    poll();
    const timer = window.setInterval(poll, STATUS_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camera?.id]);

  const refreshStream = async () => {
    const cam = cameraRef.current;
    if (!cam) return;
    try {
      releaseStream();
      const session = await getStreamUrl(cam);
      streamTokenRef.current = session.token;
      setStreamUrl(session.url);
    } catch (error) {
      console.error("Error refreshing stream:", error);
    }
  };

  // Stop this tab's viewer on the server (other tabs have their own tokens).
  const releaseStream = () => {
    const token = streamTokenRef.current;
    const cam = cameraRef.current;
    streamTokenRef.current = null;
    if (token && cam) {
      closeStream(token).catch((error) =>
        console.error("Error closing stream:", error)
      );
    }
  };

  const fetchCamera = async () => {
    try {
      const { data, error } = await supabase
        .from("cameras")
        .select("*")
        .eq("id", id)
        .single();

      if (error) throw error;

      cameraRef.current = data;
      setCamera(data);

      // Lấy token xem live ngắn hạn (gắn với camera này) từ server bằng JWT của user
      try {
        const session = await getStreamUrl(data);
        streamTokenRef.current = session.token;
        setStreamUrl(session.url);
      } catch (err) {
        console.error("Error authenticating with camera:", err);
        toast({
          variant: "destructive",
          title: "Lỗi kết nối",
          description:
            err instanceof Error ? err.message : "Không thể kết nối với camera",
        });
        navigate("/dashboard");
        return;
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
      if (camera && id) {
        try {
          await apiPost("/update_zone", { camera_id: id });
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

  // The editor shows its own <img>: it needs its own fresh token (the page's one may have expired).
  const openEditor = async () => {
    if (!camera) return;
    try {
      const session = await getStreamUrl(camera);
      setEditorUrl(session.url);
      setShowEditor(true);
    } catch (error) {
      toast({
        variant: "destructive",
        title: "Lỗi kết nối",
        description:
          error instanceof Error ? error.message : "Không thể kết nối với camera",
      });
    }
  };

  const handleBack = () => {
    releaseStream();
    navigate("/dashboard");
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  // Configuration display: the one server every camera talks to (VITE_API_BASE_URL).
  let serverUrl = "—";
  try {
    serverUrl = apiBaseUrl();
  } catch {
    // not configured: the live view above already reported it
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
                (online ?? camera.is_online) ? "bg-accent animate-pulse" : "bg-muted"
              }`}
            />
            <span className="text-sm text-muted-foreground">
              {(online ?? camera.is_online) ? "Trực tuyến" : "Ngoại tuyến"}
            </span>
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-xl font-semibold">Camera Stream</h2>
          <Button onClick={openEditor}>
            <Plus className="h-4 w-4 mr-2" />
            Thêm vùng cấm
          </Button>
        </div>

        <Card className="overflow-hidden bg-black">
          <div className="aspect-video relative">
            <PolygonOverlay
              zones={zones}
              imageUrl={streamUrl}
              onDeleteZone={handleDeleteZone}
            />
            {online === false && (
              <div className="absolute inset-0 flex items-center justify-center bg-black/70 pointer-events-none">
                <p className="text-sm text-white/80">
                  Camera đang ngoại tuyến (server không nhận được hình)
                </p>
              </div>
            )}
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
                <dt className="text-muted-foreground">Server URL:</dt>
                <dd className="font-mono text-xs break-all">
                  {serverUrl}
                </dd>
              </div>
            </dl>
          </Card>

          <Card className="p-4">
            <h3 className="font-semibold mb-2">Hướng dẫn</h3>
            <ul className="space-y-2 text-sm text-muted-foreground">
              <li>• Stream hỗ trợ định dạng MJPEG, HLS hoặc RTSP qua HTTP</li>
              <li>• Đảm bảo Raspberry Pi đang chạy streaming server</li>
              <li>• URL mẫu (địa chỉ CameraServer): http://IP:8000</li>
              <li>• Kiểm tra firewall và port forwarding nếu cần</li>
            </ul>
          </Card>
        </div>
      </main>

      {showEditor && camera && (
        <VideoPolygonEditor
          imageUrl={editorUrl}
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
