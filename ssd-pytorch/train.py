import os
import torch
import random
import torch.optim as optim
from torch.utils.data import DataLoader, random_split
from tqdm import tqdm

from model import create_model
from dataset import PeopleDetectionDataset, get_transform, collate_fn
from utils import MultiBoxLoss, generate_anchors_mobilenetv2, calculate_map50, decode_boxes, non_max_suppression

# Set random seed
torch.manual_seed(42)
random.seed(42)

def train_one_epoch(model, dataloader, optimizer, criterion, priors, device, epoch):
    model.train()
    
    total_loss = 0
    total_loc_loss = 0
    total_conf_loss = 0
    
    pbar = tqdm(dataloader, desc=f'Epoch {epoch}')
    
    for images, boxes, labels in pbar:
        images = images.to(device)
        
        boxes = [b.to(device) for b in boxes]
        labels = [l.to(device) for l in labels]
        
        # Forward
        loc_preds, conf_preds = model(images)
        
        # Loss
        loc_loss, conf_loss = criterion((loc_preds, conf_preds), priors, boxes, labels)
        loss = loc_loss + conf_loss
        
        # Backward
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        
        # Stats
        total_loss += loss.item()
        total_loc_loss += loc_loss.item()
        total_conf_loss += conf_loss.item()
        
        pbar.set_postfix({
            'loss': f'{loss.item():.4f}',
            'loc': f'{loc_loss.item():.4f}',
            'conf': f'{conf_loss.item():.4f}'
        })
    
    avg_loss = total_loss / len(dataloader)
    avg_loc_loss = total_loc_loss / len(dataloader)
    avg_conf_loss = total_conf_loss / len(dataloader)
    
    return avg_loss, avg_loc_loss, avg_conf_loss


def evaluate(model, dataloader, criterion, anchors, device, conf_threshold=0.5, iou_threshold=0.5, num_classes=2):
    model.eval()
    
    total_loss = 0
    total_loc_loss = 0
    total_conf_loss = 0
    
    # For mAP calculation
    all_predictions = []
    all_gt_boxes = []
    all_gt_labels = []
    
    with torch.no_grad():
        for images, boxes, labels in tqdm(dataloader, desc='Evaluating'):
            images = images.to(device)
            
            # Chuyển boxes và labels lên device
            boxes = [b.to(device) for b in boxes]
            labels = [l.to(device) for l in labels]
            
            # Forward
            loc_preds, conf_preds = model(images)
            
            # Loss
            loc_loss, conf_loss = criterion((loc_preds, conf_preds), anchors, boxes, labels)
            loss = loc_loss + conf_loss
            
            # Stats
            total_loss += loss.item()
            total_loc_loss += loc_loss.item()
            total_conf_loss += conf_loss.item()
            
            # Get predictions for mAP calculation
            batch_size = loc_preds.size(0)
            for i in range(batch_size):
                # Decode predictions
                loc_pred = loc_preds[i]
                conf_pred = conf_preds[i]
                
                # Softmax
                conf_pred = torch.softmax(conf_pred, dim=1)
                
                # Get person class scores
                person_scores = conf_pred[:, 1]
                
                # Filter by confidence
                mask = person_scores > conf_threshold
                
                if mask.sum() == 0:
                    all_predictions.append(None)
                else:
                    filtered_scores = person_scores[mask]
                    filtered_locs = loc_pred[mask]
                    filtered_anchors = anchors[mask]
                    
                    # Decode boxes
                    pred_boxes = decode_boxes(filtered_locs, filtered_anchors)
                    
                    # NMS
                    keep_idx = non_max_suppression(pred_boxes, filtered_scores, iou_threshold)
                    
                    if len(keep_idx) == 0:
                        all_predictions.append(None)
                    else:
                        final_boxes = pred_boxes[keep_idx].cpu()
                        final_scores = filtered_scores[keep_idx].cpu()
                        final_labels = torch.ones(len(keep_idx), dtype=torch.long)  # All person (class 1)
                        
                        all_predictions.append((final_boxes, final_scores, final_labels))
                
                # Store ground truths
                all_gt_boxes.append(boxes[i].cpu())
                all_gt_labels.append(labels[i].cpu())
    
    avg_loss = total_loss / len(dataloader)
    avg_loc_loss = total_loc_loss / len(dataloader)
    avg_conf_loss = total_conf_loss / len(dataloader)
    
    # Calculate mAP50
    mAP50, ap_per_class = calculate_map50(all_predictions, all_gt_boxes, all_gt_labels, 
                                          iou_threshold=0.5, num_classes=num_classes)
    
    return avg_loss, avg_loc_loss, avg_conf_loss, mAP50


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description='People Detection Training')
    parser.add_argument('--images_path', type=str, default=r'dataset\images', help='Path to images')
    parser.add_argument('--annotation_file', type=str, default=r'dataset\annotations.json', help='Path to annotation file')
    parser.add_argument('--save_dir', type=str, default='checkpoints', help='Path to save checkpoints')
    parser.add_argument('--batch_size', type=int, default=8, help='Batch size')
    parser.add_argument('--num_epochs', type=int, default=1000, help='Number of epochs')
    parser.add_argument('--learning_rate', type=float, default=1e-3, help='Learning rate')
    parser.add_argument('--img_size', type=int, default=300, help='Image size')
    parser.add_argument('--num_classes', type=int, default=2, help='Number of classes, default is 2 (background + person)')
    parser.add_argument('--device', type=str, default='cuda' if torch.cuda.is_available() else 'cpu', help='Device (cuda or cpu)')
    parser.add_argument('--pretrained_weights', type=str, default='pretrained_weights.pth', help='Path to pretrained weights (optional)')
    args = parser.parse_args()
    
    print(f"Using device: {args.device}")
    print(f"Batch size: {args.batch_size}")
    print(f"Number of epochs: {args.num_epochs}")
    print(f"Learning rate: {args.learning_rate}")
    print(f"Image size: {args.img_size}")
    print(f"Number of classes: {args.num_classes}")
    print(f"Save directory: {args.save_dir}")
    print(f"Pretrained weights: {args.pretrained_weights}")
    # Create save directory if it doesn't exist
    os.makedirs(args.save_dir, exist_ok=True)
    # Dataset
    full_dataset = PeopleDetectionDataset(
        root_dir=args.images_path,
        annotation_file=args.annotation_file,
        transform=get_transform(train=True, img_size=args.img_size),
        train=True
    )
    
    # Split dataset into train/val (80/20)
    train_size = int(0.8 * len(full_dataset))
    val_size = len(full_dataset) - train_size
    train_dataset, val_dataset = random_split(full_dataset, [train_size, val_size])
    
    print(f"Total dataset size: {len(full_dataset)}")
    print(f"Train set: {len(train_dataset)}, Val set: {len(val_dataset)}")
    
    train_loader = DataLoader(
        train_dataset,
        batch_size=args.batch_size,
        shuffle=True,
        num_workers=2,
        collate_fn=collate_fn,
        pin_memory=True
    )
    
    val_loader = DataLoader(
        val_dataset,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=2,
        collate_fn=collate_fn,
        pin_memory=True
    )
    
    # Model
    print("Creating model...")
    model = create_model(num_classes=args.num_classes)
    
    # Load pretrained weights if specified
    if args.pretrained_weights and os.path.exists(args.pretrained_weights):
        print(f"Loading pretrained weights from {args.pretrained_weights}")
        try:
            state_dict = torch.load(args.pretrained_weights, map_location='cpu')
            
            # Filter out num_classes mismatch for classification layers
            model_dict = model.state_dict()
            pretrained_dict = {}
            
            for k, v in state_dict.items():
                if k in model_dict:
                    # Skip conf layers if num_classes different
                    if 'conf' in k and v.shape != model_dict[k].shape:
                        print(f"Skip {k} due to shape mismatch: {v.shape} vs {model_dict[k].shape}")
                        continue
                    pretrained_dict[k] = v
                else:
                    print(f"Skip {k} (not in model)")
            
            model_dict.update(pretrained_dict)
            model.load_state_dict(model_dict)
            print(f"Loaded {len(pretrained_dict)}/{len(state_dict)} layers from pretrained weights")
        except Exception as e:
            print(f"Warning: Could not load pretrained weights: {e}")
            print("Training from scratch...")
    
    model = model.to(args.device)
    
    # Generate anchors
    anchors = generate_anchors_mobilenetv2(input_shape=[args.img_size, args.img_size])
    anchors = anchors.to(args.device)
    
    print(f"Number of anchors: {anchors.size(0)}")
    
    # Loss and optimizer
    criterion = MultiBoxLoss(num_classes=args.num_classes)
    optimizer = optim.Adam(model.parameters(), lr=args.learning_rate, weight_decay=5e-4)  # Thêm weight decay
    scheduler = optim.lr_scheduler.StepLR(optimizer, step_size=30, gamma=0.1)
    
    # Training
    print("Start training...")
    best_val_loss = float('inf')
    best_mAP50 = 0.0
    patience = 20  # Early stopping patience
    patience_counter = 0
    
    for epoch in range(1, args.num_epochs + 1):
        # Train
        train_loss, train_loc_loss, train_conf_loss = train_one_epoch(
            model, train_loader, optimizer, criterion, anchors, args.device, epoch
        )
        
        # Evaluate
        val_loss, val_loc_loss, val_conf_loss, val_mAP50 = evaluate(
            model, val_loader, criterion, anchors, args.device, num_classes=args.num_classes
        )
        
        scheduler.step()
        
        print(f"Epoch {epoch}/{args.num_epochs}")
        print(f"  Train - Loss: {train_loss:.4f}, Loc: {train_loc_loss:.4f}, Conf: {train_conf_loss:.4f}")
        print(f"  Val   - Loss: {val_loss:.4f}, Loc: {val_loc_loss:.4f}, Conf: {val_conf_loss:.4f}, mAP50: {val_mAP50:.4f}")
        
        # Save best model (mAP50)
        if val_mAP50 > best_mAP50:
            best_mAP50 = val_mAP50
            patience_counter = 0  # Reset patience
            torch.save(model.state_dict(), f'{args.save_dir}/best_model.pth')
            print(f"  → Saved best model with mAP50: {val_mAP50:.4f}")
        else:
            patience_counter += 1
            print(f"  → mAP50 not improved ({patience_counter}/{patience})")
        
        # Early stopping
        if patience_counter >= patience:
            print(f"Early stopping triggered after {epoch} epochs")
            break
        
        # Save checkpoint
        if epoch % 20 == 0:
            torch.save(model.state_dict(), f'{args.save_dir}/checkpoint_epoch_{epoch}.pth')
            print(f"  → Saved checkpoint for epoch {epoch}")
    
    print("Training completed!")


if __name__ == "__main__":
    main()