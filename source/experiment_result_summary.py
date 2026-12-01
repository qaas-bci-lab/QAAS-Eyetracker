"""Readable facts from the same verified coordinate export used by experiment plots."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np


def _number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def _time(seconds):
    if seconds is None:
        return '—'
    minutes, remainder = divmod(max(0, round(seconds)), 60)
    return f'{minutes}:{remainder:02d}'


def summarize_experiment(folder, result=None, metadata=None):
    """Return numeric metrics, calibration facts and their explicit interpretation.

    Ratios are fractions in [0, 1], distance values are cm and time values are
    seconds. Missing measurements remain None. Nothing is written or inferred.
    """
    from experiment_calibration_drift import NOTE, calibration_drift_report
    from experiment_visuals import _samples
    from processor_service import completed_result
    from record_layout import _json, _local

    folder = Path(folder)
    result = completed_result(folder) if result is None else result
    if result is None:
        raise ValueError('未找到可核对的坐标结果')
    metadata = _json(_local(folder, 'session.json')) if metadata is None else metadata
    samples = _samples(folder, result)
    sample_count = len(samples)
    valid_count = int(np.isfinite(samples[:, 1:3]).all(axis=1).sum())
    distances = samples[np.isfinite(samples[:, 3]), 3]
    hz = _number(result.get('sample_hz'))
    start = _number(result.get('start_s'))
    end = _number(result.get('end_s'))
    if start is None:
        start = float(samples[0, 0])
    if end is None:
        end = float(samples[-1, 0]) + (1 / hz if hz else 0)
    duration = end - start if end >= start else None
    metrics = dict(duration_s=duration, start_s=start, end_s=end, sample_hz=hz,
                   sample_count=sample_count, valid_count=valid_count,
                   valid_ratio=valid_count / sample_count if sample_count else None,
                   distance_count=len(distances),
                   distance_median_cm=float(np.median(distances)) if len(distances) else None,
                   distance_p90_cm=float(np.quantile(distances, .9)) if len(distances) else None,
                   off_target_ratio=float(np.mean(distances > 3)) if len(distances) else None)
    drift = calibration_drift_report(metadata)
    summary = drift.get('summary') or {}
    calibration = dict(status=drift.get('status', 'unavailable'),
                       pre_mean_cm=_number((summary.get('pre') or {}).get('mean_cm')),
                       post_mean_cm=_number((summary.get('post') or {}).get('mean_cm')),
                       delta_cm=_number((summary.get('delta') or {}).get('mean_cm')),
                       matched_targets=int(drift.get('paired_targets') or 0),
                       target_count=int(drift.get('target_count') or 0))
    facts = [f"分析时段 {_time(start)}–{_time(end)}；{sample_count:,} 个导出样本中，"
             f"{valid_count:,} 个具有有效 X/Y 坐标（{metrics['valid_ratio']:.1%}）。"]
    if len(distances):
        facts.append(f"距参考中心的中位数为 {metrics['distance_median_cm']:.2f} cm，"
                     f"P90 为 {metrics['distance_p90_cm']:.2f} cm；"
                     f"超过 3 cm 的样本占 {metrics['off_target_ratio']:.1%}。")
    else:
        facts.append('当前导出结果没有有效的距参考中心距离，距靶指标暂不可用。')
    before, after, delta = (calibration[key] for key in ('pre_mean_cm', 'post_mean_cm', 'delta_cm'))
    if calibration['matched_targets'] and None not in (before, after, delta):
        facts.append(f"前后校准配对 {calibration['matched_targets']}/{calibration['target_count']} 点："
                     f"平均距靶 {before:.2f} → {after:.2f} cm，后减前 {delta:+.2f} cm。")
    else:
        facts.append('前后校准配对数据不足，暂不提供前后变化结论。')
    quality_note = ('有效坐标占比按当前导出行计算，不代表原始采集帧成功率；'
                    '导出中的插值样本也属于统计范围。')
    details = [quality_note,
               '距靶指标使用已导出的 distance_cm；它表示相对记录参考中心的距离，不是独立验证的模型精度。',
               '距靶中位数、P90 和超过 3 cm 的占比仅使用有限距离值；3 cm 是图表所用的描述阈值，不表示正常或异常。',
               'P90 表示约 90% 的有效距离值不大于该数值；X/Y 有效样本数与有效距离样本数分别统计。',
               drift.get('note') or NOTE]
    return dict(metrics=metrics, calibration=calibration, facts=facts,
                quality_note=quality_note, details=details)
