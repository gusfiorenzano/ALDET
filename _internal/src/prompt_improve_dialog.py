"""
ALDET · "Improve Prompt with AI" (from Column Accuracy): the AI proposes better rules for the
weakest columns; the researcher reviews each one (old rule vs proposed rule, editable, with a
checkbox) and the accepted ones are written into the prompt (prompt_improver).
"""

from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
    QProgressDialog, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import aldet_shared
import launcher
import prompt_improver
from aldet_shared import redact_secrets

RECORDS_LABEL = "(records / rows)"
_RUNNING: List[QThread] = []  # requests cancelled by the user, kept alive until they end


class _SuggestThread(QThread):
    done = Signal(object, object)  # (result dict or None, error or None)

    def __init__(self, settings: Dict[str, Any], request: str, columns: List[str]) -> None:
        super().__init__()
        self.settings, self.request, self.columns = dict(settings), request, list(columns)

    def run(self) -> None:
        try:
            self.done.emit(prompt_improver.suggest(self.settings, self.request, self.columns), None)
        except Exception as e:  # shown in the GUI thread
            self.done.emit(None, e)


class RuleReviewDialog(QDialog):
    """One row per proposal: checkbox | column | current rule | proposed rule (editable) | why."""

    def __init__(self, prompt_path: Path, proposals: Dict[str, Any], current: Dict[str, str],
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Improve Prompt with AI — {prompt_path.name}")
        self.resize(1200, 640)
        lay = QVBoxLayout(self)
        info = QLabel(
            f"The AI proposes these rules for <b>{prompt_path.name}</b>, from the errors and notes of your audit. "
            "Tick the ones to keep (you can edit the proposed text first), then click <b>Apply Selected Rules</b>. "
            "The prompt is rebuilt with them; run a new pilot extraction to check they help."
        )
        info.setTextFormat(Qt.RichText)
        info.setWordWrap(True)
        lay.addWidget(info)

        items = [(p["column"], current.get(p["column"], ""), p["rule"], p.get("why", "")) for p in proposals["columns"]]
        items += [(RECORDS_LABEL, "(new special case)", p["rule"], p.get("why", "")) for p in proposals["row_rules"]]
        self.tbl = QTableWidget(len(items), 5)
        self.tbl.setHorizontalHeaderLabels(["Use", "Column", "Current rule", "Proposed rule (editable)", "Why"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setWordWrap(True)
        self.tbl.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                 | QAbstractItemView.AnyKeyPressed)
        for r, (col, old, new, why) in enumerate(items):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked)
            self.tbl.setItem(r, 0, chk)
            for c, text in ((1, col), (2, old), (4, why)):
                it = QTableWidgetItem(text)
                it.setFlags(Qt.ItemIsEnabled)
                it.setToolTip(text)
                self.tbl.setItem(r, c, it)
            it = QTableWidgetItem(new)
            it.setToolTip("Double-click to edit before applying.")
            self.tbl.setItem(r, 3, it)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.Interactive)
        self.tbl.setColumnWidth(1, 180)
        self.tbl.setColumnWidth(4, 220)
        self.tbl.resizeRowsToContents()
        self.tbl.itemChanged.connect(lambda _it: self._update_apply())
        lay.addWidget(self.tbl, 1)

        btns = QHBoxLayout()
        b_all = QPushButton("Select All")
        b_all.clicked.connect(lambda: self._check_all(True))
        b_none = QPushButton("Select None")
        b_none.clicked.connect(lambda: self._check_all(False))
        self.btn_apply = QPushButton("Apply Selected Rules")
        self.btn_apply.setObjectName("PrimaryBtn")
        self.btn_apply.clicked.connect(self.accept)
        b_cancel = QPushButton("Cancel")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_all)
        btns.addWidget(b_none)
        btns.addStretch(1)
        btns.addWidget(b_cancel)
        btns.addWidget(self.btn_apply)
        lay.addLayout(btns)
        self._update_apply()

    def _check_all(self, on: bool) -> None:
        for r in range(self.tbl.rowCount()):
            self.tbl.item(r, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _accepted(self) -> List[tuple]:
        out = []
        for r in range(self.tbl.rowCount()):
            rule = self.tbl.item(r, 3).text().strip()
            if self.tbl.item(r, 0).checkState() == Qt.Checked and rule:
                out.append((self.tbl.item(r, 1).text(), rule))
        return out

    def _update_apply(self) -> None:
        n = len(self._accepted())
        self.btn_apply.setEnabled(n > 0)
        self.btn_apply.setText(f"Apply {n} Selected Rule{'s' if n != 1 else ''}")

    def accepted_rules(self) -> tuple:
        """({column: rule}, [records rule])"""
        cols = {c: r for c, r in self._accepted() if c != RECORDS_LABEL}
        rows = [r for c, r in self._accepted() if c == RECORDS_LABEL]
        return cols, rows


def improve_prompt(parent: QWidget, workbook: Path, overview: Dict[str, Any], rows: List[Dict[str, Any]],
                   dict_rules: Dict[str, str], notes: Optional[Dict[str, Any]]) -> Optional[Path]:
    """The whole flow, from the Column Accuracy window. Returns the updated prompt, or None."""
    prompts = prompt_improver.prompts_for_workbook(workbook)
    if not prompts:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Prompt Not Found")
        box.setText(f"No prompt made in the Prompt Designer writes to '{workbook.name}'.")
        box.setInformativeText(
            "ALDET can only improve prompts built in the Prompt Designer (they keep your answers in a "
            ".config.json file). You can still copy the report and ask any AI chat for better rules."
        )
        b_copy = box.addButton("Copy Report", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Close)
        box.exec()
        if box.clickedButton() == b_copy:
            QApplication.clipboard().setText(aldet_shared.accuracy_report_text(overview, rows, dict_rules, notes))
        return None
    prompt = prompts[0]
    if len(prompts) > 1:
        names = [p.name for p in prompts]
        name, ok = QInputDialog.getItem(parent, "Which Prompt?",
                                        f"Several prompts write to '{workbook.name}'. Which one should be improved?",
                                        names, 0, False)
        if not ok:
            return None
        prompt = prompts[names.index(name)]
    if prompt_improver.edited_by_hand(prompt) and QMessageBox.question(
        parent, "Prompt Edited by Hand",
        f"'{prompt.name}' was changed in the Prompt Editor after it was built.\n\n"
        "Applying new rules rebuilds it from your Prompt Designer answers, so those text edits would be lost. "
        "Continue?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    ) != QMessageBox.Yes:
        return None

    cfg = prompt_improver.load_config(prompt)
    current = prompt_improver.prompt_builder.column_rules(cfg)
    rules = dict(dict_rules)
    rules.update(current)
    notes = notes or {}
    weak = [d for d in rows if d["Accuracy_%"] < 100.0 and d["Column"] in current]
    noted = [c for c in (notes.get("columns") or {}) if c in current]
    if not weak and not noted and not notes.get("observations"):
        QMessageBox.information(parent, "Nothing to Improve",
                                "Every audited column of this prompt was 100% correct and there are no review notes.")
        return None

    settings = launcher.load_settings()
    if not launcher._api_key_for(settings):
        QMessageBox.warning(parent, "No API Key",
                            "Add your API key in the AI & API Key step first; ALDET uses it to ask for better rules.")
        return None
    request = prompt_improver.build_request(overview, rows, rules, notes, cfg)

    wait = QProgressDialog(f"Asking {settings['model']} for better rules…\nThis can take up to a minute.",
                           "Cancel", 0, 0, parent)
    wait.setWindowTitle("Improve Prompt with AI")
    wait.setWindowModality(Qt.WindowModal)
    wait.setMinimumDuration(0)
    result: Dict[str, Any] = {}
    thread = _SuggestThread(settings, request, list(current))

    def _done(res: Any, err: Any) -> None:
        result["res"], result["err"] = res, err
        wait.reset()

    thread.done.connect(_done)
    thread.start()
    wait.exec()
    if "res" not in result:  # cancelled: let the request finish in the background, ignore it
        thread.done.disconnect()
        _RUNNING.append(thread)
        thread.finished.connect(lambda t=thread: (_RUNNING.remove(t), t.deleteLater()))
        return None
    thread.wait()
    thread.deleteLater()
    if result["err"] is not None:
        QMessageBox.warning(parent, "AI Request Failed",
                            f"Could not get suggestions from {settings['model']}:\n\n"
                            f"{redact_secrets(str(result['err']))[:600]}")
        return None
    proposals = result["res"]
    if not proposals["columns"] and not proposals["row_rules"]:
        QMessageBox.information(parent, "No Changes Proposed", "The AI did not propose any rule change.")
        return None

    dlg = RuleReviewDialog(prompt, proposals, current, parent)
    if dlg.exec() != QDialog.Accepted:
        return None
    col_rules, row_rules = dlg.accepted_rules()
    return prompt_improver.apply(prompt, col_rules, row_rules)
