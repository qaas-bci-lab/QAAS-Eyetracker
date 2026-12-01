"""Processing backbones and historical model-result compatibility.

The processor's inference catalog is independent of the acquisition model.
Removing a backbone from this catalog must not hide its saved coordinates.
"""

from model_registry import get_model, is_user_model_id


DEFAULT_PROCESSING_MODEL_ID = 'gc_full'
_MODEL_CHOICES = (
    ('gc_full', 'FAZE GazeCapture 单库重训'),
    ('foundation_gaze_dinov2', 'FoundationGaze DINOv2'),
    ('affnet_mixed', 'AFF-Net 均衡混合'),
)
SUPPORTED_MODELS = tuple(model_id for model_id, _ in _MODEL_CHOICES)
# These IDs remain readable in existing result folders. They are not available
# for new inference, including when a legacy weight is still installed.
_HISTORICAL_MODEL_IDS = frozenset((
    'affnet_official', 'faze_official', 'affnet_gc_tg_natural',
))
_FAMILY_LABELS = {'affnet': 'AFF-Net', 'faze': 'FAZE', 'custom': '自定义模型'}


def model_choices():
    return _MODEL_CHOICES


def test_models():
    return model_choices()


def experiment_models():
    return model_choices()


def is_model_result_id(model_id):
    return model_id in SUPPORTED_MODELS or model_id in _HISTORICAL_MODEL_IDS or is_user_model_id(model_id)


def is_supported_model(model_id):
    return model_id in SUPPORTED_MODELS


def model_family(model_id):
    if model_id == 'foundation_gaze_dinov2':
        return 'FoundationGaze'
    if is_user_model_id(model_id):
        spec = get_model(model_id)
        return _FAMILY_LABELS[spec.family] if spec is not None else _FAMILY_LABELS['custom']
    return 'AFF-Net' if str(model_id).startswith('affnet_') else 'FAZE'


def model_identity(model_id):
    # Retain imported identities for historical viewers; their presence does
    # not enable inference or add more processing choices.
    spec = get_model(model_id)
    return spec.identity() | {'model_family': _FAMILY_LABELS[spec.family]} if spec is not None else None


def get_tracker(model_id, cfg):
    if not is_supported_model(model_id):
        raise ValueError(f'本版本不提供模型 {model_id} 的重新推理，请选择当前处理模型。已有坐标可继续查看或生成图和回放。')
    return _tracker(model_id, cfg)


def get_test_tracker(model_id, cfg):
    return get_tracker(model_id, cfg)


def _tracker(model_id, cfg):
    if model_id == 'affnet_mixed':
        from affnet_tracker import AffnetTracker
        return AffnetTracker(model_id, cfg)
    if model_id == 'foundation_gaze_dinov2':
        from foundation_gaze_tracker import FoundationGazeTracker
        return FoundationGazeTracker(model_id, cfg)
    if model_id == 'gc_full':
        from faze_tracker import FazeTracker
        return FazeTracker(model_id, cfg)
    raise ValueError('请选择当前处理模型')
