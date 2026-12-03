"""The torch NMS stands in for torchvision's kernel where the host has none for the device."""

import sys
from types import SimpleNamespace
from typing import Any, cast

import pytest
import torch

from replay import torch_nms


def reference(boxes: torch.Tensor, scores: torch.Tensor, iou_threshold: float) -> list[int]:
    """torchvision's answer, so the stand-in is measured against the kernel it replaces."""
    torchvision = pytest.importorskip("torchvision")
    return cast("list[int]", torchvision.ops.nms(boxes, scores, iou_threshold).tolist())


def test_keeps_the_boxes_the_kernel_keeps() -> None:
    generator = torch.Generator().manual_seed(7)
    boxes = torch.stack(
        [
            torch.rand(200, generator=generator) * 100,
            torch.rand(200, generator=generator) * 100,
            torch.rand(200, generator=generator) * 100 + 100,
            torch.rand(200, generator=generator) * 100 + 100,
        ],
        dim=1,
    )
    scores = torch.rand(200, generator=generator)
    for threshold in (0.1, 0.45, 0.9):
        assert torch_nms.nms(boxes, scores, threshold).tolist() == reference(
            boxes, scores, threshold
        )


def test_suppresses_the_overlapping_box() -> None:
    boxes = torch.tensor([[0.0, 0.0, 10.0, 10.0], [1.0, 1.0, 11.0, 11.0], [20.0, 20.0, 30.0, 30.0]])
    kept = torch_nms.nms(boxes, torch.tensor([0.9, 0.8, 0.7]), 0.5)
    assert kept.tolist() == [0, 2]


def test_an_empty_frame_keeps_nothing() -> None:
    kept = torch_nms.nms(torch.zeros(0, 4), torch.zeros(0), 0.5)
    assert kept.tolist() == []
    assert kept.dtype == torch.int64


def test_a_host_without_torchvision_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes "import torchvision" raise ImportError, which is what an absent wheel does.
    monkeypatch.setitem(sys.modules, "torchvision", None)
    assert torch_nms.install("cpu") is False


def test_a_missing_kernel_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*arguments: Any, **keywords: Any) -> None:
        raise NotImplementedError("torchvision::nms is not available for this backend")

    fake = SimpleNamespace(ops=SimpleNamespace(nms=refuse))
    monkeypatch.setitem(sys.modules, "torchvision", fake)
    # The probe device only has to exist: the fake kernel raises whatever the device is.
    assert torch_nms.install("cpu") is True
    assert fake.ops.nms is torch_nms.nms


def test_a_host_with_the_kernel_keeps_torchvisions_nms() -> None:
    pytest.importorskip("torchvision")
    before = sys.modules["torchvision"].ops.nms
    assert torch_nms.install("cpu") is False
    assert sys.modules["torchvision"].ops.nms is before
