"""Independent DINOv2 binocular regression; no FAZE predictor or latent input.

The input eye strip reuses the existing *image normalization* convention only.
The image-only branch predicts an outgoing ray in that normalized camera frame.
If measured geometry is present, camera_ray = R.T @ normalized_ray.  The old
FAZE model used an incoming (+z) ray; its extra minus sign does not apply here.

The optional 73-column cache is an interchange format, not a model feature set:
only columns 6:15 (origin / 550 mm and the first two rows of R) are ever read.
A new extraction pipeline can pass those nine measured values directly.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import torch
from torch import nn
from torch.nn import functional as F


ARCHITECTURE = 'independent-dinov2-binocular-v1'
DINO_MODEL = 'vit_base_patch14_dinov2'


def pure_geometry(geometry: torch.Tensor) -> torch.Tensor:
    """Keep the measured nine values, excluding all old model outputs."""
    if geometry.shape[-1] == 73:
        return geometry[..., 6:15]
    if geometry.shape[-1] == 9:
        return geometry
    raise ValueError('Geometry must contain 9 measured values or the legacy 73-column cache')


def measured_rotation(geometry: torch.Tensor) -> torch.Tensor:
    """Recover a proper R from its measured first two rows using Gram-Schmidt.

    Projection removes float-rounding drift; no gaze labels are used.  Missing
    or degenerate rotations are rejected rather than becoming a silent identity.
    """
    values = pure_geometry(geometry).float()
    rows = values[..., 3:9].reshape(*values.shape[:-1], 2, 3)
    first = F.normalize(rows[..., 0, :], dim=-1, eps=1e-8)
    second = rows[..., 1, :]-(rows[..., 1, :]*first).sum(-1, keepdim=True)*first
    second = F.normalize(second, dim=-1, eps=1e-8)
    third = torch.linalg.cross(first, second, dim=-1)
    return torch.stack((first, second, third), dim=-2)


class BinocularMixStyle(nn.Module):
    """Mix local appearance statistics, sharing the random style between eyes.

    This does not move pixels or target coordinates.  The donor is another
    binocular sample, and a single coefficient is used for both eyes.  Style
    changes are bounded to at most half the donor statistics.  It is disabled
    in evaluation and does not alter the pretrained DINO prefix.
    """
    def __init__(self, probability: float = .5, alpha: float = .1):
        super().__init__()
        self.probability = probability
        self.alpha = alpha

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if not self.training or len(x) < 4 or self.probability == 0:
            return x
        if torch.rand((), device=x.device) >= self.probability:
            return x
        if len(x) % 2:
            raise ValueError('The local branch must preserve adjacent binocular pairs')
        # Statistics stay float32 under mixed precision and do not backpropagate
        # through donor identity or the normalization statistics.
        xf = x.float()
        mean = xf.mean((-2, -1), keepdim=True).detach()
        std = (xf.var((-2, -1), unbiased=False, keepdim=True)+1e-5).sqrt().detach()
        pairs = len(x)//2
        donor = torch.randperm(pairs, device=x.device)
        donor = (donor[:, None]*2+torch.arange(2, device=x.device)).flatten()
        concentration = torch.full((pairs, 1, 1, 1), self.alpha, device=x.device)
        ratio = torch.distributions.Beta(concentration, concentration).sample()
        ratio = (.5+.5*ratio).repeat_interleave(2, dim=0)
        mixed = (xf-mean)/std*(ratio*std+(1.-ratio)*std[donor])
        return (mixed+ratio*mean+(1.-ratio)*mean[donor]).to(x.dtype)


class LocalDetailEncoder(nn.Module):
    """Three stride-two convolutions retain an 8 x 16 native eye grid."""
    def __init__(self, mixstyle_p: float):
        super().__init__()
        self.stem = nn.Sequential(nn.Conv2d(3, 48, 3, 2, 1, bias=False), nn.GroupNorm(8, 48), nn.GELU())
        self.middle = nn.Sequential(nn.Conv2d(48, 96, 3, 2, 1, bias=False), nn.GroupNorm(8, 96), nn.GELU())
        self.style = BinocularMixStyle(mixstyle_p)
        self.final = nn.Sequential(nn.Conv2d(96, 192, 3, 2, 1, bias=False), nn.GroupNorm(12, 192), nn.GELU(),
                                   nn.Conv2d(192, 192, 3, 1, 1, groups=192, bias=False), nn.GroupNorm(12, 192), nn.GELU())

    def forward(self, eyes: torch.Tensor) -> torch.Tensor:
        return self.final(self.style(self.middle(self.stem(eyes))))


class CrossEyeBlock(nn.Module):
    def __init__(self, width: int, heads: int):
        super().__init__()
        self.norm = nn.LayerNorm(width)
        self.attention = nn.MultiheadAttention(width, heads, batch_first=True)
        self.refine = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, width*3), nn.GELU(),
                                    nn.Linear(width*3, width))

    def forward(self, tokens: torch.Tensor) -> torch.Tensor:
        n, _, sites, width = tokens.shape
        query = tokens.reshape(n*2, sites, width)
        opposite = self.norm(tokens.flip(1).reshape(n*2, sites, width))
        exchanged, _ = self.attention(self.norm(query), opposite, opposite, need_weights=False)
        value = query+exchanged
        return (value+self.refine(value)).reshape(n, 2, sites, width)


class FoundationGazeNetwork(nn.Module):
    """DINOv2 ViT-B/14 + native-resolution detail CNN + binocular attention.

    Geometry-free direct prediction and the public nine-point embedding share
    visual evidence. Only the embedding can additionally read measured pose and
    eye origin. The model does not estimate a residual on another gaze model.

    dino_weights must be an official DINOv2 state or a timm-compatible state.
    Omitting it creates the architecture without fetching remote assets, which
    is useful when restoring this network's complete training checkpoint.
    """
    def __init__(self, dino_weights: str | Path | None = None, trainable_blocks: int = 4,
                 embedding_dim: int = 64, token_width: int = 192, heads: int = 6,
                 eye_size: Sequence[int] = (112, 224), mixstyle_p: float = .5):
        super().__init__()
        import timm

        eye_size = tuple(int(x) for x in eye_size)
        if (len(eye_size) != 2 or min(eye_size) < 28 or any(x % 14 for x in eye_size)
                or embedding_dim < 8 or token_width < 12 or heads < 1 or token_width % heads
                or not 0 <= mixstyle_p <= 1):
            raise ValueError('Invalid DINO image, embedding, attention, or augmentation dimensions')
        self.eye_size = eye_size
        self.grid = (eye_size[0]//14, eye_size[1]//14)
        self.embedding_dim = embedding_dim
        self.backbone = timm.create_model(DINO_MODEL, pretrained=False, num_classes=0,
                                          img_size=eye_size, dynamic_img_size=True)
        if dino_weights is not None:
            self.load_dino_weights(dino_weights)
        self.local = LocalDetailEncoder(mixstyle_p)
        self.dino_project = nn.Sequential(nn.LayerNorm(self.backbone.num_features),
                                          nn.Linear(self.backbone.num_features, token_width))
        self.local_project = nn.Linear(192, token_width)
        self.coordinates = nn.Linear(2, token_width, bias=False)
        yy, xx = torch.meshgrid(torch.linspace(-1, 1, self.grid[0]),
                                torch.linspace(-1, 1, self.grid[1]), indexing='ij')
        self.register_buffer('grid_coordinates', torch.stack((xx, yy), -1).reshape(1, 1, -1, 2))
        self.laterality = nn.Parameter(torch.empty(1, 2, 1, token_width))
        nn.init.normal_(self.laterality, std=.02)
        self.exchange = CrossEyeBlock(token_width, heads)
        self.pool = nn.Sequential(nn.LayerNorm(token_width), nn.Linear(token_width, 1))
        self.visual_fusion = nn.Sequential(nn.Linear(token_width*4, 256), nn.LayerNorm(256), nn.GELU(),
                                           nn.Linear(256, 192), nn.LayerNorm(192), nn.GELU())
        self.direction = nn.Sequential(nn.Linear(192, 96), nn.GELU(), nn.Linear(96, 2))
        nn.init.normal_(self.direction[-1].weight, std=.003)
        nn.init.zeros_(self.direction[-1].bias)
        self.geometry_encoder = nn.Sequential(nn.Linear(10, 48), nn.LayerNorm(48), nn.GELU(), nn.Linear(48, 32))
        self.adaptation = nn.Sequential(nn.Linear(224, 128), nn.LayerNorm(128), nn.GELU(),
                                        nn.Linear(128, embedding_dim), nn.LayerNorm(embedding_dim))
        self.register_buffer('rgb_mean', torch.tensor([.485, .456, .406]).reshape(1, 3, 1, 1))
        self.register_buffer('rgb_std', torch.tensor([.229, .224, .225]).reshape(1, 3, 1, 1))
        self.set_trainable_backbone(trainable_blocks)

    def load_dino_weights(self, path: str | Path) -> None:
        from timm.models.vision_transformer import checkpoint_filter_fn
        state = torch.load(Path(path), map_location='cpu', weights_only=True)
        for wrapper in ('state_dict', 'model', 'teacher'):
            if wrapper in state and isinstance(state[wrapper], dict):
                state = state[wrapper]
        state = {key.removeprefix('module.').removeprefix('backbone.'): value for key, value in state.items()}
        filtered = checkpoint_filter_fn(state, self.backbone)
        self.backbone.load_state_dict(filtered, strict=True)

    def set_trainable_backbone(self, last_blocks: int = 4) -> None:
        if not isinstance(last_blocks, int) or not 0 <= last_blocks <= len(self.backbone.blocks):
            raise ValueError('last_blocks must be an integer from 0 to the DINO transformer depth')
        self.trainable_blocks = last_blocks
        self.backbone.requires_grad_(False)
        if last_blocks:
            for block in self.backbone.blocks[-last_blocks:]:
                block.requires_grad_(True)
            self.backbone.norm.requires_grad_(True)
        self.train(self.training)

    def train(self, mode: bool = True):
        super().train(mode)
        if not hasattr(self, 'trainable_blocks'):
            return self
        self.backbone.eval()
        if self.trainable_blocks:
            for block in self.backbone.blocks[-self.trainable_blocks:]:
                block.train(mode)
            self.backbone.norm.train(mode)
        return self

    def forward(self, images: torch.Tensor, geometry: torch.Tensor | None = None,
                base_slope: torch.Tensor | None = None) -> dict[str, torch.Tensor]:
        if base_slope is not None:
            raise ValueError('This independent model does not accept an external gaze prediction')
        if images.ndim < 4 or tuple(images.shape[-3:]) != (3, 64, 256) or not images.is_floating_point():
            raise ValueError('Expected float RGB eye strips [..., 3, 64, 256] in [-1, 1]')
        prefix = images.shape[:-3]
        x = images.reshape(-1, 3, 64, 256)
        n = len(x)
        if not n:
            raise ValueError('Empty binocular batch')
        if geometry is None:
            pure = x.new_zeros((n, 9), dtype=torch.float32)
            present = x.new_zeros((n, 1), dtype=torch.float32)
            rotation = torch.eye(3, dtype=torch.float32, device=x.device).expand(n, -1, -1)
        else:
            if geometry.shape[:-1] != prefix:
                raise ValueError('Geometry and images have different leading dimensions')
            pure = pure_geometry(geometry).reshape(n, 9).to(device=x.device, dtype=torch.float32)
            # Checking the nine measured inputs also permits arbitrary ignored
            # legacy columns, including NaNs, without allowing those into a head.
            if not torch.isfinite(pure).all():
                raise ValueError('Non-finite measured origin or camera rotation')
            norms = pure[:, 3:9].reshape(n, 2, 3).norm(dim=-1)
            rotation = measured_rotation(pure)
            if (norms < .5).any() or (torch.linalg.det(rotation) < .99).any():
                raise ValueError('Missing or degenerate measured camera rotation')
            present = x.new_ones((n, 1), dtype=torch.float32)
        eyes = torch.stack(x.split(128, dim=-1), dim=1).reshape(n*2, 3, 64, 128)
        rgb = eyes*.5+.5
        normalized = (rgb-self.rgb_mean.to(rgb))/self.rgb_std.to(rgb)
        enlarged = F.interpolate(normalized, size=self.eye_size, mode='bilinear', align_corners=False,
                                  antialias=True)
        dense = self.backbone.forward_features(enlarged)
        dense = dense[:, self.backbone.num_prefix_tokens:]
        sites = self.grid[0]*self.grid[1]
        if dense.shape[1] != sites:
            raise ValueError('DINO prefix/token count does not match the configured eye grid')
        local = F.adaptive_avg_pool2d(self.local(normalized), self.grid).flatten(-2).transpose(-1, -2)
        tokens = (self.dino_project(dense)+self.local_project(local)).reshape(n, 2, sites, -1)
        tokens = tokens+self.coordinates(self.grid_coordinates.to(tokens))+self.laterality.to(tokens)
        tokens = self.exchange(tokens)
        pooled = (self.pool(tokens).softmax(-2)*tokens).sum(-2)
        left, right = pooled.unbind(1)
        visual = self.visual_fusion(torch.cat((left, right, (left-right).abs(), left*right), -1))
        normalized_slope = self.direction(visual).float()
        normalized_ray = F.normalize(torch.cat((normalized_slope, -torch.ones_like(normalized_slope[:, :1])), -1), dim=-1)
        # Force the physical coordinate transform to float32, also under AMP.
        with torch.autocast(device_type=x.device.type, enabled=False):
            camera_ray = (rotation.transpose(-1, -2)@normalized_ray[..., None]).squeeze(-1)
            camera_slope = camera_ray[:, :2]/(-camera_ray[:, 2:]).clamp_min(.05)
        measured = torch.cat((pure.clamp(-10, 10), present), -1)
        geom = self.geometry_encoder(measured.to(visual))
        embedding = self.adaptation(torch.cat((visual, geom), -1))
        return dict(normalized_ray=normalized_ray.reshape(*prefix, 3),
                    normalized_slope=normalized_slope.reshape(*prefix, 2),
                    camera_ray=camera_ray.reshape(*prefix, 3),
                    camera_slope=camera_slope.reshape(*prefix, 2),
                    camera_forward=(camera_ray[:, 2] < -.05).reshape(prefix),
                    correction=torch.zeros_like(camera_slope).reshape(*prefix, 2),
                    embedding=embedding.reshape(*prefix, self.embedding_dim))
