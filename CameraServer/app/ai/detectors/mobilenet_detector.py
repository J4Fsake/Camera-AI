import torch
import cv2
import numpy as np
from PIL import Image
import torchvision.transforms as transforms

from app.models.MobileNet_SSD.model import create_model
from app.models.MobileNet_SSD.utils import generate_anchors_mobilenetv2, decode_boxes, non_max_suppression


class MobileNetSSD_Detect:
    def __init__(self, model_path, device='cpu', conf_threshold=0.5, iou_threshold=0.5):
        self.device = torch.device(device)
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.img_size = 300
        
        # Load model
        self.model = create_model(num_classes=2)
        self.model.load_state_dict(torch.load(model_path, map_location=self.device))
        self.model.to(self.device)
        self.model.eval()
        
        # Generate anchors
        self.anchors = generate_anchors_mobilenetv2(input_shape=[self.img_size, self.img_size])
        self.anchors = self.anchors.to(self.device)
        
        # Transform
        self.transform = transforms.Compose([
            transforms.Resize((self.img_size, self.img_size)),
            transforms.ToTensor(),
            transforms.Normalize(mean=[0.485, 0.456, 0.406],
                               std=[0.229, 0.224, 0.225])
        ])
    
    def detect(self, image):
        """
        Detect people trong image
        Args:
            image: PIL Image hoặc numpy array (BGR)
        Returns:
            boxes: list of [xmin, ymin, xmax, ymax]
            scores: list of confidence scores
        """
        # Convert to PIL if needed
        if isinstance(image, np.ndarray):
            image = Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        
        orig_w, orig_h = image.size
        
        # Transform
        img_tensor = self.transform(image).unsqueeze(0).to(self.device)
        
        # Inference
        with torch.no_grad():
            loc_preds, conf_preds = self.model(img_tensor)
        
        # Process predictions
        loc_preds = loc_preds[0]  # (num_anchors, 4)
        conf_preds = conf_preds[0]  # (num_anchors, num_classes)
        
        # Softmax
        conf_preds = torch.softmax(conf_preds, dim=1)
        
        # Get person class scores
        person_scores = conf_preds[:, 1]  # class 1 = person
        
        # Filter by confidence
        mask = person_scores > self.conf_threshold
        
        if mask.sum() == 0:
            return []
        
        filtered_scores = person_scores[mask]
        filtered_locs = loc_preds[mask]
        filtered_anchors = self.anchors[mask]
        
        # Decode boxes
        boxes = decode_boxes(filtered_locs, filtered_anchors)
        
        # NMS
        keep_idx = non_max_suppression(boxes, filtered_scores, self.iou_threshold)
        
        if len(keep_idx) == 0:
            return []
        
        boxes = boxes[keep_idx]
        scores = filtered_scores[keep_idx]
        
        # Convert to original image coordinates
        boxes[:, [0, 2]] *= orig_w
        boxes[:, [1, 3]] *= orig_h
        
        # Clip to image boundaries
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clamp(0, orig_w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clamp(0, orig_h)
        
        detections = []
        for i in range(len(boxes)):
            x1, y1, x2, y2 = boxes[i].cpu().numpy() if isinstance(boxes[i], torch.Tensor) else boxes[i]
            conf = float(scores[i])
            detections.append({
                "bbox": (int(x1), int(y1), int(x2), int(y2)),
                "conf": conf,
                "cls": 0
            })
        
        return detections