"""Image embedding backends.

Each backend turns a PIL image (already cropped to the animal) into an
L2-normalised float32 vector. The backend is chosen with the EMBEDDER
environment variable so the model can be swapped without code changes.

Backends
--------
megadescriptor   BVRA/MegaDescriptor-L-384 (Swin-L, trained for animal re-ID)
megadescriptor-b BVRA/MegaDescriptor-B-224 (Swin-B, lighter and faster)
dinov3          facebook/dinov3-vitb16 (or DINOV3_MODEL) general self-supervised ViT, gated
dinov2          facebook/dinov2-base general self-supervised ViT, open
clip            OpenCLIP ViT-B-16 (LAION-400M) - older generic baseline
"""
from __future__ import annotations

import os
from functools import lru_cache

import numpy as np
import torch
from PIL import Image, ImageOps

torch.set_num_threads(max(1, int(os.environ.get("TORCH_THREADS", os.cpu_count() or 2))))


def pick_device() -> str:
    """DEVICE=cpu|cuda|mps, or auto: GPU if present (Apple Silicon = mps), else CPU (a VPS)."""
    want = os.environ.get("DEVICE", "auto")
    if want != "auto":
        return want
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


DEVICE = pick_device()


class Embedder:
    name = "base"
    dim = 0

    def _forward(self, batch: torch.Tensor) -> torch.Tensor:  # pragma: no cover
        raise NotImplementedError

    def __init__(self):
        self.transform = None

    @torch.inference_mode()
    def embed(self, images: list[Image.Image], flip_tta: bool = True) -> np.ndarray:
        """Return (N, dim) normalised embeddings. Horizontal-flip averaging
        makes the vector less sensitive to which side the animal faces."""
        out = []
        for i in range(0, len(images), 16):
            chunk = [im.convert("RGB") for im in images[i : i + 16]]
            x = torch.stack([self.transform(im) for im in chunk]).to(DEVICE)
            f = self._forward(x)
            if flip_tta:
                f = f + self._forward(torch.flip(x, dims=[3]))
            f = torch.nn.functional.normalize(f.float(), dim=-1)
            out.append(f.cpu().numpy())
        return np.concatenate(out).astype(np.float32)


class ClipEmbedder(Embedder):
    name = "clip"

    def __init__(self):
        import open_clip

        arch = os.environ.get("CLIP_ARCH", "ViT-B-16")
        pretrained = os.environ.get("CLIP_PRETRAINED", "laion400m_e32")
        self.model, _, self.transform = open_clip.create_model_and_transforms(arch, pretrained=pretrained)
        self.model.eval().to(DEVICE)
        self.name = f"clip-{arch}"

    def _forward(self, x):
        return self.model.encode_image(x)


class TimmEmbedder(Embedder):
    """Generic timm/HF-hub backbone, used for MegaDescriptor."""

    def __init__(self, hub_id: str, name: str):
        import timm

        self.model = timm.create_model(f"hf-hub:{hub_id}", num_classes=0, pretrained=True)
        self.model.eval().to(DEVICE)
        cfg = timm.data.resolve_data_config({}, model=self.model)
        self.transform = timm.data.create_transform(**cfg)
        self.name = name

    def _forward(self, x):
        return self.model(x)


class DinoEmbedder(Embedder):
    """DINOv2 (open) or DINOv3 (needs accepting Meta's licence on Hugging Face + HF_TOKEN)."""

    def __init__(self, hub_id: str, name: str):
        from transformers import AutoImageProcessor, AutoModel

        self.processor = AutoImageProcessor.from_pretrained(hub_id)
        self.model = AutoModel.from_pretrained(hub_id).eval().to(DEVICE)
        self.name = name
        self.transform = lambda im: self.processor(images=im, return_tensors="pt")["pixel_values"][0]

    def _forward(self, x):
        out = self.model(pixel_values=x)
        # CLS token + mean of patch tokens: both global appearance and texture
        h = out.last_hidden_state
        return torch.cat([h[:, 0], h[:, 1:].mean(1)], dim=-1)


@lru_cache(maxsize=4)
def get_embedder(kind: str | None = None) -> Embedder:
    kind = (kind or os.environ.get("EMBEDDER") or "dinov3").lower()  # same default as config.EMBEDDER
    if kind == "clip":
        return ClipEmbedder()
    if kind == "megadescriptor":
        return TimmEmbedder(os.environ.get("MEGADESCRIPTOR_MODEL", "BVRA/MegaDescriptor-L-384"), "megadescriptor")
    if kind == "dinov3":
        return DinoEmbedder(os.environ.get("DINOV3_MODEL", "facebook/dinov3-vitb16-pretrain-lvd1689m"), "dinov3")
    if kind == "dinov2":
        return DinoEmbedder(os.environ.get("DINOV2_MODEL", "facebook/dinov2-base"), "dinov2")
    if kind == "megadescriptor-b":
        return TimmEmbedder("BVRA/MegaDescriptor-B-224", "megadescriptor-b")
    raise ValueError(f"Unknown EMBEDDER={kind}")


def load_image(path: str) -> Image.Image:
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)  # respect phone rotation before EXIF is dropped
    return im.convert("RGB")
