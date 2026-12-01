"""Installed processor checks use encoded fixtures and never open a physical camera."""
import csv
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import traceback

from app_paths import DATA_ROOT, RESOURCE_ROOT


def make_fixture(folder, *, mode='experiment', model_hash='processor-fixture', model_id='gc_full', duration=1., fps=20, native=False):
    import cv2
    import numpy as np
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cfg = dict(physical_width=1200, physical_height=800, logical_width=800, logical_height=534,
               screen_width_mm=260.3, screen_height_mm=173.6, dpr=1.5,
               camera_x_mm=0, camera_y_mm=10, fov_degrees=60, camera_index=0)
    metadata = dict(mode=mode, protocol_version=3, recording_protocol_version=3,
                    model_id=model_id, config=cfg, origin={'x': .5, 'y': .5},
                    actual_duration_s=duration, planned_duration_s=duration, assume_fixation=False,
                    participant=dict(name='处理验证人员', participant_id='001', age=23, sex='女'),
                    scheme=dict(name='实验验证', mode=mode),
                    calibration=dict(target_count=0, model_sha256=model_hash),
                    processing=dict(mode='immediate', retain_raw_rgb=False),
                    created_local='2026-11-10T10:00:00+08:00')
    (folder / 'session.json').write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf8')
    writer = cv2.VideoWriter(str(folder / 'camera.mp4'), cv2.VideoWriter_fourcc(*'mp4v'), fps, (96, 64))
    if not writer.isOpened():
        raise RuntimeError('无法创建诊断视频')
    try:
        for index in range(round(duration * fps)):
            writer.write(np.full((64, 96, 3), index % 255, np.uint8))
    finally:
        writer.release()
    with (folder / 'capture.csv').open('w', encoding='utf-8-sig', newline='') as file:
        out = csv.writer(file)
        out.writerow(['capture_id', 'timestamp_unix_ns', 'monotonic_ns', 'elapsed_s', 'video_index',
                      'target_id', 'origin_x_physical', 'origin_y_physical', 'label_valid',
                      'camera_timestamp', 'camera_timestamp_source', 'camera_timestamp_unit'])
        for index in range(round(duration * fps)):
            elapsed_ns = round(index * 1_000_000_000 / fps)
            out.writerow([index, 1700000000000000000 + elapsed_ns, 1000000000 + elapsed_ns,
                          index / fps, index, 0, 600, 400, 0,
                          str(round(index * 1_000_000 / fps)) if native else '',
                          'qt_video_frame_start_us' if native else '', 'us' if native else ''])
    return metadata


class FixtureTracker:
    def __init__(self, model_id, config):
        self.model_hash = 'processor-fixture'
        self.affine = None
        self.head = None
        self.cfg = config

    def infer(self, frame):
        import numpy as np
        return dict(x=610., y=420., distance_mm=550., reprojection_px=1., origin=np.array([0., 0., 550.]))

    def close(self):
        pass


class PairedFixtureTracker(FixtureTracker):
    def __init__(self, model_id, config):
        super().__init__(model_id, config)
        if model_id == 'foundation_gaze_dinov2':
            self.model_hash = 'processor-foundation-fixture'
            self.runtime_hash = 'processor-foundation-runtime-fixture'

    def infer(self, frame):
        import math

        sample = super().infer(frame)
        if self.affine is not None:
            sample['x'], sample['y'] = self.affine[-1]
            blue, green, red = frame[0, 0, :]
            if red > 180 and green < 50:
                sample['x'] += 150.
            else:
                sample['x'] += 12 * math.sin(float(blue) / 5)
                sample['y'] += 8 * math.sin(float(blue) / 9)
        return sample

    def calibrate(self, samples, use_maml, *, on_progress):
        import numpy as np
        target = samples[0]['target']
        self.affine = np.asarray([[0., 0.], [0., 0.], target])
        return dict(target_count=9, affine=self.affine.tolist(), model_sha256=self.model_hash)


def _save_calibration_fixture(folder, meta, target_x, *, offsets_ms=range(50, 300, 50), post=False):
    import cv2
    import numpy as np
    from deferred_calibration import save_material

    frame = np.zeros((64, 96, 3), np.uint8)
    if post:
        frame[..., 2] = 230
    ok, image = cv2.imencode('.jpg', frame)
    assert ok
    targets = []
    clips = []
    for index in range(9):
        target = [target_x + index, 420.]
        started = float(index + 1)
        snapshot = dict(target_id=index, target=target, target_since=started)
        targets.append(dict(target_id=index, target=target, started_monotonic_s=started))
        for offset in offsets_ms:
            clips.append((image.tobytes(), int(started * 1e9) + offset * 1_000_000, snapshot))
    return save_material(folder, meta, clips, targets, model_hash='processor-fixture')


def check_paired_records(root, window, patch, offline):
    from PyQt6.QtCore import Qt
    from deferred_calibration import digest_file
    from experiment_additional import PRODUCTS
    from experiment_pdf_report import export_person_reports, save_processed_person_reports
    from experiment_plot_paths import experiment_plot_path
    from experiment_spectra import prepare_experiment_spectra
    from processor_service import completed_result, export_mapping, process_batch, process_record, scan_sessions
    from record_layout import PAIRED_EXPERIMENT_LAYOUT, _atomic_json, compact_pending

    pair = root / 'pair'
    originals = {}
    for index, (target_x, fps) in enumerate(((610., 25), (710., 20)), 1):
        folder = pair / f'segment-{index}'
        # Legacy acquisition identity is retained while both current processing
        # backbones must independently refit this segment's original material.
        meta = make_fixture(folder, fps=fps, duration=4., model_id='affnet_mixed')
        meta.update(experiment_layout=PAIRED_EXPERIMENT_LAYOUT, experiment_session_id='fixture-pair',
                    segment_index=index, segment_count=2, rest_duration_s=900,
                    calibration_id=f'pre-{index}', created_local=f'2026-11-12T1{index}:00:00+08:00')
        meta['config'].update(calibration_points=9, calibration_dwell_s=.4, calibration_exclude_start_ms=20)
        meta['processing']['mode'] = 'deferred'
        _save_calibration_fixture(folder, meta, target_x)
        post = folder / 'post_calibration'
        post_meta = dict(config=meta['config'], participant=meta['participant'], model_id=meta['model_id'],
                         calibration_id=f'post-{index}', mode='calibration', calibration_role='post')
        post_summary = _save_calibration_fixture(post, post_meta, target_x, post=True)
        meta.update(acquisition_state='recorded', post_calibration=post_summary | {'material_folder': post.name})
        _atomic_json(folder / 'session.json', meta)
        compact_pending(folder)
        for material in (folder, post):
            archive = material / 'calibration_raw/frames.zip'
            originals[archive] = digest_file(archive)
    rows = scan_sessions(pair)
    assert [row['segment_index'] for row in rows] == [1, 2]
    with patch.object(offline, 'Tracker', PairedFixtureTracker):
        processed = process_batch([row['path'] for row in rows], retain_raw_rgb=True, device='cpu', model_id='gc_full')
    assert len(processed) == 2 and all(row['complete'] for row in processed)
    x_cm = []
    for row in processed:
        with Path(row['txt_path']).open(encoding='utf8', newline='') as file:
            x_cm.append(float(next(csv.DictReader(file, delimiter='\t'))['x_cm']))
    assert x_cm[1] > x_cm[0]
    saved = [json.loads((Path(row['analysis_path']) / 'session.json').read_text(encoding='utf8')) for row in processed]
    assert [meta['calibration']['affine'][-1][0] for meta in saved] == [610., 710.]
    assert all('post_calibration' in meta for meta in saved)
    for row, meta in zip(processed, saved):
        analysis = Path(row['analysis_path'])
        for name in PRODUCTS.values():
            path = experiment_plot_path(analysis, name)
            assert path.parent.name == 'plots' and path.stat().st_size > 0
        frequency = prepare_experiment_spectra(analysis, completed_result(analysis), stft_window_s=2)
        assert all(axis is not None for axis in (*frequency.welch, *frequency.stft))
        assert frequency.stft_window_s == 2
        drift = meta['calibration_drift']
        assert drift['status'] == 'complete' and drift['paired_targets'] == len(drift['targets']) == 9
        point = drift['targets'][0]
        assert point['pre_mean_radial_cm'] == 0 and point['same_target']
        assert abs(point['post_mean_radial_cm'] - (150 * 26.03 / 1200)) < 1e-9
        with experiment_plot_path(analysis, PRODUCTS['calibration_drift_table_path']).open(
                encoding='utf-8-sig', newline='') as file:
            points = list(csv.DictReader(file, delimiter='\t'))
        assert len(points) == 9 and points[0]['target_id'] == '0'
        assert abs(float(points[0]['shift_cm']) - (150 * 26.03 / 1200)) < 1e-9
        assert drift['summary']['post']['count'] == 9
    assert all(digest_file(path) == digest for path, digest in originals.items())
    assert all((Path(row['path']) / 'camera.mp4').is_file() for row in rows)
    window.show_records(scan_sessions(pair))
    for table, column in ((window.record_table, 7), (window.mapping_table, 7)):
        assert table.horizontalHeaderItem(column).text() == '实验阶段'
        assert [table.item(index, column).text() for index in range(2)] == ['1', '2']
    path = export_mapping(window.mapping_records, root / 'pair.csv')
    with path.open(encoding='utf-8-sig', newline='') as file:
        mapping = list(csv.DictReader(file))
    assert [(row['实验编号'], row['段号']) for row in mapping] == [('fixture-pair', '1'), ('fixture-pair', '2')]
    documents = save_processed_person_reports([row['analysis_path'] for row in processed])
    assert len(documents) == 1 and documents[0].parent == Path(processed[0]['txt_path']).parent
    with documents[0].open('rb') as pdf:
        assert pdf.read(5) == b'%PDF-'
    one_segment = export_person_reports([processed[0]['analysis_path']], root, stft_window_s=2)
    assert len(one_segment) == 1 and one_segment[0] != documents[0]
    updated = json.loads((Path(processed[0]['analysis_path']) / 'session.json').read_text(encoding='utf8'))
    assert updated['additional_analysis']['stft_window_s'] == 2
    source = Path(rows[0]['path'])
    captured = json.loads((source / 'session.json').read_text(encoding='utf8'))
    with patch.object(offline, 'Tracker', PairedFixtureTracker):
        switched = process_record(source, model_id='foundation_gaze_dinov2', retain_raw_rgb=False)
    analysis = Path(switched['analysis_path'])
    assert analysis == source / 'processing_results' / 'foundation_gaze_dinov2'
    switched_meta = json.loads((analysis / 'session.json').read_text(encoding='utf8'))
    switched_result = completed_result(analysis)
    assert switched['model_id'] == switched_result['model_id'] == switched_meta['model_id'] == 'foundation_gaze_dinov2'
    assert switched['acquisition_model_id'] == switched_meta['acquisition_model_id'] == 'affnet_mixed'
    assert switched_result['model_sha256'] == switched_meta['calibration']['model_sha256'] == 'processor-foundation-fixture'
    assert switched_meta['acquisition_model_sha256'] == 'processor-fixture'
    assert switched_meta['calibration_drift']['paired_targets'] == 9
    assert analysis != Path(processed[0]['analysis_path']) and completed_result(processed[0]['analysis_path'])
    after_switch = json.loads((source / 'session.json').read_text(encoding='utf8'))
    for key in ('model_id', 'calibration', 'post_calibration'):
        assert after_switch[key] == captured[key]
    assert (source / after_switch['processing_output']).resolve() == analysis
    assert all(digest_file(path) == digest for path, digest in originals.items())
    assert not (source / 'camera.mp4').exists()
    from PyQt6.QtWidgets import QApplication

    window.load_directory(pair)
    deadline = time.monotonic() + 20
    while (window.busy or not window.scan_button.isEnabled()) and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.02)
    assert not window.busy and window.scan_button.isEnabled()
    assert window.progress_percent.text() == '100%' and window.progress_percent.isVisible()
    assert window.progress.height() >= 14 and not window.progress.isTextVisible()
    assert all(window.record_table.horizontalHeaderItem(index).text() != '模型'
               for index in range(window.record_table.columnCount()))
    window.person_filter.setCurrentIndex(window.person_filter.findData('id:001'))
    window.scheme_filter.setCurrentIndex(window.scheme_filter.findData('实验验证'))
    window.model_filter.setCurrentIndex(window.model_filter.findData('gc_full'))
    assert [row['segment_index'] for _, row in window.visible_experiments()] == [1, 2]
    foundation = window.model_filter.findData('foundation_gaze_dinov2')
    assert foundation >= 0, [row.get('model_id') for row in window.records]
    window.model_filter.setCurrentIndex(foundation)
    assert [row['segment_index'] for _, row in window.visible_experiments()] == [1]
    assert not window.selected_folders()
    window.reset_record_filters()
    window.set_checked(False)
    window.record_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    assert window.visual_folders() == [str(analysis)]
    from experiment_browser_ui import ExperimentResultBrowser
    browser = ExperimentResultBrowser(window.records, window, initial=switched)
    deadline = time.monotonic() + 20
    while browser.task is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.01)
    assert browser.task is None and browser.participant.count() == 1
    assert browser.model.currentData() == 'foundation_gaze_dinov2' and len(browser.checked()) == 1
    browser.model.setCurrentIndex(browser.model.findData('gc_full'))
    assert len(browser.checked()) == 2
    with patch('experiment_additional_ui.ExperimentAdditionalDialog') as details:
        browser.show_analysis()
        assert len(details.call_args.args[0]) == 2
    browser.reject()
    browser.deleteLater()


def check_standalone_video(root, window, app, source):
    from model_runtime import experiment_models

    video = root / '独立视频.mp4'
    shutil.copyfile(source, video)
    destination = root / '注视坐标.txt'
    window.device_choice.setCurrentIndex(window.device_choice.findData('cpu'))
    window.cpu_threads.setValue(2)
    window.set_video_processing_enabled(True)
    window.video_button.click()
    page = window.video_page
    assert [page.models.itemData(index) for index in range(page.models.count())] == [
        model_id for model_id, _ in experiment_models()]
    page.set_video(str(video))
    page.output_path.setText(str(destination))
    page.start_button.click()
    assert page.busy and not window.experiment_button.isEnabled()
    deadline = time.monotonic() + 60
    while page.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.02)
    assert not page.busy, 'Standalone video worker timed out'
    assert page.open_result.isEnabled(), page.status.text()
    with destination.open(encoding='utf8', newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        assert reader.fieldnames == ['time_s', 'frame', 'x_cm', 'y_cm', 'distance_cm', 'time_source']
        rows = list(reader)
    assert len(rows) == 25 and rows[0]['frame'] == '1' and rows[-1]['frame'] == '25'
    assert abs(float(rows[-1]['time_s']) - .96) < .001
    assert all(row['x_cm'] == 'NaN' and row['y_cm'] == 'NaN' for row in rows)
    assert video.read_bytes() == source.read_bytes()
    window.experiment_button.click()


def check_test_processing(root, window, app, patch):
    from test_data_processing import TEST_TXT_FIELDS

    folder = root / '测试素材' / 'record'
    meta = make_fixture(folder, mode='test', fps=25, native=True)
    meta['config'].update(calibration_points=9, calibration_dwell_s=2,
                          calibration_exclude_start_ms=0, calibration_exclude_end_ms=0)
    meta['calibration'] = _save_calibration_fixture(folder, meta, 610., offsets_ms=range(550, 1100, 75))
    meta['test_protocol'] = dict(version=1, trials=[
        dict(target_id=0, point_id=0, start_s=0., end_s=.4, correct=True,
             accepted_start_s=0., accepted_end_s=.4),
        dict(target_id=1, point_id=0, start_s=.4, end_s=.8, correct=False),
    ])
    (folder / 'session.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf8')
    timeline = folder / 'capture.csv'
    with timeline.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
    for row in rows:
        row['target_id'] = '0' if float(row['elapsed_s']) < .4 else '1'
        row['label_valid'] = '1'
    with timeline.open('w', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    def wait_idle():
        deadline = time.monotonic() + 20
        while page.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.02)
        assert not page.busy, 'Test data worker timed out'

    window.test_button.click()
    page = window.test_page
    assert page.isVisible() and window.test_button.isChecked()
    from model_runtime import experiment_models
    assert [page.models.itemData(index) for index in range(page.models.count())] == [
        model_id for model_id, _ in experiment_models()]
    page.set_directory(str(folder))
    wait_idle()
    assert page.calibration_points.currentData() == 9, page.status.text()
    assert page.calibration_discard.value() == .5 and page.fixation_discard.value() == 0
    page.calibration_points.setCurrentIndex(page.calibration_points.findData(1))
    with patch('model_runtime.get_test_tracker', FixtureTracker):
        page.start_button.click()
        wait_idle()
    assert page.open_txt.isEnabled() and page.open_report.isEnabled(), page.status.text()
    output, = (folder.parent / 'test_processed').rglob('*.txt')
    with output.open(encoding='utf8', newline='') as stream:
        reader = csv.DictReader(stream, delimiter='\t')
        assert tuple(reader.fieldnames) == TEST_TXT_FIELDS
        rows = list(reader)
    assert len(rows) == 10 and {row['trial_id'] for row in rows} == {'0'}
    assert all(row['valid'] == '1' for row in rows)
    report = json.loads(output.with_name('test_report.json').read_text(encoding='utf8'))
    summary = report['summary']
    assert isinstance(summary['mean_angular_error_deg'], float)
    assert isinstance(summary['rmse_angular_error_deg'], float)
    assert summary['drift_5min_status'] == 'insufficient_duration'
    assert summary['drift_5min_pct_per_min'] is None and report['drift_5min_method']
    assert (folder / 'camera.mp4').is_file() and timeline.is_file()

    other = folder.parent / '002' / 'test1' / 'record'
    shutil.copytree(folder, other)
    other_meta = json.loads((other / 'session.json').read_text(encoding='utf8'))
    other_meta['participant'] = {'name': '批量验证人员', 'participant_id': '002'}
    other_meta.update(directory_layout='participant_test_v1', test_index=1)
    other_meta['calibration'] = _save_calibration_fixture(other, other_meta, 610., offsets_ms=range(550, 1100, 75))
    (other / 'session.json').write_text(json.dumps(other_meta, ensure_ascii=False), encoding='utf8')
    page.set_directory(str(folder.parent))
    wait_idle()
    page.select_all.click()
    assert len(page._selected_records()) == 2
    with patch('model_runtime.get_test_tracker', FixtureTracker):
        page.start_button.click()
        wait_idle()
    assert page.open_report.isEnabled() and page.batch_table.rowCount() == 2, page.status.text()
    group = json.loads(Path(page._result['report_path']).read_text(encoding='utf8'))
    assert group['summary']['participants_with_angle'] == group['summary']['completed_records'] == 2
    assert group['summary']['participant_weighted']['mean_angular_error_deg'] is not None
    numbered = next(row for row in group['records'] if row['participant_id'] == '002')
    assert Path(numbered['analysis_path']).parent == other.parent / 'processed'
    numbered_report = json.loads(Path(numbered['report_path']).read_text(encoding='utf8'))
    assert numbered_report['test_index'] == 1 and numbered_report['test_protocol'] == other_meta['test_protocol']
    window.experiment_button.click()


def check_model_settings(window, app):
    from PyQt6.QtWidgets import QPushButton, QTabWidget
    from model_runtime import (DEFAULT_PROCESSING_MODEL_ID, SUPPORTED_MODELS,
                               get_tracker, is_model_result_id)
    from processing_profile_ui import ProcessingProfileDialog

    expected = ('gc_full', 'foundation_gaze_dinov2', 'affnet_mixed')
    assert SUPPORTED_MODELS == expected and DEFAULT_PROCESSING_MODEL_ID == 'gc_full'
    dialog = ProcessingProfileDialog(window.processing_profiles, window.profile_choice.currentData(), window,
                                     recycle_available=True, video_processing_enabled=window.video_processing_enabled)
    tabs = dialog.findChild(QTabWidget)
    assert [tabs.tabText(index) for index in range(tabs.count())] == ['实验设置', '模型设置', '回收站', '额外功能']
    page = dialog.model_settings
    page.models_changed.connect(window.refresh_processing_models)
    assert tuple(page.models.itemData(i) for i in range(page.models.count())) == expected
    page.models.setCurrentIndex(page.models.findData('foundation_gaze_dinov2'))
    app.processEvents()
    assert 'FoundationGaze' in page.family.text() and 'DINOv2' in page.family.text()
    assert page.weight.text().strip() and page.inputs.text().strip()
    page.models.setCurrentIndex(page.models.findData('affnet_mixed'))
    app.processEvents()
    assert 'AFF-Net' in page.family.text()
    assert 'TorchScript' in page.weight.text()
    # Historical/imported identities remain viewable, but cannot add another
    # inference option or trigger a removed model's loader during self-check.
    page.reload_models('affnet_official')
    assert page.models.currentData() == DEFAULT_PROCESSING_MODEL_ID
    page.models_changed.emit()
    for selector in (window.experiment_model_choice, window.test_page.models, window.video_page.models):
        assert tuple(selector.itemData(i) for i in range(selector.count())) == expected
    assert not any('导入' in control.text() or '添加模型' in control.text() for control in page.findChildren(QPushButton))
    for historical in ('affnet_official', 'faze_official', 'affnet_gc_tg_natural'):
        assert is_model_result_id(historical)
        try:
            get_tracker(historical, {})
        except ValueError:
            pass
        else:
            raise AssertionError('Historical-only model unexpectedly enabled inference: ' + historical)
    dialog.reject()


def check_experiment_models_ui(window, app, records, patch):
    from model_runtime import experiment_models

    choice = window.experiment_model_choice
    expected = tuple(model_id for model_id, _ in experiment_models())
    assert tuple(choice.itemData(index) for index in range(choice.count())) == expected
    assert choice.currentData() == 'gc_full'
    size = window.size()
    window.resize(800, 560)
    app.processEvents()
    assert choice.isVisible() and choice.visibleRegion().contains(choice.rect())
    window.show_records(records)
    app.processEvents()
    scroll = window.main_scroll
    scroll.ensureWidgetVisible(choice)
    app.processEvents()
    assert choice.mapTo(window, choice.rect().topLeft()).y() > window.device_choice.mapTo(
        window, window.device_choice.rect().bottomLeft()).y()
    assert choice.isVisible() and choice.visibleRegion().contains(choice.rect())
    window.test_button.click()
    assert not choice.isVisible()
    window.experiment_button.click()
    assert choice.isVisible()
    scroll.verticalScrollBar().setValue(0)
    window.resize(size)
    window.device_choice.setCurrentIndex(window.device_choice.findData('cpu'))
    for model_id in ('foundation_gaze_dinov2', 'affnet_mixed'):
        choice.setCurrentIndex(choice.findData(model_id))
        with patch('processor_ui.process_batch', return_value=records) as batch:
            window.start_processing()
            deadline = time.monotonic() + 15
            while (window.busy or not choice.isEnabled()) and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            assert not window.busy and choice.isEnabled()
        assert batch.call_count == 1 and batch.call_args.kwargs['model_id'] == model_id
        assert batch.call_args.kwargs['retain_raw_rgb'] is True
        assert batch.call_args.args[0] == (records[0]['path'],)
    choice.setCurrentIndex(0)
    from duplicate_analysis_ui import DuplicateAnalysisDialog, previously_analyzed
    from model_runtime import experiment_models

    first = records[0]
    duplicates = previously_analyzed(
        [first], [dict(first, model_id='gc_full', analysis_path=first['path'])], 'gc_full')
    assert len(duplicates) == 1
    assert not previously_analyzed([first], [dict(first, model_id='gc_full')], 'foundation_gaze_dinov2')
    prompt = DuplicateAnalysisDialog(duplicates, dict(experiment_models()), window, unprocessed_count=1)
    assert prompt.selected_paths() == [first['path']]
    prompt.skip_existing()
    assert not prompt.selected_paths()
    prompt.deleteLater()


def check_experiment_models(torch, cfg):
    from model_runtime import SUPPORTED_MODELS, get_tracker

    assert SUPPORTED_MODELS == ('gc_full', 'foundation_gaze_dinov2', 'affnet_mixed')
    for model_id in SUPPORTED_MODELS:
        tracker = get_tracker(model_id, cfg)
        try:
            with torch.inference_mode():
                if model_id == 'gc_full':
                    identity = torch.eye(3).unsqueeze(0)
                    result = tracker.net({'image_a': torch.zeros(1, 3, 64, 256),
                                          'R_gaze_a': identity, 'R_head_a': identity})['gaze_a_hat']
                    assert tuple(result.shape) == (1, 3)
                elif model_id == 'foundation_gaze_dinov2':
                    geometry = torch.tensor([[0., 0., 1., 1., 0., 0., 0., 1., 0.]])
                    outputs = tracker.net(torch.zeros(1, 3, 64, 256), geometry)
                    assert tuple(outputs['camera_ray'].shape) == (1, 3)
                    assert tuple(outputs['camera_slope'].shape) == (1, 2)
                    assert tuple(outputs['embedding'].shape) == (1, tracker.net.embedding_dim)
                    assert outputs['camera_forward'].all()
                    torch.testing.assert_close(outputs['camera_ray'], outputs['normalized_ray'])
                    torch.testing.assert_close(outputs['camera_ray'].norm(dim=-1), torch.ones(1))
                    assert all(torch.isfinite(value).all() for value in outputs.values())
                    result = outputs['camera_slope']
                else:
                    assert model_id == 'affnet_mixed'
                    result = tracker.net(torch.zeros(1, 3, 112, 112), torch.zeros(1, 3, 112, 112),
                                         torch.zeros(1, 3, 224, 224), torch.zeros(1, 12))
                    assert tuple(result.shape) == (1, 2)
                assert torch.isfinite(result).all()
                assert len(tracker.model_hash) == len(tracker.runtime_hash) == 64
        finally:
            tracker.close()


def check_historical_coordinates(root, completed):
    """An existing coordinate result remains readable without its old weights."""
    from deferred_calibration import digest_file
    from processor_service import completed_result, scan_sessions

    historical = root / 'historical_affnet_coordinates'
    shutil.copytree(Path(completed['analysis_path']), historical)
    metadata_path = historical / 'session.json'
    metadata = json.loads(metadata_path.read_text(encoding='utf8'))
    identity = dict(model_id='affnet_official', model_name='Historical AFF-Net', model_family='AFF-Net')
    metadata.update(identity)
    # Current portable results embed their own historical identity alongside
    # the session fields; this synthetic fixture must describe one model in both.
    metadata['result'].update(identity)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf8')
    txt_name = Path(completed['txt_path']).name
    before = digest_file(historical / txt_name)
    saved = completed_result(historical)
    assert saved and saved['model_id'] == 'affnet_official'
    rows = scan_sessions(historical)
    assert len(rows) == 1 and rows[0]['complete'] and rows[0]['model_id'] == 'affnet_official'
    assert digest_file(historical / txt_name) == before


def check_batch_cancellation(root, patch, offline):
    from processing_control import ProcessingControl
    from processor_service import load_record, process_batch

    folders = [root / 'cancel_check' / f'record_{index}' for index in (1, 2)]
    for folder in folders:
        make_fixture(folder, duration=.5, fps=20)
    source_metadata = (folders[1] / 'session.json').read_bytes()
    control = ProcessingControl()

    def progress(_, message):
        if message.startswith('2 / 2') and '离线推理' in message:
            control.cancel()

    with patch.object(offline, 'Tracker', FixtureTracker):
        rows = process_batch(folders, device='cpu', jobs=1, on_progress=progress,
                             should_stop=control.is_cancelled, checkpoint=control.checkpoint)
    assert control.is_cancelled() and len(rows) == 1, rows
    assert rows[0]['complete'] and (Path(rows[0]['txt_path'])).is_file()
    assert not load_record(folders[1])['complete']
    assert source_metadata == (folders[1] / 'session.json').read_bytes()
    assert (folders[1] / 'camera.mp4').is_file()
    assert not any((folders[1] / 'processing_results').glob('**/*'))


def _close_check_window(app, window):
    """Drain deferred Qt destruction before a non-event-loop self-check exits."""
    from PyQt6.QtCore import QCoreApplication, QEvent

    window.close()
    # closeEvent can request cancellation and reject closure while a worker is
    # still busy. Never force-delete such a live window/thread during cleanup.
    if not window.isVisible():
        window.deleteLater()
    for _ in range(20):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time.sleep(.02)


def run(output):
    """Verify the installed UI and raw-to-processed contract without a real camera."""
    output = Path(output)
    result = dict(ok=False, edition='processor', data_root=str(DATA_ROOT), resources=str(RESOURCE_ROOT),
                  installer_mode=(RESOURCE_ROOT / 'installer_mode.json').is_file(),
                  portable_mode=(RESOURCE_ROOT / 'portable_mode.json').is_file(), checks=[])
    app = window = None
    try:
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from unittest.mock import patch
        import torch
        import offline
        from PyQt6.QtWidgets import QApplication, QPushButton
        from processor_ui import ProcessorWindow
        from processor_service import scan_sessions, process_record
        from processing_profiles import default_profile
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='processor_check_', dir=DATA_ROOT) as temporary:
            root = Path(temporary)
            window = ProcessorWindow(preferences_root=root / 'preferences')
            window.resize(1280, 860)
            window.show()
            app.processEvents()
            assert window.experiment_button.isChecked() and window.stats_panel.isVisible()
            experiment_buttons = window.main_scroll.widget().findChildren(QPushButton)
            assert all(button.text() not in ('高级参数', '检测设备') for button in experiment_buttons)
            result['checks'].append('Experiment page omits the advanced panel and still auto-detects hardware')
            assert window.video_button.isHidden() and window.compact_video.isHidden()
            assert window.set_video_processing_enabled(True)
            window.video_button.click()
            assert window.video_button.isChecked() and window.video_page.isVisible()
            assert not window.stats_panel.isVisible()
            window.resize(800, 560)
            app.processEvents()
            assert window.compact_video.isChecked() and window.compact_video.isVisible()
            window.compact_experiment.click()
            assert window.compact_experiment.isChecked() and window.main_scroll.isVisible()
            window.resize(1280, 860)
            app.processEvents()
            result['checks'].append('Standalone video page and sidebar/compact navigation')
            assert window.all_time.isChecked() and window.output_hz.value() == 30
            assert window.analysis_slider.startValue() == 0 and window.analysis_slider.maximum() == 720
            window.all_time.setChecked(False)
            window.analysis_start.setValue(12.125)
            window.analysis_end.setValue(432)
            assert window.analysis_slider.startValue() == 12.125 and window.analysis_slider.endValue() == 432
            assert window.analysis_end.text() == '7:12' and window.analysis_duration.value() == 419.875
            window.analysis_end.setValue(18 * 60)
            assert window.analysis_end.value() == 1080 and window.analysis_slider.maximum() == 1080
            window.all_time.setChecked(True)
            window.grab().save(str(output.with_suffix('.png')))
            result['checks'].append('Profile selection, two precise time handles, minute:second editors and full range default')
            check_model_settings(window, app)
            result['checks'].append('Exactly three processing models in settings and all three selectors; AFF-Net mixed restored while historical-only IDs cannot enable removed inference')
            experiment = root / '001' / 'experiment_1' / 'record'
            metadata = make_fixture(experiment, fps=25, native=True)
            check_experiment_models_ui(window, app, scan_sessions(root / '001'), patch)
            result['checks'].append('Experiment selector forwards both FoundationGaze and restored AFF-Net mixed to the processing worker')
            result['checks'].append('Already analyzed records are detected per selected model and are checkable for skipping or reprocessing')
            check_standalone_video(root, window, app, experiment / 'camera.mp4')
            result['checks'].append('Bundled standalone video worker, non-ASCII file paths, native 25 fps and TXT export')
            check_test_processing(root, window, app, patch)
            result['checks'].append('Test data controls, correct-trial labels, two-person batch and group metrics export')
            before = json.loads((experiment / 'session.json').read_text(encoding='utf8'))
            with patch.object(offline, 'Tracker', FixtureTracker):
                completed = process_record(experiment)
            assert completed['complete'] and completed['export_rows'] == 30
            assert Path(completed['analysis_path']) == experiment.parent / 'processed' / 'gc_full'
            assert (experiment / 'camera.mp4').is_file()
            with Path(completed['txt_path']).open(encoding='utf8', newline='') as stream:
                values = list(csv.DictReader(stream, delimiter='\t'))
            assert len(values) == 30 and values[0]['second_frame'] == '0-01'
            assert sum(row['camera_timestamp'] == 'INTERPOLATED' for row in values) == 5
            assert all(row['camera_timestamp'] == 'INTERPOLATED' or row['camera_timestamp'].isdigit() for row in values)
            after = json.loads((experiment / 'session.json').read_text(encoding='utf8'))
            for key in ('config', 'participant', 'calibration'):
                assert before[key] == after[key]
            processed = Path(completed['analysis_path'])
            from experiment_additional import PRODUCTS
            assert {path.name for path in processed.iterdir()} == {
                'session.json', Path(completed['txt_path']).name, 'plots'}
            assert {path.name for path in (processed / 'plots').iterdir()} == {
                'distribution.png', 'gaze_replay.mp4', *PRODUCTS.values()}
            analysis_info = json.loads((processed / 'session.json').read_text(encoding='utf8'))['additional_analysis']
            assert analysis_info['files'] == PRODUCTS
            assert len(scan_sessions(root / '001')) == 1
            result['checks'].append('Native camera timestamps, 30 Hz interpolation markers, signed XY, separated record/processed')
            check_historical_coordinates(root, completed)
            result['checks'].append('Historical AFF-Net coordinate results scan and load without the removed inference weights or any coordinate changes')
            profile = default_profile()
            profile['sampling_hz'] = 60
            with patch.object(offline, 'Tracker', FixtureTracker):
                partial = process_record(experiment, profile=profile, start_s=.2, end_s=.7)
            assert partial['complete'] and partial['export_rows'] == 30
            assert Path(partial['analysis_path']) != processed and Path(completed['txt_path']).is_file()
            assert Path(partial['analysis_path']).parent == processed
            window.show_records(scan_sessions(root / '001'))
            app.processEvents()
            assert window.mapping_table.rowCount() == 1
            assert window.information_path(window.records[0]) == Path(partial['participant_json_path'])
            result['checks'].append('Selected subrange and 60 Hz export preserve earlier analysis and acquisition metadata')
            check_paired_records(root, window, patch, offline)
            result['checks'].append('Paired segments calibrate independently and preserve four acquisition JPEG archives')
            result['checks'].append('Experiment plot-only analysis and paired/single-participant PDF export')
            result['checks'].append('Switching an experiment model refits pre-calibration, preserves previous results and isolates mixed-model pairs')
            result['checks'].append('Experiment table filters by historical model, participant and capture scheme; only visible records are queued')
            result['checks'].append('Experiment scan progress displays its full percentage above a thicker track')
            result['checks'].append('Analysis browser loads earlier results by participant and model with one- and two-record selections')
            check_batch_cancellation(root, patch, offline)
            result['checks'].append('Cancelling a batch removes only unfinished analysis and preserves raw data and completed results')
            check_experiment_models(torch, metadata['config'])
            result['checks'].append('Real CPU forward and model hash validation for gc_full, independent FoundationGaze DINOv2 and restored AFF-Net mixed TorchScript')
        result['ok'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    finally:
        if app is not None and window is not None:
            _close_check_window(app, window)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    return 0 if result['ok'] else 1
