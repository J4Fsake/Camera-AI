import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Video, Shield, Monitor, Zap } from "lucide-react";

const Index = () => {
  const navigate = useNavigate();

  useEffect(() => {
    document.title = "SmartCam Viewer - Giám sát camera từ xa";
  }, []);

  return (
    <div className="min-h-screen bg-gradient-to-br from-background via-background to-card">
      <div className="container mx-auto px-4 py-16">
        <div className="text-center mb-16">
          <div className="flex justify-center mb-6">
            <div className="p-4 bg-primary/10 rounded-2xl">
              <Video className="h-16 w-16 text-primary" />
            </div>
          </div>
          <h1 className="text-5xl font-bold mb-4 bg-gradient-to-r from-primary to-accent bg-clip-text text-transparent">
            SmartCam Viewer
          </h1>
          <p className="text-xl text-muted-foreground max-w-2xl mx-auto mb-8">
            Giải pháp giám sát camera thông minh từ xa. Quản lý và xem live stream từ Raspberry Pi của bạn mọi lúc, mọi nơi.
          </p>
          <div className="flex gap-4 justify-center">
            <Button size="lg" onClick={() => navigate("/auth")}>
              Bắt đầu ngay
            </Button>
            <Button size="lg" variant="outline" onClick={() => navigate("/auth")}>
              Đăng nhập
            </Button>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-6 max-w-5xl mx-auto">
          <div className="p-6 rounded-xl bg-card border border-border hover:border-primary transition-colors">
            <div className="p-3 bg-primary/10 rounded-lg w-fit mb-4">
              <Shield className="h-6 w-6 text-primary" />
            </div>
            <h3 className="text-lg font-semibold mb-2">Bảo mật cao</h3>
            <p className="text-muted-foreground text-sm">
              Xác thực JWT và mã hóa dữ liệu end-to-end đảm bảo an toàn tuyệt đối
            </p>
          </div>

          <div className="p-6 rounded-xl bg-card border border-border hover:border-primary transition-colors">
            <div className="p-3 bg-accent/10 rounded-lg w-fit mb-4">
              <Monitor className="h-6 w-6 text-accent" />
            </div>
            <h3 className="text-lg font-semibold mb-2">Live Streaming</h3>
            <p className="text-muted-foreground text-sm">
              Xem video trực tiếp từ Raspberry Pi với độ trễ thấp qua RTSP/HTTP
            </p>
          </div>

          <div className="p-6 rounded-xl bg-card border border-border hover:border-primary transition-colors">
            <div className="p-3 bg-primary/10 rounded-lg w-fit mb-4">
              <Zap className="h-6 w-6 text-primary" />
            </div>
            <h3 className="text-lg font-semibold mb-2">Dễ sử dụng</h3>
            <p className="text-muted-foreground text-sm">
              Giao diện hiện đại, responsive, thêm và quản lý camera chỉ trong vài click
            </p>
          </div>
        </div>
      </div>
    </div>
  );
};

export default Index;
