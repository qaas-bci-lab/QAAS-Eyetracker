"""Model catalog and local model import in the processor's settings."""
import json
import re
from pathlib import Path

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit,
    QProgressBar, QScrollArea, QVBoxLayout, QWidget,
)

from ui_components import button, label


TEMPLATE_LABELS = {
    'affnet': 'AFF-Net',
    'faze': 'FAZE',
    'custom': '自定义 TorchScript',
}

TEMPLATE_INPUTS = {
    'affnet': ('左眼 [N, 3, 112, 112]，右眼 [N, 3, 112, 112]\n'
               '人脸 [N, 3, 224, 224]，裁剪框 [N, 12]'),
    'faze': ('双眼图 image_a [N, 3, 64, 256]\n'
             'R_gaze_a [N, 3, 3]，R_head_a [N, 3, 3]'),
}

TEMPLATE_OUTPUTS = {
    'affnet': '[N, 2]  相机参考坐标（cm，Y 向上）',
    'faze': '[N, 3]  gaze_a_hat 三维视线方向（归一化相机坐标）',
}

TEMPLATE_HELP = {
    'affnet': ('RGB，像素缩放到 [0, 1]。右眼水平翻转。裁剪框按人脸、左眼、右眼提供，'
               '每个框依次为归一化的宽、高、左上角 X、Y。'),
    'faze': ('RGB，双眼图先做透视校正和亮度均衡，像素缩放到 [-1, 1]。'
             '推理时传入两个单位旋转矩阵。'),
}

IMAGE_RANGES = (('[0, 1]', 'zero_one'), ('[-1, 1]', 'minus_one_one'), ('[0, 255]', 'zero_255'))

OUTPUT_TYPES = (
    ('screen_pixels', '屏幕像素（X 向右，Y 向下）', 2),
    ('screen_normalized', '屏幕归一化坐标（屏幕左上为原点）', 2),
    ('camera_xy_cm', '相机参考坐标（cm，Y 向上）', 2),
    ('gaze_vector', '三维视线方向（相机坐标系）', 3),
    ('pitch_yaw_deg', '俯仰角、偏航角（度）', 2),
    ('pitch_yaw_rad', '俯仰角、偏航角（弧度）', 2),
)

SCRIPT_HELP = (
    '定义 preprocess(frame_bgr, config)。输入是 OpenCV 的 BGR 视频帧和当前处理几何配置。\n\n'
    '返回字典，inputs 为按模型参数顺序排列的 NumPy 数组或 Torch 张量。'
    '每个输入为 float32，且省略批次维。例如声明 [N, 3, 224, 224] 时，脚本返回 [3, 224, 224]。\n\n'
    '三维向量或角度输出还要求字典中有 eye_origin_mm，表示相机坐标系中的眼位 (X, Y, Z)，单位 mm。'
    '相机坐标的 X 向右、Y 向下、Z 向前，向量从眼睛指向屏幕。俯仰和偏航的正向分别为下和右，'
    '两角为零时指向 -Z。\n\n'
    '二维坐标也可附带 eye_origin_mm，供测试处理计算角度误差。'
)

SCRIPT_TEMPLATE_HELP = {
    'affnet': '按左眼、右眼、整脸、裁剪框的顺序返回四个输入，裁剪框长度为 12。',
    'faze': ('只返回双眼图 [3, 64, 256]，旋转矩阵由程序传给 DT-ED。'
             '如脚本改变了几何归一化，可提供 eye_origin_mm 和 normalized_rotation。'
             '后者是从相机坐标系转换到归一化坐标系的 3×3 旋转矩阵。'),
}


def _output_label(output_type):
    caption, size = next((caption, size) for key, caption, size in OUTPUT_TYPES if key == output_type)
    return f'[N, {size}]  {caption}'


def _shape_label(shapes):
    return '\n'.join('[' + ', '.join('N' if dim is None else str(dim) for dim in shape) + ']' for shape in shapes)


def _read_shapes(text):
    try:
        shapes = json.loads(re.sub(r'(?<=[\[,\s])N(?=[\s,\]])', '"N"', text))
    except json.JSONDecodeError as error:
        raise ValueError('请输入形如 [[N, 3, 224, 224]] 的输入 shape。') from error
    if isinstance(shapes, list) and shapes and not isinstance(shapes[0], list):
        shapes = [shapes]
    if not isinstance(shapes, list) or not shapes or any(not isinstance(shape, list) or not shape for shape in shapes):
        raise ValueError('请输入形如 [[N, 3, 224, 224]] 的输入 shape。')
    return shapes


def _form():
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setVerticalSpacing(10)
    form.setHorizontalSpacing(16)
    return form


def _value_label(*, selectable=False):
    value = label(wrap=True)
    value.setTextFormat(Qt.TextFormat.PlainText)
    if selectable:
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return value


class ModelSettingsPage(QWidget):
    models_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(14)
        top = QHBoxLayout()
        self.models = QComboBox()
        self.models.setAccessibleName('处理模型')
        self.models.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        top.addWidget(self.models, 1)
        layout.addLayout(top)
        details = _form()
        self.family = _value_label()
        self.weight = _value_label(selectable=True)
        self.script = _value_label(selectable=True)
        self.inputs = _value_label(selectable=True)
        self.output = _value_label(selectable=True)
        self.preprocessing = _value_label()
        for caption, field in (
            ('类型', self.family), ('模型文件', self.weight), ('预处理', self.script),
            ('输入 shape', self.inputs), ('输出 shape', self.output), ('输入规则', self.preprocessing),
        ):
            details.addRow(caption, field)
        layout.addLayout(details)
        layout.addStretch()
        self.models.currentIndexChanged.connect(self.update_details)
        self.reload_models()

    def reload_models(self, selected=None):
        from model_runtime import DEFAULT_PROCESSING_MODEL_ID, model_choices

        active = selected or self.models.currentData()
        self.imported = {}
        self.models.blockSignals(True)
        self.models.clear()
        for model_id, name in model_choices():
            self.models.addItem(name, model_id)
        index = self.models.findData(active)
        self.models.setCurrentIndex(index if index >= 0 else self.models.findData(DEFAULT_PROCESSING_MODEL_ID))
        self.models.blockSignals(False)
        self.update_details()

    def update_details(self):
        from model_runtime import model_family

        model_id = self.models.currentData()
        if not model_id:
            return
        if model_id == 'foundation_gaze_dinov2':
            self.family.setText('FoundationGaze / DINOv2（内置）')
            self.weight.setText('FoundationGaze 权重')
            self.weight.setToolTip('')
            self.script.setText('内置专用预处理')
            self.script.setToolTip('')
            self.inputs.setText('由 FoundationGaze 专用适配器提供')
            self.output.setText('转换为屏幕坐标的视线估计')
            self.preprocessing.setText('FoundationGaze / DINOv2 模型输入协议')
            return
        model = self.imported.get(model_id)
        family = model.family if model else ('affnet' if model_family(model_id) == 'AFF-Net' else 'faze')
        self.family.setText(TEMPLATE_LABELS[family] + (f'（版本 {model.version}）' if model else '（内置）'))
        self.weight.setText('DT-ED 权重' if family == 'faze' else 'TorchScript')
        self.weight.setToolTip(str(model.weight_path) if model else '')
        script = model.preprocess_path if model else None
        self.script.setText('自定义 Python 脚本' if script else ('整帧缩放' if family == 'custom' else '内置预处理'))
        self.script.setToolTip(str(script) if script else '')
        if family == 'custom':
            contract = model.contract
            self.inputs.setText(_shape_label(contract['input_shapes']))
            output = _output_label(contract['output_type'])
            if contract['output_key']:
                output += f"（{contract['output_key']}）"
            self.output.setText(output)
            value_range = next(label for label, key in IMAGE_RANGES if key == contract['input_range'])
            self.preprocessing.setText('由预处理脚本生成' if script else
                                       f"{contract['input_layout'].upper()} / {contract['input_color'].upper()} / {value_range}"
                                       '\n无眼位，仅计算位置误差。')
        else:
            self.inputs.setText(TEMPLATE_INPUTS[family])
            self.output.setText(TEMPLATE_OUTPUTS[family])
            self.preprocessing.setText(SCRIPT_TEMPLATE_HELP[family] if script else TEMPLATE_HELP[family])

class _ImportWorker(QThread):
    def __init__(self, arguments, parent=None):
        super().__init__(parent)
        self.arguments = arguments
        self.model = None
        self.error = None

    def run(self):
        try:
            from model_registry import import_model

            self.model = import_model(**self.arguments)
        except (Exception, SystemExit) as error:
            self.error = str(error) or type(error).__name__


class AddModelDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('添加模型')
        self.resize(580, 520)
        self.model = None
        self.worker = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.form = _form()
        self.form.setContentsMargins(0, 0, 4, 0)
        self.body.setLayout(self.form)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)

        self.name = QLineEdit()
        self.name.setPlaceholderText('在处理页面显示的名称')
        self.form.addRow('模型名称', self.name)
        self.family = QComboBox()
        for family, caption in TEMPLATE_LABELS.items():
            self.family.addItem(caption, family)
        self.form.addRow('模型类型', self.family)
        self.version = QLineEdit('1')
        self.form.addRow('模型版本', self.version)
        self.weights, _ = self._file_row('模型权重', self._pick_weights)
        self.preprocess, self.script_row = self._file_row('预处理 Python', self._pick_preprocess)
        self.script_row.addWidget(button('接口', self.show_script_help))

        self.inputs = _value_label(selectable=True)
        self.output = _value_label(selectable=True)
        self.preprocessing = _value_label()
        self.form.addRow('输入 shape', self.inputs)
        self.form.addRow('输出 shape', self.output)
        self.custom_shapes = QLineEdit('[[N, 3, 224, 224]]')
        self.custom_shapes.setToolTip('按模型输入参数的顺序填写，N 为批次维。')
        self.form.addRow('输入 shape', self.custom_shapes)
        self.output_type = QComboBox()
        for key, caption, _ in OUTPUT_TYPES:
            self.output_type.addItem(caption, key)
        self.form.addRow('输出坐标约定', self.output_type)
        self.custom_output_shape = _value_label(selectable=True)
        self.form.addRow('输出 shape', self.custom_output_shape)
        self.output_key = QLineEdit()
        self.output_key.setPlaceholderText('模型返回字典时填写')
        self.form.addRow('输出键', self.output_key)
        self.image_controls = QHBoxLayout()
        self.input_layout = self._combo('图像维度顺序', (('NCHW', 'nchw'), ('NHWC', 'nhwc')))
        self.input_color = self._combo('图像颜色顺序', (('RGB', 'rgb'), ('BGR', 'bgr')))
        self.input_range = self._combo('像素值范围', IMAGE_RANGES)
        for choice in (self.input_layout, self.input_color, self.input_range):
            self.image_controls.addWidget(choice, 1)
        self.form.addRow('整帧输入规则', self.image_controls)
        self.form.addRow(self.preprocessing)
        self.trust = QCheckBox('我信任所选模型与预处理代码，并允许程序运行')
        self.trust.setToolTip('只添加自己制作或来自可信来源的文件。导入验证会加载模型和所选脚本。')
        self.form.addRow(self.trust)

        self.status = label(wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.hide()
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName('正在验证并添加模型')
        self.progress.hide()
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel = button('取消', self.reject)
        self.submit = button('验证并添加', self.submit_model, primary=True)
        self.submit.setDefault(True)
        actions.addWidget(self.cancel)
        actions.addWidget(self.submit)
        layout.addLayout(actions)
        self.family.currentIndexChanged.connect(self.update_template)
        self.weights.textChanged.connect(self._selected_file_changed)
        self.preprocess.textChanged.connect(self._selected_file_changed)
        self.preprocess.textChanged.connect(self.update_custom_input)
        self.output_type.currentIndexChanged.connect(self.update_custom_input)
        self.update_template()

    def _combo(self, name, options):
        choice = QComboBox()
        choice.setAccessibleName(name)
        choice.setToolTip(name)
        for caption, value in options:
            choice.addItem(caption, value)
        return choice

    def _file_row(self, title, callback):
        path = QLineEdit()
        path.setAccessibleName(title)
        row = QHBoxLayout()
        row.addWidget(path, 1)
        row.addWidget(button('选择文件', callback))
        self.form.addRow(title, row)
        return path, row

    def _pick_weights(self):
        options = ('DT-ED 权重 (*.pt *.pth *.pth.tar)' if self.family.currentData() == 'faze'
                   else 'TorchScript 模型 (*.ts *.pt *.pth *.torchscript)')
        self._select_file(self.weights, '选择模型权重', options)

    def _pick_preprocess(self):
        self._select_file(self.preprocess, '选择预处理 Python 文件', 'Python 脚本 (*.py)')

    def _select_file(self, field, title, filters):
        start = str(Path(field.text().strip()).expanduser().parent) if field.text().strip() else ''
        selected, _ = QFileDialog.getOpenFileName(self, title, start, filters)
        if selected:
            field.setText(selected)

    def _selected_file_changed(self):
        self.trust.setChecked(False)

    def update_template(self):
        family = self.family.currentData()
        custom = family == 'custom'
        self.inputs.setText(TEMPLATE_INPUTS.get(family, ''))
        self.output.setText(TEMPLATE_OUTPUTS.get(family, ''))
        for field in (self.inputs, self.output):
            self.form.setRowVisible(field, not custom)
        for field in (self.custom_shapes, self.output_type, self.custom_output_shape, self.output_key):
            self.form.setRowVisible(field, custom)
        self.weights.setPlaceholderText('选择 DT-ED 权重' if family == 'faze' else '选择导出的 TorchScript 模型')
        self.preprocess.setPlaceholderText('可选，留空时直接缩放原图' if custom else '可选，留空时使用内置预处理')
        self.update_custom_input()
        self.trust.setChecked(False)

    def update_custom_input(self):
        family = self.family.currentData()
        custom = family == 'custom'
        scripted = bool(self.preprocess.text().strip())
        self.form.setRowVisible(self.image_controls, custom and not scripted)
        if custom:
            output_type = self.output_type.currentData()
            self.custom_output_shape.setText(_output_label(output_type))
            if scripted:
                self.preprocessing.setText('脚本负责裁剪、像素缩放和其他输入。')
            elif output_type in ('gaze_vector', 'pitch_yaw_deg', 'pitch_yaw_rad'):
                self.preprocessing.setText('方向输出需要预处理脚本提供每帧眼位。')
            else:
                self.preprocessing.setText('整帧缩放为指定尺寸。测试数据需要脚本提供眼位才能计算角度误差。')
        else:
            self.preprocessing.setText(SCRIPT_TEMPLATE_HELP[family] if scripted else TEMPLATE_HELP[family])

    def show_script_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('预处理脚本接口')
        dialog.resize(460, 290)
        layout = QVBoxLayout(dialog)
        content = _value_label(selectable=True)
        family = self.family.currentData()
        template = SCRIPT_TEMPLATE_HELP.get(family)
        content.setText(SCRIPT_HELP + (f'\n\n{template}' if template else ''))
        layout.addWidget(content, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button('关闭', dialog.accept, primary=True))
        layout.addLayout(actions)
        dialog.exec()

    def _arguments(self):
        name = self.name.text().strip()
        if not name:
            raise ValueError('请输入模型名称。')
        weights = self.weights.text().strip()
        if not weights or not Path(weights).expanduser().is_file():
            raise ValueError('请选择有效的模型权重文件。')
        family = self.family.currentData()
        preprocess = self.preprocess.text().strip()
        if preprocess and not Path(preprocess).expanduser().is_file():
            raise ValueError('请选择有效的预处理 Python 文件。')
        if not self.trust.isChecked():
            raise ValueError('请确认信任所选文件后再运行验证。')
        contract = None
        if family == 'custom':
            contract = dict(input_shapes=_read_shapes(self.custom_shapes.text()),
                            output_type=self.output_type.currentData(), output_key=self.output_key.text().strip(),
                            input_layout=self.input_layout.currentData(), input_color=self.input_color.currentData(),
                            input_range=self.input_range.currentData())
        return dict(name=name, family=family, weights=Path(weights).expanduser(), contract=contract,
                    preprocess=Path(preprocess).expanduser() if preprocess else None,
                    version=self.version.text().strip() or '1')

    def submit_model(self):
        if self.worker is not None:
            return
        try:
            arguments = self._arguments()
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            self.status.show()
            return
        self.body.setEnabled(False)
        self.cancel.setEnabled(False)
        self.submit.setEnabled(False)
        self.status.setText('正在验证并添加模型')
        self.status.show()
        self.progress.show()
        self.worker = _ImportWorker(arguments, self)
        self.worker.finished.connect(self._finished_import)
        self.worker.start()

    def _finished_import(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if worker.error is None and worker.model is not None:
            self.model = worker.model
            self.accept()
            return
        self.body.setEnabled(True)
        self.cancel.setEnabled(True)
        self.submit.setEnabled(True)
        self.progress.hide()
        self.status.setText(worker.error or '无法添加模型。')

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
            return
        super().closeEvent(event)
