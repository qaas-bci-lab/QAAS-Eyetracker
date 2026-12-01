"""Persistent, content-identified models added in the processor settings."""

from dataclasses import dataclass
import hashlib
import json
import re
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from app_paths import data_path


_USER_ID = re.compile(r'user_[0-9a-f]{24}')
_FORMATS = {'affnet': 'torchscript', 'faze': 'state_dict', 'custom': 'torchscript'}
_OUTPUT_TYPES = {
    'screen_pixels': 2, 'screen_normalized': 2, 'camera_xy_cm': 2,
    'gaze_vector': 3, 'pitch_yaw_deg': 2, 'pitch_yaw_rad': 2,
}


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    name: str
    family: str
    version: str
    weight_format: str
    weight_path: Path
    preprocess_path: Path | None
    fingerprint: str
    weight_sha256: str
    preprocess_sha256: str | None
    contract: dict

    def identity(self):
        return {
            'model_id': self.model_id, 'model_name': self.name, 'model_type': self.family,
            'model_version': self.version, 'model_fingerprint': self.fingerprint,
            'model_sha256': self.weight_sha256, 'preprocess_sha256': self.preprocess_sha256,
            'weight_format': self.weight_format, 'contract': self.contract,
        }


def is_user_model_id(model_id):
    return isinstance(model_id, str) and _USER_ID.fullmatch(model_id) is not None


def model_store():
    return data_path('imported_models')


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _digest(data):
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _validate_contract(family, contract, has_preprocessor):
    if family != 'custom':
        return {}
    if not isinstance(contract, dict):
        raise ValueError('请填写自定义模型的输入和输出规格。')
    shapes = contract.get('input_shapes')
    if not isinstance(shapes, (list, tuple)) or not 1 <= len(shapes) <= 16:
        raise ValueError('输入规格须列出至少一个张量形状，最多 16 个。')
    normalized_shapes = []
    for shape in shapes:
        if (not isinstance(shape, (list, tuple)) or not 2 <= len(shape) <= 6
                or (shape[0] not in ('N', None) and (type(shape[0]) is not int or shape[0] != 1))
                or any(type(dimension) is not int or not 1 <= dimension <= 4096 for dimension in shape[1:])):
            raise ValueError('每个输入形状的首维须为 N 或 1，其余维度须为 1 到 4096 的整数。')
        elements = 1
        for dimension in shape[1:]:
            elements *= dimension
        if elements > 16_777_216:
            raise ValueError('单个输入张量过大。')
        normalized_shapes.append([1 if shape[0] == 1 else None, *shape[1:]])
    output_type = contract.get('output_type')
    layout = contract.get('input_layout', 'nchw')
    color = contract.get('input_color', 'rgb')
    value_range = contract.get('input_range', 'zero_one')
    output_key = contract.get('output_key', '')
    if not isinstance(output_type, str) or output_type not in _OUTPUT_TYPES:
        raise ValueError('请选择自定义模型的输出坐标类型。')
    if layout not in ('nchw', 'nhwc') or color not in ('rgb', 'bgr') or value_range not in (
            'zero_one', 'minus_one_one', 'zero_255'):
        raise ValueError('输入布局、通道顺序或像素范围无效。')
    if not isinstance(output_key, str) or len(output_key) > 100:
        raise ValueError('输出字段名称无效。')
    if not has_preprocessor:
        shape = normalized_shapes[0]
        if len(shapes) != 1 or len(shape) != 4 or shape[1 if layout == 'nchw' else 3] != 3:
            raise ValueError('默认预处理只支持一个三通道图像输入。多输入或特殊形状请提供预处理脚本。')
        if output_type in ('gaze_vector', 'pitch_yaw_deg', 'pitch_yaw_rad'):
            raise ValueError('方向输出需要预处理脚本提供每帧眼位 eye_origin_mm。')
    return {
        'input_shapes': normalized_shapes, 'input_layout': layout, 'input_color': color,
        'input_range': value_range, 'output_type': output_type, 'output_key': output_key.strip(),
    }


def output_size(output_type):
    return _OUTPUT_TYPES[output_type]


def _read_spec(directory, model_id):
    data = json.loads((directory / 'model.json').read_text(encoding='utf-8'))
    fingerprint = data.pop('fingerprint')
    if data['schema'] != 1 or _digest(data) != fingerprint or 'user_' + fingerprint[:24] != model_id:
        raise ValueError('导入模型的登记信息不一致。')
    script_hash = data['preprocess_sha256']
    family = data['family']
    return ModelSpec(
        model_id, data['name'], family, data['version'], _FORMATS[family], directory / 'weights',
        directory / 'preprocess.py' if script_hash else None, fingerprint, data['weight_sha256'],
        script_hash, _validate_contract(family, data['contract'], bool(script_hash)),
    )


def get_model(model_id):
    if not is_user_model_id(model_id):
        return None
    directory = model_store() / model_id
    try:
        spec = _read_spec(directory, model_id)
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        return None
    if not spec.weight_path.is_file() or spec.preprocess_path and not spec.preprocess_path.is_file():
        return None
    return spec


def installed_models():
    root = model_store()
    if not root.is_dir():
        return ()
    entries = [spec for path in root.iterdir() if (spec := get_model(path.name)) is not None]
    return tuple(sorted(entries, key=lambda spec: (spec.name.casefold(), spec.version, spec.model_id)))


def verify_model_files(spec):
    if (file_hash(spec.weight_path) != spec.weight_sha256 or
            spec.preprocess_path is not None and file_hash(spec.preprocess_path) != spec.preprocess_sha256):
        raise ValueError('导入模型或预处理脚本已变更。请重新添加为新版本。')


def import_model(name, family, weights, *, preprocess=None, version='1', contract=None):
    """Copy and validate a model before publishing it in the local registry."""
    name, version = str(name).strip(), str(version).strip()
    if not name or len(name) > 100 or not version or len(version) > 40:
        raise ValueError('请填写有效的模型名称和版本。')
    if family not in _FORMATS:
        raise ValueError('请选择模型结构。')
    weights = Path(weights)
    script = Path(preprocess) if preprocess else None
    if not weights.is_file() or not weights.stat().st_size:
        raise ValueError('请选择有效的模型文件。')
    if script is not None and (not script.is_file() or script.suffix.lower() != '.py'):
        raise ValueError('预处理文件须为可读取的 .py 脚本。')
    contract = _validate_contract(family, contract, script is not None)

    root = model_store()
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.import-', dir=root) as transaction:
        staged = Path(transaction) / 'model'
        staged.mkdir()
        weight_copy = staged / 'weights'
        shutil.copyfile(weights, weight_copy)
        script_copy = staged / 'preprocess.py'
        if script is not None:
            shutil.copyfile(script, script_copy)
        data = {
            'schema': 1, 'name': name, 'family': family, 'version': version, 'contract': contract,
            'weight_sha256': file_hash(weight_copy),
            'preprocess_sha256': file_hash(script_copy) if script is not None else None,
        }
        fingerprint = _digest(data)
        model_id = 'user_' + fingerprint[:24]
        existing = get_model(model_id)
        if existing is not None:
            verify_model_files(existing)
            return existing
        (staged / 'model.json').write_text(json.dumps(data | {'fingerprint': fingerprint},
                                                     ensure_ascii=False, indent=2), encoding='utf-8')
        from custom_model_tracker import validate_imported_model
        validate_imported_model(_read_spec(staged, model_id))
        installed = root / model_id
        try:
            staged.rename(installed)
        except OSError:
            existing = get_model(model_id)
            if existing is None:
                raise
            verify_model_files(existing)
            return existing
    return _read_spec(installed, model_id)
