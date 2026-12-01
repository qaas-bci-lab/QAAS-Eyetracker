"""Compare calibration points measured with the same initial screen mapping."""
from __future__ import annotations

import csv
import math
from pathlib import Path
import tempfile

from experiment_plot_style import cjk_plot_font

NOTE = ('前、后校准均使用本段开始时实际拟合的校准参数。'
        '前校准用于拟合，起始误差是拟合样本上的误差。'
        '每点距靶误差为有效帧二维距离的均值，九点汇总按点等权。'
        'X 向右、Y 向上，差值为末次减去起始。中心位移是 X、Y 差值组成的二维距离。')

TABLE_FIELDS = ('target_id', *(
    f'{phase}_{field}' for phase in ('pre', 'post')
    for field in ('target_x_px', 'target_y_px', 'frames', 'dx_cm', 'dy_cm', 'mean_radial_cm')
), 'same_target', 'delta_dx_cm', 'delta_dy_cm', 'delta_mean_radial_cm', 'shift_cm')


def _finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def _shift(row):
    dx, dy = row.get('delta_dx_cm'), row.get('delta_dy_cm')
    return math.hypot(dx, dy) if row.get('same_target') and _finite(dx) and _finite(dy) else None


def _stats(values):
    return dict(count=len(values), mean_cm=math.fsum(values) / len(values) if values else None,
                min_cm=min(values, default=None), max_cm=max(values, default=None))


def compare_calibration_points(pre, post, target_count):
    """Pair the same target ID and verify its displayed position before differencing."""
    phases = {name: {row['target_id']: row for row in phase.get('targets', [])}
              for name, phase in (('pre', pre), ('post', post))}
    targets = []
    for target_id in range(target_count):
        row = {'target_id': target_id}
        for name, points in phases.items():
            values = points.get(target_id, {})
            x, y = values.get('target_px') or (None, None)
            dx, dy = values.get('mean_offset_cm') or (None, None)
            row.update({f'{name}_target_x_px': x, f'{name}_target_y_px': y,
                        f'{name}_frames': values.get('valid_frames', 0),
                        f'{name}_dx_cm': dx, f'{name}_dy_cm': dy,
                        f'{name}_mean_radial_cm': values.get('mean_radial_cm')})
        before_position = (row['pre_target_x_px'], row['pre_target_y_px'])
        after_position = (row['post_target_x_px'], row['post_target_y_px'])
        row['same_target'] = (None not in (*before_position, *after_position) and
                              math.dist(before_position, after_position) <= 1.)
        for field in ('dx_cm', 'dy_cm', 'mean_radial_cm'):
            before, after = row[f'pre_{field}'], row[f'post_{field}']
            row[f'delta_{field}'] = (after - before if row['same_target'] and
                                    before is not None and after is not None else None)
        row['shift_cm'] = _shift(row)
        targets.append(row)

    paired = [row for row in targets if row['delta_mean_radial_cm'] is not None]
    if len(paired) == target_count and target_count:
        status = 'complete'
    else:
        status = 'partial' if any(row.get(f'{name}_mean_radial_cm') is not None
                                  for row in targets for name in phases) else 'unavailable'
    return dict(version=1, status=status, target_count=target_count, paired_targets=len(paired),
                note=NOTE, pre=pre, post=post, targets=targets,
                summary={name: _stats([row[f'{name}_mean_radial_cm'] for row in paired])
                         for name in ('pre', 'post', 'delta')})


def _plot_target_distances(ax, report, phases, label, font):
    for point in report['targets']:
        number = point['target_id'] + 1
        pre, post = point['pre_mean_radial_cm'], point['post_mean_radial_cm']
        if point['same_target'] and _finite(pre) and _finite(post):
            ax.plot((number - .13, number + .13), (pre, post), color='#a0aec0', linewidth=1)
        for value, (_, color, marker, _), offset in zip((pre, post), phases, (-.13, .13)):
            if _finite(value):
                ax.scatter(number + offset, value, c=color, marker=marker,
                           s=34, edgecolor='white', linewidth=.5, zorder=3)
    ax.set_title(label('逐点平均距靶误差', 'Mean radial error by target'), loc='left', fontproperties=font)
    ax.set_xlabel(label('靶点序号', 'Target number'), fontproperties=font)
    ax.set_ylabel(label('距靶误差（cm）', 'Distance to target (cm)'), fontproperties=font)
    ax.set(xlim=(.5, report['target_count'] + .5), xticks=range(1, report['target_count'] + 1))
    ax.set_ylim(bottom=0)
    ax.grid(axis='y', color='#dbe2ec')
    ax.set_axisbelow(True)
    ax.spines[['top', 'right']].set_visible(False)


def _plot_screen_map(ax, targets, config, phases, label, font):
    from matplotlib.patches import Rectangle

    geometry = [config.get(key) for key in ('screen_width_mm', 'screen_height_mm',
                                             'physical_width', 'physical_height')]
    if not all(_finite(value) and value > 0 for value in geometry):
        ax.set_axis_off()
        ax.text(.5, .5, label('缺少屏幕尺寸或分辨率，无法绘制位移图',
                               'Screen size or resolution is unavailable'),
                ha='center', va='center', transform=ax.transAxes, fontproperties=font)
        return
    width_mm, height_mm, width_px, height_px = geometry
    width, height = width_mm / 10, height_mm / 10
    ax.add_patch(Rectangle((-width / 2, -height / 2), width, height,
                           facecolor='#f2f6fb', edgecolor='#8799b2', linewidth=1, linestyle='--'))
    bounds = [(-width / 2, -height / 2), (width / 2, height / 2)]
    for point in targets:
        positions = {}
        for phase, color, marker, _ in phases:
            x = point[f'{phase}_target_x_px']
            y = point[f'{phase}_target_y_px']
            if not (_finite(x) and _finite(y)):
                continue
            target = (width * (x / width_px - .5), height * (.5 - y / height_px))
            bounds.append(target)
            if phase == 'pre' or not point['same_target']:
                ax.scatter(*target, c='#64778f', marker='+', s=41, linewidth=1, zorder=4)
                ax.annotate(str(point['target_id'] + 1), target, xytext=(5, 5),
                            textcoords='offset points', color='#526079', fontsize=8)
            dx, dy = point[f'{phase}_dx_cm'], point[f'{phase}_dy_cm']
            if _finite(dx) and _finite(dy):
                predicted = (target[0] + dx, target[1] + dy)
                positions[phase] = predicted
                bounds.append(predicted)
                ax.scatter(*predicted, c=color, marker=marker, s=31, edgecolor='white',
                           linewidth=.5, zorder=3)
        if point['same_target'] and 'pre' in positions and 'post' in positions:
            ax.annotate('', xy=positions['post'], xytext=positions['pre'], zorder=2,
                        arrowprops=dict(arrowstyle='->', mutation_scale=10, color='#526079',
                                        linewidth=1, shrinkA=2.5, shrinkB=2.5))

    limits = []
    for values in zip(*bounds):
        lo, hi = min(values), max(values)
        pad = max(.6, .05 * (hi - lo))
        limits.append((lo - pad, hi + pad))
    ax.set(xlim=limits[0], ylim=limits[1], aspect='equal')
    ax.set_title(label('预测中心从前到后的位移', 'Shift of mean predicted gaze'), fontproperties=font)
    ax.set_xlabel(label('屏幕 X（cm）', 'Screen X (cm)'), fontproperties=font)
    ax.set_ylabel(label('屏幕 Y（cm）', 'Screen Y (cm)'), fontproperties=font)


def _plot_calibration_drift(path, report, config):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D

    font = cjk_plot_font()

    def label(zh, en):
        return zh if font is not None else en

    fig = Figure(figsize=(11.5, 4.85), dpi=180)
    FigureCanvasAgg(fig)
    fig.suptitle(label('实验前后校准偏差', 'Start and end calibration error'),
                 y=.97, fontsize=16, fontproperties=font)
    if report['status'] == 'unavailable':
        reasons = {
            'interrupted': label('采集在校准完成前中断', 'Calibration capture was interrupted'),
            'not_recorded': label('未保存校准帧', 'Calibration frames were not recorded'),
            'invalid_material': label('校准帧无法读取或与本段不匹配', 'Calibration data are unreadable or mismatched'),
            'not_evaluated': label('尚无校准分析结果', 'Calibration was not evaluated'),
            'unsupported_model': label('模型不支持校准评估', 'The model does not support calibration evaluation'),
        }
        default_reason = label('有效预测帧不足', 'Insufficient valid predicted frames')
        for y, phase, name in ((.5, 'pre', label('实验前', 'Start')),
                               (.43, 'post', label('实验后', 'End'))):
            reason = reasons.get(report.get(phase, {}).get('status'), default_reason)
            fig.text(.5, y, f'{name}　{reason}', ha='center', color='#526079',
                     fontsize=12, fontproperties=font)
    else:
        phases = (('pre', '#24549a', 'o', label('实验前', 'Start')),
                  ('post', '#b85026', 's', label('实验后', 'End')))
        distance, screen = fig.subplots(1, 2, gridspec_kw={'width_ratios': (1.25, 1.)})
        _plot_target_distances(distance, report, phases, label, font)
        _plot_screen_map(screen, report['targets'], config, phases, label, font)
        legend = [Line2D([], [], color=color, marker=marker, linestyle='none', label=name)
                  for _, color, marker, name in phases]
        legend.append(Line2D([], [], color='#64778f', marker='+', linestyle='none',
                             label=label('实际靶点', 'Target')))
        fig.legend(handles=legend, loc='upper center', bbox_to_anchor=(.5, .895),
                   ncol=3, frameon=False, prop=font)
        paired = f"{report['paired_targets']}/{report['target_count']}"
        summary = label(f'配对靶点 {paired}', f'Matched targets {paired}')
        if report['paired_targets']:
            for metric, name in (('mean_cm', label('均值', 'Mean')),
                                 ('min_cm', label('最小值', 'Min')),
                                 ('max_cm', label('最大值', 'Max'))):
                before, after = (report['summary'][phase][metric] for phase in ('pre', 'post'))
                summary += f'    {name} {before:.2f} → {after:.2f} cm'
        fig.text(.5, .074, summary, ha='center', color='#526079', fontsize=9, fontproperties=font)
        fig.text(.5, .035, label(
            '前后使用同一组起始校准参数，起始误差基于拟合帧。箭头由实验前指向实验后，虚线框为屏幕范围。',
            'Both phases use the start calibration. Start errors use fitting frames. '
            'Arrows point to the end. The dashed box is the screen.'),
            ha='center', color='#526079', fontsize=9, fontproperties=font)
        fig.subplots_adjust(left=.087, right=.97, top=.765, bottom=.215, wspace=.27)

    fig.savefig(path, format='png')


def calibration_drift_report(metadata):
    """Return the archived comparison with normalized shifts for legacy records."""
    report = metadata.get('calibration_drift')
    if isinstance(report, dict) and report.get('version') == 1:
        rows = [row | {'shift_cm': _shift(row)} for row in report['targets']]
        return report | {'targets': rows}
    target_count = (metadata.get('calibration') or {}).get('target_count', 0)
    target_count = target_count if target_count in (5, 9) else 0
    return compare_calibration_points({'status': 'not_evaluated'}, {'status': 'not_evaluated'}, target_count)


def write_calibration_drift(folder, metadata):
    """Publish the figure and its UTF-8 tabular counterpart."""
    folder = Path(folder)
    path = folder / 'calibration_drift.png'
    table = folder / 'calibration_drift.tsv'
    report = calibration_drift_report(metadata)
    pending_plot = pending_table = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            pending_plot = Path(stream.name)
        _plot_calibration_drift(pending_plot, report, metadata.get('config') or {})
        with tempfile.NamedTemporaryFile('w', dir=folder, delete=False,
                                         encoding='utf-8-sig', newline='') as stream:
            pending_table = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=TABLE_FIELDS, delimiter='\t', extrasaction='ignore')
            writer.writeheader()
            writer.writerows(report['targets'])
        pending_plot.replace(path)
        pending_table.replace(table)
    finally:
        for pending in (pending_plot, pending_table):
            if pending is not None:
                pending.unlink(missing_ok=True)
    return {'calibration_drift_plot_path': str(path), 'calibration_drift_table_path': str(table)}
