"""The portable folder for experiment visualizations and auxiliary tables."""
from pathlib import Path

from record_layout import _local


PLOT_FOLDER = 'plots'


def experiment_plot_path(folder, name):
    folder = Path(folder).resolve()
    path = _local(folder, f'{PLOT_FOLDER}/{name}')
    return path if path.is_file() else _local(folder, name)


def experiment_plot_folder(folder):
    path = _local(Path(folder).resolve(), PLOT_FOLDER)
    path.mkdir(exist_ok=True)
    return path
