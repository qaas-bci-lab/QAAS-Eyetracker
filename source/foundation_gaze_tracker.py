"""Offline adapter for the independently trained FoundationGaze DINOv2 model.

The vendor network and nine-target kernel are the verified training sources.
Only eye-image normalization/physical pose extraction is shared with the older
binocular pipeline: no FAZE predictor, checkpoint, latent or output is used.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import pickle

import cv2
import numpy as np
import torch

from affnet_tracker import (
    _ensure_default_threads, apply_screen_affine, fit_screen_affine, inference_device,
)
from app_paths import RESOURCE_ROOT
from vendor.foundation_gaze.network import FoundationGazeNetwork
from vendor.foundation_gaze.calibration import personal_prediction


MODEL_ID = 'foundation_gaze_dinov2'
PROTOCOL = 'foundation-gaze-v1'
_MODEL_OPTIONS = {'trainable_blocks', 'embedding_dim', 'token_width', 'heads', 'eye_size', 'mixstyle_p'}
_RUNTIME_PROTOCOL = 'foundation-gaze-local-v1:rgb-y-equalized-64x256:outgoing-Rt:kernel9-affine5'


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def load_foundation_network(path, device, *, expected_sha256=None):
    """Restore the complete selected state, without fetching DINO initialization.

    A missing/incompatible state is an error.  Architecture initialization is
    always followed by strict loading of every parameter and persistent buffer.
    """
    from pathlib import Path

    path = Path(path)
    actual = _digest(path)
    if expected_sha256 is not None and actual != expected_sha256:
        raise ValueError('FoundationGaze 权重校验失败')
    try:
        saved = torch.load(path, map_location='cpu', weights_only=True)
        if (not isinstance(saved, Mapping) or saved.get('protocol') != PROTOCOL
                or not isinstance(saved.get('model'), Mapping)):
            raise ValueError('权重不是完整的 foundation-gaze-v1 检查点')
        options = dict(saved['config']['model'])
        # Complete checkpoints already contain the DINO backbone. Never follow
        # a training-machine initialization path or download another checkpoint.
        options.pop('dino_weights', None)
        if set(options) != _MODEL_OPTIONS:
            raise ValueError('FoundationGaze 网络配置缺失或包含未知参数')
        ridge = float(saved['selection']['ridge'])
        if not np.isfinite(ridge) or ridge <= 0:
            raise ValueError('FoundationGaze 个人校准正则化参数无效')
        net = FoundationGazeNetwork(**options)
        net.load_state_dict(saved['model'], strict=True)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, EOFError, pickle.UnpicklingError) as error:
        raise ValueError(f'FoundationGaze 无法加载指定权重：{error}') from error
    return net.to(device).eval(), ridge


def screen_point(origin, slope, cfg):
    """Exact server screen_uv convention, expressed in physical screen pixels.

    The network predicts an outgoing ray (sx,sy,-1). Camera +x points to the
    subject's right, hence screen x is negated. There is no FAZE sign flip.
    """
    origin, slope = np.asarray(origin, dtype=float), np.asarray(slope, dtype=float)
    if origin.shape != (3,) or slope.shape != (2,) or not np.isfinite(np.r_[origin, slope]).all() or origin[2] <= 0:
        raise ValueError('FoundationGaze 眼位或视线方向无效')
    camera = origin[:2] + origin[2] * slope
    zero = np.array([cfg.get('camera_x_mm', 0.), cfg.get('camera_y_mm', 0.)])
    size = np.array([cfg['screen_width_mm'], cfg['screen_height_mm']], dtype=float)
    pixels = np.array([cfg['physical_width'], cfg['physical_height']], dtype=float)
    if not np.isfinite(np.r_[zero, size, pixels]).all() or np.any(size <= 0) or np.any(pixels <= 0):
        raise ValueError('FoundationGaze 屏幕参数无效')
    return ((camera-zero) / size * [-1., 1.] + [.5, 0.]) * pixels


class FoundationGazeTracker:
    model_family = 'FoundationGaze'
    supports_embedding_kernel_calibration = True
    calibration_method = 'personal_kernel_ridge_9_or_screen_affine_5'

    def __init__(self, model_id, cfg):
        import mediapipe as mp

        if model_id != MODEL_ID:
            raise ValueError(f'FoundationGaze 不支持模型：{model_id}')
        manifest = json.loads((RESOURCE_ROOT / 'models/manifest.json').read_text(encoding='utf-8'))
        entry = next((entry for entry in manifest if entry['id'] == model_id), None)
        if entry is None:
            raise ValueError('FoundationGaze 不在已安装模型清单中')
        backbone = entry['files']['backbone']
        path = RESOURCE_ROOT / backbone['path']
        self.model_hash = _digest(path)
        if self.model_hash != backbone['sha256']:
            raise ValueError('FoundationGaze 权重校验失败')
        self.runtime_hash = hashlib.sha256(f'{self.model_hash}:{_RUNTIME_PROTOCOL}'.encode()).hexdigest()
        _ensure_default_threads()
        self.device = inference_device(cfg.get('inference_device', 'cpu'))
        self.model_id = model_id
        self.cfg = self.config = cfg
        self.head = self.initial_head = self.affine = None
        self.net, self.ridge = load_foundation_network(path, self.device, expected_sha256=self.model_hash)
        self.mp = mp
        # Same measured six-point face/eye template as the frozen extraction
        # pipeline; it does not depend on any other gaze model's outputs.
        self.points3 = np.array([[0, 0, 0], [0, 63.6, -12.5], [-43.3, -32.7, -26],
                                 [43.3, -32.7, -26], [-28.9, 28.9, -24.1], [28.9, 28.9, -24.1]])
        self.eye3 = np.array([0., -32.7, -26.])
        options = mp.tasks.vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(
                model_asset_buffer=(RESOURCE_ROOT / 'models/face_landmarker.task').read_bytes()),
            running_mode=mp.tasks.vision.RunningMode.IMAGE,
            num_faces=1, min_face_detection_confidence=.5, min_face_presence_confidence=.5,
        )
        self.landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(options)

    def _prepare(self, frame):
        if frame is None or not isinstance(frame, np.ndarray) or not frame.size or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError('视频帧无效')
        height, width = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb)
        faces = self.landmarker.detect(image).face_landmarks
        if not faces:
            raise ValueError('未检测到人脸')
        points = np.array([[faces[0][i].x*width, faces[0][i].y*height] for i in (1, 152, 33, 263, 61, 291)])
        cfg = self.cfg
        if cfg.get('camera_matrix') is not None:
            intrinsics = np.array(cfg['camera_matrix'], dtype=float)
            original_width, original_height = cfg.get('intrinsics_resolution', (width, height))
            if (intrinsics.shape != (3, 3) or not np.isfinite(intrinsics).all()
                    or not np.isfinite([original_width, original_height]).all()
                    or min(original_width, original_height) <= 0):
                raise ValueError('相机内参或标定分辨率无效')
            intrinsics[0] *= width / original_width
            intrinsics[1] *= height / original_height
            distortion = np.array(cfg.get('distortion', np.zeros(5)), dtype=float)
        else:
            focal = width / (2*np.tan(np.deg2rad(cfg.get('fov_degrees', 60))/2))
            intrinsics = np.array([[focal, 0, width/2], [0, focal, height/2], [0, 0, 1.]])
            distortion = np.zeros(5)
        if (intrinsics.shape != (3, 3) or not np.isfinite(intrinsics).all()
                or not np.isfinite(distortion).all() or intrinsics[0, 0] <= 0 or intrinsics[1, 1] <= 0):
            raise ValueError('相机内参无效')
        ok, rotation, translation = cv2.solvePnP(self.points3, points, intrinsics, distortion, flags=cv2.SOLVEPNP_EPNP)
        if not ok or translation[2, 0] <= 0:
            raise ValueError('人脸姿态估计失败')
        rotation, translation = cv2.solvePnPRefineLM(self.points3, points, intrinsics, distortion, rotation, translation)
        projected = cv2.projectPoints(self.points3, rotation, translation, intrinsics, distortion)[0].reshape(-1, 2)
        reprojection = float(np.sqrt(np.mean((projected-points)**2)))
        if not np.isfinite(reprojection) or reprojection > max(width, height)*.06:
            raise ValueError('人脸姿态重投影误差过大')
        face_rotation = cv2.Rodrigues(rotation)[0]
        origin = face_rotation @ self.eye3 + translation.ravel()
        if not np.isfinite(origin).all() or origin[2] <= 0:
            raise ValueError('眼位估计失败')
        if cfg.get('distance_mode') == 'fixed':
            distance = float(cfg.get('view_distance_cm', 55.))*10
            if not np.isfinite(distance) or distance <= 0:
                raise ValueError('固定观看距离无效')
            origin *= distance/origin[2]
        depth = np.linalg.norm(origin)
        forward = origin/depth
        down = np.cross(forward, face_rotation[:, 0])
        side_length = np.linalg.norm(down)
        if side_length < 1e-8:
            raise ValueError('归一化相机姿态无效')
        down /= side_length
        normalized_rotation = np.stack([np.cross(down, forward), down, forward])
        scale = np.diag([1., 1., 600./depth])
        normalized_intrinsics = np.array([[1300., 0, 128.], [0, 1300., 32.], [0, 0, 1.]])
        if np.any(distortion):
            rgb = cv2.undistort(rgb, intrinsics, distortion)
        homography = normalized_intrinsics @ scale @ normalized_rotation @ np.linalg.inv(intrinsics)
        patch = cv2.warpPerspective(rgb, homography, (256, 64))
        ycc = cv2.cvtColor(patch, cv2.COLOR_RGB2YCrCb)
        ycc[:, :, 0] = cv2.equalizeHist(ycc[:, :, 0])
        normalized = cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB)
        tensor = torch.from_numpy(normalized.transpose(2, 0, 1).copy()).float()/127.5-1.
        return tensor, origin, normalized_rotation, reprojection

    def _personal_slopes(self, slopes, embeddings):
        if self.head is None:
            return np.asarray(slopes)
        try:
            if not isinstance(self.head, Mapping) or set(self.head) != {'support_slope', 'support_embedding', 'support_ideal', 'ridge'}:
                raise ValueError('个人校准参数集合无效')
            head = {key: torch.as_tensor(self.head[key], dtype=torch.float32, device='cpu')
                    for key in ('support_slope', 'support_embedding', 'support_ideal', 'ridge')}
            if (head['support_slope'].shape != (9, 2) or head['support_ideal'].shape != (9, 2)
                    or head['support_embedding'].shape != (9, self.net.embedding_dim)
                    or head['ridge'].numel() != 1 or head['ridge'].item() <= 0
                    or any(not value.isfinite().all() for value in head.values())):
                raise ValueError('个人校准参数形状或数值无效')
            query = torch.as_tensor(np.asarray(slopes), dtype=torch.float32)
            features = torch.as_tensor(np.asarray(embeddings), dtype=torch.float32)
            with torch.inference_mode():
                result = personal_prediction(
                    torch.cat((head['support_slope'], query))[None],
                    torch.cat((head['support_embedding'], features))[None],
                    torch.cat((head['support_ideal'], torch.zeros_like(query)))[None],
                    ridge=float(head['ridge'].item()),
                )[0].numpy()
            return result
        except (KeyError, TypeError, RuntimeError) as error:
            raise ValueError(f'FoundationGaze 个人校准参数无效：{error}') from error

    def infer_batch(self, frames):
        results, prepared = [None]*len(frames), []
        for index, frame in enumerate(frames):
            try:
                prepared.append((index, self._prepare(frame)))
            except (ValueError, cv2.error) as error:
                results[index] = ValueError(str(error))
        if not prepared:
            return results
        images = torch.stack([value[0] for _, value in prepared]).to(self.device)
        geometry = np.stack([np.r_[value[1]/550., value[2][:2].ravel()] for _, value in prepared])
        with torch.inference_mode():
            prediction = self.net(images, torch.as_tensor(geometry, dtype=torch.float32, device=self.device))
        slopes = prediction['camera_slope'].float().cpu().numpy()
        embeddings = prediction['embedding'].float().cpu().numpy()
        forward = prediction['camera_forward'].cpu().numpy()
        if not np.isfinite(slopes).all() or not np.isfinite(embeddings).all():
            raise ValueError('FoundationGaze 网络输出无效')
        corrected = self._personal_slopes(slopes, embeddings)
        for (index, (_, origin, rotation, reprojection)), slope, feature, adjusted, is_forward in zip(
                prepared, slopes, embeddings, corrected, forward, strict=True):
            try:
                raw = screen_point(origin, slope, self.cfg)
                x, y = apply_screen_affine(screen_point(origin, adjusted, self.cfg), self.cfg, self.affine)
                if not np.isfinite([x, y]).all():
                    raise ValueError('FoundationGaze 预测位置无效')
                results[index] = dict(x=float(x), y=float(y), raw=raw, origin=origin,
                    distance_mm=float(origin[2]), reprojection_px=reprojection,
                    camera_slope=slope, embedding=feature, camera_forward=bool(is_forward))
            except ValueError as error:
                results[index] = error
        return results

    def infer(self, frame):
        result = self.infer_batch([frame])[0]
        if isinstance(result, ValueError):
            raise result
        return result

    def calibrate(self, samples, use_maml=False, *, on_progress=None):
        """Use server nine-target kernel; retain explicit five-target affine mode.

        No network weights are trained at deployment. The legacy head NPZ is
        simply a container for the kernel's nine measured support prototypes.
        """
        groups = {}
        for sample in samples:
            groups.setdefault(sample['target_id'], []).append(sample)
        if len(groups) == 5:
            previous_head, previous_affine = self.head, self.affine
            self.head = None
            try:
                result = fit_screen_affine(self, samples, on_progress=on_progress)
            except BaseException:
                self.head, self.affine = previous_head, previous_affine
                raise
            result['calibration_method'] = 'personal_screen_affine_5'
            result['note'] = 'Five-target application affine calibration; not the server nine-target kernel or MAML.'
            return result
        if len(groups) != 9 or any(len(group) < 5 for group in groups.values()):
            raise ValueError('FoundationGaze 九点个人校准每点至少需要5帧有效预测（也支持独立五点仿射模式）')
        if on_progress:
            on_progress(0, '拟合 FoundationGaze 九点个人校准')
        slopes, embeddings, ideals = [], [], []
        size = np.array([self.cfg['physical_width'], self.cfg['physical_height']], dtype=float)
        wh = np.array([self.cfg['screen_width_mm'], self.cfg['screen_height_mm']], dtype=float)
        zero = np.array([self.cfg.get('camera_x_mm', 0.), self.cfg.get('camera_y_mm', 0.)])
        for target_id in sorted(groups):
            group = groups[target_id]
            targets = np.asarray([sample['target'] for sample in group], dtype=float)
            if targets.shape != (len(group), 2) or not np.allclose(targets, targets[0], rtol=0, atol=1e-6):
                raise ValueError('同一校准点的目标坐标不一致')
            origins = np.asarray([sample['origin'] for sample in group], dtype=float)
            point = np.r_[zero+wh*(targets[0]/size-[.5, 0.])*[-1., 1.], 0.]
            direction = point-origins
            slopes.append(np.median([sample['camera_slope'] for sample in group], axis=0))
            embeddings.append(np.median([sample['embedding'] for sample in group], axis=0))
            ideals.append(np.median(direction[:, :2]/(-direction[:, 2:]).clip(30.), axis=0))
        head = dict(support_slope=torch.as_tensor(np.asarray(slopes), dtype=torch.float32),
                    support_embedding=torch.as_tensor(np.asarray(embeddings), dtype=torch.float32),
                    support_ideal=torch.as_tensor(np.asarray(ideals), dtype=torch.float32),
                    ridge=torch.tensor(self.ridge, dtype=torch.float32))
        if any(not value.isfinite().all() for value in head.values()):
            raise ValueError('FoundationGaze 校准样本包含无效数值')
        # Identity in normalized-screen-input -> screen-pixel-output form; the
        # real learned correction is persisted in head and applied before it.
        affine = np.array([[size[0], 0.], [0., size[1]], [0., 0.]])
        if on_progress:
            on_progress(100, 'FoundationGaze 九点校准完成')
        self.head, self.affine = head, affine
        return dict(target_count=9, valid_frames=len(samples), head_adapted=True,
                    affine=affine.tolist(), model_sha256=self.model_hash, runtime_sha256=self.runtime_hash,
                    model_family=self.model_family, calibration_method='personal_kernel_ridge_9', ridge=self.ridge,
                    note='Server nine-target median-prototype kernel correction; frozen network weights, not MAML. Fit is not independent accuracy.')

    def close(self):
        self.landmarker.close()
