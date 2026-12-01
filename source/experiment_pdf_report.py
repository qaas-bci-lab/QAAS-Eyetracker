"""Export selected experiment results as one PDF per participant and model."""
from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPageSize, QPainter, QPdfWriter

from experiment_additional import ensure_experiment_analysis, write_experiment_comparison
from experiment_calibration_drift import calibration_drift_report
from experiment_result_summary import summarize_experiment
from processor_service import completed_result, processed_folder
from record_layout import _json, _local, experiment_segment, participant_identity


_INK = '#152345'
_MUTED = '#516484'
_BLUE = '#235eea'
_BAND = '#eef3ff'


def _number(value):
    return f'{value:.2f}' if type(value) in (int, float) and math.isfinite(value) else '—'


def _elapsed(seconds):
    total_ms = round(float(seconds) * 1000)
    minutes, remainder = divmod(total_ms, 60000)
    return f'{minutes:02d}:{remainder / 1000:06.3f}'.rstrip('0').rstrip('.')


def _collect(folders, *, by_model=False, model_id=None):
    groups, seen = defaultdict(list), set()
    for source in folders:
        folder = processed_folder(source)
        if folder in seen:
            continue
        seen.add(folder)
        result = completed_result(folder)
        if not result:
            raise ValueError(f'{Path(source).name} 没有可导出的实验数据')
        metadata = _json(_local(folder, 'session.json'))
        result_model = result.get('model_id')
        metadata_model = metadata.get('model_id')
        if result_model and metadata_model and result_model != metadata_model:
            raise ValueError(f'{folder.name} 的结果模型与人员信息中的处理模型不一致，不能导出')
        actual_model = result_model or metadata_model
        if model_id is not None and actual_model != model_id:
            raise ValueError(f'{folder.name} 的结果使用模型 {actual_model or "未记录"}，'
                             f'与所选模型 {model_id} 不符，请选择该模型已完成的结果')
        person = metadata.get('participant') or {}
        identifier = str(person.get('participant_id') or '').strip()
        key = participant_identity(person) or ('record', str(folder))
        if by_model:
            key += (actual_model,)
        groups[key].append(dict(folder=folder, result=result, metadata=metadata,
                                participant_id=identifier, name=str(person.get('name') or '').strip()))
    if not groups:
        raise ValueError('请选择已处理的实验记录')
    for records in groups.values():
        records.sort(key=lambda record: (str(record['metadata'].get('created_local') or ''),
                                         experiment_segment(record['metadata']).get('segment_index', 0),
                                         str(record['folder'])))
    return groups.values()


def _prepare(record, stft_window_s, on_progress):
    folder, result = record['folder'], record['result']
    record['paths'] = ensure_experiment_analysis(folder, result, stft_window_s=stft_window_s, on_progress=on_progress)
    # Analysis may recover archived calibration; use the same refreshed metadata
    # for summary metrics and the detailed calibration appendix.
    record['metadata'] = _json(_local(folder, 'session.json'))
    record['summary'] = summarize_experiment(folder, result, record['metadata'])


def _record_label(record, index):
    segment = experiment_segment(record['metadata'])
    if segment:
        return f"记录 {index:02d}　|　第 {segment['segment_index']} / {segment['segment_count']} 段"
    return f'记录 {index:02d}'


def _record_date(record):
    value = str(record['metadata'].get('created_local') or '')
    return value.replace('T', ' ', 1)[:19] or '时间未记录'


def _record_interval(record):
    result = record['result']
    return f"{_elapsed(result.get('start_s', 0))} - {_elapsed(result.get('end_s', result.get('duration_s', 0)))}"


def _record_model(record):
    return record['result'].get('model_id') or record['metadata'].get('model_id') or ''


def _record_model_name(record):
    from model_runtime import experiment_models

    model_id = _record_model(record)
    return (dict(experiment_models()).get(model_id) or record['result'].get('model_name')
            or record['metadata'].get('model_name') or model_id)


def _percent(value):
    return f'{value:.1%}' if value is not None and math.isfinite(value) else '—'


def _signed(value):
    return f'{value:+.2f}' if value is not None and math.isfinite(value) else '—'


def _detail(record, index):
    return f'{_record_label(record, index)}  /  {_record_date(record)}  /  {_record_interval(record)}'


def _pairs(records):
    groups = defaultdict(list)
    for record in records:
        segment = experiment_segment(record['metadata'])
        if segment.get('segment_count') == 2 and record['participant_id']:
            groups[segment['experiment_session_id'], _record_model(record)].append((segment['segment_index'], record))
    return [(items[0][1], items[1][1]) for group in groups.values()
            if sorted(index for index, _ in group) == [1, 2]
            for items in [sorted(group, key=lambda item: item[0])]]


class _Report:
    def __init__(self, path, title):
        self.writer = QPdfWriter(str(path))
        self.writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        self.writer.setResolution(96)
        self.writer.setTitle(title)
        self.writer.setCreator('QAAS-Eyetracker')
        self.painter = QPainter()
        if not self.painter.begin(self.writer):
            raise OSError('无法创建 PDF 报告')
        self.painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.width, self.height = self.writer.width(), self.writer.height()
        self.left, self.span = 19, self.width - 38
        self.number = 0
        self.title = title
        self.model = ''

    def close(self):
        self.painter.end()

    def text(self, text, x, y, width, height, *, size=13, color=_INK, bold=False,
             align=Qt.AlignmentFlag.AlignLeft, wrap=False):
        font = QFont('Microsoft YaHei UI')
        font.setPixelSize(size)
        font.setBold(bold)
        self.painter.setFont(font)
        self.painter.setPen(QColor(color))
        value = str(text)
        flags = int(align | (Qt.AlignmentFlag.AlignTop if wrap else Qt.AlignmentFlag.AlignVCenter))
        if wrap:
            flags |= int(Qt.TextFlag.TextWordWrap)
        else:
            value = QFontMetrics(font).elidedText(value, Qt.TextElideMode.ElideRight, max(0, int(width)))
        self.painter.drawText(QRectF(x, y, width, height), flags, value)

    def box(self, x, y, width, height, *, fill=_BAND, border=None, radius=9):
        self.painter.setPen(QColor(border) if border else Qt.PenStyle.NoPen)
        self.painter.setBrush(QColor(fill))
        self.painter.drawRoundedRect(QRectF(x, y, width, height), radius, radius)
        self.painter.setBrush(Qt.BrushStyle.NoBrush)

    def line(self, y):
        self.painter.setPen(QColor('#d6e1f3'))
        self.painter.drawLine(self.left, int(y), self.left + self.span, int(y))

    def page(self, heading, detail):
        if self.number and not self.writer.newPage():
            raise OSError('无法创建 PDF 新页')
        self.number += 1
        self.box(self.left, 8, 4, 19, fill=_BLUE, radius=2)
        self.text('QAAS / EYETRACKER', self.left + 13, 7, 260, 22, color=_BLUE, size=12, bold=True)
        self.text('实验分析报告', self.left + self.span - 160, 7, 160, 22, color=_MUTED, size=12,
                  align=Qt.AlignmentFlag.AlignRight)
        self.text(heading, self.left, 38, self.span, 39, size=27, bold=True)
        self.text(detail, self.left, 84, self.span, 24, color=_MUTED, size=12)
        self.line(121)

    def section(self, title, y, detail=''):
        self.text(title, self.left, y, self.span * .61, 26, size=16, bold=True)
        if detail:
            self.text(detail, self.left + self.span * .61, y, self.span * .39, 26, size=11, color=_MUTED,
                      align=Qt.AlignmentFlag.AlignRight)

    def note(self, text, y, height=40):
        self.text(text, self.left + 1, y, self.span - 2, height, size=11, color=_MUTED, wrap=True)

    def cards(self, y, values, *, height=78):
        gap = 10
        width = (self.span - gap * (len(values) - 1)) / len(values)
        for index, (caption, value, detail) in enumerate(values):
            x = self.left + index * (width + gap)
            self.text(caption, x + 8, y + 2, width - 16, 20, size=11, color=_MUTED)
            self.text(value, x + 8, y + 22, width - 16, 26, size=19, bold=True)
            if detail:
                self.text(detail, x + 8, y + 49, width - 16, 17, size=10, color=_MUTED)
        self.line(y + 72)

    def table(self, y, headers, rows, row_height=34, weights=None, *, size=11):
        weights = weights or [1] * len(headers)
        widths = [self.span * weight / sum(weights) for weight in weights]
        for index, row in enumerate((headers, *rows)):
            fill = _BAND if index == 0 else ('#f6f8fc' if index % 2 == 0 else '#ffffff')
            self.painter.fillRect(QRectF(self.left, y, self.span, row_height), QColor(fill))
            x = self.left
            for col, cell in enumerate(row):
                self.text(cell, x + 4, y, widths[col] - 8, row_height, size=size,
                          bold=index == 0, align=Qt.AlignmentFlag.AlignHCenter)
                x += widths[col]
            y += row_height
        return y

    def figure(self, path, y, height):
        path = Path(path)
        image = QImage(str(path))
        if image.isNull():
            raise ValueError(f'图表无法读取：{path.name}')
        scale = min(self.span / image.width(), height / image.height())
        width, scaled_height = image.width() * scale, image.height() * scale
        box = QRectF(self.left + (self.span - width) / 2, y + (height - scaled_height) / 2,
                     width, scaled_height)
        self.painter.drawImage(box, image)

    def record_table(self, records, *, y=133, start=0):
        """Place the retained measurements beside the report's first charts."""
        self.section('记录与测量结果', y, '距靶单位 cm')
        rows = []
        for index, record in enumerate(records, start + 1):
            item = record['summary']['metrics']
            rows.append((f'{index:02d}', _record_date(record), _record_interval(record),
                         _percent(item['valid_ratio']), _number(item['distance_median_cm']),
                         _number(item['distance_p90_cm']), _percent(item['off_target_ratio'])))
        return self.table(y + 33,
                          ('记录', '采集时间', '分析时段', '有效坐标', '中位距靶', 'P90', '> 3 cm'), rows,
                          row_height=28, weights=(.5, 2.1, 1.6, .85, .85, .7, .85), size=10)

    def measurement_pages(self, records):
        # Only longer selections need a table continuation; never compress the
        # chart labels to accommodate an unbounded number of records.
        for start in range(0, len(records), 25):
            self.page('记录与测量结果' + ('（续）' if start else ''), f'共 {len(records)} 段')
            self.record_table(records[start:start + 25], start=start)

    def pair_overview(self, pair, index, *, records=None):
        first, second = pair['records']
        self.page(f'两段对比 {index:02d} / 空间与时域',
                  f'第 1 段 {_record_date(first)}  /  第 2 段 {_record_date(second)}')
        if records:
            top = self.record_table(records) + 12
            time_height, gap = 245, 10
            spatial_height = (self.height - 12 - top - time_height - 2 * gap) / 2
            self.figure(pair['paths']['spatial_inside_path'], top, spatial_height)
            self.figure(pair['paths']['spatial_path'], top + spatial_height + gap, spatial_height)
            self.figure(pair['paths']['time_series_path'], top + 2 * (spatial_height + gap), time_height)
        else:
            self.figure(pair['paths']['spatial_inside_path'], 137, 285)
            self.figure(pair['paths']['spatial_path'], 440, 285)
            self.figure(pair['paths']['time_series_path'], 743, self.height - 791)

    def charts(self, record, index, *, records=None):
        detail = _detail(record, index)
        paths, metrics = record['paths'], record['summary']['metrics']
        self.page(f'记录 {index:02d} / 空间分布', detail)
        if records:
            top = self.record_table(records) + 12
            height = min(350, (self.height - 89 - top) / 2)
            self.figure(paths['spatial_inside_path'], top, height)
            self.figure(paths['spatial_path'], top + height + 19, height)
        else:
            self.cards(139, [('分析时长', _elapsed(metrics['duration_s'] or 0), '分:秒'),
                             ('有效坐标占比', _percent(metrics['valid_ratio']),
                              f"{metrics['valid_count']:,} / {metrics['sample_count']:,} 行"),
                             ('距靶中位数', _number(metrics['distance_median_cm']), 'cm'),
                             ('超过 3 cm', _percent(metrics['off_target_ratio']), '有效距离样本')])
            self.figure(paths['spatial_inside_path'], 226, 350)
            self.figure(paths['spatial_path'], 595, 350)
        self.note('上下图使用相同时间配色；上图限定在屏幕范围，下图保留屏幕外注视点。',
                  self.height - 67, height=23)

        self.page(f'记录 {index:02d} / 时间与稳定性', detail)
        self.figure(paths['time_series_path'], 145, 286)
        self.line(454)
        self.figure(paths['stability_path'], 478, 386)
        calibration = record['summary']['calibration']
        self.line(881)
        self.text('前后校准', self.left + 13, 889, 90, 22, size=12, bold=True)
        if calibration['matched_targets']:
            value = (f"{_number(calibration['pre_mean_cm'])} → {_number(calibration['post_mean_cm'])} cm"
                     f"   /   后减前 {_signed(calibration['delta_cm'])} cm"
                     f"   /   配对 {calibration['matched_targets']}/{calibration['target_count']} 点")
        else:
            value = '配对数据不足，暂不提供前后变化结论。'
        self.text(value, self.left + 104, 889, self.span - 117, 22, size=12)
        self.text('前后使用同一起始校准参数；起始误差基于拟合帧。', self.left + 13, 920,
                  self.span - 26, 20, size=11, color=_MUTED)
        self.note('时间序列为每 5 秒中位数及 P10-P90 区间；距靶指标仅使用有效距离。', 967, height=27)

        self.page(f'记录 {index:02d} / 离靶与频谱', detail)
        self.figure(paths['off_target_path'], 138, 285)
        self.figure(paths['welch_path'], 440, 265)
        self.figure(paths['stft_path'], 724, self.height - 773)

    def spectra(self, paths, detail, title, *, paired=False):
        self.page(title, detail)
        self.section('Welch 功率谱', 140, '频率分布')
        self.figure(paths['welch_path'], 178, 293)
        self.line(490)
        self.section('STFT 时频图', 509, 'X/Y 共用色标')
        self.figure(paths['stft_path'], 547, self.height - 623 if paired else 340)
        self.note('频谱来自有效连续坐标片段；图中标注实际窗长与步长。缺失数据区域不作推断。',
                  self.height - 72, height=30)

    def calibration_table(self, record, index):
        calibration = calibration_drift_report(record['metadata'])
        paired = calibration.get('paired_targets', 0)
        targets = calibration.get('target_count', 0)
        columns = ('pre_dx_cm', 'pre_dy_cm', 'pre_mean_radial_cm', 'post_dx_cm', 'post_dy_cm',
                   'post_mean_radial_cm', 'delta_dx_cm', 'delta_dy_cm', 'delta_mean_radial_cm', 'shift_cm')
        rows = [(point['target_id'] + 1, *(_number(point.get(key)) for key in columns))
                for point in calibration['targets']]
        for start in range(0, max(1, len(rows)), 12):
            self.page(f'记录 {index:02d} / 前后校准' + ('（续）' if start else ''), _detail(record, index))
            if start == 0:
                self.section('前后校准偏差', 139, f'有效配对 {paired} / {targets} 点')
                self.figure(record['paths']['calibration_drift_plot_path'], 179, 295)
            if calibration.get('status') == 'unavailable' and not rows:
                self.note('该记录未保存可用的逐点校准数值；未测得值不以零替代。', 500)
                continue
            y = 490 if start == 0 else 145
            self.section('逐点测量', y, '单位 cm；差值为后减前')
            y = self.table(y + 35, ('靶点', '前 X', '前 Y', '前距靶', '后 X', '后 Y', '后距靶',
                                   'ΔX', 'ΔY', 'Δ距靶', '位移'), rows[start:start + 12], row_height=25,
                           weights=(.7, 1, 1, 1.1, 1, 1, 1.1, 1, 1, 1.1, 1), size=10)
            if start + 12 >= len(rows):
                stats = calibration['summary']
                summary_rows = [(label, *(_number(stats[phase].get(metric)) for phase in ('pre', 'post', 'delta')))
                                for label, metric in (('均值', 'mean_cm'), ('最小值', 'min_cm'), ('最大值', 'max_cm'))]
                y = self.table(y + 16, ('配对点距靶 / cm', '起始', '结束', '后减前'), summary_rows,
                               row_height=24)
            self.note('X 向右、Y 向上；位移为前后平均注视位置的二维距离。起始误差来自拟合样本。',
                      min(y + 15, self.height - 75), height=35)


def _write_pdf(temporary, records, title, stft_window_s, *, include_details=True):
    pairs = []
    for index, pair in enumerate(_pairs(records), 1):
        staging = temporary.parent / f'comparison_{index:02d}'
        staging.mkdir()
        paths = write_experiment_comparison([record['folder'] for record in pair], staging,
                                            stft_window_s=stft_window_s)
        pairs.append(dict(records=pair, paths=paths))
    report = _Report(temporary, title)
    try:
        report.model = _record_model_name(records[0]) or '模型未记录'
        if _record_model(records[0]):
            report.model += f' [{_record_model(records[0])}]'
        inline_records = records if len(records) <= 4 else None
        if inline_records is None:
            report.measurement_pages(records)
        for index, pair in enumerate(pairs, 1):
            report.pair_overview(pair, index, records=inline_records if index == 1 else None)
            first, second = pair['records']
            detail = f'第 1 段 {_record_date(first)}  /  第 2 段 {_record_date(second)}'
            report.spectra(pair['paths'], detail, f'两段对比 {index:02d} / 频谱', paired=True)
        for index, record in enumerate(records, 1):
            report.charts(record, index, records=inline_records if index == 1 and not pairs else None)
            report.calibration_table(record, index)
    finally:
        report.close()
    with temporary.open('rb') as stream:
        if stream.read(5) != b'%PDF-':
            raise OSError('PDF 保存校验失败')


def export_person_reports(folders, destination, *, stft_window_s=None, on_progress=None, model_id=None,
                          include_details=True):
    """Export exact completed results, optionally requiring a chosen model.

    A raw acquisition path may resolve through its existing processing pointer;
    a mismatching model is rejected rather than substituting another result.
    Explicit verified analysis paths preserve the selected historical results.
    All figures and calibration rows are always retained. ``include_details``
    is accepted for compatibility and no longer suppresses any report content.
    """
    if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
        raise ValueError('请选择已处理的模型')
    destination = Path(destination).resolve()
    if not destination.is_dir():
        raise ValueError('请选择有效的报告保存位置')
    return _export_reports(list(_collect(folders, by_model=True, model_id=model_id)), destination,
                           stft_window_s, on_progress, include_model=True, include_details=include_details)


def save_processed_person_reports(folders, *, stft_window_s=None, on_progress=None, checkpoint=None,
                                  include_details=True):
    """Save one report per participant and model alongside their first coordinate TXT."""
    return _export_reports(list(_collect(folders, by_model=True)), None, stft_window_s, on_progress, checkpoint,
                           include_details=include_details)


def _export_reports(groups, destination, stft_window_s, on_progress, checkpoint=None, *, include_model=False,
                    include_details=True):
    emit = on_progress or (lambda percent, message: None)
    check = checkpoint or (lambda: None)
    total = sum(map(len, groups)) + len(groups)
    completed = 0
    outputs = []
    for records in groups:
        check()
        output_folder = destination if destination is not None else records[0]['folder']
        identifier = records[0]['participant_id']
        name = next((record['name'] for record in reversed(records) if record['name']), '')
        title = '　'.join(value for value in (identifier or '未填写编号', name) if value)
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', identifier or name or '未编号').strip(' .')[:80] or '未编号'
        base = f'QAAS_个人报告_{stem}'
        if include_model:
            model = _record_model(records[0]) or '未记录模型'
            model_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', model).strip(' .')[:80] or '未记录模型'
            base += '_' + model_stem
        for record in records:
            check()
            emit(round(100 * completed / total), '正在准备图表')
            _prepare(record, stft_window_s,
                     lambda percent, message: emit(round(100 * (completed + percent / 100) / total), message))
            completed += 1
        check()
        emit(round(100 * completed / total), '正在生成个人 PDF')
        with TemporaryDirectory(prefix='.qaas-pdf-', dir=output_folder) as staging:
            temporary = Path(staging) / 'report.pdf'
            _write_pdf(temporary, records, title, stft_window_s, include_details=include_details)
            check()
            serial = 1
            while True:
                target = output_folder / f'{base}{f"_{serial}" if serial > 1 else ""}.pdf'
                try:
                    target.touch(exist_ok=False)
                except FileExistsError:
                    serial += 1
                    continue
                try:
                    temporary.replace(target)
                except OSError:
                    target.unlink(missing_ok=True)
                    raise
                break
            outputs.append(target)
        completed += 1
    emit(100, '个人 PDF 已保存')
    return outputs

