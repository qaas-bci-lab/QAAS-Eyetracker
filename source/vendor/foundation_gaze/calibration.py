"""Nine-target kernel ridge adaptation shared by training and external scoring.

Only the first nine ideal slopes are read. Query labels cannot influence the
adaptation; callers may supply zero placeholders for them.
"""
import torch
from torch.nn import functional as F


def personal_prediction(slope, embedding, ideal, ridge=.15):
    if (slope.ndim != 3 or slope.shape[-1] != 2 or slope.shape[1] <= 9
            or embedding.shape[:2] != slope.shape[:2]
            or ideal.shape != slope.shape or ridge <= 0):
        raise ValueError('Expected aligned [batch, nine support + query, ...] arrays and positive ridge')
    with torch.autocast(device_type=slope.device.type, enabled=False):
        support = F.normalize(embedding[:, :9].float(), dim=-1)
        query = F.normalize(embedding[:, 9:].float(), dim=-1)
        center = support.mean(1, keepdim=True)
        support, query = support-center, query-center
        residual = ideal[:, :9].float()-slope[:, :9].float()
        offset = residual.mean(1, keepdim=True)
        residual = residual-offset
        gram = support@support.transpose(1, 2)
        regularizer = torch.eye(9, device=slope.device, dtype=torch.float32)*ridge
        fitted = torch.linalg.solve(gram+regularizer, residual)
        correction = query@support.transpose(1, 2)@fitted+offset
        return slope[:, 9:].float()+.32*torch.tanh(correction/.32)
