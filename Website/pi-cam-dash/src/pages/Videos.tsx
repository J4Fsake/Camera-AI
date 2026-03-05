import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { supabase } from "@/integrations/supabase/client";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { useToast } from "@/hooks/use-toast";
import { ArrowLeft, Video as VideoIcon, Calendar, Trash2 } from "lucide-react";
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

interface Camera {
  id: string;
  name: string;
  stream_url: string;
  location: string | null;
}

const Videos = () => {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<Camera | null>(null);
  const [videoDays, setVideoDays] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingDays, setLoadingDays] = useState(false);

  // Delete confirmation state
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [dayToDelete, setDayToDelete] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    fetchCameras();
  }, []);

  const fetchCameras = async () => {
    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();

      if (!user) {
        navigate("/auth");
        return;
      }

      const { data, error } = await supabase
        .from("cameras")
        .select("id, name, stream_url, location")
        .eq("user_id", user.id)
        .order("created_at", { ascending: false });

      if (error) throw error;
      setCameras(data || []);
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể tải danh sách camera",
      });
    } finally {
      setLoading(false);
    }
  };

  const fetchVideoDays = async (camera: Camera) => {
    setLoadingDays(true);
    setSelectedCamera(camera);
    setVideoDays([]);

    try {
      const baseUrl = camera.stream_url.replace(/\/stream.*$/, "");
      const response = await fetch(`${baseUrl}/video_days`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ camera_id: camera.id }),
      });

      if (!response.ok) {
        throw new Error("Không thể lấy danh sách ngày có video");
      }

      const data = await response.json();
      setVideoDays(data.days || []);
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể lấy danh sách ngày có video",
      });
    } finally {
      setLoadingDays(false);
    }
  };

  const handleDeleteDay = async () => {
    if (!selectedCamera || !dayToDelete) return;

    setDeleting(true);
    try {
      const baseUrl = selectedCamera.stream_url.replace(/\/stream.*$/, "");
      const response = await fetch(`${baseUrl}/videos/delete`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          camera_id: selectedCamera.id,
          day: dayToDelete,
        }),
      });

      if (!response.ok) {
        throw new Error("Không thể xóa video");
      }

      // Remove day from list
      setVideoDays((prev) => prev.filter((d) => d !== dayToDelete));

      toast({
        title: "Thành công",
        description: `Đã xóa video ngày ${dayToDelete}`,
      });
    } catch (error: any) {
      console.error("Error deleting video day:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể xóa video",
      });
    } finally {
      setDeleting(false);
      setDeleteDialogOpen(false);
      setDayToDelete(null);
    }
  };

  const openDeleteDialog = (day: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setDayToDelete(day);
    setDeleteDialogOpen(true);
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-gradient-to-br from-background via-background to-muted/20">
      <header className="border-b bg-card/50 backdrop-blur-sm">
        <div className="container mx-auto px-4 py-4">
          <Button variant="ghost" onClick={() => navigate("/dashboard")}>
            <ArrowLeft className="h-4 w-4 mr-2" />
            Quay lại Dashboard
          </Button>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="flex items-center gap-3 mb-6">
          <div className="p-3 bg-primary/10 rounded-xl">
            <VideoIcon className="h-8 w-8 text-primary" />
          </div>
          <div>
            <h1 className="text-3xl font-bold">Video đã lưu</h1>
            <p className="text-muted-foreground">Xem lại các video từ camera</p>
          </div>
        </div>

        {!selectedCamera ? (
          <>
            <h2 className="text-xl font-semibold mb-4">
              Chọn camera để xem video
            </h2>
            {cameras.length === 0 ? (
              <Card>
                <CardContent className="flex flex-col items-center justify-center py-12">
                  <VideoIcon className="h-16 w-16 text-muted-foreground mb-4" />
                  <p className="text-lg font-medium mb-2">Chưa có camera nào</p>
                  <p className="text-muted-foreground text-center">
                    Vui lòng thêm camera từ Dashboard
                  </p>
                </CardContent>
              </Card>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {cameras.map((camera) => (
                  <Card
                    key={camera.id}
                    className="hover:border-primary transition-colors cursor-pointer"
                    onClick={() => fetchVideoDays(camera)}
                  >
                    <CardHeader>
                      <CardTitle className="text-lg">{camera.name}</CardTitle>
                      {camera.location && (
                        <CardDescription>{camera.location}</CardDescription>
                      )}
                    </CardHeader>
                    <CardContent>
                      <Button className="w-full">
                        <VideoIcon className="h-4 w-4 mr-2" />
                        Xem video đã lưu
                      </Button>
                    </CardContent>
                  </Card>
                ))}
              </div>
            )}
          </>
        ) : (
          <>
            <div className="mb-6">
              <Button
                variant="ghost"
                onClick={() => {
                  setSelectedCamera(null);
                  setVideoDays([]);
                }}
              >
                <ArrowLeft className="h-4 w-4 mr-2" />
                Quay lại danh sách camera
              </Button>
              <h2 className="text-xl font-semibold mt-4">
                {selectedCamera.name}
              </h2>
              <p className="text-muted-foreground">Chọn ngày để xem video</p>
            </div>

            {loadingDays ? (
              <div className="flex items-center justify-center py-12">
                <p className="text-muted-foreground">Đang tải...</p>
              </div>
            ) : videoDays.length === 0 ? (
              <Card>
                <CardContent className="flex flex-col items-center justify-center py-12">
                  <Calendar className="h-16 w-16 text-muted-foreground mb-4" />
                  <p className="text-lg font-medium mb-2">Chưa có video nào</p>
                  <p className="text-muted-foreground text-center">
                    Không có video đã lưu cho camera này
                  </p>
                </CardContent>
              </Card>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {videoDays.map((day) => (
                  <Card
                    key={day}
                    className="hover:border-primary transition-colors cursor-pointer"
                  >
                    <CardHeader>
                      <CardTitle className="text-lg flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <Calendar className="h-5 w-5 text-primary" />
                          {day}
                        </div>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="h-8 w-8 text-destructive hover:text-destructive hover:bg-destructive/10"
                          onClick={(e) => openDeleteDialog(day, e)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </CardTitle>
                    </CardHeader>
                    <CardContent>
                      <Button
                        className="w-full"
                        onClick={() =>
                          navigate("/video-playback", {
                            state: {
                              camera: selectedCamera,
                              date: day,
                            },
                          })
                        }
                      >
                        Xem video ngày này
                      </Button>
                    </CardContent>
                  </Card>
                ))}
              </div>
            )}
          </>
        )}
      </main>

      {/* Delete Confirmation Dialog */}
      <AlertDialog open={deleteDialogOpen} onOpenChange={setDeleteDialogOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Xác nhận xóa video</AlertDialogTitle>
            <AlertDialogDescription>
              Bạn có chắc chắn muốn xóa tất cả video ngày {dayToDelete}? Hành
              động này không thể hoàn tác.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>Hủy</AlertDialogCancel>
            <AlertDialogAction
              onClick={handleDeleteDay}
              disabled={deleting}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {deleting ? "Đang xóa..." : "Xóa"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};

export default Videos;
