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
    return f"{_elapsed(result.get('start_s', 0))}–{_elapsed(result.get('end_s', result.get('duration_s', 0)))}"


def _record_model(record):
    return record['result'].get('model_id') or record['metadata'].get('model_id') or ''


def _record_model_name(record):
    from model_runtime import experiment_models

    model_id = _record_model(record)
    return (dict(experiment_models()).get(model_id) or record['result'].get('model_name')
            or record['metadata'].get('model_name') or model_id)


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
        self.width, self.height = self.writer.width(), self.writer.height()
        self.left, self.span = 23, self.width - 46
        self.number = 0
        self.title = title

    def close(self):
        self.painter.end()

    def text(self, text, x, y, width, height, *, size=13, color=_INK, bold=False,
             align=Qt.AlignmentFlag.AlignLeft):
        font = QFont('Microsoft YaHei UI')
        font.setPixelSize(size)
        font.setBold(bold)
        self.painter.setFont(font)
        self.painter.setPen(QColor(color))
        value = QFontMetrics(font).elidedText(str(text), Qt.TextElideMode.ElideRight, max(0, int(width)))
        self.painter.drawText(QRectF(x, y, width, height), int(align | Qt.AlignmentFlag.AlignVCenter), value)

    def line(self, y):
        self.painter.setPen(QColor('#d6e1f3'))
        self.painter.drawLine(self.left, y, self.left + self.span, y)

    def page(self, heading, detail):
        if self.number and not self.writer.newPage():
            raise OSError('无法创建 PDF 新页')
        self.number += 1
        self.text('QAAS-Eyetracker', self.left, 8, self.span, 22, color=_BLUE, size=13, bold=True)
        self.text(heading, self.left, 36, self.span, 43, size=32, bold=True)
        self.text(detail, self.left, 86, self.span, 25, color=_MUTED, size=14)
        self.line(122)
        self.line(self.height - 39)
        self.text(self.title, self.left, self.height - 33, self.span - 70, 23, color=_MUTED, size=11)
        self.text(str(self.number), self.left + self.span - 68, self.height - 33, 68, 23, color=_MUTED,
                  size=11, align=Qt.AlignmentFlag.AlignRight)

    def section(self, title, y):
        self.text(title, self.left, y, self.span, 27, size=19, bold=True)

    def table(self, y, headers, rows, row_height=34):
        width = self.span / len(headers)
        for index, row in enumerate((headers, *rows)):
            fill = _BAND if index == 0 else ('#f6f8fc' if index % 2 == 0 else '#ffffff')
            self.painter.fillRect(QRectF(self.left, y, self.span, row_height), QColor(fill))
            for col, cell in enumerate(row):
                self.text(cell, self.left + col * width + 3, y, width - 6, row_height, size=12,
                          bold=index == 0, align=Qt.AlignmentFlag.AlignHCenter)
            y += row_height
        return y

    def figure(self, path, y, height):
        image = QImage(str(path))
        if image.isNull():
            raise ValueError(f'图表无法读取：{path.name}')
        scale = min(self.span / image.width(), height / image.height())
        width, scaled_height = image.width() * scale, image.height() * scale
        box = QRectF(self.left + (self.span - width) / 2, y, width, scaled_height)
        self.painter.drawImage(box, image)

    def overview(self, records):
        for start in range(0, len(records), 13):
            batch = records[start:start + 13]
            detail = f'{self.title}　|　共 {len(records)} 段　|　记录 {start + 1}–{start + len(batch)}'
            self.page('个人实验总览', detail)
            for offset, record in enumerate(batch):
                y = 151 + 61 * offset
                self.painter.fillRect(QRectF(self.left, y, self.span, 51), QColor(_BAND))
                self.text(_record_label(record, start + offset + 1), self.left + 11, y, self.span - 22, 25,
                          size=15, bold=True)
                detail = f'{_record_date(record)}　　分析时段 {_record_interval(record)}　　{_record_model_name(record)}'
                self.text(detail, self.left + 11, y + 24, self.span - 22, 20, color=_MUTED)

    def pair_overview(self, records, staging, stft_window_s):
        paired = defaultdict(list)
        for record in records:
            segment = experiment_segment(record['metadata'])
            if segment.get('segment_count') == 2 and record['participant_id']:
                paired[segment['experiment_session_id'], _record_model(record)].append((segment['segment_index'], record))
        for segments in paired.values():
            if sorted(index for index, _ in segments) != [1, 2]:
                continue
            first, second = (entry[1] for entry in sorted(segments))
            paths = write_experiment_comparison([first['folder'], second['folder']], staging,
                                                stft_window_s=stft_window_s)
            detail = f'第 1 段　{_record_date(first)}　　|　　第 2 段　{_record_date(second)}'
            self.signal_charts(paths, detail, title_prefix='两段对比　')

    def signal_charts(self, paths, detail, *, title_prefix=''):
        available = self.height - 184
        self.page(title_prefix + '空间分布与时域', detail)
        self.section('空间分布', 137)
        self.figure(paths['spatial_inside_path'], 172, available * .55)
        y = int(183 + available * .55)
        self.section('X/Y 时域图', y)
        self.figure(paths['time_series_path'], y + 31, available * .34)
        self.page(title_prefix + '功率谱与时频分析', detail)
        self.section('Welch 功率谱', 137)
        self.figure(paths['welch_path'], 172, available * .41)
        y = int(187 + available * .41)
        self.section('STFT 时频图　X/Y 共用色标', y)
        self.figure(paths['stft_path'], y + 31, available * .49)

    def charts(self, record, detail):
        self.signal_charts(record['paths'], detail)
        available = self.height - 184
        self.page('注视稳定性与离靶', detail)
        self.figure(record['paths']['stability_path'], 153, available * .46)
        self.figure(record['paths']['off_target_path'], 172 + available * .47, available * .43)
        self.page('实验前后校准偏差', detail)
        self.figure(record['paths']['calibration_drift_plot_path'], 160, available * .82)

    def calibration_table(self, record, detail):
        calibration = calibration_drift_report(record['metadata'])
        paired = calibration.get('paired_targets', 0)
        targets = calibration.get('target_count', 0)
        self.page('九点校准逐点表' if targets == 9 else '校准逐点表', detail)
        if calibration.get('status') == 'unavailable':
            self.text('这段记录缺少可计算的前后校准数据。', self.left, 155, self.span, 27, color=_MUTED)
            return
        self.section('有符号偏移、距靶误差及位移（cm）', 143)
        self.text(f'有效配对 {paired} / {targets}', self.left, 178, self.span, 23, color=_MUTED)
        columns = ('pre_dx_cm', 'pre_dy_cm', 'pre_mean_radial_cm', 'post_dx_cm', 'post_dy_cm',
                   'post_mean_radial_cm', 'delta_dx_cm', 'delta_dy_cm', 'delta_mean_radial_cm', 'shift_cm')
        rows = [(point['target_id'] + 1, *(_number(point.get(key)) for key in columns))
                for point in calibration['targets']]
        y = self.table(210, ('靶点', '前 X', '前 Y', '前距靶', '后 X', '后 Y', '后距靶',
                             'ΔX', 'ΔY', 'Δ距靶', '位移'), rows)
        stats = calibration['summary']
        rows = [(label, *(_number(stats[phase].get(metric)) for phase in ('pre', 'post', 'delta')))
                for label, metric in (('均值', 'mean_cm'), ('最小值', 'min_cm'), ('最大值', 'max_cm'))]
        self.section('配对点距靶汇总（cm）', y + 23)
        y = self.table(y + 57, ('统计量', '起始', '结束', '差值'), rows)
        self.text('前后均用本段起始校准参数，起始误差来自拟合样本。', self.left, y + 14,
                  self.span, 22, size=12, color=_MUTED)
        self.text('X 向右，Y 向上。Δ 为后减前。位移为前后平均注视位置的二维距离。', self.left, y + 37,
                  self.span, 22, size=12, color=_MUTED)


def _write_pdf(temporary, records, title, stft_window_s):
    report = _Report(temporary, title)
    try:
        report.overview(records)
        report.pair_overview(records, temporary.parent, stft_window_s)
        for index, record in enumerate(records, 1):
            detail = (f'{_record_label(record, index)}　　{_record_date(record)}　　'
                      f'{_record_interval(record)}　　{_record_model_name(record)}')
            report.charts(record, detail)
            report.calibration_table(record, detail)
    finally:
        report.close()
    with temporary.open('rb') as stream:
        if stream.read(5) != b'%PDF-':
            raise OSError('PDF 保存校验失败')


def export_person_reports(folders, destination, *, stft_window_s=None, on_progress=None, model_id=None):
    """Export exact completed results, optionally requiring a chosen model.

    A raw acquisition path may resolve through its existing processing pointer;
    a mismatching model is rejected rather than substituting another result.
    Explicit verified analysis paths preserve the selected historical results.
    """
    if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
        raise ValueError('请选择已处理的模型')
    destination = Path(destination).resolve()
    if not destination.is_dir():
        raise ValueError('请选择有效的报告保存位置')
    return _export_reports(list(_collect(folders, by_model=True, model_id=model_id)), destination,
                           stft_window_s, on_progress, include_model=True)


def save_processed_person_reports(folders, *, stft_window_s=None, on_progress=None, checkpoint=None):
    """Save one report per participant and model alongside their first coordinate TXT."""
    return _export_reports(list(_collect(folders, by_model=True)), None, stft_window_s, on_progress, checkpoint)


def _export_reports(groups, destination, stft_window_s, on_progress, checkpoint=None, *, include_model=False):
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
            _write_pdf(temporary, records, title, stft_window_s)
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

