"""Named processing geometry, stored independently from acquisition metadata."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import uuid

from experiment_spectra import DEFAULT_STFT_WINDOW_S, MAX_STFT_WINDOW_S, MIN_STFT_WINDOW_S
from scheme_store import DEFAULT_GEOMETRY

DEFAULT_VIDEO_RESOLUTION = (3200, 2136)
# Processing defaults are deliberately independent from PC acquisition defaults.
# Physical dimensions are inferred from the advertised diagonal and aspect ratio.
PROCESSOR_DEVICE_REFERENCE = dict(
    device='Xiaomi Pad 8', camera='front', diagonal_in=11.2,
    resolution=[3200, 2136], physical_size_mm=[236.61, 157.94],
    physical_size_source='computed_from_diagonal_and_resolution',
    front_horizontal_fov_degrees=None, front_horizontal_fov_source='not_published',
    compatibility_fov_degrees=60.0, camera_gap_cm_estimate=1.0,
    sources=['https://www.mi.com/global/product/xiaomi-pad-8/specs/',
             'https://www.mi.com/global/support/faq/details/KA-667473/'],
)
PROCESSOR_DEFAULT_GEOMETRY = dict(
    copy.deepcopy(DEFAULT_GEOMETRY), screen_width_cm=23.661,
    screen_height_cm=15.794, screen_diagonal_in=11.2,
    screen_resolution_width=3200, screen_resolution_height=2136,
)


def default_profile():
    return dict(id='default', name='默认实验', geometry=copy.deepcopy(PROCESSOR_DEFAULT_GEOMETRY),
                use_recorded_geometry=True, sampling_hz=30, stft_window_s=DEFAULT_STFT_WINDOW_S,
                device_defaults_version=1, device_reference=copy.deepcopy(PROCESSOR_DEVICE_REFERENCE))


def validate_profile(profile):
    from scheme_store import _validate_geometry
    result = copy.deepcopy(profile)
    if not str(result.get('name', '')).strip():
        raise ValueError('请输入处理方案名称')
    result['name'] = str(result['name']).strip()
    result['id'] = str(result.get('id') or uuid.uuid4().hex)
    result['geometry'] = _validate_geometry(result.get('geometry', {}))
    hz = float(result.get('sampling_hz', 30))
    if not math.isfinite(hz) or not 1 <= hz <= 1000:
        raise ValueError('输出采样率应为 1 至 1000 Hz')
    result['sampling_hz'] = hz
    stft_window = float(result.get('stft_window_s', DEFAULT_STFT_WINDOW_S))
    if not math.isfinite(stft_window) or not MIN_STFT_WINDOW_S <= stft_window <= MAX_STFT_WINDOW_S:
        raise ValueError(f'STFT 窗长应为 {MIN_STFT_WINDOW_S:g} 至 {MAX_STFT_WINDOW_S:g} 秒')
    result['stft_window_s'] = stft_window
    result['use_recorded_geometry'] = bool(result.get('use_recorded_geometry', True))
    return result


def load_profiles(root):
    path = Path(root) / 'processing_profiles.json'
    try:
        saved = json.loads(path.read_text(encoding='utf-8-sig'))
        profiles = []
        for item in saved['profiles']:
            profile = validate_profile(item)
            # Migrate only the complete previous factory profile, never a named,
            # manually overridden, calibrated or otherwise customized profile.
            if (not item.get('device_defaults_version') and profile['id'] == 'default'
                    and profile['name'] == '默认实验' and profile['use_recorded_geometry']
                    and profile['sampling_hz'] == 30
                    and profile['stft_window_s'] == DEFAULT_STFT_WINDOW_S
                    and profile['geometry'] == DEFAULT_GEOMETRY):
                profile.update(default_profile())
            profiles.append(profile)
        if not profiles:
            raise ValueError('empty profiles')
        selected = saved.get('selected', profiles[0]['id'])
        return profiles, selected
    except (OSError, ValueError, TypeError, KeyError):
        return [default_profile()], 'default'


def save_profiles(root, profiles, selected):
    from record_layout import _atomic_json
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    profiles = [validate_profile(item) for item in profiles]
    _atomic_json(root / 'processing_profiles.json', dict(profiles=profiles, selected=selected))


def profile_config(profile):
    profile = validate_profile(profile)
    result = dict(sampling_hz=profile['sampling_hz'], sampling_schema_version=2)
    if profile['use_recorded_geometry']:
        return result
    geometry = profile['geometry']
    result.update(screen_width_mm=geometry['screen_width_cm'] * 10,
                  screen_height_mm=geometry['screen_height_cm'] * 10,
                  camera_top_center=geometry['camera_top_center'],
                  camera_x_mm=0 if geometry['camera_top_center'] else geometry['camera_x_cm'] * 10,
                  camera_y_mm=geometry['camera_gap_cm'] * 10,
                  fov_degrees=geometry['fov_degrees'],
                  distance_mode=geometry['distance_mode'],
                  view_distance_cm=geometry['view_distance_cm'])
    result.update(geometry.get('intrinsics') or {})
    if geometry.get('intrinsics'):
        result.setdefault('distortion', [0] * 5)
    for axis, output in (('width', 'physical_width'), ('height', 'physical_height')):
        key = 'screen_resolution_' + axis
        if key in geometry:
            result[output] = geometry[key]
    return result


def recorded_config(recorded, profile=None):
    """Merge explicit profile > valid recording > Pad 8 fallback, preserving K.

    Screen defaults never rewrite acquisition metadata. A profile's explicitly
    supplied intrinsics replace recording intrinsics; screen/FOV edits alone do
    not discard the camera calibration that belongs to the captured video.
    """
    profile = validate_profile(default_profile() if profile is None else profile)
    cfg = copy.deepcopy(recorded or {})
    defaults = profile_config(default_profile() | {'use_recorded_geometry': False})
    sources = {}
    positive = {'physical_width', 'physical_height', 'screen_width_mm',
                'screen_height_mm', 'view_distance_cm'}
    offsets = {'camera_x_mm', 'camera_y_mm'}
    for key, value in defaults.items():
        if key in ('sampling_hz', 'sampling_schema_version'):
            continue
        candidate = cfg.get(key)
        if key in positive or key in offsets or key == 'fov_degrees':
            try:
                number = float(candidate)
                valid = not isinstance(candidate, bool) and math.isfinite(number)
                if key in positive:
                    valid = valid and number > 0
                elif key == 'fov_degrees':
                    valid = valid and 0 < number < 180
            except (TypeError, ValueError, OverflowError):
                valid = False
        elif key == 'distance_mode':
            valid = candidate in ('fixed', 'estimated')
        elif key == 'camera_top_center':
            valid = isinstance(candidate, bool)
        else:
            valid = key in cfg
        sources[key] = 'recorded' if valid else 'device_default'
        if not valid:
            cfg[key] = value
    overrides = profile_config(profile)
    cfg.update(overrides)
    for key in overrides:
        if key not in ('sampling_hz', 'sampling_schema_version'):
            sources[key] = 'profile_override'
    cfg['processing_geometry_sources'] = sources
    cfg['processing_device_reference'] = copy.deepcopy(PROCESSOR_DEVICE_REFERENCE)
    cfg['processing_camera_intrinsics_source'] = (
        'profile' if (not profile['use_recorded_geometry'] and profile['geometry'].get('intrinsics'))
        else 'recorded' if cfg.get('camera_matrix') else 'uncalibrated_fov_estimate')
    return cfg


def camera_geometry_status(profile):
    """Describe calibration availability without claiming a measured front FOV."""
    if profile.get('use_recorded_geometry', True):
        return '优先使用记录内参；无内参时使用水平视场角估值。'
    if profile.get('geometry', {}).get('intrinsics'):
        return '使用方案内参。'
    return '相机未标定：使用可编辑的水平视场角估值。'


def calibration_geometry_changed(recorded, configured):
    """Compare effective inference geometry, ignoring equivalent fallback fields."""
    def same(left, right):
        try:
            return (not isinstance(left, bool) and not isinstance(right, bool)
                    and math.isfinite(float(left)) and float(left) == float(right))
        except (TypeError, ValueError, OverflowError):
            return left == right

    for key in ('physical_width', 'physical_height', 'screen_width_mm', 'screen_height_mm'):
        if not same(recorded.get(key), configured.get(key)):
            return True
    for key in ('camera_x_mm', 'camera_y_mm'):
        if not same(recorded.get(key, 0), configured.get(key, 0)):
            return True
    if recorded.get('camera_matrix') != configured.get('camera_matrix'):
        return True
    if configured.get('camera_matrix'):
        if (recorded.get('intrinsics_resolution') != configured.get('intrinsics_resolution')
                or recorded.get('distortion', [0] * 5) != configured.get('distortion', [0] * 5)):
            return True
    elif not same(recorded.get('fov_degrees', 60), configured.get('fov_degrees', 60)):
        return True
    old_mode = 'fixed' if recorded.get('distance_mode') == 'fixed' else 'estimated'
    new_mode = 'fixed' if configured.get('distance_mode') == 'fixed' else 'estimated'
    if old_mode != new_mode:
        return True
    return (new_mode == 'fixed' and not same(recorded.get('view_distance_cm', 55),
                                           configured.get('view_distance_cm', 55)))
