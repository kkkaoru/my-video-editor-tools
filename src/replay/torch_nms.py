"""A torch non-maximum suppression for hosts whose torchvision has no NMS kernel for the device.

``torchvision.ops.nms`` is a compiled kernel: the CPU-only Windows build the Radeon host can
install raises ``NotImplementedError`` for a CUDA tensor, and Ultralytics calls it whenever
``torchvision`` is in ``sys.modules``. The greedy suppression here keeps torchvision's
score-descending order, so the detector runs on that GPU without adding a dependency.
"""

import torch
from torch import Tensor

IOU_EPSILON = 1e-9  # keeps two zero-area boxes from dividing by zero


def intersection_over_union(box: Tensor, boxes: Tensor) -> Tensor:
    """IoU of one xyxy box against a row of xyxy boxes."""
    left = torch.maximum(box[0], boxes[:, 0])
    top = torch.maximum(box[1], boxes[:, 1])
    right = torch.minimum(box[2], boxes[:, 2])
    bottom = torch.minimum(box[3], boxes[:, 3])
    overlap = (right - left).clamp(min=0) * (bottom - top).clamp(min=0)
    area = (box[2] - box[0]) * (box[3] - box[1])
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    return overlap / (area + areas - overlap).clamp(min=IOU_EPSILON)


def nms(boxes: Tensor, scores: Tensor, iou_threshold: float) -> Tensor:
    """Greedy NMS of xyxy boxes, keeping the indices torchvision keeps, in the same order."""
    order = torch.argsort(scores, descending=True, stable=True)
    kept: list[Tensor] = []
    while order.numel() > 0:
        first = order[0]
        kept.append(first)
        if order.numel() == 1:
            break
        rest = order[1:]
        order = rest[intersection_over_union(boxes[first], boxes[rest]) <= iou_threshold]
    if not kept:
        return torch.empty(0, dtype=torch.int64, device=boxes.device)
    return torch.stack(kept)


def install(device: str) -> bool:
    """Replace ``torchvision.ops.nms`` when its kernel cannot run on ``device``.

    Returns whether the replacement happened: a host whose torchvision has the kernel, or that
    never imported torchvision, keeps torchvision's own NMS.
    """
    try:
        import torchvision  # type: ignore[import-untyped]  # imported here: a host without it is left alone
    except ImportError:
        return False
    ops = getattr(torchvision, "ops", None)
    if ops is None:
        return False
    try:
        ops.nms(torch.zeros(2, 4, device=device), torch.ones(2, device=device), 0.5)
    except (NotImplementedError, RuntimeError):
        ops.nms = nms
        return True
    return False
