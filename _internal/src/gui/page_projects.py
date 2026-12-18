"""Projects page: one folder per study (create, open, duplicate, edit, archive)."""

import datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any, Optional, Tuple

from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

import launcher
import prompt_builder
from gui.common import (
    _make_card, _open_local_path, _page_header, PAGE_OVERVIEW, PAGE_PROJECTS, polish_interaction,
    show_structured_error,
)
from gui.theme import COLORS, SPACE


class ProjectsPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_projects_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)
        _page_header(
            lay, PAGE_PROJECTS,
            "Each study is a project with its own articles, prompts, results and history. "
            "Pick the project you want to work on, or create a new one — switching never loses anything.",
        )

        cur_card = _make_card("AccentCard")
        cl = QVBoxLayout(cur_card)
        cl.setContentsMargins(18, 12, 18, 12)
        cl.setSpacing(4)
        cur_sec = QLabel("YOU ARE WORKING ON")
        cur_sec.setObjectName("SectionLabel")
        cl.addWidget(cur_sec)
        self.lbl_proj_current = QLabel("")
        self.lbl_proj_current.setTextFormat(Qt.RichText)
        self.lbl_proj_current.setWordWrap(True)
        cl.addWidget(self.lbl_proj_current)
        lay.addWidget(cur_card)

        tools = QHBoxLayout()
        btn_new = QPushButton("+ New Project...")
        btn_new.setObjectName("PrimaryBtn")
        btn_new.clicked.connect(self.action_new_project)
        self.btn_proj_open = QPushButton("Open Selected")
        self.btn_proj_open.clicked.connect(self.action_open_selected_project)

        # Less frequent actions live in one menu (also on right-click in the table).
        self.menu_proj = QMenu(self)
        self.act_proj_edit = self.menu_proj.addAction("Rename / Edit Description...")
        self.act_proj_edit.triggered.connect(lambda: self.action_edit_project(self._selected_project_dir()))
        self.act_proj_dup = self.menu_proj.addAction("Duplicate (same prompts & AI settings)...")
        self.act_proj_dup.triggered.connect(self.action_duplicate_project)
        self.act_proj_folder = self.menu_proj.addAction("Open Project Folder")
        self.act_proj_folder.triggered.connect(
            lambda: _open_local_path(self._selected_project_dir() or launcher.PROJECT_DIR)
        )
        self.menu_proj.addSeparator()
        self.act_proj_archive = self.menu_proj.addAction("Archive")
        self.act_proj_archive.triggered.connect(self.action_toggle_archive_project)
        btn_more = QPushButton("More")
        btn_more.setMenu(self.menu_proj)

        self.chk_proj_archived = QCheckBox("Show archived")
        self.chk_proj_archived.toggled.connect(lambda _c: self.refresh_projects_page())
        tools.addWidget(btn_new)
        tools.addWidget(self.btn_proj_open)
        tools.addWidget(btn_more)
        tools.addStretch(1)
        tools.addWidget(self.chk_proj_archived)
        lay.addLayout(tools)

        self.tbl_projects = QTableWidget(0, 5)
        self.tbl_projects.setAlternatingRowColors(True)
        self.tbl_projects.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_projects.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_projects.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_projects.verticalHeader().setVisible(False)
        self.tbl_projects.setHorizontalHeaderLabels(["Project", "Articles", "Processed", "Workbooks", "Last Activity"])
        hh = self.tbl_projects.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 5):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.tbl_projects.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_projects.customContextMenuRequested.connect(
            lambda pos: self.menu_proj.exec(self.tbl_projects.viewport().mapToGlobal(pos))
        )
        self.tbl_projects.itemSelectionChanged.connect(self._on_project_selection_changed)
        self.tbl_projects.cellDoubleClicked.connect(lambda _r, _c: self.action_open_selected_project())
        lay.addWidget(self.tbl_projects, 1)

        hint = QLabel(
            "Double-click a project to open it; right-click for more options. Projects live in the "
            "<code>Projects/</code> folder — copy a project's folder to back it up. API keys are shared by all projects."
        )
        hint.setObjectName("Muted")
        hint.setTextFormat(Qt.RichText)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return container

    @staticmethod
    def _fmt_project_date(value: Any) -> str:
        if isinstance(value, datetime.datetime):
            return value.strftime("%d/%m/%Y %H:%M")
        if isinstance(value, str) and value:
            try:
                return datetime.datetime.fromisoformat(value).strftime("%d/%m/%Y")
            except ValueError:
                return value[:10]
        return "—"

    def refresh_projects_page(self) -> None:
        cur = launcher.PROJECT_DIR
        meta = launcher.projects.load_meta(cur)
        stats = launcher.projects.project_stats(cur)
        desc = html_escape(meta.get("description") or "")
        self.lbl_proj_current.setText(
            f"<span style='font-size:20px;font-weight:700;color:{COLORS['text_strong']};'>{html_escape(meta.get('name', cur.name))}</span>"
            + (f"<br><span style='color:{COLORS['text_muted']};'>{desc}</span>" if desc else "")
            + f"<br><span style='color:{COLORS['text_muted']};'>{stats['articles']} article file(s) · {stats['processed']} processed · "
            f"{stats['prompts']} prompt(s) · {stats['results']} workbook(s) · created "
            f"{self._fmt_project_date(meta.get('created'))}</span>"
        )

        items = launcher.projects.list_projects(include_archived=self.chk_proj_archived.isChecked())
        self.tbl_projects.setRowCount(0)
        select_row = 0
        for row, m in enumerate(items):
            pdir: Path = m["path"]
            st = launcher.projects.project_stats(pdir)
            is_current = pdir.resolve() == cur.resolve()
            label = m.get("name", pdir.name)
            if is_current:
                label = f"● {label}   (open)"
                select_row = row
            if m.get("archived"):
                label = f"{label}   [archived]"
            cells = [
                label,
                str(st["articles"]),
                str(st["processed"]),
                str(st["results"]),
                self._fmt_project_date(st["last_activity"]),
            ]
            self.tbl_projects.insertRow(row)
            for col, txt in enumerate(cells):
                it = QTableWidgetItem(txt)
                if col == 0:
                    it.setData(Qt.UserRole, str(pdir))
                    tip = m.get("description") or ""
                    if m.get("duplicated_from"):
                        tip = (tip + "\n\n" if tip else "") + f"Duplicated from: {m['duplicated_from']}"
                    it.setToolTip(tip or f"Projects/{pdir.name}/")
                    if is_current:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
                        it.setForeground(QColor(COLORS["accent_text"]))
                if m.get("archived"):
                    it.setForeground(QColor(COLORS["text_subtle"]))
                self.tbl_projects.setItem(row, col, it)
        if items:
            self.tbl_projects.selectRow(select_row)
        self._on_project_selection_changed()

    def _selected_project_dir(self) -> Optional[Path]:
        rows = self.tbl_projects.selectionModel().selectedRows() if self.tbl_projects.selectionModel() else []
        if not rows:
            return None
        it = self.tbl_projects.item(rows[0].row(), 0)
        return Path(it.data(Qt.UserRole)) if it else None

    def _on_project_selection_changed(self) -> None:
        sel = self._selected_project_dir()
        has = sel is not None
        is_current = has and sel.resolve() == launcher.PROJECT_DIR.resolve()
        self.btn_proj_open.setEnabled(has and not is_current)
        self.act_proj_dup.setEnabled(has)
        self.act_proj_edit.setEnabled(has)
        self.act_proj_archive.setEnabled(has and not is_current)
        archived = has and bool(launcher.projects.load_meta(sel).get("archived"))
        self.act_proj_archive.setText("Restore from Archive" if archived else "Archive (hide from the list)")

    def _project_details_dialog(
        self, title: str, intro: str, name: str = "", description: str = "",
        ok_text: str = "Save", exclude: Optional[Path] = None, show_copy_articles: bool = False,
    ) -> Optional[Tuple[str, str, bool]]:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(480)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        if intro:
            lbl = QLabel(intro)
            lbl.setWordWrap(True)
            lbl.setTextFormat(Qt.RichText)
            v.addWidget(lbl)
        form = QFormLayout()
        inp_name = QLineEdit(name)
        inp_name.setPlaceholderText("e.g. Mindfulness interventions in schools")
        inp_name.setMaxLength(80)
        inp_desc = QPlainTextEdit(description)
        inp_desc.setPlaceholderText("Optional: research question, review scope, collaborators...")
        inp_desc.setFixedHeight(80)
        form.addRow("Project name:", inp_name)
        form.addRow("Description:", inp_desc)
        v.addLayout(form)
        chk_articles = QCheckBox("Also copy the article and supplementary files")
        if show_copy_articles:
            v.addWidget(chk_articles)
        err = QLabel("")
        err.setObjectName("ErrorText")
        v.addWidget(err)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_ok = QPushButton(ok_text)
        b_ok.setObjectName("PrimaryBtn")
        b_ok.setDefault(True)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        v.addLayout(btns)
        b_cancel.clicked.connect(dlg.reject)

        def _accept() -> None:
            clean = launcher.projects.clean_project_name(inp_name.text())
            if not clean:
                err.setText("Please type a project name.")
                return
            if launcher.projects.name_in_use(clean, exclude=exclude):
                err.setText("Another project already has this name.")
                return
            dlg.accept()

        b_ok.clicked.connect(_accept)
        inp_name.selectAll()
        inp_name.setFocus()
        polish_interaction(dlg)
        if dlg.exec() != QDialog.Accepted:
            return None
        return (
            launcher.projects.clean_project_name(inp_name.text()),
            inp_desc.toPlainText().strip(),
            chk_articles.isChecked(),
        )

    def _can_switch_project(self) -> bool:
        if self.proc and self.proc.state() != QProcess.NotRunning:
            QMessageBox.warning(
                self,
                "Extraction Running",
                f"An extraction is running in the project '{launcher.active_project_name()}'.\n\n"
                "Pause it (Run Extraction step) or wait for it to finish before switching projects. Its progress is saved automatically.",
            )
            return False
        if self.pip_proc and self.pip_proc.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "Installation Running", "Please wait for the package installation to finish.")
            return False
        if self._editor_dirty and self.editor_current_docx is not None:
            ans = QMessageBox.question(
                self,
                "Unsaved Prompt Changes",
                f"'{self.editor_current_docx.name}' has unsaved changes in the Prompt Text Editor.\n\n"
                "Switch projects and discard those changes?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return False
        return True

    def _reset_project_ui_state(self) -> None:
        """Forgets what belonged to the previous project (editor file, designer draft, extraction log)."""
        self.wizard_cfg = prompt_builder.get_default_config()
        self.wizard_filename = "prompt_data_extraction_custom.md"
        self.wizard_step = 0
        self.editor_current_docx = None
        self._ext_pick_prompt = None
        self._clear_editor_silently()
        self.ext_log.clear()
        self._ext_log_file_path = None
        self.lbl_ext_log_path.setText("")
        self.lbl_ext_action.setText("Ready to start extraction.")
        self.ext_progress.setValue(0)
        try:
            self._load_cfg_into_wizard_widgets()
        except Exception:
            pass

    def _refresh_project_identity(self) -> None:
        name = launcher.active_project_name() or "No project"
        self.setWindowTitle(f"ALDET {launcher.APP_VERSION_FULL} — Academic Literature Data Extractor — {name}")
        shown = name if len(name) <= 30 else name[:28] + "…"
        self.btn_top_project.setText(f" {shown}")
        self.btn_top_project.setToolTip(f"Current project: {name}\nClick to switch, create or manage projects.")

    def activate_project(self, project_dir: Path) -> None:
        if project_dir.resolve() == launcher.PROJECT_DIR.resolve():
            self.switch_page(PAGE_OVERVIEW)
            return
        if not self._can_switch_project():
            return
        try:
            launcher.set_active_project(project_dir)
        except Exception as e:
            show_structured_error(self, "Open Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._reset_project_ui_state()
        self._refresh_project_identity()
        self.switch_page(PAGE_OVERVIEW)

    def action_open_selected_project(self) -> None:
        sel = self._selected_project_dir()
        if sel is None:
            return
        if launcher.projects.load_meta(sel).get("archived"):
            launcher.projects.set_archived(sel, False)
        self.activate_project(sel)

    def action_new_project(self) -> None:
        res = self._project_details_dialog(
            "New Project",
            "A new project starts with empty <b>Articles</b>, <b>Prompts</b> (with the starter guide) and "
            "<b>Results</b> folders. Your current AI provider, model and API key are reused.",
            ok_text="Create Project",
        )
        if not res:
            return
        if not self._can_switch_project():
            return
        name, desc, _ = res
        try:
            new_dir = launcher.projects.create_project(name, desc, copy_settings_from=launcher.SETTINGS_FILE)
        except Exception as e:
            show_structured_error(self, "New Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self.activate_project(new_dir)

    def action_duplicate_project(self) -> None:
        src = self._selected_project_dir() or launcher.PROJECT_DIR
        src_name = launcher.projects.load_meta(src).get("name", src.name)
        res = self._project_details_dialog(
            "Duplicate Project",
            f"Creates a new project from <b>{html_escape(src_name)}</b> with the same prompts and AI settings, "
            "so you can adapt the protocol for another study. Results and extraction history are not copied.",
            name=f"{src_name} (copy)",
            ok_text="Duplicate",
            show_copy_articles=True,
        )
        if not res:
            return
        if not self._can_switch_project():
            return
        name, desc, copy_articles = res
        try:
            new_dir = launcher.projects.duplicate_project(src, name, include_articles=copy_articles)
            if desc:
                meta = launcher.projects.load_meta(new_dir)
                meta["description"] = desc
                launcher.projects.save_meta(new_dir, meta)
        except Exception as e:
            show_structured_error(self, "Duplicate Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self.activate_project(new_dir)

    def action_edit_project(self, project_dir: Optional[Path]) -> None:
        if project_dir is None:
            return
        meta = launcher.projects.load_meta(project_dir)
        res = self._project_details_dialog(
            "Edit Project",
            "",
            name=meta.get("name", project_dir.name),
            description=meta.get("description", ""),
            exclude=project_dir,
        )
        if not res:
            return
        name, desc, _ = res
        is_current = project_dir.resolve() == launcher.PROJECT_DIR.resolve()
        running = self.proc and self.proc.state() != QProcess.NotRunning
        try:
            if is_current and running:
                # Keep the folder while an extraction writes into it; only the display name changes.
                meta.update({"name": name, "description": desc, "needs_naming": False})
                launcher.projects.save_meta(project_dir, meta)
                new_dir = project_dir
            else:
                new_dir = launcher.projects.rename_project(project_dir, name, desc)
            if is_current and new_dir != project_dir:
                launcher.set_active_project(new_dir)
        except Exception as e:
            show_structured_error(self, "Edit Project", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return
        self._refresh_project_identity()
        if self.stack.currentIndex() == PAGE_PROJECTS:
            self.refresh_projects_page()

    def action_toggle_archive_project(self) -> None:
        sel = self._selected_project_dir()
        if sel is None or sel.resolve() == launcher.PROJECT_DIR.resolve():
            return
        archived = bool(launcher.projects.load_meta(sel).get("archived"))
        launcher.projects.set_archived(sel, not archived)
        self.refresh_projects_page()

    def prompt_project_name_if_needed(self) -> None:
        """First launch with projects: ask the user to name the (migrated or new) project."""
        meta = launcher.projects.load_meta(launcher.PROJECT_DIR)
        if not meta.get("needs_naming"):
            return
        if meta.get("migrated_from_legacy"):
            intro = (
                "<b>ALDET now organizes your work into projects.</b><br><br>"
                "Your existing articles, prompts, results and extraction history were moved into a project folder — "
                "nothing was deleted. Give this project a name (for example, the topic of your study):"
            )
            default_name = ""
        else:
            intro = (
                "<b>Welcome to ALDET!</b><br><br>Each study you run lives in its own project, with its own articles, "
                "prompts and results. Name your first project:"
            )
            default_name = ""
        res = self._project_details_dialog(
            "Name Your Project", intro, name=default_name, ok_text="Save Name", exclude=launcher.PROJECT_DIR,
        )
        if res:
            name, desc, _ = res
            new_dir = launcher.projects.rename_project(launcher.PROJECT_DIR, name, desc)
            if new_dir != launcher.PROJECT_DIR:
                launcher.set_active_project(new_dir)
        else:
            meta["needs_naming"] = False
            launcher.projects.save_meta(launcher.PROJECT_DIR, meta)
        self._refresh_project_identity()
        self.switch_page(self.stack.currentIndex())
