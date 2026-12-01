"""TorchScript import checks and optional preprocessing for the model adapters."""

from copy import deepcopy
import io

import cv2
import numpy as np
import torch

from affnet_tracker import (
    _ensure_default_threads, apply_screen_affine, fit_screen_affine, inference_device, to_screen,
)
from model_registry import output_size


AFFNET_INPUTS = ((None, 3, 112, 112), (None, 3, 112, 112), (None, 3, 224, 224), (None, 12))
FAZE_INPUTS = ((None, 3, 64, 256),)
_DIRECTION_OUTPUTS = ('gaze_vector', 'pitch_yaw_deg', 'pitch_yaw_rad')


def load_torchscript(path, device):
    # An in-memory source also supports Unicode paths on older Windows builds.
    try:
        return torch.jit.load(io.BytesIO(path.read_bytes()), map_location=device).eval()
    except (RuntimeError, ValueError, OSError) as error:
        raise ValueError(f'无法将 TorchScript 模型加载到 {device}：{error}') from error


def load_preprocessor(path):
    if path is None:
        return None
    # Execute the explicitly imported single-file hook without creating a .pyc file.
    scope = {'__name__': 'qaas_eyetracker_preprocessor', '__file__': str(path)}
    try:
        exec(compile(path.read_bytes(), str(path), 'exec'), scope)
    except (Exception, SystemExit) as error:
        raise ValueError(f'无法加载预处理脚本：{error}') from error
    method = scope.get('preprocess')
    if not callable(method):
        raise ValueError('预处理脚本须提供 preprocess(frame_bgr, config) 函数。')
    return method


def run_preprocessor(method, frame, config, input_shapes):
    try:
        result = method(frame.copy(), deepcopy(config))
    except (Exception, SystemExit) as error:
        raise ValueError(f'预处理脚本无法处理当前帧：{error}') from error
    if not isinstance(result, dict) or not isinstance(result.get('inputs'), (list, tuple)):
        raise ValueError('预处理须返回包含 inputs 张量列表的字典。')
    if len(result['inputs']) != len(input_shapes):
        raise ValueError('预处理返回的张量数量和输入规格不一致。')
    inputs = []
    for index, (item, shape) in enumerate(zip(result['inputs'], input_shapes, strict=True), 1):
        try:
            tensor = torch.as_tensor(item)
        except (TypeError, ValueError, RuntimeError) as error:
            raise ValueError(f'预处理输入 {index} 不是可用的张量。') from error
        if tensor.dtype != torch.float32 or tuple(tensor.shape) != tuple(shape[1:]):
            raise ValueError(f'预处理输入 {index} 须为不带批次维的 float32 张量 {shape[1:]}。')
        if not torch.isfinite(tensor).all():
            raise ValueError(f'预处理输入 {index} 含有无效数值。')
        inputs.append(tensor.detach().cpu())
    return inputs, result


def eye_origin(context, *, required=False):
    origin = context.get('eye_origin_mm')
    if origin is None and not required:
        return None
    try:
        origin = np.asarray(origin, dtype=float)
    except (TypeError, ValueError) as error:
        raise ValueError('预处理须提供有效的眼位 eye_origin_mm。') from error
    if origin.shape != (3,) or not np.isfinite(origin).all() or origin[2] <= 0:
        raise ValueError('预处理须提供有效的眼位 eye_origin_mm，单位毫米，Z 大于零。')
    return origin


def _predictions(output, count, size, key=''):
    if key:
        if not isinstance(output, dict) or key not in output:
            raise ValueError(f'模型输出字典中缺少字段 {key}。')
        output = output[key]
    if not isinstance(output, torch.Tensor) or tuple(output.shape) != (count, size):
        raise ValueError(f'模型输出须为形状 {count}×{size} 的张量。')
    return output.detach().cpu().float().numpy()


def _sample_outputs(model, shapes, count, size, key=''):
    inputs = [torch.zeros((count, *shape[1:]), dtype=torch.float32) for shape in shapes]
    with torch.inference_mode():
        values = _predictions(model(*inputs), count, size, key)
    if not np.isfinite(values).all():
        raise ValueError('模型对验证张量返回了无效数值。')


def validate_imported_model(spec):
    """Validate loadability and tensor interface before recording the import."""
    _ensure_default_threads()
    load_preprocessor(spec.preprocess_path)
    if spec.family == 'faze':
        from faze_tracker import load_faze_network
        load_faze_network(spec.weight_path, torch.device('cpu'))
        return
    net = load_torchscript(spec.weight_path, torch.device('cpu'))
    try:
        if spec.family == 'affnet':
            _sample_outputs(net, AFFNET_INPUTS, 1, 2)
        else:
            contract = spec.contract
            shapes = contract['input_shapes']
            key = contract['output_key']
            size = output_size(contract['output_type'])
            _sample_outputs(net, shapes, 1, size, key)
            if all(shape[0] is None for shape in shapes):
                _sample_outputs(net, shapes, 2, size, key)
    except RuntimeError as error:
        raise ValueError(f'模型与选定的输入输出规格不匹配：{error}') from error


def _default_input(frame, contract):
    shape = contract['input_shapes'][0]
    channel_first = contract['input_layout'] == 'nchw'
    height, width = shape[2:] if channel_first else shape[1:3]
    image = cv2.resize(frame, (width, height))
    if contract['input_color'] == 'rgb':
        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    values = image.astype(np.float32)
    if contract['input_range'] == 'zero_one':
        values /= 255
    elif contract['input_range'] == 'minus_one_one':
        values = values / 127.5 - 1
    if channel_first:
        values = values.transpose(2, 0, 1).copy()
    return [torch.from_numpy(values)], {}


def _screen_xy(prediction, output_type, origin, config):
    screen_size = np.array([config['physical_width'], config['physical_height']])
    if output_type == 'screen_pixels':
        return prediction
    if output_type == 'screen_normalized':
        return prediction * screen_size
    if output_type == 'camera_xy_cm':
        return to_screen(prediction, config)
    if output_type == 'gaze_vector':
        magnitude = np.linalg.norm(prediction.astype(float))
        if magnitude <= 1e-12:
            raise ValueError('模型输出的视线方向无效。')
        direction = prediction / magnitude
    else:
        pitch, yaw = np.deg2rad(prediction) if output_type == 'pitch_yaw_deg' else prediction
        direction = np.array([np.cos(pitch) * np.sin(yaw), np.sin(pitch), -np.cos(pitch) * np.cos(yaw)])
    if direction[2] >= -1e-8:
        raise ValueError('视线与前方屏幕没有交点。')
    x, y, _ = origin - origin[2] / direction[2] * direction
    return screen_size * np.array([
        (x + config.get('camera_x_mm', 0)) / config['screen_width_mm'] + .5,
        (y - config.get('camera_y_mm', 0)) / config['screen_height_mm'],
    ])


class CustomModelTracker:
    model_family = '自定义模型'
    calibration_method = 'personal_screen_affine'

    def __init__(self, spec, config):
        self.cfg = config
        self.affine = self.head = self.initial_head = None
        self.model_hash = spec.weight_sha256
        self.runtime_hash = spec.fingerprint
        self.contract = spec.contract
        self.preprocess = load_preprocessor(spec.preprocess_path)
        _ensure_default_threads()
        self.device = inference_device(config.get('inference_device', 'cpu'))
        self.net = load_torchscript(spec.weight_path, self.device)

    def _prepare(self, frame):
        if frame is None or frame.ndim != 3 or frame.shape[2] != 3 or not frame.size:
            raise ValueError('视频帧无效。')
        if self.preprocess is None:
            return _default_input(frame, self.contract)
        return run_preprocessor(self.preprocess, frame, self.cfg, self.contract['input_shapes'])

    def _finish(self, prediction, context):
        output_type = self.contract['output_type']
        origin = eye_origin(context, required=output_type in _DIRECTION_OUTPUTS)
        if not np.isfinite(prediction).all():
            raise ValueError('模型输出含有无效数值。')
        raw = np.asarray(_screen_xy(prediction, output_type, origin, self.cfg), dtype=float)
        x, y = apply_screen_affine(raw, self.cfg, self.affine)
        if not np.isfinite([x, y]).all():
            raise ValueError('预测位置无效。')
        return dict(x=float(x), y=float(y), raw=raw, origin=origin,
                    distance_mm=float(origin[2]) if origin is not None else float('nan'),
                    reprojection_px=float('nan'), model_family=self.model_family)

    def infer_batch(self, frames):
        results = [None] * len(frames)
        prepared = []
        for index, frame in enumerate(frames):
            try:
                inputs, context = self._prepare(frame)
                prepared.append((index, inputs, context))
            except (ValueError, cv2.error) as error:
                results[index] = ValueError(str(error))
        shapes = self.contract['input_shapes']
        batch_size = 16 if all(shape[0] is None for shape in shapes) else 1
        for start in range(0, len(prepared), batch_size):
            batch = prepared[start:start + batch_size]
            arrays = [torch.stack([inputs[part] for _, inputs, _ in batch]).to(self.device)
                      for part in range(len(shapes))]
            with torch.inference_mode():
                predictions = _predictions(self.net(*arrays), len(batch), output_size(self.contract['output_type']),
                                           self.contract['output_key'])
            for prediction, (index, _, context) in zip(predictions, batch, strict=True):
                try:
                    results[index] = self._finish(prediction, context)
                except ValueError as error:
                    results[index] = error
        return results

    def infer(self, frame):
        result = self.infer_batch([frame])[0]
        if isinstance(result, ValueError):
            raise result
        return result

    def calibrate(self, samples, use_maml=False, *, on_progress=None):
        return fit_screen_affine(self, samples, on_progress=on_progress)

    def close(self):
        self.net = None
