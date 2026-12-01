"""Validation, matching, and display for the experiment's manual start input."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence


DEFAULT_START_TRIGGER = {'kind': 'right_click', 'key': 'Space'}
START_TRIGGER_KINDS = ('right_click', 'left_click', 'key', 'any_key')
_EXCLUDED_KEYS = {
    Qt.Key.Key_unknown, Qt.Key.Key_Escape, Qt.Key.Key_Shift, Qt.Key.Key_Control,
    Qt.Key.Key_Meta, Qt.Key.Key_Alt, Qt.Key.Key_AltGr,
}
_PORTABLE = QKeySequence.SequenceFormat.PortableText


def normalize_start_trigger(value=None):
    if value is None:
        return dict(DEFAULT_START_TRIGGER)
    if not isinstance(value, dict) or value.get('kind') not in START_TRIGGER_KINDS:
        raise ValueError('请选择有效的实验开始方式。')
    kind = value['kind']
    key = value.get('key', DEFAULT_START_TRIGGER['key'])
    sequence = QKeySequence.fromString(key, _PORTABLE) if isinstance(key, str) else QKeySequence()
    if sequence.count() != 1 or not sequence[0].key() or sequence[0].key() in _EXCLUDED_KEYS:
        if kind == 'key':
            raise ValueError('请指定一个有效按键。Esc 用于结束实验。')
        key = DEFAULT_START_TRIGGER['key']
    else:
        key = sequence.toString(_PORTABLE)
    return {'kind': kind, 'key': key}


def start_trigger_prompt(config):
    kind = config['kind']
    if kind == 'right_click':
        return '点击鼠标右键开始'
    if kind == 'left_click':
        return '点击鼠标左键开始'
    if kind == 'any_key':
        return '按任意键开始'
    sequence = QKeySequence.fromString(config['key'], _PORTABLE)
    display = '空格键' if config['key'] == 'Space' else sequence.toString(QKeySequence.SequenceFormat.NativeText)
    return f'按 {display} 开始' if config['key'] != 'Space' else '按空格键开始'


def matches_start_key(config, event):
    if event.isAutoRepeat() or not event.key() or event.key() in _EXCLUDED_KEYS:
        return False
    if config['kind'] == 'any_key':
        return True
    return (config['kind'] == 'key'
            and QKeySequence(event.keyCombination()).toString(_PORTABLE) == config['key'])


def matches_start_mouse(config, event):
    return ((config['kind'] == 'right_click' and event.button() == Qt.MouseButton.RightButton)
            or (config['kind'] == 'left_click' and event.button() == Qt.MouseButton.LeftButton))
