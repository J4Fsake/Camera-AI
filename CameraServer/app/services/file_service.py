import os
import json
import cv2
from datetime import datetime
import zipfile


from app.core.config import SAVED_IMAGES_PATH


class FileLoader:
    @staticmethod
    def isExist(file_path):
        return os.path.exists(file_path)
    

    @staticmethod
    def load_days(file_path):
        days = []
        for day in os.listdir(file_path):
            path = os.path.join(file_path, day)
            if os.path.isdir(path):
                days.append(day)

        return days
    

    @staticmethod
    def read_json_file(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        return data
    

    @staticmethod
    def clean_meta_data(data: list):
        cleaned = []
        for item in data:
            if item.get("start") is None:
                continue
            if item.get("end") is None:
                continue
            if item.get("file") is None:
                continue

            cleaned.append(item)

        return cleaned
    

    def save_image(frame, camera_id: str):
        now = datetime.now()
        day_folder = now.strftime("%Y-%m-%d")
        time_name = now.strftime("%H%M%S")

        cam_dir = os.path.join(SAVED_IMAGES_PATH, camera_id, day_folder)
        os.makedirs(cam_dir, exist_ok=True)

        filename = f"{time_name}.jpg"
        path = os.path.join(cam_dir, filename)

        cv2.imwrite(path, frame)

        return path
    

    @staticmethod
    def zip_folder(folder_path: str):
        if not os.path.exists(folder_path):
            return None

        # Ví dụ: camera1/2025-01-10  → 2025-01-10.zip
        folder_name = os.path.basename(folder_path)
        parent_dir = os.path.dirname(folder_path)

        zip_name = f"{folder_name}.zip"
        zip_path = os.path.join(parent_dir, zip_name)

        # Nếu đã zip rồi thì trả lại luôn (cache)
        if os.path.exists(zip_path):
            return zip_path

        # Tạo file zip
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for root, _, files in os.walk(folder_path):
                for file in files:
                    if file.lower().endswith((".jpg", ".jpeg", ".png")):
                        full_path = os.path.join(root, file)

                        # Đường dẫn tương đối trong zip
                        arcname = os.path.relpath(full_path, folder_path)
                        zipf.write(full_path, arcname)

        return zip_path