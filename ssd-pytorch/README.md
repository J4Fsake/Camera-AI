# People Detection - SSD MobileNetV2

A people detection model using SSD MobileNetV2, optimized to run on Edge devices.

## Features

- ✅ **Lightweight Backbone**: MobileNetV2 (suitable for embedded devices)
- ✅ **Architecture**: Based on ssd-pytorch (L2Norm, InvertedResidual blocks)
- ✅ **Pretrained weights**: Can load pretrained VOC weights
- ✅ **Input size**: 300x300 (balanced speed and accuracy)
- ✅ **3000 anchors**: 6 feature maps with aspect ratios [1, 2, 3, 1/2, 1/3]
- ✅ **Anti-overfitting**: Data augmentation, Weight decay, Early stopping
- ✅ **Train/Val split**: 80/20 with validation-based model selection
- ✅ **Simple & Clean**: Simple, easy to understand, easy to customize code

## Project Structure

```
PEOPLE_DETECTION_SSD/
├── model.py              # SSD MobileNetV2 architecture (with dropout)
├── dataset.py            # Dataset loader (with augmentation)
├── utils.py              # Loss function, NMS, box encoding/decoding
├── train.py              # Training script (with early stopping)
├── inference.py          # Inference script
├── requirements.txt      # Dependencies
├── README.md             # This file
├── dataset/
│   ├── images/          # Training images directory
│   └── annotations.json # Annotations file (COCO format)
└── checkpoints/
    ├── best_model.pth   # Best model (highest mAP50)
    └── checkpoint_epoch_*.pth  # Checkpoints every 10 epochs
```

## Installation

### 1. Clone or download the project

### 2. Install dependencies:
```bash
pip install -r requirements.txt
```

**Requirements:**
- torch >= 1.9.0
- torchvision >= 0.10.0
- opencv-python >= 4.5.0
- Pillow >= 8.0.0
- numpy >= 1.19.0
- tqdm >= 4.60.0

## Dataset Preparation

Dataset must follow **COCO format**:

### Structure:
- `dataset/images/`: Directory containing image files
- `dataset/annotations.json`: Annotations file

### annotations.json format:
```json
{
  "images": [
    {
      "id": 1,
      "file_name": "image1.jpg",
      "width": 640,
      "height": 480
    }
  ],
  "annotations": [
    {
      "id": 1,
      "image_id": 1,
      "category_id": 1,
      "bbox": [x, y, width, height]
    }
  ]
}
```

**Notes:**
- `bbox` format: `[x_min, y_min, width, height]` (COCO format)
- Script automatically checks and skips non-existent or corrupted images

## Training

### Basic usage:

```bash
python train.py
```

### With pretrained weights (recommended):

```bash
python train.py \
  --pretrained_weights path/to/mobilenetv2_ssd_weights.pth \
  --save_dir checkpoints \
  --batch_size 8 \
  --num_epochs 100 \
  --device cuda
```

**Notes about pretrained weights:**
- Pretrained weights from VOC dataset (21 classes) can be used
- Only classification heads (conf layers) are incompatible and will be re-initialized
- Backbone and localization heads (397/409 parameters) load successfully
- Training with pretrained weights is faster and gives better results

### With custom parameters:

```bash
python train.py \
  --images_path dataset/images \
  --annotation_file dataset/annotations.json \
  --save_dir checkpoints \
  --batch_size 8 \
  --num_epochs 100 \
  --learning_rate 1e-3 \
  --img_size 300 \
  --device cuda \
  --pretrained_weights mobilenetv2_ssd_weights.pth
```

### Training parameters:

| Parameter | Default | Description |
|---------|----------|-------|
| `--images_path` | `dataset/images` | Path to images directory |
| `--annotation_file` | `dataset/annotations.json` | Annotations file |
| `--save_dir` | `checkpoints` | Checkpoints save directory |
| `--batch_size` | `8` | Batch size |
| `--num_epochs` | `100` | Maximum number of epochs |
| `--learning_rate` | `1e-3` | Learning rate |
| `--img_size` | `300` | Input image size |
| `--num_classes` | `2` | Number of classes (background + person) |
| `--device` | `cuda/cpu` | Device (auto-detect) |
| `--pretrained_weights` | `''` | Path to pretrained weights (optional) |

### Training features:

#### 1. **Data Augmentation** 🎨
Training data is augmented with:
- Color jitter (brightness, contrast, saturation, hue)
- Random grayscale (10%)
- Helps model generalize better

#### 2. **Regularization** 🛡️
- **Dropout**: 30% on prediction layers
- **Weight decay**: 5e-4 (L2 regularization)
- **Early stopping**: Patience = 20 epochs

#### 3. **Train/Val Split** 📊
- Dataset automatically split into 80% train / 20% validation
- Best model selected based on **validation loss**
- Prevents overfitting to training set

#### 4. **Learning Rate Schedule** 📉
- StepLR: reduces learning rate every 30 epochs (gamma=0.1)

### Training output:

```
Epoch 15/100
  Train - Loss: 1.2340, Loc: 0.5123, Conf: 0.7217
  Val   - Loss: 1.4567, Loc: 0.6234, Conf: 0.8333, mAP50: 0.8542
  → Saved best model with mAP50: 0.8542
  → Saved best loss model: 1.4567
```

**Metrics:**
- **Loss**: Training loss (Localization + Confidence)
- **mAP50**: mean Average Precision at IoU threshold 0.5 (primary metric)
- Model selection based on **mAP50** (best_model.pth)
- Model with best loss also saved (best_loss_model.pth)

### Checkpoints:

- `checkpoints/best_model.pth`: Best model (highest mAP50)
- `checkpoints/best_loss_model.pth`: Model with lowest validation loss
- `checkpoints/checkpoint_epoch_*.pth`: Checkpoint every 10 epochs
- Only saves **weights** (state_dict), no optimizer to keep files small

**Model Selection Strategy:**
- Primary metric: **mAP50** (mean Average Precision at IoU=0.5)
- Early stopping based on mAP50 (patience=20 epochs)
- Both best mAP50 and best loss models are saved

## Demo Results

### Detection Results:

**Input Image:**

![Input Image](images/000000035228.jpg)

**Output with People Detection:**

![Detection Result](images/output.jpg)

*Model successfully detected people in the image with bounding boxes and confidence scores*

---

## Inference

### 1. Inference on images:

**Basic syntax:**
```bash
python inference.py \
  --model checkpoints/best_model.pth \
  --image test.jpg \
  --output result.jpg \
  --conf 0.5 \
  --device cpu \
  --show
```

**Real examples:**
```bash
# Test with dataset image
python inference.py \
  --model checkpoints/best_model.pth \
  --image dataset/images/000000035228.jpg \
  --output images/output.jpg \
  --conf 0.3 \
  --device cpu

# Or shorter (using default model)
python inference.py --image dataset/images/000000035228.jpg --output images/output.jpg --conf 0.3 --device cpu
```

### 2. Inference on videos:

**Syntax:**
```bash
python inference.py \
  --model checkpoints/best_model.pth \
  --video test.mp4 \
  --output result.mp4 \
  --conf 0.5 \
  --device cpu
```

**Example:**
```bash
python inference.py --video test_video.mp4 --output output_video.mp4 --conf 0.3 --device cpu
```

### 3. Inference parameters:

| Parameter | Default | Description |
|---------|----------|-------|
| `--model` | `best_model.pth` | Path to model checkpoint |
| `--image` | - | Path to input image |
| `--video` | - | Path to input video |
| `--output` | - | Path to save output |
| `--conf` | `0.5` | Confidence threshold (0.0-1.0) |
| `--iou` | `0.5` | IoU threshold for NMS (0.0-1.0) |
| `--device` | `cpu` | Device (cpu or cuda) |
| `--show` | `False` | Show results (flag) |

**Tips:**
- Lower `--conf` (e.g., 0.3) to detect more objects
- Increase `--conf` (e.g., 0.7) to keep only high-confidence detections
- Use `--show` to see results immediately
- For Raspberry Pi, always use `--device cpu`

## Using in Python Code

### Initialize detector:

```python
from inference import PeopleDetector
import cv2

# Create detector
detector = PeopleDetector(
    model_path='checkpoints/best_model.pth',
    device='cpu',
    conf_threshold=0.5,
    iou_threshold=0.5
)
```

### Detect from image:

```python
# Read image
image = cv2.imread('test.jpg')

# Detect
boxes, scores = detector.detect(image)

# boxes: numpy array (N, 4) - [xmin, ymin, xmax, ymax]
# scores: numpy array (N,) - confidence scores

# Print results
for box, score in zip(boxes, scores):
    xmin, ymin, xmax, ymax = box.astype(int)
    print(f"Person at [{xmin}, {ymin}, {xmax}, {ymax}] - confidence: {score:.2f}")
```

### Detect from file and save result:

```python
# Detect and draw boxes
boxes, scores = detector.detect_image_file(
    image_path='test.jpg',
    output_path='result.jpg',
    show=True
)
```

### Detect from video:

```python
# Process video
detector.detect_video(
    video_path='test.mp4',
    output_path='result.mp4',
    show=False
)
```

## Optimization for Raspberry Pi 3B

### Recommendations:

1. **Use CPU mode**
   ```python
   detector = PeopleDetector(model_path='...', device='cpu')
   ```

2. **Reduce input size** (increase speed)
   - Train with `--img_size 256` instead of 300
   - Trade-off: speed ↑, accuracy ↓

3. **Increase confidence threshold** (reduce false positives)
   ```python
   detector = PeopleDetector(model_path='...', conf_threshold=0.6)
   ```

4. **Batch size = 1** during inference
   - Raspberry Pi has limited RAM

### Estimated performance on Raspberry Pi 3B:
- Input 300x300: ~1-2 FPS
- Input 256x256: ~2-3 FPS
- Input 224x224: ~3-4 FPS

## Troubleshooting

### 1. Overfitting (Val loss >> Train loss)
✅ **Already solved** with:
- Data augmentation
- Dropout 30%
- Weight decay
- Early stopping

### 2. Corrupted images
✅ **Automatically handled**: Script automatically skips corrupted images and tries another

### 3. Out of Memory
- Reduce `batch_size`
- Reduce `img_size`
- Reduce `num_workers` in DataLoader

### 4. Training too slow
- Use GPU: `--device cuda`
- Increase `num_workers` (if you have multiple CPU cores)

## Model Architecture

```
Input (3, 300, 300)
    ↓
MobileNetV2 Backbone
    ↓
L2 Normalization (layer 13, 96 channels)
    ↓
Multi-scale Feature Maps (6 levels)
    ├─ 19x19 (96 channels) - L2 normalized
    ├─ 10x10 (1280 channels)
    ├─ 5x5 (512 channels)
    ├─ 3x3 (256 channels)
    ├─ 2x2 (256 channels)
    └─ 1x1 (64 channels)
    ↓
Prediction Heads (Location + Classification)
    ↓
Output: 3000 anchors
    ├─ Location: (batch, 3000, 4)
    └─ Confidence: (batch, 3000, 2)
```

**Architecture Details:**
- Based on [ssd-pytorch](https://github.com/amdegroot/ssd.pytorch) implementation
- L2Norm layer on first feature map (scale=20)
- InvertedResidual blocks for extra layers
- 6 boxes per location: [1, 1, 2, 1/2, 3, 1/3] aspect ratios

## Technical Details

### Loss Function:
- **MultiBox Loss** = Localization Loss + Confidence Loss
- **Localization**: Smooth L1 Loss (only for positive boxes)
- **Confidence**: Cross Entropy Loss with hard negative mining (ratio 3:1)

### Anchors:
- 3000 default boxes across 6 feature maps
- Sizes: [30, 60, 111, 162, 213, 264, 315]
- Aspect ratios: [1, 2, 3, 1/2, 1/3] for each feature map
- Matched with ground truth using IoU threshold 0.5
- Variance: [0.1, 0.2] for encoding/decoding

### Data Processing:
- Images resized to 300x300
- Normalized with ImageNet mean/std
- Boxes normalized to [0, 1]

### Evaluation Metrics:
- **mAP50**: mean Average Precision at IoU threshold 0.5
  - Standard metric for object detection
  - Calculated using 11-point interpolation
  - Range: 0.0 (worst) to 1.0 (perfect)
- **Loss**: MultiBox Loss (Localization + Confidence)
  - Used for training optimization
  - Lower is better

## Citation

If you use this code, please reference:
- **SSD**: Liu et al. "SSD: Single Shot MultiBox Detector" (ECCV 2016)
- **MobileNetV2**: Sandler et al. "MobileNetV2: Inverted Residuals and Linear Bottlenecks" (CVPR 2018)

## License

MIT License - Free to use for learning and commercial purposes.
