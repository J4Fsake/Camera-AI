import os
import torch
import cv2
import numpy as np
from PIL import Image
import torchvision.transforms as transforms

from model import create_model
from utils import generate_anchors_mobilenetv2, decode_boxes, non_max_suppression


class PeopleDetector:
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
        
        print(f"Model loaded from {model_path}")
        print(f"Using device: {self.device}")
    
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
            return [], []
        
        filtered_scores = person_scores[mask]
        filtered_locs = loc_preds[mask]
        filtered_anchors = self.anchors[mask]
        
        # Decode boxes
        boxes = decode_boxes(filtered_locs, filtered_anchors)
        
        # NMS
        keep_idx = non_max_suppression(boxes, filtered_scores, self.iou_threshold)
        
        if len(keep_idx) == 0:
            return [], []
        
        boxes = boxes[keep_idx]
        scores = filtered_scores[keep_idx]
        
        # Convert to original image coordinates
        boxes[:, [0, 2]] *= orig_w
        boxes[:, [1, 3]] *= orig_h
        
        # Clip to image boundaries
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clamp(0, orig_w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clamp(0, orig_h)
        
        return boxes.cpu().numpy(), scores.cpu().numpy()
    
    def detect_image_file(self, image_path, output_path=None, show=False):
        """
        Detect từ file ảnh
        """
        # Load image
        image = cv2.imread(image_path)
        
        if image is None:
            print(f"Error: Cannot read image {image_path}")
            return
        
        # Detect
        boxes, scores = self.detect(image)
        
        print(f"Detected {len(boxes)} person(s)")
        
        # Draw boxes
        for box, score in zip(boxes, scores):
            xmin, ymin, xmax, ymax = box.astype(int)
            cv2.rectangle(image, (xmin, ymin), (xmax, ymax), (0, 255, 0), 2)
            
            label = f"Person: {score:.2f}"
            cv2.putText(image, label, (xmin, ymin - 10),
                       cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)
        
        # Save
        if output_path:
            cv2.imwrite(output_path, image)
            print(f"Result saved to {output_path}")
        
        # Show
        if show:
            cv2.imshow('Detection Result', image)
            cv2.waitKey(0)
            cv2.destroyAllWindows()
        
        return boxes, scores
    
    def detect_video(self, video_path, output_path=None, show=False):
        """
        Detect từ video
        """
        cap = cv2.VideoCapture(video_path)
        
        if not cap.isOpened():
            print(f"Error: Cannot open video {video_path}")
            return
        
        # Video writer
        if output_path:
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            fps = int(cap.get(cv2.CAP_PROP_FPS))
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            out = cv2.VideoWriter(output_path, fourcc, fps, (width, height))
        
        frame_count = 0
        
        while True:
            ret, frame = cap.read()
            
            if not ret:
                break
            
            frame_count += 1
            
            # Detect
            boxes, scores = self.detect(frame)
            
            # Draw
            for box, score in zip(boxes, scores):
                xmin, ymin, xmax, ymax = box.astype(int)
                cv2.rectangle(frame, (xmin, ymin), (xmax, ymax), (0, 255, 0), 2)
                
                label = f"Person: {score:.2f}"
                cv2.putText(frame, label, (xmin, ymin - 10),
                           cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)
            
            # Write
            if output_path:
                out.write(frame)
            
            # Show
            if show:
                cv2.imshow('Detection', frame)
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
        
        cap.release()
        if output_path:
            out.release()
            print(f"Video saved to {output_path}")
        
        if show:
            cv2.destroyAllWindows()
        
        print(f"Processed {frame_count} frames")


def main():
    """
    Demo inference
    """
    import argparse
    
    parser = argparse.ArgumentParser(description='People Detection Inference')
    parser.add_argument('--model', type=str, default='checkpoints/best_model.pth',
                       help='Path to model checkpoint')
    parser.add_argument('--image', type=str, help='Path to input image')
    parser.add_argument('--video', type=str, help='Path to input video')
    parser.add_argument('--output', type=str, default='output.jpg', help='Path to output file')
    parser.add_argument('--conf', type=float, default=0.3, help='Confidence threshold')
    parser.add_argument('--iou', type=float, default=0.5, help='IoU threshold for NMS')
    parser.add_argument('--device', type=str, default='cpu', help='Device (cpu or cuda)')
    parser.add_argument('--show', action='store_true', help='Show result')
    
    args = parser.parse_args()
    
    # Create detector
    detector = PeopleDetector(
        model_path=args.model,
        device=args.device,
        conf_threshold=args.conf,
        iou_threshold=args.iou
    )
    
    # Inference
    if args.image:
        detector.detect_image_file(args.image, args.output, args.show)
    elif args.video:
        detector.detect_video(args.video, args.output, args.show)
    else:
        print("Please specify --image or --video")


if __name__ == "__main__":
    main()

