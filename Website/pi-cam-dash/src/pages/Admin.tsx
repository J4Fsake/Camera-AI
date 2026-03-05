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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "sonner";
import {
  LogOut,
  Shield,
  Users,
  Camera,
  BarChart3,
  Plus,
  Trash2,
  Edit,
  Save,
  X,
  Search,
  MessageSquare,
  Send,
} from "lucide-react";
import { ThemeToggle } from "@/components/ThemeToggle";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Textarea } from "@/components/ui/textarea";

interface CameraData {
  id: string;
  user_id: string;
  name: string;
  location: string | null;
  stream_url: string;
  password: string | null;
  is_online: boolean;
  created_at: string;
}

interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  phone_number: string | null;
  created_at: string;
}

const Admin = () => {
  const navigate = useNavigate();
  const [isAdmin, setIsAdmin] = useState(false);
  const [loading, setLoading] = useState(true);
  const [allCameras, setAllCameras] = useState<CameraData[]>([]);
  const [allUsers, setAllUsers] = useState<UserProfile[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [cameraSearchQuery, setCameraSearchQuery] = useState("");

  // Message states
  const [conversations, setConversations] = useState<any[]>([]);
  const [selectedConversation, setSelectedConversation] = useState<any>(null);
  const [messages, setMessages] = useState<any[]>([]);
  const [newMessage, setNewMessage] = useState("");
  const [totalUnreadCount, setTotalUnreadCount] = useState(0);

  // Dialog states
  const [addUserOpen, setAddUserOpen] = useState(false);
  const [editUserOpen, setEditUserOpen] = useState(false);
  const [addCameraOpen, setAddCameraOpen] = useState(false);
  const [editingCamera, setEditingCamera] = useState<CameraData | null>(null);
  const [editingUser, setEditingUser] = useState<UserProfile | null>(null);

  // Form states
  const [newUser, setNewUser] = useState({
    email: "",
    password: "",
    full_name: "",
    phone_number: "",
  });
  const [newCamera, setNewCamera] = useState({
    name: "",
    stream_url: "",
    location: "",
    password: "",
    user_id: "",
    is_online: false,
  });

  useEffect(() => {
    checkAdminAccess();
  }, []);

  const checkAdminAccess = async () => {
    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();

      if (!user) {
        navigate("/auth");
        return;
      }

      const { data, error } = await supabase.rpc("has_role", {
        _user_id: user.id,
        _role: "admin",
      });

      if (error) throw error;

      if (!data) {
        toast.error("Bạn không có quyền truy cập trang này");
        navigate("/dashboard");
        return;
      }

      setIsAdmin(true);
      fetchAllData();
    } catch (error) {
      console.error("Error checking admin access:", error);
      toast.error("Lỗi kiểm tra quyền truy cập");
      navigate("/dashboard");
    } finally {
      setLoading(false);
    }
  };

  const fetchAllData = () => {
    fetchAllCameras();
    fetchAllUsers();
    fetchConversations();
  };

  const fetchConversations = async () => {
    try {
      const { data, error } = await supabase
        .from("conversations")
        .select("*")
        .order("updated_at", { ascending: false });

      if (error) throw error;

      // Get profiles and auth data
      const { data: profiles } = await supabase
        .from("profiles")
        .select("id, full_name");

      const { data: authData } = await supabase.auth.admin.listUsers();

      const conversationsWithDetails = (data || []).map((conv) => {
        const profile = profiles?.find((p) => p.id === conv.user_id);
        const authUser = authData?.users.find(
          (u: any) => u.id === conv.user_id
        );

        return {
          ...conv,
          user_name: profile?.full_name || "Người dùng",
          user_email: authUser?.email || "N/A",
        };
      });

      setConversations(conversationsWithDetails);

      // Calculate total unread count
      const total = conversationsWithDetails.reduce(
        (sum, conv) => sum + (conv.unread_count || 0),
        0
      );
      setTotalUnreadCount(total);
    } catch (error) {
      console.error("Error fetching conversations:", error);
      toast.error("Lỗi tải danh sách tin nhắn");
    }
  };

  const fetchMessages = async (conversationId: string) => {
    try {
      console.log("Admin loading messages for conversation:", conversationId);
      const { data, error } = await supabase
        .from("messages")
        .select("*")
        .eq("conversation_id", conversationId)
        .order("created_at", { ascending: true });

      if (error) throw error;
      console.log("Admin loaded messages:", data?.length || 0);
      setMessages(data || []);
    } catch (error) {
      console.error("Error fetching messages:", error);
    }
  };

  const handleSendAdminMessage = async () => {
    if (!newMessage.trim() || !selectedConversation) return;

    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();
      if (!user) return;

      const { error } = await supabase.from("messages").insert({
        conversation_id: selectedConversation.id,
        sender_id: user.id,
        content: newMessage,
        is_admin: true,
      });

      if (error) throw error;

      setNewMessage("");
      toast.success("Tin nhắn đã được gửi");
    } catch (error) {
      console.error("Error sending message:", error);
      toast.error("Không thể gửi tin nhắn");
    }
  };

  // Realtime subscription for conversations
  useEffect(() => {
    const channel = supabase
      .channel("admin-conversations")
      .on(
        "postgres_changes",
        {
          event: "UPDATE",
          schema: "public",
          table: "conversations",
        },
        () => {
          fetchConversations();
        }
      )
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  // Realtime subscriptions for messages
  useEffect(() => {
    if (!selectedConversation) return;

    console.log(
      "Admin setting up realtime for conversation:",
      selectedConversation.id
    );
    fetchMessages(selectedConversation.id);

    const channel = supabase
      .channel(`admin-messages-${selectedConversation.id}`)
      .on(
        "postgres_changes",
        {
          event: "INSERT",
          schema: "public",
          table: "messages",
          filter: `conversation_id=eq.${selectedConversation.id}`,
        },
        (payload) => {
          console.log("Admin received new message:", payload.new);
          setMessages((prev) => {
            // Avoid duplicates
            if (prev.find((m: any) => m.id === payload.new.id)) {
              return prev;
            }
            return [...prev, payload.new as any];
          });
        }
      )
      .subscribe((status) => {
        console.log("Admin realtime subscription status:", status);
      });

    return () => {
      console.log("Admin removing realtime channel");
      supabase.removeChannel(channel);
    };
  }, [selectedConversation]);

  useEffect(() => {
    const channel = supabase
      .channel("admin-conversations")
      .on(
        "postgres_changes",
        {
          event: "*",
          schema: "public",
          table: "conversations",
        },
        () => {
          fetchConversations();
        }
      )
      .subscribe();

    return () => {
      supabase.removeChannel(channel);
    };
  }, []);

  const fetchAllUsers = async () => {
    try {
      // Fetch profiles first
      const { data: profiles, error: profileError } = await supabase
        .from("profiles")
        .select("*")
        .order("created_at", { ascending: false });

      if (profileError) throw profileError;

      // Fetch auth users to get emails
      const { data: authData, error: authError } =
        await supabase.auth.admin.listUsers();

      if (authError) throw authError;

      // Merge profile data with email from auth
      const mergedUsers: UserProfile[] = (profiles || []).map((profile) => {
        const authUser = authData.users.find((u: any) => u.id === profile.id);
        return {
          id: profile.id,
          full_name: profile.full_name,
          phone_number: profile.phone_number,
          created_at: profile.created_at,
          email: authUser?.email || "N/A",
        };
      });

      setAllUsers(mergedUsers);
    } catch (error) {
      console.error("Error fetching users:", error);
      toast.error("Lỗi tải danh sách người dùng");
    }
  };

  const fetchAllCameras = async () => {
    try {
      const { data, error } = await supabase
        .from("cameras")
        .select("*")
        .order("created_at", { ascending: false });

      if (error) throw error;
      setAllCameras(data || []);
    } catch (error) {
      console.error("Error fetching cameras:", error);
      toast.error("Lỗi tải danh sách camera");
    }
  };

  const handleAddUser = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const { data: authData, error: authError } =
        await supabase.auth.admin.createUser({
          email: newUser.email,
          password: newUser.password,
          email_confirm: true,
          user_metadata: {
            full_name: newUser.full_name,
            phone_number: newUser.phone_number,
          },
        });

      if (authError) throw authError;

      toast.success("Đã thêm người dùng thành công");
      setAddUserOpen(false);
      setNewUser({ email: "", password: "", full_name: "", phone_number: "" });
      fetchAllUsers();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const handleUpdateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingUser) return;

    try {
      // Update profile
      const { error: profileError } = await supabase
        .from("profiles")
        .update({
          full_name: editingUser.full_name,
          phone_number: editingUser.phone_number,
        })
        .eq("id", editingUser.id);

      if (profileError) throw profileError;

      // Update password if provided
      if (
        (editingUser as any).newPassword &&
        (editingUser as any).newPassword.trim() !== ""
      ) {
        const { error: passwordError } =
          await supabase.auth.admin.updateUserById(editingUser.id, {
            password: (editingUser as any).newPassword,
          });

        if (passwordError) throw passwordError;
      }

      toast.success("Đã cập nhật thông tin người dùng");
      setEditUserOpen(false);
      setEditingUser(null);
      fetchAllUsers();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const handleAddCamera = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const { error } = await supabase.from("cameras").insert([newCamera]);

      if (error) throw error;

      toast.success("Đã thêm camera thành công");
      setAddCameraOpen(false);
      setNewCamera({
        name: "",
        stream_url: "",
        location: "",
        password: "",
        user_id: "",
        is_online: false,
      });
      fetchAllCameras();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const handleUpdateCamera = async (camera: CameraData) => {
    try {
      const { error } = await supabase
        .from("cameras")
        .update({
          name: camera.name,
          location: camera.location,
          stream_url: camera.stream_url,
          is_online: camera.is_online,
        })
        .eq("id", camera.id);

      if (error) throw error;

      toast.success("Đã cập nhật camera");
      setEditingCamera(null);
      fetchAllCameras();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const handleDeleteCamera = async (id: string) => {
    if (!confirm("Bạn có chắc muốn xóa camera này?")) return;

    try {
      const { error } = await supabase.from("cameras").delete().eq("id", id);

      if (error) throw error;
      toast.success("Đã xóa camera");
      fetchAllCameras();
    } catch (error: any) {
      toast.error(error.message);
    }
  };

  const handleSignOut = async () => {
    await supabase.auth.signOut();
    navigate("/");
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang kiểm tra quyền truy cập...</p>
      </div>
    );
  }

  if (!isAdmin) {
    return null;
  }

  return (
    <div className="min-h-screen bg-gradient-to-br from-background via-background to-muted/20">
      <nav className="border-b bg-card/50 backdrop-blur-sm sticky top-0 z-10">
        <div className="container mx-auto px-4 py-4 flex justify-between items-center">
          <div className="flex items-center gap-2">
            <Shield className="h-6 w-6 text-primary" />
            <h1 className="text-2xl font-bold">Admin Dashboard</h1>
          </div>
          <div className="flex items-center gap-2">
            <ThemeToggle />
            <Button variant="destructive" onClick={handleSignOut}>
              <LogOut className="mr-2 h-4 w-4" />
              Đăng Xuất
            </Button>
          </div>
        </div>
      </nav>

      <main className="container mx-auto px-4 py-8">
        <Tabs defaultValue="users" className="space-y-6">
          <TabsList className="grid w-full grid-cols-4 lg:w-[800px]">
            <TabsTrigger value="users">
              <Users className="h-4 w-4 mr-2" />
              Quản Lý Người Dùng
            </TabsTrigger>
            <TabsTrigger value="cameras">
              <Camera className="h-4 w-4 mr-2" />
              Quản Lý Camera
            </TabsTrigger>
            <TabsTrigger value="messages" className="relative">
              <MessageSquare className="h-4 w-4 mr-2" />
              Tin Nhắn
              {totalUnreadCount > 0 && (
                <Badge
                  variant="destructive"
                  className="ml-2 h-5 w-5 rounded-full p-0 flex items-center justify-center text-xs"
                >
                  {totalUnreadCount > 99 ? "99+" : totalUnreadCount}
                </Badge>
              )}
            </TabsTrigger>
            <TabsTrigger value="stats">
              <BarChart3 className="h-4 w-4 mr-2" />
              Thống Kê
            </TabsTrigger>
          </TabsList>

          {/* User Management Tab */}
          <TabsContent value="users" className="space-y-4">
            <Card>
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <Users className="h-5 w-5" />
                    Quản Lý Người Dùng
                  </CardTitle>
                  <CardDescription>
                    Xem và chỉnh sửa thông tin người dùng
                  </CardDescription>
                </div>
                <Dialog open={addUserOpen} onOpenChange={setAddUserOpen}>
                  <DialogTrigger asChild>
                    <Button>
                      <Plus className="h-4 w-4 mr-2" />
                      Thêm Người Dùng
                    </Button>
                  </DialogTrigger>
                  <DialogContent>
                    <DialogHeader>
                      <DialogTitle>Thêm Người Dùng Mới</DialogTitle>
                      <DialogDescription>
                        Tạo tài khoản người dùng mới
                      </DialogDescription>
                    </DialogHeader>
                    <form onSubmit={handleAddUser} className="space-y-4">
                      <div className="space-y-2">
                        <Label htmlFor="email">Email</Label>
                        <Input
                          id="email"
                          type="email"
                          value={newUser.email}
                          onChange={(e) =>
                            setNewUser({ ...newUser, email: e.target.value })
                          }
                          placeholder="user@example.com"
                          required
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="password">Mật khẩu</Label>
                        <Input
                          id="password"
                          type="password"
                          value={newUser.password}
                          onChange={(e) =>
                            setNewUser({ ...newUser, password: e.target.value })
                          }
                          placeholder="********"
                          required
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="full_name">Họ và Tên</Label>
                        <Input
                          id="full_name"
                          value={newUser.full_name}
                          onChange={(e) =>
                            setNewUser({
                              ...newUser,
                              full_name: e.target.value,
                            })
                          }
                          placeholder="Nguyễn Văn A"
                          required
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="phone_number">Số Điện Thoại</Label>
                        <Input
                          id="phone_number"
                          value={newUser.phone_number}
                          onChange={(e) =>
                            setNewUser({
                              ...newUser,
                              phone_number: e.target.value,
                            })
                          }
                          placeholder="0123456789"
                        />
                      </div>
                      <Button type="submit" className="w-full">
                        Tạo Người Dùng
                      </Button>
                    </form>
                  </DialogContent>
                </Dialog>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="relative">
                  <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                  <Input
                    placeholder="Tìm kiếm theo tên, email, số điện thoại..."
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    className="pl-10"
                  />
                </div>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Họ Tên</TableHead>
                      <TableHead>Email</TableHead>
                      <TableHead>Số Điện Thoại</TableHead>
                      <TableHead>Số Camera</TableHead>
                      <TableHead>Ngày Tạo</TableHead>
                      <TableHead className="text-right">Thao Tác</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {allUsers
                      .filter((user) => {
                        const query = searchQuery.toLowerCase();
                        return (
                          user.full_name.toLowerCase().includes(query) ||
                          user.email.toLowerCase().includes(query) ||
                          (user.phone_number &&
                            user.phone_number.toLowerCase().includes(query))
                        );
                      })
                      .map((user) => {
                        const userCameras = allCameras.filter(
                          (c) => c.user_id === user.id
                        );
                        return (
                          <TableRow key={user.id}>
                            <TableCell className="font-medium">
                              {user.full_name || "N/A"}
                            </TableCell>
                            <TableCell>{user.email}</TableCell>
                            <TableCell>{user.phone_number || "N/A"}</TableCell>
                            <TableCell>
                              <Badge variant="secondary">
                                {userCameras.length}
                              </Badge>
                            </TableCell>
                            <TableCell>
                              {new Date(user.created_at).toLocaleDateString(
                                "vi-VN"
                              )}
                            </TableCell>
                            <TableCell className="text-right">
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={() => {
                                  setEditingUser(user);
                                  setEditUserOpen(true);
                                }}
                              >
                                <Edit className="h-4 w-4" />
                              </Button>
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    {allUsers.length === 0 && (
                      <TableRow>
                        <TableCell
                          colSpan={6}
                          className="text-center text-muted-foreground"
                        >
                          Chưa có người dùng nào trong hệ thống
                        </TableCell>
                      </TableRow>
                    )}
                    {allUsers.length > 0 &&
                      allUsers.filter((user) => {
                        const query = searchQuery.toLowerCase();
                        return (
                          user.full_name.toLowerCase().includes(query) ||
                          user.email.toLowerCase().includes(query) ||
                          (user.phone_number &&
                            user.phone_number.toLowerCase().includes(query))
                        );
                      }).length === 0 && (
                        <TableRow>
                          <TableCell
                            colSpan={6}
                            className="text-center text-muted-foreground"
                          >
                            Không tìm thấy người dùng nào
                          </TableCell>
                        </TableRow>
                      )}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>

            {/* Edit User Dialog */}
            <Dialog open={editUserOpen} onOpenChange={setEditUserOpen}>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Chỉnh Sửa Thông Tin Người Dùng</DialogTitle>
                  <DialogDescription>
                    Cập nhật thông tin người dùng
                  </DialogDescription>
                </DialogHeader>
                {editingUser && (
                  <form onSubmit={handleUpdateUser} className="space-y-4">
                    <div className="space-y-2">
                      <Label htmlFor="edit_email">Email</Label>
                      <Input
                        id="edit_email"
                        type="email"
                        value={editingUser.email}
                        disabled
                        className="bg-muted"
                      />
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="edit_full_name">Họ và Tên</Label>
                      <Input
                        id="edit_full_name"
                        value={editingUser.full_name}
                        onChange={(e) =>
                          setEditingUser({
                            ...editingUser,
                            full_name: e.target.value,
                          })
                        }
                        placeholder="Nguyễn Văn A"
                        required
                      />
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="edit_phone_number">Số Điện Thoại</Label>
                      <Input
                        id="edit_phone_number"
                        value={editingUser.phone_number || ""}
                        onChange={(e) =>
                          setEditingUser({
                            ...editingUser,
                            phone_number: e.target.value,
                          })
                        }
                        placeholder="0123456789"
                      />
                    </div>
                    <div className="space-y-2">
                      <Label htmlFor="edit_password">
                        Mật Khẩu Mới (để trống nếu không đổi)
                      </Label>
                      <Input
                        id="edit_password"
                        type="password"
                        value={(editingUser as any).newPassword || ""}
                        onChange={(e) =>
                          setEditingUser({
                            ...editingUser,
                            newPassword: e.target.value,
                          } as any)
                        }
                        placeholder="********"
                      />
                    </div>
                    <Button type="submit" className="w-full">
                      Cập Nhật
                    </Button>
                  </form>
                )}
              </DialogContent>
            </Dialog>
          </TabsContent>

          {/* Camera Management Tab */}
          <TabsContent value="cameras" className="space-y-4">
            <Card>
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <Camera className="h-5 w-5" />
                    Quản Lý Tất Cả Camera
                  </CardTitle>
                  <CardDescription>
                    Thêm, sửa, xóa camera trong hệ thống
                  </CardDescription>
                </div>
                <Dialog open={addCameraOpen} onOpenChange={setAddCameraOpen}>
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
                        Thêm camera cho người dùng
                      </DialogDescription>
                    </DialogHeader>
                    <form onSubmit={handleAddCamera} className="space-y-4">
                      <div className="space-y-2">
                        <Label htmlFor="camera_name">Tên Camera</Label>
                        <Input
                          id="camera_name"
                          value={newCamera.name}
                          onChange={(e) =>
                            setNewCamera({ ...newCamera, name: e.target.value })
                          }
                          placeholder="Camera phòng khách"
                          required
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="stream_url">URL Stream</Label>
                        <Input
                          id="stream_url"
                          value={newCamera.stream_url}
                          onChange={(e) =>
                            setNewCamera({
                              ...newCamera,
                              stream_url: e.target.value,
                            })
                          }
                          placeholder="http://..."
                          required
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="location">Vị Trí</Label>
                        <Input
                          id="location"
                          value={newCamera.location}
                          onChange={(e) =>
                            setNewCamera({
                              ...newCamera,
                              location: e.target.value,
                            })
                          }
                          placeholder="Phòng khách"
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="camera_user_id">Chọn Người Dùng</Label>
                        <Select
                          value={newCamera.user_id}
                          onValueChange={(value) =>
                            setNewCamera({ ...newCamera, user_id: value })
                          }
                        >
                          <SelectTrigger>
                            <SelectValue placeholder="Chọn người dùng" />
                          </SelectTrigger>
                          <SelectContent>
                            {allUsers.map((user) => (
                              <SelectItem key={user.id} value={user.id}>
                                {user.full_name} ({user.email})
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>
                      <Button type="submit" className="w-full">
                        Thêm Camera
                      </Button>
                    </form>
                  </DialogContent>
                </Dialog>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="relative">
                  <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                  <Input
                    placeholder="Tìm kiếm theo tên camera, vị trí, URL stream, tên hoặc email người dùng..."
                    value={cameraSearchQuery}
                    onChange={(e) => setCameraSearchQuery(e.target.value)}
                    className="pl-10"
                  />
                </div>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Tên Camera</TableHead>
                      <TableHead>Vị Trí</TableHead>
                      <TableHead>URL Stream</TableHead>
                      <TableHead>Trạng Thái</TableHead>
                      <TableHead>Người Dùng</TableHead>
                      <TableHead className="text-right">Thao Tác</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {allCameras
                      .filter((camera) => {
                        const query = cameraSearchQuery.toLowerCase();
                        const owner = allUsers.find(
                          (u) => u.id === camera.user_id
                        );
                        return (
                          camera.name.toLowerCase().includes(query) ||
                          (camera.location &&
                            camera.location.toLowerCase().includes(query)) ||
                          camera.stream_url.toLowerCase().includes(query) ||
                          (owner?.full_name &&
                            owner.full_name.toLowerCase().includes(query)) ||
                          (owner?.email &&
                            owner.email.toLowerCase().includes(query))
                        );
                      })
                      .map((camera) => {
                        const owner = allUsers.find(
                          (u) => u.id === camera.user_id
                        );
                        return (
                          <TableRow key={camera.id}>
                            <TableCell>
                              {editingCamera?.id === camera.id ? (
                                <Input
                                  value={editingCamera.name}
                                  onChange={(e) =>
                                    setEditingCamera({
                                      ...editingCamera,
                                      name: e.target.value,
                                    })
                                  }
                                  className="h-8"
                                />
                              ) : (
                                <span className="font-medium">
                                  {camera.name}
                                </span>
                              )}
                            </TableCell>
                            <TableCell>
                              {editingCamera?.id === camera.id ? (
                                <Input
                                  value={editingCamera.location || ""}
                                  onChange={(e) =>
                                    setEditingCamera({
                                      ...editingCamera,
                                      location: e.target.value,
                                    })
                                  }
                                  className="h-8"
                                />
                              ) : (
                                camera.location || "N/A"
                              )}
                            </TableCell>
                            <TableCell className="max-w-[200px] truncate">
                              {editingCamera?.id === camera.id ? (
                                <Input
                                  value={editingCamera.stream_url}
                                  onChange={(e) =>
                                    setEditingCamera({
                                      ...editingCamera,
                                      stream_url: e.target.value,
                                    })
                                  }
                                  className="h-8"
                                  placeholder="URL Stream"
                                />
                              ) : (
                                <p>{camera.stream_url}</p>
                              )}
                            </TableCell>
                            <TableCell>
                              <Badge
                                variant={
                                  camera.is_online ? "default" : "secondary"
                                }
                              >
                                {camera.is_online ? "Online" : "Offline"}
                              </Badge>
                            </TableCell>
                            <TableCell>
                              <div>
                                <p className="font-medium">
                                  {owner?.full_name || "N/A"}
                                </p>
                                <p className="text-sm text-muted-foreground">
                                  {owner?.email || camera.user_id}
                                </p>
                              </div>
                            </TableCell>
                            <TableCell className="text-right">
                              <div className="flex gap-2 justify-end">
                                {editingCamera?.id === camera.id ? (
                                  <>
                                    <Button
                                      variant="default"
                                      size="sm"
                                      onClick={() =>
                                        handleUpdateCamera(editingCamera)
                                      }
                                    >
                                      <Save className="h-4 w-4" />
                                    </Button>
                                    <Button
                                      variant="outline"
                                      size="sm"
                                      onClick={() => setEditingCamera(null)}
                                    >
                                      <X className="h-4 w-4" />
                                    </Button>
                                  </>
                                ) : (
                                  <>
                                    <Button
                                      variant="outline"
                                      size="sm"
                                      onClick={() => setEditingCamera(camera)}
                                    >
                                      <Edit className="h-4 w-4" />
                                    </Button>
                                    <Button
                                      variant="destructive"
                                      size="sm"
                                      onClick={() =>
                                        handleDeleteCamera(camera.id)
                                      }
                                    >
                                      <Trash2 className="h-4 w-4" />
                                    </Button>
                                  </>
                                )}
                              </div>
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    {allCameras.length === 0 && (
                      <TableRow>
                        <TableCell
                          colSpan={6}
                          className="text-center text-muted-foreground"
                        >
                          Chưa có camera nào trong hệ thống
                        </TableCell>
                      </TableRow>
                    )}
                    {allCameras.length > 0 &&
                      allCameras.filter((camera) => {
                        const query = cameraSearchQuery.toLowerCase();
                        const owner = allUsers.find(
                          (u) => u.id === camera.user_id
                        );
                        return (
                          camera.name.toLowerCase().includes(query) ||
                          (camera.location &&
                            camera.location.toLowerCase().includes(query)) ||
                          camera.stream_url.toLowerCase().includes(query) ||
                          (owner?.full_name &&
                            owner.full_name.toLowerCase().includes(query)) ||
                          (owner?.email &&
                            owner.email.toLowerCase().includes(query))
                        );
                      }).length === 0 && (
                        <TableRow>
                          <TableCell
                            colSpan={6}
                            className="text-center text-muted-foreground"
                          >
                            Không tìm thấy camera nào
                          </TableCell>
                        </TableRow>
                      )}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          </TabsContent>

          {/* Statistics Tab */}
          <TabsContent value="stats" className="space-y-4">
            <div className="grid gap-4 md:grid-cols-3">
              <Card>
                <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                  <CardTitle className="text-sm font-medium">
                    Tổng Người Dùng
                  </CardTitle>
                  <Users className="h-4 w-4 text-muted-foreground" />
                </CardHeader>
                <CardContent>
                  <div className="text-2xl font-bold">{allUsers.length}</div>
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                  <CardTitle className="text-sm font-medium">
                    Tổng Camera
                  </CardTitle>
                  <Camera className="h-4 w-4 text-muted-foreground" />
                </CardHeader>
                <CardContent>
                  <div className="text-2xl font-bold">{allCameras.length}</div>
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
                  <CardTitle className="text-sm font-medium">
                    Camera Online
                  </CardTitle>
                  <Camera className="h-4 w-4 text-accent" />
                </CardHeader>
                <CardContent>
                  <div className="text-2xl font-bold">
                    {allCameras.filter((c) => c.is_online).length}
                  </div>
                </CardContent>
              </Card>
            </div>
          </TabsContent>

          {/* Messages Tab */}
          <TabsContent value="messages" className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              {/* Conversations List */}
              <Card className="md:col-span-1">
                <CardHeader>
                  <CardTitle className="flex items-center gap-2">
                    <MessageSquare className="h-5 w-5" />
                    Danh Sách Tin Nhắn
                  </CardTitle>
                  <CardDescription>
                    {conversations.length} cuộc hội thoại
                  </CardDescription>
                </CardHeader>
                <CardContent className="p-0">
                  <ScrollArea className="h-[600px]">
                    {conversations.length === 0 ? (
                      <div className="p-4 text-center text-muted-foreground">
                        Chưa có tin nhắn nào
                      </div>
                    ) : (
                      <div className="space-y-1 p-2">
                        {conversations.map((conv) => (
                          <div
                            key={conv.id}
                            onClick={async () => {
                              setSelectedConversation(conv);
                              fetchMessages(conv.id);

                              // Mark conversation as read
                              if (conv.unread_count > 0) {
                                await supabase
                                  .from("conversations")
                                  .update({ unread_count: 0 })
                                  .eq("id", conv.id);

                                // Update local state
                                setTotalUnreadCount((prev) =>
                                  Math.max(0, prev - conv.unread_count)
                                );
                                setConversations((prev) =>
                                  prev.map((c) =>
                                    c.id === conv.id
                                      ? { ...c, unread_count: 0 }
                                      : c
                                  )
                                );
                              }
                            }}
                            className={`p-3 rounded-lg cursor-pointer transition-colors ${
                              selectedConversation?.id === conv.id
                                ? "bg-primary text-primary-foreground"
                                : "hover:bg-muted"
                            }`}
                          >
                            <div className="flex items-center justify-between mb-1">
                              <p className="font-medium text-sm">
                                {conv.user_name}
                              </p>
                              {conv.unread_count > 0 && (
                                <Badge
                                  variant="destructive"
                                  className="h-5 w-5 rounded-full p-0 flex items-center justify-center text-xs"
                                >
                                  {conv.unread_count}
                                </Badge>
                              )}
                            </div>
                            <p className="text-xs opacity-70">
                              {conv.user_email}
                            </p>
                            {conv.last_message && (
                              <p className="text-xs mt-1 truncate opacity-70">
                                {conv.last_message}
                              </p>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </ScrollArea>
                </CardContent>
              </Card>

              {/* Messages Area */}
              <Card className="md:col-span-2">
                <CardHeader className="border-b">
                  <CardTitle>
                    {selectedConversation
                      ? selectedConversation.user_name
                      : "Chọn cuộc hội thoại"}
                  </CardTitle>
                  {selectedConversation && (
                    <CardDescription>
                      {selectedConversation.user_email}
                    </CardDescription>
                  )}
                </CardHeader>
                <CardContent className="p-0">
                  {!selectedConversation ? (
                    <div className="h-[500px] flex items-center justify-center text-muted-foreground">
                      Chọn một cuộc hội thoại để xem tin nhắn
                    </div>
                  ) : (
                    <div className="flex flex-col h-[500px]">
                      {/* Messages */}
                      <ScrollArea className="flex-1 p-4">
                        <div className="space-y-4">
                          {messages.map((msg) => (
                            <div
                              key={msg.id}
                              className={`flex ${
                                msg.is_admin ? "justify-end" : "justify-start"
                              }`}
                            >
                              <div
                                className={`max-w-[70%] rounded-lg p-3 ${
                                  msg.is_admin
                                    ? "bg-primary text-primary-foreground"
                                    : "bg-muted"
                                }`}
                              >
                                <p className="text-sm">{msg.content}</p>
                                <p className="text-xs opacity-70 mt-1">
                                  {new Date(msg.created_at).toLocaleString(
                                    "vi-VN"
                                  )}
                                </p>
                              </div>
                            </div>
                          ))}
                        </div>
                      </ScrollArea>

                      {/* Input */}
                      <div className="p-4 border-t">
                        <div className="flex gap-2">
                          <Textarea
                            placeholder="Nhập tin nhắn..."
                            value={newMessage}
                            onChange={(e) => setNewMessage(e.target.value)}
                            onKeyPress={(e) => {
                              if (e.key === "Enter" && !e.shiftKey) {
                                e.preventDefault();
                                handleSendAdminMessage();
                              }
                            }}
                            className="min-h-[60px] max-h-[120px]"
                          />
                          <Button
                            onClick={handleSendAdminMessage}
                            disabled={!newMessage.trim()}
                            size="icon"
                            className="h-[60px] w-[60px]"
                          >
                            <Send className="h-5 w-5" />
                          </Button>
                        </div>
                      </div>
                    </div>
                  )}
                </CardContent>
              </Card>
            </div>
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
};

export default Admin;
