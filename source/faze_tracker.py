"""FAZE DTED gaze inference and personal screen calibration."""

from collections.abc import Mapping
import hashlib
import json
import pickle

import cv2
import numpy as np
import torch

from affnet_tracker import _ensure_default_threads, apply_screen_affine, fit_screen_affine, inference_device
from app_paths import RESOURCE_ROOT
from vendor.faze_models import DTED


def _screen_point(origin, rotation, gaze, config):
    direction = -rotation.T @ gaze
    if not np.isfinite(direction).all() or abs(direction[2]) < 1e-8:
        raise ValueError('FAZE 视线方向无效')
    distance = -origin[2] / direction[2]
    if distance <= 0:
        raise ValueError('FAZE 视线未与前方屏幕相交')
    x, y, _ = origin + distance * direction
    return (
        ((x + config['camera_x_mm']) / config['screen_width_mm'] + .5) * config['physical_width'],
        (y - config['camera_y_mm']) / config['screen_height_mm'] * config['physical_height'],
    )


def load_faze_network(path, device):
    net = DTED(growth_rate=32, z_dim_app=64, z_dim_gaze=2, z_dim_head=16, decoder_input_c=32,
               normalize_3d_codes=True, normalize_3d_codes_axis=1, backprop_gaze_to_encoder=True)
    try:
        state = torch.load(path, map_location='cpu', weights_only=True)
        if isinstance(state, Mapping):
            for key in ('state_dict', 'model_state_dict', 'model'):
                if isinstance(state.get(key), Mapping):
                    state = state[key]
                    break
        if not isinstance(state, Mapping) or any(not isinstance(key, str) for key in state):
            raise ValueError('文件中没有 FAZE DTED state_dict。')
        net.load_state_dict({key.removeprefix('module.'): value for key, value in state.items()}, strict=True)
    except (OSError, RuntimeError, ValueError, TypeError, EOFError, pickle.UnpicklingError) as error:
        raise ValueError(f'FAZE DTED 无法加载指定权重：{error}') from error
    return net.to(device).eval()


class FazeTracker:
    model_family = 'FAZE'
    calibration_method = 'personal_screen_affine'

    def __init__(self, model_id, config, *, imported=None):
        import mediapipe as mp

        self.preprocess = None
        if imported is None:
            manifest = json.loads((RESOURCE_ROOT / 'models/manifest.json').read_text(encoding='utf-8'))
            options = next(entry['files']['backbone'] for entry in manifest if entry['id'] == model_id)
            path = RESOURCE_ROOT / options['path']
            with path.open('rb') as stream:
                self.model_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
            if self.model_hash != options['sha256']:
                raise ValueError('FAZE 权重校验失败')
            self.runtime_hash = self.model_hash
        else:
            from custom_model_tracker import load_preprocessor
            path = imported.weight_path
            self.model_hash = imported.weight_sha256
            self.runtime_hash = imported.fingerprint
            self.preprocess = load_preprocessor(imported.preprocess_path)
        _ensure_default_threads()
        self.device = inference_device(config.get('inference_device', 'cpu'))
        self.cfg = self.config = config
        self.head = None
        self.initial_head = None
        self.affine = None
        self.mp = mp
        self.net = load_faze_network(path, self.device)
        self.points3 = np.array([[0, 0, 0], [0, 63.6, -12.5], [-43.3, -32.7, -26],
                                 [43.3, -32.7, -26], [-28.9, 28.9, -24.1], [28.9, 28.9, -24.1]])
        self.eye3 = np.array([0., -32.7, -26.])
        mp_options = mp.tasks.vision.FaceLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(
                model_asset_buffer=(RESOURCE_ROOT / 'models/face_landmarker.task').read_bytes()),
            running_mode=mp.tasks.vision.RunningMode.IMAGE,
            num_faces=1, min_face_detection_confidence=.5, min_face_presence_confidence=.5,
        )
        self.landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(mp_options)

    def _prepare(self, frame):
        if frame is None or not frame.size:
            raise ValueError('视频帧无效')
        config = self.cfg
        height, width = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb)
        faces = self.landmarker.detect(image).face_landmarks
        if not faces:
            raise ValueError('未检测到人脸')
        landmarks = faces[0]
        points = np.array([[landmarks[index].x * width, landmarks[index].y * height]
                           for index in (1, 152, 33, 263, 61, 291)])
        if config.get('camera_matrix'):
            intrinsics = np.array(config['camera_matrix'], dtype=float)
            original_width, original_height = config.get('intrinsics_resolution', (width, height))
            intrinsics[0] *= width / original_width
            intrinsics[1] *= height / original_height
            distortion = np.array(config.get('distortion', np.zeros(5)), dtype=float)
        else:
            focal = width / (2 * np.tan(np.deg2rad(config.get('fov_degrees', 60)) / 2))
            intrinsics = np.array([[focal, 0, width / 2], [0, focal, height / 2], [0, 0, 1.]])
            distortion = np.zeros(5)
        ok, rotation, translation = cv2.solvePnP(
            self.points3, points, intrinsics, distortion, flags=cv2.SOLVEPNP_EPNP)
        if not ok or translation[2, 0] <= 0:
            raise ValueError('人脸姿态估计失败')
        rotation, translation = cv2.solvePnPRefineLM(
            self.points3, points, intrinsics, distortion, rotation, translation)
        projected = cv2.projectPoints(self.points3, rotation, translation, intrinsics, distortion)[0].reshape(-1, 2)
        reprojection_px = float(np.sqrt(np.mean((projected - points) ** 2)))
        if not np.isfinite(reprojection_px) or reprojection_px > max(width, height) * .06:
            raise ValueError('人脸姿态重投影误差过大')
        face_rotation = cv2.Rodrigues(rotation)[0]
        origin = face_rotation @ self.eye3 + translation.ravel()
        if not np.isfinite(origin).all() or origin[2] <= 0:
            raise ValueError('眼位估计失败')
        if config.get('distance_mode') == 'fixed':
            origin *= float(config.get('view_distance_cm', 55.)) * 10 / origin[2]
        depth = np.linalg.norm(origin)
        forward = origin / depth
        down = np.cross(forward, face_rotation[:, 0])
        side_length = np.linalg.norm(down)
        if side_length < 1e-8:
            raise ValueError('归一化相机姿态无效')
        down /= side_length
        normalized_rotation = np.stack([np.cross(down, forward), down, forward])
        if self.preprocess is not None:
            from custom_model_tracker import FAZE_INPUTS, eye_origin, run_preprocessor
            inputs, context = run_preprocessor(self.preprocess, frame, self.cfg, FAZE_INPUTS)
            script_origin = eye_origin(context)
            if script_origin is not None:
                origin = script_origin
            if 'normalized_rotation' in context:
                try:
                    normalized_rotation = np.asarray(context['normalized_rotation'], dtype=float)
                except (TypeError, ValueError) as error:
                    raise ValueError('预处理脚本须提供有效的 normalized_rotation 旋转矩阵。') from error
                if (normalized_rotation.shape != (3, 3) or not np.isfinite(normalized_rotation).all()
                        or not np.allclose(normalized_rotation @ normalized_rotation.T, np.eye(3), atol=1e-3)
                        or not np.isclose(np.linalg.det(normalized_rotation), 1., atol=1e-3)):
                    raise ValueError('预处理脚本须提供有效的 normalized_rotation 旋转矩阵。')
            return inputs[0], origin, normalized_rotation, reprojection_px
        scale = np.diag([1, 1, 600 / depth])
        normalized_intrinsics = np.array([[1300, 0, 128], [0, 1300, 32], [0, 0, 1.]])
        if np.any(distortion):
            rgb = cv2.undistort(rgb, intrinsics, distortion)
        homography = normalized_intrinsics @ scale @ normalized_rotation @ np.linalg.inv(intrinsics)
        patch = cv2.warpPerspective(rgb, homography, (256, 64))
        ycc = cv2.cvtColor(patch, cv2.COLOR_RGB2YCrCb)
        ycc[:, :, 0] = cv2.equalizeHist(ycc[:, :, 0])
        normalized = cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB)
        tensor = torch.from_numpy(normalized.transpose(2, 0, 1).copy()).float() / 127.5 - 1
        return tensor, origin, normalized_rotation, reprojection_px

    def infer_batch(self, frames):
        results = [None] * len(frames)
        prepared = []
        for index, frame in enumerate(frames):
            try:
                prepared.append((index, self._prepare(frame)))
            except (ValueError, cv2.error) as error:
                results[index] = ValueError(str(error))
        if not prepared:
            return results
        inputs = torch.stack([item[0] for _, item in prepared]).to(self.device)
        identity = torch.eye(3, device=self.device).expand(len(prepared), -1, -1)
        with torch.inference_mode():
            output = self.net({'image_a': inputs, 'R_gaze_a': identity, 'R_head_a': identity})
            predictions = output['gaze_a_hat'].cpu().numpy()
        for (index, (_, origin, rotation, reprojection_px)), gaze in zip(prepared, predictions, strict=True):
            try:
                raw = np.array(_screen_point(origin, rotation, gaze, self.cfg), dtype=float)
                x, y = apply_screen_affine(raw, self.cfg, self.affine)
                if not np.isfinite([x, y]).all():
                    raise ValueError('FAZE 预测位置无效')
            except ValueError as error:
                results[index] = error
                continue
            results[index] = dict(x=float(x), y=float(y), raw=raw, distance_mm=float(origin[2]),
                                  origin=origin, reprojection_px=reprojection_px)
        return results

    def infer(self, frame):
        result = self.infer_batch([frame])[0]
        if isinstance(result, ValueError):
            raise result
        return result

    def calibrate(self, samples, use_maml=False, *, on_progress=None):
        return fit_screen_affine(self, samples, on_progress=on_progress)

    def close(self):
        self.landmarker.close()
