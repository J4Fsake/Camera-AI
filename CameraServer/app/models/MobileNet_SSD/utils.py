import torch
import torch.nn as nn
import torch.nn.functional as F
import numpy as np


def generate_anchors_mobilenetv2(input_shape=[300, 300]):
    """
    Generate anchor boxes for SSD MobileNetV2
    Based on ssd-pytorch implementation
    
    Returns:
        anchors: (num_anchors, 4) in format [xmin, ymin, xmax, ymax], normalized to [0, 1]
    """
    # Anchor sizes for each feature map
    anchors_size = [30, 60, 111, 162, 213, 264, 315]
    
    # Feature map sizes for 300x300 input with MobileNetV2
    # [19, 10, 5, 3, 2, 1]
    feature_heights = np.array([19, 10, 5, 3, 2, 1])
    feature_widths = np.array([19, 10, 5, 3, 2, 1])
    
    # Aspect ratios for each feature map
    aspect_ratios = [[1, 2, 3], [1, 2, 3], [1, 2, 3], [1, 2, 3], [1, 2, 3], [1, 2, 3]]
    
    all_anchors = []
    
    for i in range(len(feature_heights)):
        anchors = generate_anchors_for_feature_map(
            input_shape, 
            feature_heights[i], 
            feature_widths[i],
            anchors_size[i], 
            anchors_size[i+1], 
            aspect_ratios[i]
        )
        all_anchors.append(anchors)
    
    return torch.tensor(np.concatenate(all_anchors, axis=0), dtype=torch.float32)


def generate_anchors_for_feature_map(input_shape, layer_height, layer_width, min_size, max_size, aspect_ratios):
    """
    Generate anchors for a single feature map
    """
    img_height, img_width = input_shape
    
    # Generate aspect ratios: [1, 2, 3] -> [1, 1, 2, 1/2, 3, 1/3]
    ar_list = []
    for ar in aspect_ratios:
        ar_list.append(ar)
        ar_list.append(1.0 / ar)
    
    box_widths = []
    box_heights = []
    
    for ar in ar_list:
        # First square box (min_size)
        if ar == 1 and len(box_widths) == 0:
            box_widths.append(min_size)
            box_heights.append(min_size)
        # Second square box (sqrt(min_size * max_size))
        elif ar == 1 and len(box_widths) > 0:
            box_widths.append(np.sqrt(min_size * max_size))
            box_heights.append(np.sqrt(min_size * max_size))
        # Rectangular boxes
        elif ar != 1:
            box_widths.append(min_size * np.sqrt(ar))
            box_heights.append(min_size / np.sqrt(ar))
    
    box_widths = 0.5 * np.array(box_widths)
    box_heights = 0.5 * np.array(box_heights)
    
    # Step size for centers
    step_x = img_width / layer_width
    step_y = img_height / layer_height
    
    # Generate grid centers
    linx = np.linspace(0.5 * step_x, img_width - 0.5 * step_x, layer_width)
    liny = np.linspace(0.5 * step_y, img_height - 0.5 * step_y, layer_height)
    centers_x, centers_y = np.meshgrid(linx, liny)
    centers_x = centers_x.reshape(-1, 1)
    centers_y = centers_y.reshape(-1, 1)
    
    # Create anchor boxes
    num_anchors = len(ar_list)
    anchor_boxes = np.concatenate((centers_x, centers_y), axis=1)
    anchor_boxes = np.tile(anchor_boxes, (1, 2 * num_anchors))
    
    # Set box coordinates [xmin, ymin, xmax, ymax]
    anchor_boxes[:, ::4] -= box_widths
    anchor_boxes[:, 1::4] -= box_heights
    anchor_boxes[:, 2::4] += box_widths
    anchor_boxes[:, 3::4] += box_heights
    
    # Normalize to [0, 1]
    anchor_boxes[:, ::2] /= img_width
    anchor_boxes[:, 1::2] /= img_height
    anchor_boxes = anchor_boxes.reshape(-1, 4)
    
    # Clip to [0, 1]
    anchor_boxes = np.minimum(np.maximum(anchor_boxes, 0.0), 1.0)
    
    return anchor_boxes


def box_iou(box1, box2):
    """
    Calculate IoU between two sets of boxes
    Args:
        box1: (N, 4) [xmin, ymin, xmax, ymax]
        box2: (M, 4) [xmin, ymin, xmax, ymax]
    Returns:
        iou: (N, M)
    """
    def box_area(box):
        return (box[:, 2] - box[:, 0]) * (box[:, 3] - box[:, 1])
    
    area1 = box_area(box1)
    area2 = box_area(box2)
    
    lt = torch.max(box1[:, None, :2], box2[:, :2])
    rb = torch.min(box1[:, None, 2:], box2[:, 2:])
    
    wh = (rb - lt).clamp(min=0)
    inter = wh[:, :, 0] * wh[:, :, 1]
    
    iou = inter / (area1[:, None] + area2 - inter + 1e-6)
    
    return iou


def encode_boxes(gt_boxes, gt_labels, anchors, iou_threshold=0.5):
    """
    Encode ground truth boxes to anchor-based targets
    
    Args:
        gt_boxes: (num_gt, 4) [xmin, ymin, xmax, ymax]
        gt_labels: (num_gt,) class labels
        anchors: (num_anchors, 4) [xmin, ymin, xmax, ymax]
        iou_threshold: IoU threshold for positive anchors
    
    Returns:
        loc_targets: (num_anchors, 4) encoded box offsets
        conf_targets: (num_anchors,) class labels (0 = background)
    """
    num_anchors = anchors.size(0)
    
    if gt_boxes.size(0) == 0:
        # No ground truth
        return torch.zeros(num_anchors, 4), torch.zeros(num_anchors, dtype=torch.long)
    
    # Calculate IoU between anchors and ground truth
    ious = box_iou(anchors, gt_boxes)  # (num_anchors, num_gt)
    
    # For each anchor, find the best matching ground truth
    best_gt_iou, best_gt_idx = ious.max(dim=1)
    
    # For each ground truth, find the best matching anchor (ensure each GT has at least one anchor)
    best_anchor_iou, best_anchor_idx = ious.max(dim=0)
    
    # Set best anchors for each GT as positive
    best_gt_iou[best_anchor_idx] = 2.0  # Ensure these are selected
    
    # Assign ground truth boxes to anchors
    matched_boxes = gt_boxes[best_gt_idx]
    matched_labels = gt_labels[best_gt_idx]
    
    # Set background for low IoU anchors
    conf_targets = matched_labels.clone()
    conf_targets[best_gt_iou < iou_threshold] = 0  # Background
    
    # Encode box offsets (using variance [0.1, 0.2])
    # Convert to center format
    anchor_cxcy = (anchors[:, :2] + anchors[:, 2:]) / 2
    anchor_wh = anchors[:, 2:] - anchors[:, :2]
    
    matched_cxcy = (matched_boxes[:, :2] + matched_boxes[:, 2:]) / 2
    matched_wh = matched_boxes[:, 2:] - matched_boxes[:, :2]
    
    # Encode: g_cxcy = (matched_cxcy - anchor_cxcy) / (anchor_wh * 0.1)
    #         g_wh = log(matched_wh / anchor_wh) / 0.2
    g_cxcy = (matched_cxcy - anchor_cxcy) / (anchor_wh * 0.1 + 1e-6)
    g_wh = torch.log(matched_wh / (anchor_wh + 1e-6) + 1e-6) / 0.2
    
    loc_targets = torch.cat([g_cxcy, g_wh], dim=1)
    
    return loc_targets, conf_targets


def decode_boxes(loc_preds, anchors):
    """
    Decode box predictions from anchor-based offsets
    
    Args:
        loc_preds: (num_anchors, 4) encoded offsets
        anchors: (num_anchors, 4) [xmin, ymin, xmax, ymax]
    
    Returns:
        boxes: (num_anchors, 4) [xmin, ymin, xmax, ymax]
    """
    # Convert anchors to center format
    anchor_cxcy = (anchors[:, :2] + anchors[:, 2:]) / 2
    anchor_wh = anchors[:, 2:] - anchors[:, :2]
    
    # Decode
    pred_cxcy = loc_preds[:, :2] * 0.1 * anchor_wh + anchor_cxcy
    pred_wh = torch.exp(loc_preds[:, 2:] * 0.2) * anchor_wh
    
    # Convert back to corner format
    boxes = torch.cat([
        pred_cxcy - pred_wh / 2,
        pred_cxcy + pred_wh / 2
    ], dim=1)
    
    return boxes


def non_max_suppression(boxes, scores, iou_threshold=0.5, top_k=200):
    """
    Non-maximum suppression
    """
    if boxes.size(0) == 0:
        return torch.tensor([], dtype=torch.long)
    
    # Sort by scores
    scores, order = scores.sort(descending=True)
    boxes = boxes[order]
    
    if boxes.size(0) > top_k:
        boxes = boxes[:top_k]
        scores = scores[:top_k]
        order = order[:top_k]
    
    keep = []
    
    while boxes.size(0) > 0:
        keep.append(order[0].item())
        
        if boxes.size(0) == 1:
            break
        
        # IoU of first box with remaining boxes
        ious = box_iou(boxes[0:1], boxes[1:]).squeeze(0)
        
        # Keep boxes with IoU < threshold
        mask = ious < iou_threshold
        boxes = boxes[1:][mask]
        scores = scores[1:][mask]
        order = order[1:][mask]
    
    return torch.tensor(keep, dtype=torch.long)


def calculate_map50(predictions_list, gt_boxes_list, gt_labels_list, iou_threshold=0.5, num_classes=2):
    """
    Calculate mAP@0.5 for object detection
    
    Args:
        predictions_list: List of (boxes, scores, labels) per image
        gt_boxes_list: List of ground truth boxes per image
        gt_labels_list: List of ground truth labels per image
        iou_threshold: IoU threshold for matching (0.5 for mAP50)
        num_classes: Number of classes
    
    Returns:
        mAP50: mean Average Precision at IoU=0.5
        ap_per_class: AP for each class
    """
    # Collect all predictions and ground truths per class
    all_predictions = {c: [] for c in range(1, num_classes)}  # Skip background (0)
    all_ground_truths = {c: [] for c in range(1, num_classes)}
    
    for img_idx, (preds, gt_boxes, gt_labels) in enumerate(zip(predictions_list, gt_boxes_list, gt_labels_list)):
        if preds is not None:
            pred_boxes, pred_scores, pred_labels = preds
            
            # Group predictions by class
            for box, score, label in zip(pred_boxes, pred_scores, pred_labels):
                label_id = int(label.item()) if torch.is_tensor(label) else int(label)
                if label_id > 0:  # Skip background
                    all_predictions[label_id].append({
                        'image_id': img_idx,
                        'box': box,
                        'score': score,
                        'matched': False
                    })
        
        # Group ground truths by class
        if len(gt_boxes) > 0:
            for box, label in zip(gt_boxes, gt_labels):
                label_id = int(label.item()) if torch.is_tensor(label) else int(label)
                if label_id > 0:  # Skip background
                    all_ground_truths[label_id].append({
                        'image_id': img_idx,
                        'box': box,
                        'matched': False
                    })
    
    # Calculate AP for each class
    ap_per_class = {}
    
    for class_id in range(1, num_classes):
        predictions = all_predictions[class_id]
        ground_truths = all_ground_truths[class_id]
        
        if len(ground_truths) == 0:
            ap_per_class[class_id] = 0.0
            continue
        
        if len(predictions) == 0:
            ap_per_class[class_id] = 0.0
            continue
        
        # Sort predictions by confidence score
        predictions = sorted(predictions, key=lambda x: x['score'], reverse=True)
        
        # Match predictions to ground truths
        tp = []
        fp = []
        
        for pred in predictions:
            # Find ground truths for the same image
            img_gt = [gt for gt in ground_truths if gt['image_id'] == pred['image_id'] and not gt['matched']]
            
            if len(img_gt) == 0:
                fp.append(1)
                tp.append(0)
                continue
            
            # Calculate IoU with all ground truths in this image
            pred_box = pred['box'].unsqueeze(0) if torch.is_tensor(pred['box']) else torch.tensor([pred['box']])
            gt_boxes = torch.stack([torch.tensor(gt['box']) if not torch.is_tensor(gt['box']) else gt['box'] for gt in img_gt])
            
            ious = box_iou(pred_box, gt_boxes)[0]
            max_iou, max_idx = ious.max(dim=0)
            
            if max_iou >= iou_threshold:
                # True positive
                if not img_gt[max_idx]['matched']:
                    tp.append(1)
                    fp.append(0)
                    img_gt[max_idx]['matched'] = True
                else:
                    # Already matched
                    fp.append(1)
                    tp.append(0)
            else:
                # False positive
                fp.append(1)
                tp.append(0)
        
        # Calculate precision and recall
        tp = np.array(tp)
        fp = np.array(fp)
        tp_cumsum = np.cumsum(tp)
        fp_cumsum = np.cumsum(fp)
        
        recalls = tp_cumsum / len(ground_truths)
        precisions = tp_cumsum / (tp_cumsum + fp_cumsum)
        
        # Calculate AP using 11-point interpolation
        ap = 0.0
        for t in np.linspace(0, 1, 11):
            if np.sum(recalls >= t) == 0:
                p = 0
            else:
                p = np.max(precisions[recalls >= t])
            ap += p / 11
        
        ap_per_class[class_id] = ap
    
    # Calculate mAP
    if len(ap_per_class) > 0:
        mAP = np.mean(list(ap_per_class.values()))
    else:
        mAP = 0.0
    
    return mAP, ap_per_class


class MultiBoxLoss(nn.Module):
    """
    SSD MultiBox Loss
    Loss = (Conf Loss + alpha * Loc Loss) / num_pos
    """
    def __init__(self, num_classes=2, alpha=1.0, neg_pos_ratio=3.0):
        super(MultiBoxLoss, self).__init__()
        self.num_classes = num_classes
        self.alpha = alpha
        self.neg_pos_ratio = neg_pos_ratio
    
    def forward(self, predictions, anchors, gt_boxes, gt_labels):
        """
        Args:
            predictions: (loc_preds, conf_preds)
            anchors: prior boxes
            gt_boxes: list of ground truth boxes per image
            gt_labels: list of ground truth labels per image
        """
        loc_preds, conf_preds = predictions
        batch_size = loc_preds.size(0)
        num_anchors = anchors.size(0)
        
        # Encode ground truth
        loc_targets_list = []
        conf_targets_list = []
        
        for i in range(batch_size):
            loc_t, conf_t = encode_boxes(gt_boxes[i], gt_labels[i], anchors)
            loc_targets_list.append(loc_t)
            conf_targets_list.append(conf_t)
        
        loc_targets = torch.stack(loc_targets_list).to(loc_preds.device)
        conf_targets = torch.stack(conf_targets_list).to(conf_preds.device)
        
        # Positive anchors
        pos = conf_targets > 0  # (batch_size, num_anchors)
        num_pos = pos.sum(dim=1, keepdim=True).float()
        
        # Localization loss (only for positive anchors)
        pos_loc_preds = loc_preds[pos]
        pos_loc_targets = loc_targets[pos]
        
        if pos_loc_preds.size(0) > 0:
            loc_loss = F.smooth_l1_loss(pos_loc_preds, pos_loc_targets, reduction='sum')
        else:
            loc_loss = torch.tensor(0.0, device=loc_preds.device)
        
        # Confidence loss with hard negative mining
        conf_loss_all = F.cross_entropy(
            conf_preds.view(-1, self.num_classes),
            conf_targets.view(-1),
            reduction='none'
        ).view(batch_size, num_anchors)
        
        # Hard negative mining
        conf_loss_pos = conf_loss_all[pos].sum()
        
        # Select hard negatives
        conf_loss_neg = conf_loss_all.clone()
        conf_loss_neg[pos] = 0  # Ignore positives
        
        # Sort and select top negatives
        _, loss_idx = conf_loss_neg.sort(dim=1, descending=True)
        _, idx_rank = loss_idx.sort(dim=1)
        
        num_neg = torch.clamp(self.neg_pos_ratio * num_pos, max=num_anchors - 1)
        neg = idx_rank < num_neg
        
        conf_loss_neg = conf_loss_all[neg].sum()
        conf_loss = conf_loss_pos + conf_loss_neg
        
        # Normalize
        num_pos_total = num_pos.sum().clamp(min=1.0)
        loc_loss = loc_loss / num_pos_total
        conf_loss = conf_loss / num_pos_total
        
        return loc_loss, conf_loss
