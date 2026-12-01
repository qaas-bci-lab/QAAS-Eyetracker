"""Blue desktop controls, dialogs, and settings for the capture edition."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QDialog, QFileDialog, QLabel

from settings_layout import SETTINGS_STYLE
from ui_symbols import edition_brand_pixmap


CAPTURE_DESKTOP_STYLE = '''
QDialog { background: #f0f5ff; }
QDialog[plain_fullscreen="true"] { background: transparent; }
QDialog QLabel, QDialog QCheckBox, QDialog QRadioButton { color: #121c51; }
QLabel#HeroTitle, QLabel#SectionTitle, QLabel#CardTitle, QLabel#Title { color: #101e61; }
QLabel#Muted, QLabel#HeroSubtitle, QLabel#FieldGroupTitle { color: #465782; }
QFrame#CaptureDialogCard, QWidget#PersonWorkspace, QFrame#Card {
    background: #fbfcff; border: 1px solid #d3def4; border-radius: 12px;
}
QFrame#Divider { background: #d7e3f8; }
QPushButton, QToolButton {
    color: #121c51; background: #fbfcff; border: 1px solid #becded; border-radius: 9px;
}
QPushButton[quiet="true"] { color: #334b7b; background: #f3f7ff; border-color: #cfdbf1; }
QPushButton:hover:enabled, QPushButton[quiet="true"]:hover:enabled,
QToolButton:hover:enabled { color: #121c51; background: #edf3ff; border-color: #9cb3e6; }
QPushButton:pressed:enabled, QPushButton[quiet="true"]:pressed:enabled,
QToolButton:pressed:enabled { color: #121c51; background: #dce8ff; border-color: #88a2d8; }
QPushButton[primary="true"], QDialogButtonBox QPushButton:default {
    background: #0839ad; border-color: #0839ad; color: #ffffff;
}
QPushButton[primary="true"]:hover:enabled, QDialogButtonBox QPushButton:default:hover:enabled {
    background: #1649bd; border-color: #1649bd; color: #ffffff;
}
QPushButton[primary="true"]:pressed:enabled, QDialogButtonBox QPushButton:default:pressed:enabled {
    background: #062a89; border-color: #062a89; color: #ffffff;
}
QPushButton:disabled, QPushButton[primary="true"]:disabled,
QPushButton[quiet="true"]:disabled, QToolButton:disabled {
    color: #687695; background: #edf1f9; border-color: #dbe3f2;
}
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: #f8faff; border-color: #cfdbf1; color: #121c51;
    selection-background-color: #dce8ff; selection-color: #101e61;
}
QComboBox:hover:enabled, QLineEdit:hover:enabled, QSpinBox:hover:enabled,
QDoubleSpinBox:hover:enabled { background: #ffffff; border-color: #adc2eb; }
QPushButton:focus:enabled, QPushButton[primary="true"]:focus:enabled,
QPushButton[quiet="true"]:focus:enabled, QToolButton:focus:enabled,
QComboBox:focus:enabled, QLineEdit:focus:enabled, QSpinBox:focus:enabled,
QDoubleSpinBox:focus:enabled, QTextEdit:focus:enabled, QPlainTextEdit:focus:enabled {
    border: 2px solid #4877cf;
}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: #edf1f9; border-color: #dbe3f2; color: #687695;
}
QComboBox QAbstractItemView, QTreeView, QTableWidget {
    background: #fbfcff; color: #121c51; border-color: #cad8f3;
    selection-background-color: #dce8ff; selection-color: #101e61;
    alternate-background-color: #f3f7ff;
}
QHeaderView::section { background: #eaf1fd; color: #334b7b; }
QListWidget::item:hover { background: #eef4ff; }
QListWidget::item:selected { background: #dce8ff; color: #101e61; }
QTabBar::tab { color: #465782; }
QTabBar::tab:selected { color: #0839ad; border-bottom-color: #255bd4; }
QProgressBar { background: #dfe9fa; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #255bd4; border-radius: 3px; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background: #bbcdf0; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #8fabe4; }
QToolTip { color: #121c51; background: #fbfcff; border-color: #becded; }
'''


CAPTURE_SETTINGS_STYLE = SETTINGS_STYLE + '''
QDialog#EyeSettings {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #f1f5ff, stop:1 #e5edfc);
}
QDialog#EyeSettings QWidget#SettingsPage { background: transparent; }
QDialog#EyeSettings QScrollArea { background: transparent; border: none; }
QDialog#EyeSettings QFrame#SettingsNavigation {
    background: #e8effd; border: 1px solid #cfdcf6; border-radius: 12px;
}
QDialog#EyeSettings QFrame#SettingsGroup, QDialog#EyeSettings QFrame#Card {
    background: #fbfcff; border: 1px solid #d3def4; border-radius: 12px;
}
QDialog#EyeSettings QLabel { color: #121c51; }
QDialog#EyeSettings QLabel#SettingsHeading { color: #101e61; }
QDialog#EyeSettings QLabel#CaptureCameraPreview {
    background: #eaf0fd; border-radius: 8px; color: #465782;
}
QDialog#EyeSettings QLabel#CaptureSchemeThumbnail {
    background: #eaf0fd; border: 1px solid #d3def4; border-radius: 8px; color: #465782;
}
QDialog#EyeSettings QListWidget#SchemeList {
    background: #f3f7ff; border-color: #cfdcf6; color: #121c51;
}
QDialog#EyeSettings QListWidget#SchemeList::item:hover {
    background: #eef4ff; border-color: #d3def4;
}
QDialog#EyeSettings QListWidget#SchemeList::item:selected {
    background: #dce8ff; border-color: #a9c1ee; color: #103e9f;
}
QDialog#EyeSettings QListWidget#SchemeList:focus { border-color: #4877cf; }
QDialog#EyeSettings QPushButton {
    background: #fbfcff; border-color: #becded; color: #121c51;
}
QDialog#EyeSettings QPushButton:hover:enabled {
    background: #edf3ff; border-color: #9cb3e6;
}
QDialog#EyeSettings QPushButton:pressed:enabled {
    background: #dce8ff; border-color: #88a2d8;
}
QDialog#EyeSettings QPushButton:disabled {
    background: #edf1f9; border-color: #dbe3f2; color: #687695;
}
QDialog#EyeSettings QPushButton[primary="true"] {
    background: #0839ad; border-color: #0839ad; color: #ffffff;
}
QDialog#EyeSettings QPushButton[primary="true"]:hover:enabled {
    background: #1649bd; border-color: #1649bd;
}
QDialog#EyeSettings QPushButton[primary="true"]:pressed:enabled {
    background: #062a89; border-color: #062a89;
}
QDialog#EyeSettings QPushButton[primary="true"]:disabled {
    background: #dbe3f5; border-color: #cad6ef; color: #687695;
}
QDialog#EyeSettings QPushButton#SettingsNav {
    background: transparent; border-color: transparent; color: #334b7b;
}
QDialog#EyeSettings QPushButton#SettingsNav:checked {
    background: #ffffff; border-color: #a9c1ee; color: #103e9f;
}
QDialog#EyeSettings QPushButton#SettingsNav:hover:!checked {
    background: #f5f8ff; border-color: #cfdbf4;
}
QDialog#EyeSettings QPushButton#SettingsNav:pressed {
    background: #dce8ff; border-color: #a9c1ee;
}
QDialog#EyeSettings QPushButton:focus:enabled,
QDialog#EyeSettings QPushButton#SettingsNav:focus:enabled,
QDialog#EyeSettings QPushButton[primary="true"]:focus:enabled {
    border: 2px solid #4877cf;
}
QDialog#EyeSettings QComboBox, QDialog#EyeSettings QLineEdit,
QDialog#EyeSettings QSpinBox, QDialog#EyeSettings QDoubleSpinBox {
    background: #f8faff; border: 1px solid #cfdbf1; color: #121c51;
    selection-background-color: #dce8ff; selection-color: #101e61;
}
QDialog#EyeSettings QComboBox:hover:enabled, QDialog#EyeSettings QLineEdit:hover:enabled,
QDialog#EyeSettings QSpinBox:hover:enabled, QDialog#EyeSettings QDoubleSpinBox:hover:enabled {
    background: #ffffff; border-color: #adc2eb;
}
QDialog#EyeSettings QComboBox:focus:enabled, QDialog#EyeSettings QLineEdit:focus:enabled,
QDialog#EyeSettings QSpinBox:focus:enabled, QDialog#EyeSettings QDoubleSpinBox:focus:enabled {
    background: #ffffff; border: 2px solid #4877cf;
}
QDialog#EyeSettings QComboBox:disabled, QDialog#EyeSettings QLineEdit:disabled,
QDialog#EyeSettings QSpinBox:disabled, QDialog#EyeSettings QDoubleSpinBox:disabled {
    background: #edf1f9; border-color: #dbe3f2; color: #687695;
}
QDialog#EyeSettings QComboBox QAbstractItemView {
    background: #ffffff; color: #121c51; border: 1px solid #cad8f3;
    selection-background-color: #dce8ff; selection-color: #101e61;
}
QDialog#EyeSettings QProgressBar { background: #dfe9fa; border: 0; }
QDialog#EyeSettings QProgressBar::chunk { background: #255bd4; }
QDialog#EyeSettings QScrollBar::handle:vertical { background: #bbcdf0; }
QDialog#EyeSettings QScrollBar::handle:vertical:hover { background: #8fabe4; }
QDialog#EyeSettings QSlider::groove:horizontal { background: #d6e2f6; }
QDialog#EyeSettings QSlider::sub-page:horizontal { background: #3463c8; }
QDialog#EyeSettings QSlider::handle:horizontal { border-color: #4877cf; }
QDialog#EyeSettings QSlider::sub-page:horizontal:disabled { background: #ccd8ee; }
QDialog#EyeSettings QSlider::handle:horizontal:disabled {
    background: #edf1f9; border-color: #b9c7e3;
}
'''


def apply_capture_application_style(application):
    palette = application.palette()
    for role, color in (
        (QPalette.ColorRole.Window, '#f0f5ff'),
        (QPalette.ColorRole.WindowText, '#121c51'),
        (QPalette.ColorRole.Text, '#121c51'),
        (QPalette.ColorRole.ButtonText, '#121c51'),
        (QPalette.ColorRole.Highlight, '#255bd4'),
        (QPalette.ColorRole.HighlightedText, '#ffffff'),
        (QPalette.ColorRole.AlternateBase, '#f3f7ff'),
    ):
        palette.setColor(role, QColor(color))
    application.setPalette(palette)
    application.setStyleSheet(application.styleSheet() + CAPTURE_DESKTOP_STYLE)


def apply_capture_settings_style(dialog):
    """Use the settings layout's compact geometry with matching blue controls."""
    preview = getattr(dialog, 'preview', None)
    if isinstance(preview, QLabel):
        preview.setObjectName('CaptureCameraPreview')
        preview.setStyleSheet('')
    dialog.setStyleSheet(CAPTURE_SETTINGS_STYLE)


def apply_capture_dialog_titlebar(titlebar):
    titlebar.setObjectName('CaptureDialogTitleBar')
    titlebar.setStyleSheet('QLabel { background: transparent; }')
    artwork = edition_brand_pixmap('logo_r1.png', 28, 28)
    for label in titlebar.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly):
        if label.pixmap().isNull():
            label.setStyleSheet('color:#101e61; font-size:15px; font-weight:600;')
        elif not artwork.isNull():
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setPixmap(artwork)


def choose_capture_path(parent, title, directory='', name_filter=None):
    """Run a Qt picker so capture file and folder dialogs use the same chrome."""
    from window_chrome import install_chrome

    dialog = QFileDialog(parent)
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.setWindowTitle(title)
    if directory:
        dialog.setDirectory(directory)
    if name_filter is None:
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        dialog.setLabelText(QFileDialog.DialogLabel.FileName, '文件夹')
    else:
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilter(name_filter)
        dialog.setLabelText(QFileDialog.DialogLabel.FileName, '文件名')
    dialog.setLabelText(QFileDialog.DialogLabel.LookIn, '位置')
    dialog.setLabelText(QFileDialog.DialogLabel.FileType, '文件类型')
    dialog.setLabelText(QFileDialog.DialogLabel.Accept, '选择')
    dialog.setLabelText(QFileDialog.DialogLabel.Reject, '取消')
    install_chrome(dialog, resizable=False)
    try:
        return dialog.selectedFiles()[0] if dialog.exec() == QDialog.DialogCode.Accepted else ''
    finally:
        dialog.deleteLater()
