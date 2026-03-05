import { useEffect, useState, useCallback } from "react";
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
import {
  ArrowLeft,
  ImageIcon,
  Calendar,
  Video,
  RefreshCw,
  Trash2,
  Download,
  X,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";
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
import { format } from "date-fns";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Progress } from "@/components/ui/progress";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import JSZip from "jszip";

interface Camera {
  id: string;
  name: string;
  stream_url: string;
  location: string | null;
}

interface ExtractedImage {
  name: string;
  url: string;
  blob: Blob;
}

const Images = () => {
  const navigate = useNavigate();
  const { toast } = useToast();

  const [loading, setLoading] = useState(true);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<Camera | null>(null);
  const [availableDays, setAvailableDays] = useState<string[]>([]);
  const [selectedDay, setSelectedDay] = useState("");
  const [images, setImages] = useState<ExtractedImage[]>([]);
  const [loadingDays, setLoadingDays] = useState(false);
  const [loadingImages, setLoadingImages] = useState(false);
  const [downloadProgress, setDownloadProgress] = useState(0);
  const [extractProgress, setExtractProgress] = useState(0);
  const [statusMessage, setStatusMessage] = useState("");

  // Lightbox state
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [currentImageIndex, setCurrentImageIndex] = useState(0);

  // Lazy loading state
  const [visibleCount, setVisibleCount] = useState(20);

  // Delete confirmation state
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [imageToDelete, setImageToDelete] = useState<ExtractedImage | null>(
    null
  );
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    fetchCameras();
  }, []);

  useEffect(() => {
    if (selectedCamera) {
      fetchAvailableDays();
    }
  }, [selectedCamera]);

  useEffect(() => {
    if (selectedDay && selectedCamera) {
      fetchImagesFromZip();
    }
  }, [selectedDay]);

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

  const fetchAvailableDays = async () => {
    if (!selectedCamera) return;

    setLoadingDays(true);
    setAvailableDays([]);
    setSelectedDay("");
    setImages([]);

    try {
      const response = await fetch(`${selectedCamera.stream_url}/image_days`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          camera_id: selectedCamera.id,
        }),
      });
      const data = await response.json();
      setAvailableDays(data.days || []);
      if (data.days && data.days.length > 0) {
        setSelectedDay(data.days[0]);
      }
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Không thể tải danh sách ngày",
      });
    } finally {
      setLoadingDays(false);
    }
  };

  const fetchImagesFromZip = async () => {
    if (!selectedCamera || !selectedDay) return;

    // Clear previous images
    clearImageCache();
    setLoadingImages(true);
    setDownloadProgress(0);
    setExtractProgress(0);
    setStatusMessage("Đang kết nối đến server...");
    setVisibleCount(20);

    try {
      const url = `${selectedCamera.stream_url}/get_images/${selectedCamera.id}/${selectedDay}`;

      const response = await fetch(url);

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const contentLength = response.headers.get("content-length");
      const totalBytes = contentLength ? parseInt(contentLength, 10) : 0;

      setStatusMessage("Đang tải file ZIP...");

      // Stream the response
      const reader = response.body?.getReader();
      if (!reader) {
        throw new Error("Không thể đọc dữ liệu từ server");
      }

      const chunks: Uint8Array[] = [];
      let receivedBytes = 0;

      while (true) {
        const { done, value } = await reader.read();

        if (done) break;

        chunks.push(value);
        receivedBytes += value.length;

        if (totalBytes > 0) {
          setDownloadProgress(Math.round((receivedBytes / totalBytes) * 100));
        } else {
          // If no content-length, show indeterminate progress
          setStatusMessage(
            `Đang tải... ${(receivedBytes / 1024 / 1024).toFixed(2)} MB`
          );
        }
      }

      setStatusMessage("Đang giải nén file ZIP...");

      // Combine chunks into a single ArrayBuffer
      const totalLength = chunks.reduce((acc, chunk) => acc + chunk.length, 0);
      const zipData = new Uint8Array(totalLength);
      let offset = 0;
      for (const chunk of chunks) {
        zipData.set(chunk, offset);
        offset += chunk.length;
      }

      // Extract ZIP using JSZip
      const zip = await JSZip.loadAsync(zipData);
      const imageFiles = Object.keys(zip.files).filter(
        (filename) =>
          !zip.files[filename].dir &&
          /\.(jpg|jpeg|png|gif|webp)$/i.test(filename)
      );

      const extractedImages: ExtractedImage[] = [];
      let processedCount = 0;

      for (const filename of imageFiles) {
        const file = zip.files[filename];
        const blob = await file.async("blob");
        const url = URL.createObjectURL(blob);

        extractedImages.push({
          name: filename.split("/").pop() || filename,
          url,
          blob,
        });

        processedCount++;
        setExtractProgress(
          Math.round((processedCount / imageFiles.length) * 100)
        );
      }

      // Sort images by name
      extractedImages.sort((a, b) => a.name.localeCompare(b.name));

      setImages(extractedImages);
      setStatusMessage("");

      if (extractedImages.length === 0) {
        toast({
          title: "Thông báo",
          description: "Không có ảnh nào trong ngày này",
        });
      } else {
        toast({
          title: "Thành công",
          description: `Đã tải ${extractedImages.length} ảnh`,
        });
      }
    } catch (error: any) {
      console.error("Error fetching images:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tải ảnh",
      });
      setStatusMessage("");
    } finally {
      setLoadingImages(false);
      setDownloadProgress(0);
      setExtractProgress(0);
    }
  };

  const clearImageCache = useCallback(() => {
    // Revoke all object URLs to free memory
    images.forEach((img) => URL.revokeObjectURL(img.url));
    setImages([]);
  }, [images]);

  const handleReload = () => {
    if (selectedDay && selectedCamera) {
      fetchImagesFromZip();
    }
  };

  const handleClearCache = () => {
    clearImageCache();
    toast({
      title: "Đã xóa cache",
      description: "Cache ảnh đã được xóa",
    });
  };

  const handleDownloadImage = (image: ExtractedImage) => {
    const link = document.createElement("a");
    link.href = image.url;
    link.download = image.name;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const handleDownloadAll = async () => {
    if (images.length === 0) return;

    // Create a new ZIP with all images
    const zip = new JSZip();

    for (const image of images) {
      zip.file(image.name, image.blob);
    }

    const content = await zip.generateAsync({ type: "blob" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(content);
    link.download = `images_${selectedCamera?.name}_${selectedDay}.zip`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(link.href);

    toast({
      title: "Đang tải xuống",
      description: "File ZIP đang được tải xuống",
    });
  };

  const openLightbox = (index: number) => {
    setCurrentImageIndex(index);
    setLightboxOpen(true);
  };

  const closeLightbox = () => {
    setLightboxOpen(false);
  };

  const goToPreviousImage = () => {
    setCurrentImageIndex((prev) => (prev > 0 ? prev - 1 : images.length - 1));
  };

  const goToNextImage = () => {
    setCurrentImageIndex((prev) => (prev < images.length - 1 ? prev + 1 : 0));
  };

  const handleSelectCamera = (camera: Camera) => {
    setSelectedCamera(camera);
  };

  const loadMoreImages = () => {
    setVisibleCount((prev) => Math.min(prev + 20, images.length));
  };

  const handleDeleteImage = async () => {
    if (!selectedCamera || !selectedDay || !imageToDelete) return;

    setDeleting(true);
    try {
      const response = await fetch(
        `${selectedCamera.stream_url}/images/delete`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            camera_id: selectedCamera.id,
            day: selectedDay,
            image_name: imageToDelete.name,
          }),
        }
      );

      if (!response.ok) {
        throw new Error("Không thể xóa ảnh");
      }

      // Revoke URL and remove image from list
      URL.revokeObjectURL(imageToDelete.url);
      setImages((prev) =>
        prev.filter((img) => img.name !== imageToDelete.name)
      );

      toast({
        title: "Thành công",
        description: "Đã xóa ảnh",
      });
    } catch (error: any) {
      console.error("Error deleting image:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể xóa ảnh",
      });
    } finally {
      setDeleting(false);
      setDeleteDialogOpen(false);
      setImageToDelete(null);
    }
  };

  const openDeleteDialog = (image: ExtractedImage, e: React.MouseEvent) => {
    e.stopPropagation();
    setImageToDelete(image);
    setDeleteDialogOpen(true);
  };

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      images.forEach((img) => URL.revokeObjectURL(img.url));
    };
  }, []);

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  // Camera selection screen
  if (!selectedCamera) {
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
              <ImageIcon className="h-8 w-8 text-primary" />
            </div>
            <div>
              <h1 className="text-3xl font-bold">Ảnh đã lưu</h1>
              <p className="text-muted-foreground">Chọn camera để xem ảnh</p>
            </div>
          </div>

          {cameras.length === 0 ? (
            <Card>
              <CardContent className="flex flex-col items-center justify-center py-12">
                <Video className="h-16 w-16 text-muted-foreground mb-4" />
                <p className="text-lg font-medium mb-2">Chưa có camera nào</p>
                <p className="text-muted-foreground text-center">
                  Thêm camera để xem ảnh đã lưu
                </p>
              </CardContent>
            </Card>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {cameras.map((camera) => (
                <Card
                  key={camera.id}
                  className="hover:border-primary transition-colors cursor-pointer"
                  onClick={() => handleSelectCamera(camera)}
                >
                  <CardHeader>
                    <CardTitle className="text-lg">{camera.name}</CardTitle>
                    {camera.location && (
                      <CardDescription>{camera.location}</CardDescription>
                    )}
                  </CardHeader>
                  <CardContent>
                    <Button className="w-full">
                      <ImageIcon className="h-4 w-4 mr-2" />
                      Xem ảnh
                    </Button>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </main>
      </div>
    );
  }

  // Images view screen
  return (
    <div className="min-h-screen bg-gradient-to-br from-background via-background to-muted/20">
      <header className="border-b bg-card/50 backdrop-blur-sm">
        <div className="container mx-auto px-4 py-4 flex items-center justify-between">
          <Button
            variant="ghost"
            onClick={() => {
              clearImageCache();
              setSelectedCamera(null);
            }}
          >
            <ArrowLeft className="h-4 w-4 mr-2" />
            Chọn camera khác
          </Button>

          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={handleReload}
              disabled={loadingImages || !selectedDay}
            >
              <RefreshCw className="h-4 w-4 mr-2" />
              Tải lại
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={handleClearCache}
              disabled={images.length === 0}
            >
              <Trash2 className="h-4 w-4 mr-2" />
              Xóa cache
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={handleDownloadAll}
              disabled={images.length === 0}
            >
              <Download className="h-4 w-4 mr-2" />
              Tải tất cả
            </Button>
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="flex items-center justify-between mb-6">
          <div className="flex items-center gap-3">
            <div className="p-3 bg-primary/10 rounded-xl">
              <ImageIcon className="h-8 w-8 text-primary" />
            </div>
            <div>
              <h1 className="text-3xl font-bold">
                Ảnh nhận dạng - {selectedCamera.name}
              </h1>
              <p className="text-muted-foreground">
                {images.length > 0
                  ? `${images.length} ảnh`
                  : "Xem các ảnh đã lưu từ camera"}
              </p>
            </div>
          </div>

          {availableDays.length > 0 && (
            <div className="flex items-center gap-2">
              <Calendar className="h-5 w-5 text-muted-foreground" />
              <Select
                value={selectedDay}
                onValueChange={setSelectedDay}
                disabled={loadingImages}
              >
                <SelectTrigger className="w-[180px]">
                  <SelectValue placeholder="Chọn ngày" />
                </SelectTrigger>
                <SelectContent>
                  {availableDays.map((day) => (
                    <SelectItem key={day} value={day}>
                      {format(new Date(day), "dd/MM/yyyy")}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
        </div>

        {/* Loading progress */}
        {loadingImages && (
          <Card className="mb-6">
            <CardContent className="py-6">
              <div className="space-y-4">
                <p className="text-center text-muted-foreground">
                  {statusMessage}
                </p>

                {downloadProgress > 0 && (
                  <div className="space-y-2">
                    <div className="flex justify-between text-sm">
                      <span>Tải xuống</span>
                      <span>{downloadProgress}%</span>
                    </div>
                    <Progress value={downloadProgress} className="h-2" />
                  </div>
                )}

                {extractProgress > 0 && (
                  <div className="space-y-2">
                    <div className="flex justify-between text-sm">
                      <span>Giải nén</span>
                      <span>{extractProgress}%</span>
                    </div>
                    <Progress value={extractProgress} className="h-2" />
                  </div>
                )}
              </div>
            </CardContent>
          </Card>
        )}

        {loadingDays ? (
          <div className="flex items-center justify-center py-12">
            <p className="text-muted-foreground">Đang tải danh sách ngày...</p>
          </div>
        ) : !loadingImages && availableDays.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center py-12">
              <ImageIcon className="h-16 w-16 text-muted-foreground mb-4" />
              <p className="text-lg font-medium mb-2">Chưa có ảnh nào</p>
              <p className="text-muted-foreground text-center">
                Camera này chưa có ảnh được lưu
              </p>
            </CardContent>
          </Card>
        ) : !loadingImages && images.length === 0 && selectedDay ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center py-12">
              <ImageIcon className="h-16 w-16 text-muted-foreground mb-4" />
              <p className="text-lg font-medium mb-2">Chưa có ảnh nào</p>
              <p className="text-muted-foreground text-center">
                Không có ảnh nào trong ngày{" "}
                {format(new Date(selectedDay), "dd/MM/yyyy")}
              </p>
            </CardContent>
          </Card>
        ) : !loadingImages && images.length > 0 ? (
          <>
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
              {images.slice(0, visibleCount).map((image, index) => (
                <div
                  key={index}
                  className="group relative aspect-square bg-muted rounded-lg overflow-hidden cursor-pointer hover:ring-2 hover:ring-primary transition-all"
                  onClick={() => openLightbox(index)}
                >
                  <img
                    src={image.url}
                    alt={image.name}
                    className="w-full h-full object-cover"
                    loading="lazy"
                  />
                  <div className="absolute inset-0 bg-black/0 group-hover:bg-black/40 transition-colors flex items-center justify-center">
                    <div className="opacity-0 group-hover:opacity-100 transition-opacity flex gap-2">
                      <Button
                        variant="secondary"
                        size="icon"
                        className="h-8 w-8"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleDownloadImage(image);
                        }}
                      >
                        <Download className="h-4 w-4" />
                      </Button>
                      <Button
                        variant="destructive"
                        size="icon"
                        className="h-8 w-8"
                        onClick={(e) => openDeleteDialog(image, e)}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                  <div className="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/60 to-transparent p-2">
                    <p className="text-white text-xs truncate">{image.name}</p>
                  </div>
                </div>
              ))}
            </div>

            {visibleCount < images.length && (
              <div className="flex justify-center mt-6">
                <Button variant="outline" onClick={loadMoreImages}>
                  Tải thêm ({images.length - visibleCount} ảnh còn lại)
                </Button>
              </div>
            )}
          </>
        ) : null}
      </main>

      {/* Lightbox Dialog */}
      <Dialog open={lightboxOpen} onOpenChange={setLightboxOpen}>
        <DialogContent className="max-w-[95vw] max-h-[95vh] p-0 bg-black/95 border-none">
          <div className="relative w-full h-[90vh] flex items-center justify-center">
            {/* Close button */}
            <Button
              variant="ghost"
              size="icon"
              className="absolute top-4 right-4 z-10 text-white hover:bg-white/20"
              onClick={closeLightbox}
            >
              <X className="h-6 w-6" />
            </Button>

            {/* Navigation */}
            <Button
              variant="ghost"
              size="icon"
              className="absolute left-4 z-10 text-white hover:bg-white/20 h-12 w-12"
              onClick={goToPreviousImage}
            >
              <ChevronLeft className="h-8 w-8" />
            </Button>

            <Button
              variant="ghost"
              size="icon"
              className="absolute right-4 z-10 text-white hover:bg-white/20 h-12 w-12"
              onClick={goToNextImage}
            >
              <ChevronRight className="h-8 w-8" />
            </Button>

            {/* Image */}
            {images[currentImageIndex] && (
              <div className="flex flex-col items-center">
                <img
                  src={images[currentImageIndex].url}
                  alt={images[currentImageIndex].name}
                  className="max-w-full max-h-[80vh] object-contain"
                />
                <div className="mt-4 text-white text-center">
                  <p className="text-lg">{images[currentImageIndex].name}</p>
                  <p className="text-sm text-white/60">
                    {currentImageIndex + 1} / {images.length}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  className="mt-2"
                  onClick={() => handleDownloadImage(images[currentImageIndex])}
                >
                  <Download className="h-4 w-4 mr-2" />
                  Tải xuống
                </Button>
              </div>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Delete Confirmation Dialog */}
      <AlertDialog open={deleteDialogOpen} onOpenChange={setDeleteDialogOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Xác nhận xóa ảnh</AlertDialogTitle>
            <AlertDialogDescription>
              Bạn có chắc chắn muốn xóa ảnh "{imageToDelete?.name}"? Hành động
              này không thể hoàn tác.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>Hủy</AlertDialogCancel>
            <AlertDialogAction
              onClick={handleDeleteImage}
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

export default Images;
