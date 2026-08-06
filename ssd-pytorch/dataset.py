import os
import json
import torch
from torch.utils.data import Dataset
from PIL import Image, ImageFile
import torchvision.transforms as transforms

# Cho phép load ảnh bị truncated
ImageFile.LOAD_TRUNCATED_IMAGES = True


class PeopleDetectionDataset(Dataset):
    """
    Dataset cho people detection
    Format: COCO format với annotations.json
    """
    def __init__(self, root_dir, annotation_file, transform=None, train=True):
        """
        Args:
            root_dir: thư mục chứa images (dataset/images)
            annotation_file: file annotations.json
            transform: transforms cho image
            train: True nếu là training set
        """
        self.root_dir = root_dir
        self.transform = transform
        self.train = train
        
        # Load annotations
        with open(annotation_file, 'r') as f:
            self.coco_data = json.load(f)
        
        # Tạo mapping
        self.images = {img['id']: img for img in self.coco_data['images']}
        
        # Group annotations by image_id
        self.img_to_anns = {}
        for ann in self.coco_data['annotations']:
            img_id = ann['image_id']
            if img_id not in self.img_to_anns:
                self.img_to_anns[img_id] = []
            self.img_to_anns[img_id].append(ann)
        
        # List of valid image ids (có annotations VÀ file tồn tại)
        self.image_ids = []
        for img_id in self.img_to_anns.keys():
            if img_id in self.images:
                img_info = self.images[img_id]
                img_path = os.path.join(self.root_dir, img_info['file_name'])
                # Chỉ thêm nếu file thực sự tồn tại
                if os.path.exists(img_path):
                    self.image_ids.append(img_id)
        
        print(f"Found {len(self.image_ids)} valid images with annotations")
        
    def __len__(self):
        return len(self.image_ids)
    
    def __getitem__(self, idx):
        # Retry với ảnh khác nếu ảnh hiện tại bị lỗi
        max_retries = 10
        for retry in range(max_retries):
            try:
                img_id = self.image_ids[idx]
                img_info = self.images[img_id]
                
                # Load image
                img_path = os.path.join(self.root_dir, img_info['file_name'])
                image = Image.open(img_path).convert('RGB')
                break
            except Exception as e:
                print(f"Warning: Error loading image {img_path}: {e}")
                # Thử ảnh khác
                idx = (idx + 1) % len(self.image_ids)
                if retry == max_retries - 1:
                    # Tạo ảnh trắng nếu không load được sau nhiều lần thử
                    image = Image.new('RGB', (300, 300), color='white')
                    print("Using blank image as fallback")
                continue
        
        # Get annotations
        anns = self.img_to_anns[img_id]
        
        boxes = []
        labels = []
        
        for ann in anns:
            # COCO format: [x, y, width, height]
            x, y, w, h = ann['bbox']
            
            # Convert to [xmin, ymin, xmax, ymax]
            xmin = x
            ymin = y
            xmax = x + w
            ymax = y + h
            
            # Normalize to [0, 1]
            img_w, img_h = image.size
            xmin /= img_w
            ymin /= img_h
            xmax /= img_w
            ymax /= img_h
            
            # Clip to [0, 1]
            xmin = max(0, min(1, xmin))
            ymin = max(0, min(1, ymin))
            xmax = max(0, min(1, xmax))
            ymax = max(0, min(1, ymax))
            
            # Kiểm tra box hợp lệ
            if xmax > xmin and ymax > ymin:
                boxes.append([xmin, ymin, xmax, ymax])
                labels.append(1)  # 1 = person (0 = background)
        
        # Convert to tensor
        boxes = torch.tensor(boxes, dtype=torch.float32)
        labels = torch.tensor(labels, dtype=torch.long)
        
        # Transform image
        if self.transform:
            image = self.transform(image)
        
        return image, boxes, labels


def get_transform(train=True, img_size=300):
    """
    Transform cho images
    """
    if train:
        # Thêm augmentation để tránh overfitting
        transform = transforms.Compose([
            transforms.Resize((img_size, img_size)),
            transforms.ColorJitter(brightness=0.3, contrast=0.3, saturation=0.3, hue=0.1),
            transforms.RandomGrayscale(p=0.1),
            transforms.ToTensor(),
            transforms.Normalize(mean=[0.485, 0.456, 0.406],
                               std=[0.229, 0.224, 0.225])
        ])
    else:
        transform = transforms.Compose([
            transforms.Resize((img_size, img_size)),
            transforms.ToTensor(),
            transforms.Normalize(mean=[0.485, 0.456, 0.406],
                               std=[0.229, 0.224, 0.225])
        ])
    
    return transform


def collate_fn(batch):
    """
    Custom collate function để xử lý varying number of boxes
    """
    images = []
    boxes = []
    labels = []
    
    for image, box, label in batch:
        images.append(image)
        boxes.append(box)
        labels.append(label)
    
    images = torch.stack(images, 0)
    
    return images, boxes, labels


if __name__ == "__main__":
    # Test dataset
    dataset = PeopleDetectionDataset(
        root_dir='dataset/images',
        annotation_file='dataset/annotations.json',
        transform=get_transform(train=True)
    )
    
    print(f"Dataset size: {len(dataset)}")
    
    if len(dataset) > 0:
        image, boxes, labels = dataset[0]
        print(f"Image shape: {image.shape}")
        print(f"Boxes shape: {boxes.shape}")
        print(f"Labels shape: {labels.shape}")

