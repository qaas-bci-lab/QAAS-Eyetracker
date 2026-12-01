"""Use a system Chinese font for experiment figures when available."""
from functools import lru_cache
import os
from pathlib import Path


@lru_cache(maxsize=1)
def cjk_plot_font():
    from matplotlib.font_manager import FontProperties, findfont

    windows_font = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
    if windows_font.is_file():
        return FontProperties(fname=windows_font)
    for family in ('Microsoft YaHei', 'Noto Sans CJK SC', 'PingFang SC', 'SimHei'):
        try:
            return FontProperties(fname=findfont(family, fallback_to_default=False))
        except ValueError:
            continue
    return None
