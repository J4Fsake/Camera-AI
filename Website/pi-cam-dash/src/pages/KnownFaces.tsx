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
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { useToast } from "@/hooks/use-toast";
import {
  ArrowLeft,
  Upload,
  Users,
  X,
  FolderOpen,
  Plus,
  Image,
  Loader2,
  Trash2,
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
import JSZip from "jszip";

interface Camera {
  id: string;
  name: string;
  stream_url: string;
}

interface ExtractedImage {
  name: string;
  url: string;
}

const KnownFaces = () => {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<Camera | null>(null);
  const [albums, setAlbums] = useState<string[]>([]);
  const [selectedAlbum, setSelectedAlbum] = useState<string | null>(null);
  const [images, setImages] = useState<ExtractedImage[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadingAlbums, setLoadingAlbums] = useState(false);
  const [loadingImages, setLoadingImages] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [lightboxImage, setLightboxImage] = useState<string | null>(null);

  // Upload dialog state
  const [uploadDialogOpen, setUploadDialogOpen] = useState(false);
  const [uploadAlbumName, setUploadAlbumName] = useState("");
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);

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
      fetchAlbums();
      setSelectedAlbum(null);
      setImages([]);
    }
  }, [selectedCamera]);

  useEffect(() => {
    if (selectedCamera && selectedAlbum) {
      fetchImages();
    }
  }, [selectedAlbum]);

  const fetchCameras = async () => {
    setLoading(true);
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
        .select("id, name, stream_url")
        .eq("user_id", user.id)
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

  const fetchAlbums = async () => {
    if (!selectedCamera) return;

    setLoadingAlbums(true);
    setAlbums([]);
    try {
      const response = await fetch(
        `${selectedCamera.stream_url}/known_faces/albums`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ camera_id: selectedCamera.id }),
        }
      );

      if (!response.ok) {
        throw new Error("Không thể tải danh sách album");
      }

      const data = await response.json();
      setAlbums(data.albums || []);
    } catch (error: any) {
      console.error("Error fetching albums:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tải danh sách album",
      });
    } finally {
      setLoadingAlbums(false);
    }
  };

  const fetchImages = async () => {
    if (!selectedCamera || !selectedAlbum) return;

    setLoadingImages(true);
    setImages([]);
    try {
      const response = await fetch(
        `${selectedCamera.stream_url}/known_faces/images/${
          selectedCamera.id
        }/${encodeURIComponent(selectedAlbum)}`,
        { method: "GET" }
      );

      if (!response.ok) {
        throw new Error("Không thể tải ảnh");
      }

      const blob = await response.blob();
      const zip = new JSZip();
      const zipContent = await zip.loadAsync(blob);

      const extractedImages: ExtractedImage[] = [];
      const imageExtensions = [".jpg", ".jpeg", ".png", ".gif", ".webp"];

      for (const [filename, file] of Object.entries(zipContent.files)) {
        if (file.dir) continue;
        const lowerName = filename.toLowerCase();
        if (imageExtensions.some((ext) => lowerName.endsWith(ext))) {
          const imageBlob = await file.async("blob");
          const imageUrl = URL.createObjectURL(imageBlob);
          extractedImages.push({
            name: filename.split("/").pop() || filename,
            url: imageUrl,
          });
        }
      }

      setImages(extractedImages);
    } catch (error: any) {
      console.error("Error fetching images:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tải ảnh từ album",
      });
    } finally {
      setLoadingImages(false);
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files) {
      const newFiles = Array.from(files);
      setSelectedFiles((prev) => [...prev, ...newFiles]);
    }
  };

  const removeFile = (index: number) => {
    setSelectedFiles((prev) => prev.filter((_, i) => i !== index));
  };

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();

    if (!selectedCamera) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng chọn camera",
      });
      return;
    }

    if (!uploadAlbumName.trim()) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng nhập tên album",
      });
      return;
    }

    if (selectedFiles.length === 0) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: "Vui lòng chọn ít nhất một ảnh",
      });
      return;
    }

    setUploading(true);

    try {
      const formData = new FormData();
      formData.append("camera_id", selectedCamera.id);
      formData.append("album_name", uploadAlbumName.trim());

      selectedFiles.forEach((file) => {
        formData.append("files", file);
      });

      const response = await fetch(
        `${selectedCamera.stream_url}/known_faces/upload`,
        {
          method: "POST",
          body: formData,
        }
      );

      if (!response.ok) {
        throw new Error("Không thể tải ảnh lên");
      }

      toast({
        title: "Thành công!",
        description: `Đã tải lên ${selectedFiles.length} ảnh cho album "${uploadAlbumName}"`,
      });

      // Reset form and close dialog
      setUploadAlbumName("");
      setSelectedFiles([]);
      setUploadDialogOpen(false);

      // Refresh albums list
      await fetchAlbums();

      // If uploaded to current album, refresh images
      if (selectedAlbum === uploadAlbumName.trim()) {
        await fetchImages();
      }
    } catch (error: any) {
      console.error("Error uploading images:", error);
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tải ảnh lên",
      });
    } finally {
      setUploading(false);
    }
  };

  const handleCameraChange = (cameraId: string) => {
    const camera = cameras.find((c) => c.id === cameraId);
    setSelectedCamera(camera || null);
  };

  const handleDeleteImage = async () => {
    if (!selectedCamera || !selectedAlbum || !imageToDelete) return;

    setDeleting(true);
    try {
      const response = await fetch(
        `${selectedCamera.stream_url}/known_faces/delete`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            camera_id: selectedCamera.id,
            album_name: selectedAlbum,
            image_name: imageToDelete.name,
          }),
        }
      );

      if (!response.ok) {
        throw new Error("Không thể xóa ảnh");
      }

      // Remove image from list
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

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border bg-card">
        <div className="container mx-auto px-4 py-4 flex items-center justify-between">
          <Button variant="ghost" onClick={() => navigate("/dashboard")}>
            <ArrowLeft className="h-4 w-4 mr-2" />
            Quay lại Dashboard
          </Button>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <div className="max-w-6xl mx-auto space-y-6">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="p-3 bg-primary/10 rounded-xl">
                <Users className="h-8 w-8 text-primary" />
              </div>
              <div>
                <h1 className="text-3xl font-bold">Người quen</h1>
                <p className="text-muted-foreground">
                  Quản lý ảnh nhận diện khuôn mặt
                </p>
              </div>
            </div>

            {selectedCamera && (
              <Dialog
                open={uploadDialogOpen}
                onOpenChange={setUploadDialogOpen}
              >
                <DialogTrigger asChild>
                  <Button>
                    <Plus className="h-4 w-4 mr-2" />
                    Thêm ảnh
                  </Button>
                </DialogTrigger>
                <DialogContent className="max-w-lg">
                  <DialogHeader>
                    <DialogTitle>Tải ảnh lên</DialogTitle>
                  </DialogHeader>
                  <form onSubmit={handleUpload} className="space-y-4">
                    <div className="space-y-2">
                      <Label htmlFor="albumName">Tên album / Tên người</Label>
                      <Input
                        id="albumName"
                        value={uploadAlbumName}
                        onChange={(e) => setUploadAlbumName(e.target.value)}
                        placeholder="Ví dụ: Nguyễn Văn A"
                        disabled={uploading}
                        required
                      />
                    </div>

                    <div className="space-y-2">
                      <Label htmlFor="files">Chọn ảnh</Label>
                      <Input
                        id="files"
                        type="file"
                        accept="image/*"
                        multiple
                        onChange={handleFileChange}
                        disabled={uploading}
                        className="cursor-pointer"
                      />
                    </div>

                    {selectedFiles.length > 0 && (
                      <div className="space-y-2">
                        <Label>Ảnh đã chọn ({selectedFiles.length})</Label>
                        <div className="grid grid-cols-3 gap-2 max-h-48 overflow-y-auto p-2 border rounded-md">
                          {selectedFiles.map((file, index) => (
                            <div
                              key={index}
                              className="relative group aspect-square"
                            >
                              <img
                                src={URL.createObjectURL(file)}
                                alt={file.name}
                                className="w-full h-full object-cover rounded"
                              />
                              <Button
                                type="button"
                                variant="destructive"
                                size="icon"
                                onClick={() => removeFile(index)}
                                disabled={uploading}
                                className="absolute top-1 right-1 h-6 w-6 opacity-0 group-hover:opacity-100 transition-opacity"
                              >
                                <X className="h-3 w-3" />
                              </Button>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    <Button
                      type="submit"
                      disabled={uploading || selectedFiles.length === 0}
                      className="w-full"
                    >
                      {uploading ? (
                        <>
                          <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                          Đang tải lên...
                        </>
                      ) : (
                        <>
                          <Upload className="h-4 w-4 mr-2" />
                          Tải lên {selectedFiles.length} ảnh
                        </>
                      )}
                    </Button>
                  </form>
                </DialogContent>
              </Dialog>
            )}
          </div>

          {/* Camera Selection */}
          <Card>
            <CardHeader>
              <CardTitle>Chọn Camera</CardTitle>
              <CardDescription>
                Chọn camera để xem danh sách album người quen
              </CardDescription>
            </CardHeader>
            <CardContent>
              <Select
                value={selectedCamera?.id || ""}
                onValueChange={handleCameraChange}
                disabled={loading}
              >
                <SelectTrigger className="max-w-md">
                  <SelectValue placeholder="Chọn camera..." />
                </SelectTrigger>
                <SelectContent>
                  {cameras.map((camera) => (
                    <SelectItem key={camera.id} value={camera.id}>
                      {camera.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </CardContent>
          </Card>

          {/* Albums List */}
          {selectedCamera && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <FolderOpen className="h-5 w-5" />
                  Danh sách Album
                </CardTitle>
                <CardDescription>
                  Chọn album để xem ảnh người quen
                </CardDescription>
              </CardHeader>
              <CardContent>
                {loadingAlbums ? (
                  <div className="flex items-center justify-center py-8">
                    <Loader2 className="h-8 w-8 animate-spin text-primary" />
                  </div>
                ) : albums.length === 0 ? (
                  <div className="text-center py-8 text-muted-foreground">
                    <Users className="h-12 w-12 mx-auto mb-4 opacity-50" />
                    <p>Chưa có album nào</p>
                    <p className="text-sm">Nhấn "Thêm ảnh" để tạo album mới</p>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3">
                    {albums.map((album) => (
                      <Button
                        key={album}
                        variant={
                          selectedAlbum === album ? "default" : "outline"
                        }
                        className="h-auto py-4 flex flex-col gap-1"
                        onClick={() => setSelectedAlbum(album)}
                      >
                        <Users className="h-6 w-6" />
                        <span className="text-sm font-medium truncate w-full">
                          {album}
                        </span>
                      </Button>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* Images Gallery */}
          {selectedAlbum && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <Image className="h-5 w-5" />
                  Ảnh trong album: {selectedAlbum}
                </CardTitle>
                <CardDescription>{images.length} ảnh</CardDescription>
              </CardHeader>
              <CardContent>
                {loadingImages ? (
                  <div className="flex items-center justify-center py-8">
                    <Loader2 className="h-8 w-8 animate-spin text-primary" />
                  </div>
                ) : images.length === 0 ? (
                  <div className="text-center py-8 text-muted-foreground">
                    <Image className="h-12 w-12 mx-auto mb-4 opacity-50" />
                    <p>Album này chưa có ảnh</p>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-3">
                    {images.map((image, index) => (
                      <div
                        key={index}
                        className="group relative aspect-square cursor-pointer overflow-hidden rounded-lg border hover:border-primary transition-colors"
                        onClick={() => setLightboxImage(image.url)}
                      >
                        <img
                          src={image.url}
                          alt={image.name}
                          className="w-full h-full object-cover"
                          loading="lazy"
                        />
                        <Button
                          variant="destructive"
                          size="icon"
                          className="absolute top-1 right-1 h-7 w-7 opacity-0 group-hover:opacity-100 transition-opacity"
                          onClick={(e) => openDeleteDialog(image, e)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          )}
        </div>
      </main>

      {/* Lightbox */}
      {lightboxImage && (
        <div
          className="fixed inset-0 z-50 bg-black/90 flex items-center justify-center p-4"
          onClick={() => setLightboxImage(null)}
        >
          <Button
            variant="ghost"
            size="icon"
            className="absolute top-4 right-4 text-white hover:bg-white/20"
            onClick={() => setLightboxImage(null)}
          >
            <X className="h-6 w-6" />
          </Button>
          <img
            src={lightboxImage}
            alt="Lightbox"
            className="max-w-full max-h-full object-contain"
            onClick={(e) => e.stopPropagation()}
          />
        </div>
      )}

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

export default KnownFaces;
