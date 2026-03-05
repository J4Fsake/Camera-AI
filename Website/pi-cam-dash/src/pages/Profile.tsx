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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useToast } from "@/hooks/use-toast";
import {
  User,
  ArrowLeft,
  Save,
  Key,
  Bell,
  Plus,
  Trash2,
  Edit,
  RefreshCw,
} from "lucide-react";
import { Separator } from "@/components/ui/separator";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const Profile = () => {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [loading, setLoading] = useState(false);
  const [user, setUser] = useState<any>(null);
  const [fullName, setFullName] = useState("");
  const [phoneNumber, setPhoneNumber] = useState("");
  const [email, setEmail] = useState("");

  // Password change fields
  const [oldPassword, setOldPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");

  // Notification accounts
  const [notificationAccounts, setNotificationAccounts] = useState<any[]>([]);
  const [notificationType, setNotificationType] = useState<string>("");
  const [notificationValue, setNotificationValue] = useState("");

  // Edit notification account
  const [editingAccount, setEditingAccount] = useState<any>(null);
  const [editDialogOpen, setEditDialogOpen] = useState(false);
  const [editNotificationType, setEditNotificationType] = useState<string>("");
  const [editNotificationValue, setEditNotificationValue] = useState("");

  useEffect(() => {
    fetchProfile();
    fetchNotificationAccounts();
  }, []);

  const fetchProfile = async () => {
    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();

      if (!user) {
        navigate("/auth");
        return;
      }

      setUser(user);
      setEmail(user.email || "");

      const { data: profile } = await supabase
        .from("profiles")
        .select("*")
        .eq("id", user.id)
        .single();

      if (profile) {
        setFullName(profile.full_name || "");
        setPhoneNumber(profile.phone_number || "");
      }
    } catch (error) {
      console.error("Error fetching profile:", error);
    }
  };

  const handleUpdateProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);

    try {
      const { error } = await supabase
        .from("profiles")
        .update({
          full_name: fullName,
          phone_number: phoneNumber,
        })
        .eq("id", user?.id);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Thông tin cá nhân đã được cập nhật",
      });
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    } finally {
      setLoading(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();

    if (newPassword !== confirmPassword) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Mật khẩu mới không khớp",
      });
      return;
    }

    setLoading(true);

    try {
      const { error } = await supabase.auth.updateUser({
        password: newPassword,
      });

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Mật khẩu đã được thay đổi",
      });

      setOldPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    } finally {
      setLoading(false);
    }
  };

  const fetchNotificationAccounts = async () => {
    try {
      const {
        data: { user },
      } = await supabase.auth.getUser();
      if (!user) return;

      const { data, error } = await supabase
        .from("notification_accounts")
        .select("*")
        .eq("user_id", user.id)
        .order("created_at", { ascending: false });

      if (error) throw error;
      setNotificationAccounts(data || []);
    } catch (error) {
      console.error("Error fetching notification accounts:", error);
    }
  };

  const handleAddNotificationAccount = async (e: React.FormEvent) => {
    e.preventDefault();

    if (!notificationType || !notificationValue) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng chọn loại thông báo và điền thông tin",
      });
      return;
    }

    setLoading(true);

    try {
      const { error } = await supabase.from("notification_accounts").insert([
        {
          user_id: user?.id,
          type: notificationType as "gmail" | "telegram" | "sms",
          value: notificationValue,
        },
      ]);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Tài khoản thông báo đã được thêm",
      });

      setNotificationType("");
      setNotificationValue("");
      fetchNotificationAccounts();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteNotificationAccount = async (id: string) => {
    try {
      const { error } = await supabase
        .from("notification_accounts")
        .delete()
        .eq("id", id);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Tài khoản thông báo đã được xóa",
      });

      fetchNotificationAccounts();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    }
  };

  const handleEditNotificationAccount = (account: any) => {
    setEditingAccount(account);
    setEditNotificationType(account.type);
    setEditNotificationValue(account.value);
    setEditDialogOpen(true);
  };

  const handleUpdateNotificationAccount = async (e: React.FormEvent) => {
    e.preventDefault();

    if (!editNotificationType || !editNotificationValue) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng điền đầy đủ thông tin",
      });
      return;
    }

    setLoading(true);

    try {
      const { error } = await supabase
        .from("notification_accounts")
        .update({
          type: editNotificationType as "gmail" | "telegram" | "sms",
          value: editNotificationValue,
        })
        .eq("id", editingAccount.id);

      if (error) throw error;

      toast({
        title: "Thành công!",
        description: "Tài khoản thông báo đã được cập nhật",
      });

      setEditDialogOpen(false);
      setEditingAccount(null);
      setEditNotificationType("");
      setEditNotificationValue("");
      fetchNotificationAccounts();
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message,
      });
    } finally {
      setLoading(false);
    }
  };

  const getNotificationLabel = (type: string) => {
    switch (type) {
      case "gmail":
        return "Gmail";
      case "telegram":
        return "Telegram";
      case "sms":
        return "SMS";
      default:
        return type;
    }
  };

  const getInputPlaceholder = (type: string) => {
    switch (type) {
      case "gmail":
        return "example@gmail.com";
      case "telegram":
        return "123456789";
      case "sms":
        return "0912345678";
      default:
        return "";
    }
  };

  const getInputLabel = (type: string) => {
    switch (type) {
      case "gmail":
        return "Email nhận thông báo";
      case "telegram":
        return "Telegram ID";
      case "sms":
        return "Số điện thoại";
      default:
        return "Giá trị";
    }
  };

  const handleSyncNotificationAccounts = async () => {
    setLoading(true);

    try {
      // Get all cameras for this user
      const { data: cameras, error: camerasError } = await supabase
        .from("cameras")
        .select("stream_url")
        .eq("user_id", user?.id);

      if (camerasError) throw camerasError;

      if (!cameras || cameras.length === 0) {
        toast({
          variant: "destructive",
          title: "Lỗi",
          description: "Không tìm thấy camera nào",
        });
        return;
      }

      // Group notification accounts by type
      const groupedAccounts: Record<string, string> = {};
      notificationAccounts.forEach((account) => {
        if (!groupedAccounts[account.type]) {
          groupedAccounts[account.type] = account.value;
        } else {
          groupedAccounts[account.type] += `,${account.value}`;
        }
      });

      // Send to each camera
      const promises = cameras.map(async (camera) => {
        const response = await fetch(
          `${camera.stream_url}/update_noti_accounts`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(groupedAccounts),
          }
        );

        if (!response.ok) {
          throw new Error(`Failed to update camera: ${camera.stream_url}`);
        }

        return response.json();
      });

      await Promise.all(promises);

      toast({
        title: "Thành công!",
        description: `Đã cập nhật tài khoản thông báo cho ${cameras.length} camera`,
      });
    } catch (error: any) {
      console.error("Error syncing notification accounts:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể cập nhật tài khoản thông báo",
      });
    } finally {
      setLoading(false);
    }
  };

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
        <div className="max-w-2xl mx-auto space-y-6">
          <div className="flex items-center gap-3 mb-6">
            <div className="p-3 bg-primary/10 rounded-xl">
              <User className="h-8 w-8 text-primary" />
            </div>
            <div>
              <h1 className="text-3xl font-bold">Thông tin cá nhân</h1>
              <p className="text-muted-foreground">
                Quản lý thông tin và bảo mật tài khoản
              </p>
            </div>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Thông tin tài khoản</CardTitle>
              <CardDescription>
                Cập nhật thông tin cá nhân của bạn
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleUpdateProfile} className="space-y-4">
                <div className="space-y-2">
                  <Label htmlFor="fullName">Họ và tên</Label>
                  <Input
                    id="fullName"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="Nguyễn Văn A"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="phoneNumber">Số điện thoại</Label>
                  <Input
                    id="phoneNumber"
                    type="tel"
                    value={phoneNumber}
                    onChange={(e) => setPhoneNumber(e.target.value)}
                    placeholder="0912345678"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="email">Email</Label>
                  <Input
                    id="email"
                    type="email"
                    value={email}
                    disabled
                    className="bg-muted"
                  />
                  <p className="text-sm text-muted-foreground">
                    Email không thể thay đổi
                  </p>
                </div>
                <Button type="submit" disabled={loading} className="w-full">
                  <Save className="h-4 w-4 mr-2" />
                  {loading ? "Đang lưu..." : "Lưu thay đổi"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Separator />

          <Card>
            <CardHeader>
              <CardTitle>Đổi mật khẩu</CardTitle>
              <CardDescription>
                Cập nhật mật khẩu của bạn để bảo mật tài khoản
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleChangePassword} className="space-y-4">
                <div className="space-y-2">
                  <Label htmlFor="newPassword">Mật khẩu mới</Label>
                  <Input
                    id="newPassword"
                    type="password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    required
                    minLength={6}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="confirmPassword">Xác nhận mật khẩu mới</Label>
                  <Input
                    id="confirmPassword"
                    type="password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    required
                    minLength={6}
                  />
                </div>
                <Button type="submit" disabled={loading} className="w-full">
                  <Key className="h-4 w-4 mr-2" />
                  {loading ? "Đang thay đổi..." : "Đổi mật khẩu"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Separator />

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Bell className="h-5 w-5" />
                Tài khoản thông báo
              </CardTitle>
              <CardDescription>
                Thêm tài khoản để nhận thông báo qua Gmail, Telegram hoặc SMS
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-6">
              <form
                onSubmit={handleAddNotificationAccount}
                className="space-y-4"
              >
                <div className="space-y-2">
                  <Label htmlFor="notificationType">Loại thông báo</Label>
                  <Select
                    value={notificationType}
                    onValueChange={setNotificationType}
                  >
                    <SelectTrigger>
                      <SelectValue placeholder="Chọn loại thông báo" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="gmail">Gmail</SelectItem>
                      <SelectItem value="telegram">Telegram</SelectItem>
                      <SelectItem value="sms">SMS</SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                {notificationType && (
                  <div className="space-y-2">
                    <Label htmlFor="notificationValue">
                      {getInputLabel(notificationType)}
                    </Label>
                    <Input
                      id="notificationValue"
                      type={notificationType === "gmail" ? "email" : "text"}
                      value={notificationValue}
                      onChange={(e) => setNotificationValue(e.target.value)}
                      placeholder={getInputPlaceholder(notificationType)}
                      required
                    />
                  </div>
                )}

                <Button
                  type="submit"
                  disabled={loading || !notificationType}
                  className="w-full"
                >
                  <Plus className="h-4 w-4 mr-2" />
                  {loading ? "Đang thêm..." : "Thêm tài khoản thông báo"}
                </Button>
              </form>

              {notificationAccounts.length > 0 && (
                <>
                  <Separator />
                  <div className="space-y-3">
                    <div className="flex items-center justify-between">
                      <h4 className="text-sm font-medium">
                        Danh sách tài khoản
                      </h4>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={handleSyncNotificationAccounts}
                        disabled={loading}
                      >
                        <RefreshCw className="h-4 w-4 mr-2" />
                        Cập nhật tới camera
                      </Button>
                    </div>
                    {notificationAccounts.map((account) => (
                      <div
                        key={account.id}
                        className="flex items-center justify-between p-3 rounded-lg border bg-card"
                      >
                        <div className="space-y-1">
                          <p className="text-sm font-medium">
                            {getNotificationLabel(account.type)}
                          </p>
                          <p className="text-sm text-muted-foreground">
                            {account.value}
                          </p>
                        </div>
                        <div className="flex gap-2">
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() =>
                              handleEditNotificationAccount(account)
                            }
                          >
                            <Edit className="h-4 w-4" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="icon"
                            onClick={() =>
                              handleDeleteNotificationAccount(account.id)
                            }
                            className="text-destructive hover:text-destructive"
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>
      </main>

      <Dialog open={editDialogOpen} onOpenChange={setEditDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Sửa tài khoản thông báo</DialogTitle>
            <DialogDescription>
              Cập nhật thông tin tài khoản thông báo
            </DialogDescription>
          </DialogHeader>
          <form
            onSubmit={handleUpdateNotificationAccount}
            className="space-y-4"
          >
            <div className="space-y-2">
              <Label htmlFor="editNotificationType">Loại thông báo</Label>
              <Select
                value={editNotificationType}
                onValueChange={setEditNotificationType}
              >
                <SelectTrigger>
                  <SelectValue placeholder="Chọn loại thông báo" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="gmail">Gmail</SelectItem>
                  <SelectItem value="telegram">Telegram</SelectItem>
                  <SelectItem value="sms">SMS</SelectItem>
                </SelectContent>
              </Select>
            </div>

            {editNotificationType && (
              <div className="space-y-2">
                <Label htmlFor="editNotificationValue">
                  {getInputLabel(editNotificationType)}
                </Label>
                <Input
                  id="editNotificationValue"
                  type={editNotificationType === "gmail" ? "email" : "text"}
                  value={editNotificationValue}
                  onChange={(e) => setEditNotificationValue(e.target.value)}
                  placeholder={getInputPlaceholder(editNotificationType)}
                  required
                />
              </div>
            )}

            <div className="flex gap-2">
              <Button
                type="button"
                variant="outline"
                onClick={() => setEditDialogOpen(false)}
                className="flex-1"
              >
                Hủy
              </Button>
              <Button
                type="submit"
                disabled={loading || !editNotificationType}
                className="flex-1"
              >
                <Save className="h-4 w-4 mr-2" />
                {loading ? "Đang lưu..." : "Lưu thay đổi"}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default Profile;
