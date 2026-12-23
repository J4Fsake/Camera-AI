import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { supabase } from "@/integrations/supabase/client";
import { apiPost, createDeviceToken } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useToast } from "@/hooks/use-toast";
import {
  Video,
  Plus,
  LogOut,
  Trash2,
  Eye,
  Shield,
  User as UserIcon,
  Film,
  ImageIcon,
  Edit,
  Users,
  Menu,
  ChevronDown,
  ChevronUp,
  KeyRound,
  Copy,
} from "lucide-react";
import { ThemeToggle } from "@/components/ThemeToggle";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Switch } from "@/components/ui/switch";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import type { User } from "@supabase/supabase-js";
import { ChatButton } from "@/components/ChatButton";
import { RecentEvents } from "@/components/RecentEvents";
import { EventSearch } from "@/components/EventSearch";

interface Camera {
  id: string;
  name: string;
  location: string | null;
  is_online: boolean;
  person_detection_enabled: boolean | null;
  face_recognition_enabled: boolean | null;
  ai_descriptions_enabled: boolean | null;
}

const Dashboard = () => {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [user, setUser] = useState<User | null>(null);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [loading, setLoading] = useState(true);
  const [isAdmin, setIsAdmin] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editDialogOpen, setEditDialogOpen] = useState(false);
  const [newCamera, setNewCamera] = useState({
    name: "",
    location: "",
  });
  const [editCamera, setEditCamera] = useState<Camera | null>(null);
  const [aiConfigOpen, setAiConfigOpen] = useState(false);
  const [personDetectionEnabled, setPersonDetectionEnabled] = useState(false);
  const [faceRecognitionEnabled, setFaceRecognitionEnabled] = useState(false);
  // P5-1 opt-in: send a crop of the person in each intrusion snapshot to Claude for a text description.
  const [aiDescriptionsEnabled, setAiDescriptionsEnabled] = useState(false);
  // Plaintext device token: shown once right after creation, never stored in the browser.
  const [deviceToken, setDeviceToken] = useState<string | null>(null);
  const [creatingDeviceToken, setCreatingDeviceToken] = useState(false);

  useEffect(() => {
    supabase.auth.getSession().then(({ data: { session } }) => {
      if (!session) {
        navigate("/auth");
      } else {
        setUser(session.user);
        fetchCameras(session.user.id);

        checkAdminStatus(session.user.id);
      }
    });

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((event, session) => {
      if (!session) {
        navigate("/auth");
      } else {
        setUser(session.user);
        setTimeout(() => {
          checkAdminStatus(session.user.id);
        }, 0);
      }
    });

    return () => subscription.unsubscribe();
  }, [navigate]);

  const checkAdminStatus = async (userId: string) => {
    try {
      const { data, error } = await supabase.rpc("has_role", {
        _user_id: userId,
        _role: "admin",
      });
      if (!error && data) {
        setIsAdmin(true);
      }
    } catch (error) {
      console.error("Error checking admin status:", error);
    }
  };

  const fetchCameras = async (userId?: string) => {
    try {
      const id = userId || user?.id;
      if (!id) return;

      const { data, error } = await supabase
        .from("cameras")
        .select("*")
        .eq("user_id", id)
        .order("created_at", { ascending: false });

      if (error) throw error;
      setCameras(data || []);
    } catch (error: any) {
      console.error("Error fetching cameras:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể tải danh sách camera",
      });
    } finally {
      setLoading(false);
    }
  };

  const handleSignOut = async () => {
    await supabase.auth.signOut();
    navigate("/auth");
  };

  const handleAddCamera = async (e: React.FormEvent) => {
    e.preventDefault();

    try {
      const { error } = await supabase.from("cameras").insert([
        {
          ...newCamera,
          user_id: user?.id,
        },
      ]);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Camera đã được thêm",
      });

      setDialogOpen(false);
      setNewCamera({ name: "", location: "" });
      fetchCameras();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    }
  };

  const handleDeleteCamera = async (id: string) => {
    try {
      const { error } = await supabase.from("cameras").delete().eq("id", id);

      if (error) throw error;

      toast({
        title: "Đã xóa",
        description: "Camera đã được xóa",
      });

      fetchCameras();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    }
  };

  const handleEditCamera = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editCamera) return;

    try {
      const { error } = await supabase
        .from("cameras")
        .update({
          name: editCamera.name,
          location: editCamera.location,
          person_detection_enabled: personDetectionEnabled,
          face_recognition_enabled: faceRecognitionEnabled,
          ai_descriptions_enabled: aiDescriptionsEnabled,
        })
        .eq("id", editCamera.id);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Camera đã được cập nhật",
      });

      setEditDialogOpen(false);
      setEditCamera(null);
      setAiConfigOpen(false);
      fetchCameras();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    }
  };

  const handleCreateDeviceToken = async () => {
    if (!editCamera) return;
    if (
      !window.confirm(
        "Tạo token mới sẽ vô hiệu hoá token cũ (camera đang dùng token cũ sẽ không kết nối lại được). Tiếp tục?"
      )
    ) {
      return;
    }
    setCreatingDeviceToken(true);
    try {
      setDeviceToken(await createDeviceToken(editCamera));
      toast({
        title: "Đã tạo token thiết bị",
        description: "Sao chép token ngay: nó chỉ hiển thị một lần.",
      });
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tạo token thiết bị",
      });
    } finally {
      setCreatingDeviceToken(false);
    }
  };

  const handleCopyDeviceToken = async () => {
    if (!deviceToken) return;
    try {
      await navigator.clipboard.writeText(deviceToken);
      toast({ title: "Đã sao chép token" });
    } catch {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể sao chép, hãy chọn và sao chép thủ công",
      });
    }
  };

  const handleOpenEditDialog = (camera: Camera) => {
    setDeviceToken(null);
    setEditCamera(camera);
    setPersonDetectionEnabled(camera.person_detection_enabled || false);
    setFaceRecognitionEnabled(camera.face_recognition_enabled || false);
    setAiDescriptionsEnabled(camera.ai_descriptions_enabled || false);
    setAiConfigOpen(false);
    setEditDialogOpen(true);
  };

  const handlePersonDetectionToggle = async (enabled: boolean) => {
    if (!editCamera) return;

    try {
      await apiPost(
        `/cameras/${editCamera.id}/features/person-detection`,
        { enabled }
      );

      setPersonDetectionEnabled(enabled);

      // If turning off person detection, also turn off face recognition
      if (!enabled && faceRecognitionEnabled) {
        await apiPost(
          `/cameras/${editCamera.id}/features/face-recognition`,
          { enabled: false }
        );
        setFaceRecognitionEnabled(false);
      }

      toast({
        title: enabled ? "Đã bật" : "Đã tắt",
        description: enabled
          ? "Chế độ giám sát đã được bật"
          : "Chế độ giám sát đã được tắt",
      });
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể cập nhật cấu hình",
      });
    }
  };

  const handleFaceRecognitionToggle = async (enabled: boolean) => {
    if (!editCamera) return;

    try {
      await apiPost(
        `/cameras/${editCamera.id}/features/face-recognition`,
        { enabled }
      );

      setFaceRecognitionEnabled(enabled);

      toast({
        title: enabled ? "Đã bật" : "Đã tắt",
        description: enabled
          ? "Nhận diện khuôn mặt đã được bật"
          : "Nhận diện khuôn mặt đã được tắt",
      });
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể cập nhật cấu hình",
      });
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border bg-card">
        <div className="container mx-auto px-4 py-4 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="p-2 bg-primary/10 rounded-lg">
              <Video className="h-6 w-6 text-primary" />
            </div>
            <div>
              <h1 className="text-xl font-bold">SmartCam Viewer</h1>
              <p className="text-sm text-muted-foreground">{user?.email}</p>
            </div>
          </div>
          <div className="flex gap-2 items-center">
            <ThemeToggle />
            {isAdmin && (
              <Button
                onClick={() => navigate("/admin")}
                variant="secondary"
                size="sm"
              >
                <Shield className="h-4 w-4 mr-2" />
                Admin
              </Button>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="sm">
                  <Menu className="h-4 w-4 mr-2" />
                  Chức Năng
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="bg-popover">
                <DropdownMenuItem onClick={() => navigate("/profile")}>
                  <UserIcon className="h-4 w-4 mr-2" />
                  Tài khoản
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => navigate("/videos")}>
                  <Film className="h-4 w-4 mr-2" />
                  Video Đã lưu
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => navigate("/images")}>
                  <ImageIcon className="h-4 w-4 mr-2" />
                  Ảnh đã lưu
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => navigate("/known-faces")}>
                  <Users className="h-4 w-4 mr-2" />
                  Người quen
                </DropdownMenuItem>
                <DropdownMenuItem onClick={handleSignOut}>
                  <LogOut className="h-4 w-4 mr-2" />
                  Đăng xuất
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="flex items-center justify-between mb-6">
          <div>
            <h2 className="text-2xl font-bold">Danh sách Camera</h2>
            <p className="text-muted-foreground mt-1">
              Quản lý các camera của bạn
            </p>
          </div>

          <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
            <DialogTrigger asChild>
              <Button>
                <Plus className="h-4 w-4 mr-2" />
                Thêm Camera
              </Button>
            </DialogTrigger>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>Thêm Camera Mới</DialogTitle>
                <DialogDescription>
                  Nhập thông tin camera của bạn
                </DialogDescription>
              </DialogHeader>
              <form onSubmit={handleAddCamera} className="space-y-4">
                <div className="space-y-2">
                  <Label htmlFor="name">Tên Camera</Label>
                  <Input
                    id="name"
                    value={newCamera.name}
                    onChange={(e) =>
                      setNewCamera({ ...newCamera, name: e.target.value })
                    }
                    placeholder="Camera phòng khách"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="location">Vị trí (tùy chọn)</Label>
                  <Input
                    id="location"
                    value={newCamera.location}
                    onChange={(e) =>
                      setNewCamera({ ...newCamera, location: e.target.value })
                    }
                    placeholder="Phòng khách"
                  />
                </div>
                <Button type="submit" className="w-full">
                  Thêm Camera
                </Button>
              </form>
            </DialogContent>
          </Dialog>
        </div>

        {cameras.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center py-12">
              <Video className="h-16 w-16 text-muted-foreground mb-4" />
              <p className="text-lg font-medium mb-2">Chưa có camera nào</p>
              <p className="text-muted-foreground text-center mb-4">
                Thêm camera đầu tiên để bắt đầu giám sát
              </p>
            </CardContent>
          </Card>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {cameras.map((camera) => (
              <Card
                key={camera.id}
                className="hover:border-primary transition-colors"
              >
                <CardHeader>
                  <div className="flex items-start justify-between">
                    <div>
                      <CardTitle className="text-lg">{camera.name}</CardTitle>
                      {camera.location && (
                        <CardDescription>{camera.location}</CardDescription>
                      )}
                    </div>
                    <div className="flex items-center gap-1">
                      <div
                        className={`h-2 w-2 rounded-full ${
                          camera.is_online ? "bg-accent" : "bg-muted"
                        }`}
                      />
                    </div>
                  </div>
                </CardHeader>
                <CardContent>
                  <div className="flex gap-2">
                    <Button
                      onClick={() => navigate(`/camera/${camera.id}`)}
                      className="flex-1"
                      size="sm"
                    >
                      <Eye className="h-4 w-4 mr-2" />
                      Xem
                    </Button>
                    <Button
                      onClick={() => handleOpenEditDialog(camera)}
                      variant="outline"
                      size="sm"
                    >
                      <Edit className="h-4 w-4" />
                    </Button>
                    <Button
                      onClick={() => handleDeleteCamera(camera.id)}
                      variant="destructive"
                      size="sm"
                    >
                      <Trash2 className="h-4 w-4" />
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        )}

        {cameras.length > 0 && <EventSearch cameras={cameras} />}

        {cameras.length > 0 && (
          <RecentEvents
            cameraNames={Object.fromEntries(cameras.map((c) => [c.id, c.name]))}
          />
        )}
      </main>

      <Dialog
        open={editDialogOpen}
        onOpenChange={(open) => {
          setEditDialogOpen(open);
          if (!open) setDeviceToken(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Chỉnh sửa Camera</DialogTitle>
            <DialogDescription>
              Cập nhật thông tin camera của bạn
            </DialogDescription>
          </DialogHeader>
          {editCamera && (
            <form onSubmit={handleEditCamera} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="edit-name">Tên Camera</Label>
                <Input
                  id="edit-name"
                  value={editCamera.name}
                  onChange={(e) =>
                    setEditCamera({ ...editCamera, name: e.target.value })
                  }
                  placeholder="Camera phòng khách"
                  required
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="edit-location">Vị trí (tùy chọn)</Label>
                <Input
                  id="edit-location"
                  value={editCamera.location || ""}
                  onChange={(e) =>
                    setEditCamera({ ...editCamera, location: e.target.value })
                  }
                  placeholder="Phòng khách"
                />
              </div>

              {/* AI Configuration Section */}
              <div className="border border-border rounded-lg p-4 space-y-4">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <Switch
                      checked={personDetectionEnabled}
                      onCheckedChange={handlePersonDetectionToggle}
                    />
                    <Collapsible
                      open={aiConfigOpen}
                      onOpenChange={setAiConfigOpen}
                    >
                      <CollapsibleTrigger className="flex items-center gap-1 text-sm font-medium cursor-pointer hover:text-primary transition-colors">
                        Bật Chế độ Giám sát
                        {aiConfigOpen ? (
                          <ChevronUp className="h-4 w-4" />
                        ) : (
                          <ChevronDown className="h-4 w-4" />
                        )}
                      </CollapsibleTrigger>
                      <CollapsibleContent className="mt-4 ml-6 space-y-3">
                        <div className="flex items-center gap-2">
                          <Switch
                            checked={faceRecognitionEnabled}
                            onCheckedChange={handleFaceRecognitionToggle}
                            disabled={!personDetectionEnabled}
                          />
                          <span
                            className={`text-sm ${
                              !personDetectionEnabled
                                ? "text-muted-foreground"
                                : ""
                            }`}
                          >
                            Bật Chế độ Nhận diện khuôn mặt
                          </span>
                        </div>
                        {!personDetectionEnabled && (
                          <p className="text-xs text-muted-foreground">
                            Bật Chế độ Giám sát để sử dụng tính năng này
                          </p>
                        )}
                      </CollapsibleContent>
                    </Collapsible>
                  </div>
                </div>
              </div>

              {/* P5-1: opt-in to AI descriptions (snapshots leave the server for Claude) */}
              <div className="border border-border rounded-lg p-4 space-y-2">
                <div className="flex items-center gap-2">
                  <Switch
                    id="edit-ai-descriptions"
                    checked={aiDescriptionsEnabled}
                    onCheckedChange={setAiDescriptionsEnabled}
                  />
                  <Label htmlFor="edit-ai-descriptions" className="cursor-pointer">
                    Mô tả sự kiện bằng AI (gửi ảnh cho Claude)
                  </Label>
                </div>
                <p className="text-xs text-muted-foreground">
                  Khi có người xâm nhập, ảnh người đó (đã cắt khỏi khung hình) được gửi tới Claude API của Anthropic
                  để tạo mô tả ngắn (trang phục, đồ mang theo, hành động), phục vụ tìm kiếm bằng câu hỏi. Mặc định
                  tắt; camera tắt tuỳ chọn này không bao giờ gửi ảnh. Có hiệu lực sau khi bấm Cập nhật, và khi
                  server bật <code>AI_DESCRIBE_ENABLED</code>.
                </p>
              </div>

              <div className="space-y-2 pt-4 border-t">
                <Label>Token thiết bị</Label>
                <p className="text-xs text-muted-foreground">
                  Camera dùng token này để gửi hình lên server (
                  <code>--token</code> của client). Server chỉ lưu bản băm.
                </p>
                {deviceToken && (
                  <div className="flex gap-2">
                    <Input
                      readOnly
                      value={deviceToken}
                      className="font-mono text-xs"
                      onFocus={(e) => e.target.select()}
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="icon"
                      onClick={handleCopyDeviceToken}
                      title="Sao chép"
                    >
                      <Copy className="h-4 w-4" />
                    </Button>
                  </div>
                )}
                <Button
                  type="button"
                  variant="secondary"
                  onClick={handleCreateDeviceToken}
                  disabled={creatingDeviceToken}
                >
                  <KeyRound className="h-4 w-4 mr-2" />
                  {creatingDeviceToken ? "Đang tạo..." : "Tạo token thiết bị"}
                </Button>
              </div>

              <div className="flex gap-2">
                <Button type="submit" className="flex-1">
                  Cập nhật
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    setEditDialogOpen(false);
                    setEditCamera(null);
                    setAiConfigOpen(false);
                    setDeviceToken(null);
                  }}
                >
                  Hủy
                </Button>
              </div>
            </form>
          )}
        </DialogContent>
      </Dialog>

      <ChatButton />
    </div>
  );
};

export default Dashboard;
