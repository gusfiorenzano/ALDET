"""
Choosing the ALDET data folder (packaged executable only; see app_paths.py).

Imports only Qt and app_paths, so aldet_app.py can ask on first start, before the
interface modules read the data folder.

The dialog offers two plain choices: create a new ALDET folder somewhere, or keep
using an ALDET folder that already exists (one with a Projects/ folder inside).
"""

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

import app_paths

TITLE = "ALDET Data Folder"


def _is_aldet_folder(path: Path) -> bool:
    return (path / "Projects").is_dir()


def _target_for(picked: Path) -> Path:
    """'Create new': a picked folder that already is an ALDET folder is used as is;
    otherwise an ALDET folder is created inside it."""
    if picked.name.lower() == "aldet" or _is_aldet_folder(picked):
        return picked
    return picked / ("ALDET" if not (picked / "ALDET").is_file() else "ALDET Data")


def _existing_for(picked: Path) -> Path:
    """'Use existing': the user may pick the ALDET folder itself or the folder that holds it."""
    if not _is_aldet_folder(picked):
        for name in ("ALDET", "ALDET Data"):
            if _is_aldet_folder(picked / name):
                return picked / name
    return picked


def _suggested_new(current: Path) -> Path:
    """Place offered for a new folder: the suggested one, unless an ALDET folder already lives there."""
    if not _is_aldet_folder(current):
        return current
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "ALDET"


def _option_box(radio: QRadioButton, hint: str, edit: QLineEdit, button: QPushButton) -> QFrame:
    box = QFrame()
    box.setFrameShape(QFrame.StyledPanel)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(6)
    radio.setStyleSheet("font-weight: 700; font-size: 14px;")
    lay.addWidget(radio)
    h = QLabel(hint)
    h.setWordWrap(True)
    h.setContentsMargins(24, 0, 0, 0)
    lay.addWidget(h)
    row = QHBoxLayout()
    row.setContentsMargins(24, 0, 0, 0)
    row.addWidget(edit, 1)
    row.addWidget(button)
    lay.addLayout(row)
    return box


def ask_data_dir(
    parent: Optional[QWidget], current: Path, first_start: bool, missing: Optional[Path] = None
) -> Optional[Path]:
    """Shows the folder chooser; returns the chosen (created and saved) folder, or None if cancelled.

    missing: a folder ALDET used before that no longer exists (it is mentioned, not recreated)."""
    current = Path(current)
    dlg = QDialog(parent)
    dlg.setWindowTitle(TITLE)
    dlg.setMinimumWidth(720)
    v = QVBoxLayout(dlg)
    v.setContentsMargins(22, 20, 22, 18)
    v.setSpacing(12)

    title = QLabel("Welcome to ALDET" if first_start else "Change the ALDET data folder")
    title.setStyleSheet("font-size: 18px; font-weight: 700;")
    v.addWidget(title)
    intro = QLabel(
        "ALDET keeps everything you create — your projects (articles, prompts, results), "
        "API keys and settings — in <b>one folder</b> on your computer. Where should it be?"
    )
    intro.setWordWrap(True)
    v.addWidget(intro)
    if missing is not None:
        warn = QLabel(
            f"<b>The folder ALDET used before was not found:</b><br>{missing}<br>"
            "If it is on a USB stick or external drive, connect it and pick it under "
            "<i>Use a folder I already have</i>. Otherwise, create a new folder."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet("background-color: #78350F; color: #FFFFFF; border-radius: 6px; padding: 8px;")
        v.addWidget(warn)

    rb_new = QRadioButton("Create a new ALDET folder")
    new_edit = QLineEdit(str(_suggested_new(current)))
    btn_new = QPushButton("Choose Place...")
    rb_old = QRadioButton("Use a folder I already have")
    old_edit = QLineEdit()
    old_edit.setPlaceholderText("The ALDET folder (it has a 'Projects' folder inside)")
    btn_old = QPushButton("Choose Folder...")
    group = QButtonGroup(dlg)
    group.addButton(rb_new)
    group.addButton(rb_old)

    v.addWidget(_option_box(
        rb_new, "First time using ALDET? A new folder named ALDET is created in the place you pick.",
        new_edit, btn_new,
    ))
    v.addWidget(_option_box(
        rb_old, "Used ALDET before, or copied its folder from another computer? Pick that folder "
        "and your projects open as they are.", old_edit, btn_old,
    ))

    # An ALDET folder already in the suggested place is preselected; otherwise a new folder is.
    if _is_aldet_folder(current):
        old_edit.setText(str(current))
        rb_old.setChecked(True)
    else:
        rb_new.setChecked(True)

    def _sync() -> None:
        for w in (new_edit, btn_new):
            w.setEnabled(rb_new.isChecked())
        for w in (old_edit, btn_old):
            w.setEnabled(rb_old.isChecked())

    rb_new.toggled.connect(_sync)
    _sync()

    def _browse_new() -> None:
        start = Path(new_edit.text().strip() or str(current))
        picked = QFileDialog.getExistingDirectory(dlg, "Where should the new ALDET folder be created?", str(start.parent))
        if picked:
            new_edit.setText(str(_target_for(Path(picked))))

    def _browse_old() -> None:
        start = old_edit.text().strip() or str(Path.home())
        picked = QFileDialog.getExistingDirectory(dlg, "Choose your existing ALDET folder", start)
        if picked:
            old_edit.setText(str(_existing_for(Path(picked))))

    btn_new.clicked.connect(_browse_new)
    btn_old.clicked.connect(_browse_old)

    hint = QLabel("You can change this later in Files & Error Logs → Change...")
    v.addWidget(hint)

    btns = QHBoxLayout()
    btns.addStretch(1)
    b_cancel = QPushButton("Quit" if first_start else "Cancel")
    b_ok = QPushButton("Continue")
    b_ok.setDefault(True)
    b_ok.setMinimumWidth(140)
    b_ok.setStyleSheet("font-weight: 700; padding: 6px 18px;")
    btns.addWidget(b_cancel)
    btns.addWidget(b_ok)
    v.addLayout(btns)
    b_cancel.clicked.connect(dlg.reject)
    b_ok.clicked.connect(dlg.accept)

    dlg.adjustSize()
    while dlg.exec() == QDialog.Accepted:
        use_old = rb_old.isChecked()
        text = (old_edit if use_old else new_edit).text().strip()
        if not text:
            QMessageBox.warning(dlg, TITLE, "Choose a folder first.")
            continue
        chosen = Path(text).expanduser()
        if not chosen.is_absolute():
            QMessageBox.warning(dlg, TITLE, "Enter a full folder path, or use the Choose button.")
            continue
        if use_old:
            chosen = _existing_for(chosen)
            if not chosen.is_dir():
                QMessageBox.warning(dlg, TITLE, f"This folder does not exist:\n{chosen}")
                continue
            if not _is_aldet_folder(chosen):
                ans = QMessageBox.question(
                    dlg, TITLE,
                    f"No ALDET projects were found in:\n{chosen}\n\n"
                    "(An ALDET folder has a 'Projects' folder inside.)\n\nUse this folder anyway?",
                )
                if ans != QMessageBox.Yes:
                    continue
        try:
            app_paths.save_data_dir(chosen)
        except OSError as exc:
            QMessageBox.warning(dlg, TITLE, f"ALDET cannot write to this folder:\n{chosen}\n\n{exc}\n\nChoose another one.")
            continue
        return chosen.resolve()
    return None
