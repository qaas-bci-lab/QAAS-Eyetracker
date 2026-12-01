"""Discover verified experiment outputs by acquisition and actual processing model."""
from __future__ import annotations

import csv
import os
from pathlib import Path

from model_runtime import is_model_result_id
from processor_service import PROCESSING_PENDING_MARKER, _linked, _processing_root, _record_folder, processed_folder
from record_layout import _json, _local, _verify_coordinates, experiment_segment, read_result


_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, csv.Error)


def _result_dirs(source):
    """Visit documented layouts only, including flat results from older releases."""
    yield source, None
    base = _processing_root(source)
    if _linked(base) or not base.is_dir():
        return
    yield base, None
    for child in base.iterdir():
        if _linked(child) or not child.is_dir():
            continue
        if child.name.startswith('analysis_'):
            yield child, None
        elif is_model_result_id(child.name):
            yield child, child.name
            for run in child.glob('analysis_*'):
                if run.is_dir() and not _linked(run):
                    yield run, child.name


def _belongs_to_source(folder, metadata, source, recorded):
    if folder == source:
        return True
    hint = metadata.get('source_record')
    if hint is not None:
        if not isinstance(hint, str) or Path(hint).is_absolute():
            return False
        if Path(os.path.normpath(folder / hint.replace('\\', '/'))) != source:
            return False
    for key in ('participant', 'created_local', 'experiment_session_id', 'segment_index', 'calibration_id'):
        if key in metadata and key in recorded and metadata[key] != recorded[key]:
            return False
    return True


def _candidate(folder, expected_model, source, recorded, latest, row):
    folder = _record_folder(folder)
    if folder != latest and (folder / PROCESSING_PENDING_MARKER).exists():
        return None
    metadata = recorded if folder == source else _json(_local(folder, 'session.json'))
    if not _belongs_to_source(folder, metadata, source, recorded):
        return None
    result = metadata.get('result') if 'result' in metadata else read_result(folder)
    if not isinstance(result, dict) or result.get('mode') != 'experiment':
        return None
    # A staged historical attempt can have a verified TXT before publishing its
    # replay and completing. Do not let a failed attempt mask an older result.
    if (folder != source and folder != latest and (folder / 'camera.mp4').is_file()
            and not metadata.get('visualization') and not result.get('video_created')):
        return None
    result_model = result.get('model_id')
    metadata_model = metadata.get('model_id')
    actual_model = result_model or metadata_model or row.get('acquisition_model_id') or row.get('model_id')
    if (not isinstance(actual_model, str) or not actual_model
            or result_model and metadata_model and result_model != metadata_model
            or expected_model and actual_model != expected_model):
        return None
    data = _verify_coordinates(folder, result)
    from experiment_visuals import visual_products

    visuals = visual_products(folder)
    person = metadata.get('participant') or recorded.get('participant') or {}
    details = row | experiment_segment(recorded | metadata) | {
        'path': str(source), 'analysis_path': str(folder), 'model_id': actual_model,
        'model_name': result.get('model_name') or metadata.get('model_name') or '',
        'participant_id': str(person.get('participant_id') or row.get('participant_id') or '').strip(),
        'name': str(person.get('name') or row.get('name') or '').strip(),
        'created': str(metadata.get('created_local') or row.get('created') or source.name),
        'complete': True, 'txt_path': str(data), 'participant_json_path': str(folder / 'session.json'),
        'export_rows': result['export_rows'], 'visuals_complete': visuals is not None,
    }
    for key in ('distribution_path', 'video_path', 'poster_path'):
        details[key] = visuals[key] if visuals else ''
    return (folder == latest, data.stat().st_mtime_ns, str(folder)), details


def discover_analysis_records(records):
    """Return each acquisition's most recent verified result for each available model."""
    outputs = []
    seen = set()
    for row in records:
        try:
            source = _record_folder(row['path'])
            if source in seen:
                continue
            seen.add(source)
            recorded = _json(_local(source, 'session.json'))
        except _READ_ERRORS:
            continue
        try:
            latest = processed_folder(source, recorded)
        except _READ_ERRORS:
            latest = None
        choices = {}
        try:
            for folder, expected_model in _result_dirs(source):
                try:
                    candidate = _candidate(folder, expected_model, source, recorded, latest, row)
                except _READ_ERRORS:
                    continue
                if candidate is None:
                    continue
                rank, details = candidate
                model = details['model_id']
                if model not in choices or rank > choices[model][0]:
                    choices[model] = rank, details
        except OSError:
            pass
        outputs.extend(details for _, details in choices.values())
    return sorted(outputs, key=lambda row: (row['created'], row['path'], row['model_id']), reverse=True)

