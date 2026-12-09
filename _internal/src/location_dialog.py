"""
Choosing the ALDET data folder (packaged executable only; see app_paths.py).

Imports only Qt and app_paths, so aldet_app.py can ask on first start, before the
interface modules read the data folder.
"""

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import app_paths


def _target_for(picked: Path) -> Path:
    """A picked folder that already is an ALDET folder is used as is; otherwise ALDET/ is created inside it."""
    if picked.name.lower() == "aldet" or (picked / "Projects").is_dir():
        return picked
    return picked / ("ALDET" if not (picked / "ALDET").is_file() else "ALDET Data")


def ask_data_dir(parent: Optional[QWidget], current: Path, first_start: bool) -> Optional[Path]:
    """Shows the folder chooser; returns the chosen (created and saved) folder, or None if cancelled."""
    dlg = QDialog(parent)
    dlg.setWindowTitle("ALDET Data Folder")
    dlg.resize(680, 230)
    v = QVBoxLayout(dlg)
    v.setContentsMargins(20, 18, 20, 16)
    v.setSpacing(10)
    intro = QLabel(
        ("<b>Welcome to ALDET.</b> " if first_start else "")
        + "Choose where ALDET keeps your projects (articles, prompts, results), API keys and settings. "
        "The program file itself holds no data, so you can update it without losing anything."
    )
    intro.setWordWrap(True)
    v.addWidget(intro)

    row = QHBoxLayout()
    path_edit = QLineEdit(str(current))
    btn_browse = QPushButton("Browse...")
    row.addWidget(path_edit, 1)
    row.addWidget(btn_browse)
    v.addLayout(row)
    hint = QLabel("Browse picks the place; an ALDET folder is created there.")
    hint.setObjectName("Muted")
    v.addWidget(hint)
    v.addStretch(1)

    btns = QHBoxLayout()
    btns.addStretch(1)
    b_cancel = QPushButton("Quit" if first_start else "Cancel")
    b_ok = QPushButton("Use This Folder")
    b_ok.setObjectName("PrimaryBtn")
    b_ok.setDefault(True)
    btns.addWidget(b_cancel)
    btns.addWidget(b_ok)
    v.addLayout(btns)

    def _browse() -> None:
        start = Path(path_edit.text().strip() or str(current))
        picked = QFileDialog.getExistingDirectory(dlg, "Where should the ALDET folder be?", str(start.parent))
        if picked:
            path_edit.setText(str(_target_for(Path(picked))))

    btn_browse.clicked.connect(_browse)
    b_cancel.clicked.connect(dlg.reject)
    b_ok.clicked.connect(dlg.accept)

    while dlg.exec() == QDialog.Accepted:
        chosen = Path(path_edit.text().strip()).expanduser()
        if not chosen.is_absolute():
            QMessageBox.warning(dlg, "ALDET Data Folder", "Enter a full folder path, or use Browse...")
            continue
        try:
            app_paths.save_data_dir(chosen)
        except OSError as exc:
            QMessageBox.warning(dlg, "ALDET Data Folder", f"ALDET cannot write to this folder:\n{chosen}\n\n{exc}\n\nChoose another one.")
            continue
        return chosen.resolve()
    return None
