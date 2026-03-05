-- Thêm các cột để lưu kích thước ảnh gốc khi tạo polygon
ALTER TABLE public.restricted_zones 
ADD COLUMN IF NOT EXISTS original_image_width integer,
ADD COLUMN IF NOT EXISTS original_image_height integer;