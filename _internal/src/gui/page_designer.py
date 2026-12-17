"""Prompt Designer step: the wizard that builds a prompt (topic, columns table, rows, options)."""

import datetime
import json
import re
from html import escape as html_escape
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy,
    QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import filenames
import launcher
import prompt_builder
from gui.common import (
    _make_card, _page_header, _wrap_vertical_scroll, ColumnTableDelegate, FitComboBox,
    PAGE_DESIGNER, PAGE_EDITOR, PAGE_EXTRACTION, polish_interaction, show_structured_error,
)
from gui.theme import COLORS, SPACE


class DesignerPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    WIZ_STEPS = ["1 Topic", "2 Columns", "3 Rows · optional", "4 Articles · optional",
                 "5 Rules · optional", "6 Save"]
    WIZ_COLUMNS_STEP = 1
    # Columns of the schema table (column 0 is the row checkbox).
    COL_HEADERS = ["", "Group", "Column name (unit)", "Key", "Type", "Only these values ('; ')",
                   "What the AI should write here", "Required only if"]
    COL_GROUP, COL_NAME, COL_KEY, COL_TYPE, COL_ALLOWED, COL_RULE, COL_REQ = range(1, 8)
    # Shown only with "Show advanced settings": the simple view is just name + instruction.
    COL_ADVANCED = (COL_GROUP, COL_KEY, COL_TYPE, COL_ALLOWED, COL_REQ)

    def _build_wizard_page(self) -> QWidget:
        # No scroll area: the page is laid out to fit the window; text boxes grow and shrink with it.
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(8)
        _page_header(
            lay, PAGE_DESIGNER,
            "Answer a few questions in plain words and ALDET writes the instructions (the <i>prompt</i>) for the AI. "
            "<b>Only steps 1 and 2 are needed</b>; the optional steps already have safe defaults. "
            "Every box shows a short example in grey: write your own answer in its place.",
        )

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Start from:"))
        self.cmb_start_from = FitComboBox()
        self.cmb_start_from.setToolTip(
            "One of your saved prompts or drafts, or a blank form."
        )
        btn_load = QPushButton("Use")
        btn_load.setToolTip("Fill the form with the choice on the left.")
        btn_load.clicked.connect(self.action_wizard_start_from)
        btn_help = QPushButton("How does it work?")
        btn_help.clicked.connect(self._show_designer_help)
        self.lbl_wiz_loaded = QLabel("")
        self.lbl_wiz_loaded.setObjectName("Muted")
        self.lbl_wiz_loaded.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        btn_preview = QPushButton("Preview")
        btn_preview.setToolTip("Show the full prompt text that will be sent to the AI.")
        btn_preview.clicked.connect(self.action_preview_prompt)
        self.btn_wiz_save = QPushButton("Save Prompt")
        self.btn_wiz_save.setObjectName("PrimaryBtn")
        self.btn_wiz_save.setToolTip("Save to Prompts/. You can save at any question; unanswered ones keep sensible defaults.")
        self.btn_wiz_save.clicked.connect(self.action_save_wizard_prompt)
        btn_save_answers = QPushButton("Save Draft")
        btn_save_answers.setToolTip(
            "Not finished yet? Save your answers as a draft and come back later "
            "(reopen it from 'Start from'). The prompt is only built by Save Prompt."
        )
        btn_save_answers.clicked.connect(self.action_save_wizard_answers)
        bar.addWidget(self.cmb_start_from, 2)
        bar.addWidget(btn_load)
        bar.addWidget(btn_help)
        bar.addWidget(self.lbl_wiz_loaded, 1)
        self.lbl_wiz_saved = QLabel("")
        self.lbl_wiz_saved.setTextFormat(Qt.RichText)
        bar.addWidget(self.lbl_wiz_saved)
        bar.addWidget(btn_preview)
        bar.addWidget(btn_save_answers)
        bar.addWidget(self.btn_wiz_save)
        lay.addLayout(bar)

        # Step tabs (one row). They also show where you are, so no separate progress bar.
        pills_grid = QGridLayout()
        pills_grid.setSpacing(4)
        self.step_pills: List[QPushButton] = []
        per_row = len(self.WIZ_STEPS)
        for idx, slbl in enumerate(self.WIZ_STEPS):
            b = QPushButton(slbl)
            b.setObjectName("StepPill")
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.clicked.connect(lambda checked=False, i=idx: self._goto_wizard_step(i))
            pills_grid.addWidget(b, idx // per_row, idx % per_row)
            self.step_pills.append(b)
        lay.addLayout(pills_grid)

        self.wiz_stack = QStackedWidget()
        lay.addWidget(self.wiz_stack, 1)
        self._populate_wizard_cards()
        for box in (
            self.inp_goal, self.inp_inc, self.inp_exc, self.inp_borderline, self.inp_newrow, self.inp_notnewrow,
            self.inp_special, self.tbl_cols,
        ):
            box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
            box.setMinimumHeight(56)

        # Question navigation: large, high-contrast buttons on both sides, with the position in between.
        nav_h = QHBoxLayout()
        nav_h.setSpacing(12)
        self.btn_wiz_prev = QPushButton("←  Previous Step")
        self.btn_wiz_prev.setObjectName("WizNavBtn")
        self.btn_wiz_prev.setStyleSheet("font-size: 15px;")
        self.btn_wiz_prev.setMinimumSize(220, 42)
        self.btn_wiz_prev.setToolTip("Previous step (Ctrl+PgUp)")
        self.btn_wiz_prev.clicked.connect(lambda: self._goto_wizard_step(max(0, self.wizard_step - 1)))
        self.btn_wiz_next = QPushButton("Next Step  →")
        self.btn_wiz_next.setObjectName("PrimaryBtn")
        self.btn_wiz_next.setStyleSheet("font-size: 15px;")
        self.btn_wiz_next.setMinimumSize(220, 42)
        self.btn_wiz_next.setToolTip("Next step (Ctrl+PgDown)")
        self.btn_wiz_next.clicked.connect(self._on_wizard_next)
        self.lbl_wiz_pos = QLabel("")
        self.lbl_wiz_pos.setObjectName("Muted")
        self.lbl_wiz_pos.setTextFormat(Qt.RichText)
        self.lbl_wiz_pos.setWordWrap(True)
        self.lbl_wiz_pos.setAlignment(Qt.AlignCenter)
        QShortcut(QKeySequence("Ctrl+PgUp"), container).activated.connect(
            lambda: self._goto_wizard_step(max(0, self.wizard_step - 1))
        )
        QShortcut(QKeySequence("Ctrl+PgDown"), container).activated.connect(self._on_wizard_next)
        nav_h.addWidget(self.btn_wiz_prev)
        nav_h.addWidget(self.lbl_wiz_pos, 1)
        nav_h.addWidget(self.btn_wiz_next)
        lay.addLayout(nav_h)

        self._load_cfg_into_wizard_widgets()
        self._goto_wizard_step(0)
        return container

    def _make_step_card(self, step_num: int, title: str, desc: str, examples: List[str], why: str = "",
                        optional: bool = False) -> Tuple[QWidget, QVBoxLayout]:
        card = _make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 12, 18, 12)
        cl.setSpacing(8)

        badge = (
            " &nbsp;<span style='font-size:12px; color:#8CC490; font-weight:600;'>OPTIONAL — the defaults work; "
            "skip it with Next Step if you are unsure</span>" if optional else ""
        )
        hdr = QLabel(f"{step_num}. {html_escape(title)}{badge}")
        hdr.setTextFormat(Qt.RichText)
        hdr.setStyleSheet("font-size: 15px; font-weight: 700; color: #7EA6E0;")
        hdr.setWordWrap(True)
        d_lbl = QLabel(desc)
        d_lbl.setTextFormat(Qt.RichText)
        d_lbl.setWordWrap(True)
        cl.addWidget(hdr)
        cl.addWidget(d_lbl)
        if why:
            w_lbl = QLabel(f"<b>Why it matters:</b> {html_escape(why)}")
            w_lbl.setObjectName("Muted")
            w_lbl.setTextFormat(Qt.RichText)
            w_lbl.setWordWrap(True)
            cl.addWidget(w_lbl)

        if examples:
            ex_lbl = QLabel("<b>For example:</b><br>" + "<br>".join(f"• {html_escape(e)}" for e in examples))
            ex_lbl.setObjectName("Muted")
            ex_lbl.setTextFormat(Qt.RichText)
            ex_lbl.setWordWrap(True)
            cl.addWidget(ex_lbl)
        return card, cl

    @staticmethod
    def _lines_box(placeholder: str) -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setPlaceholderText(placeholder)
        return box

    def _populate_wizard_cards(self) -> None:
        # 1 · Topic and goal -----------------------------------------------------------------
        w, l = self._make_step_card(
            1, "What are your articles about?",
            "Describe your research in your own words, as you would to a colleague. Short answers are fine.",
            [],
            why="The AI reads every article with this in mind: it uses your area's vocabulary and "
                "recognizes which data matter for your question.",
        )
        self.inp_field = QLineEdit()
        self.inp_field.setPlaceholderText("e.g. Food Science, Nursing, Economics, Materials Science")
        self.inp_domain = QLineEdit()
        self.inp_domain.setPlaceholderText("e.g. Effect of physical exercise on blood pressure in older adults")
        self.inp_goal = self._lines_box(
            "e.g. Compare how the type, dose and duration of the intervention change the main outcome."
        )
        self.cmb_analysis = FitComboBox()
        for key, (label, _) in prompt_builder.INTENDED_ANALYSIS.items():
            self.cmb_analysis.addItem(label, key)
        self.inp_field.textChanged.connect(self._autofill_file_names)
        self.inp_domain.textChanged.connect(self._autofill_file_names)
        f = QFormLayout()
        f.setSpacing(10)
        f.addRow("Your research area:", self.inp_field)
        f.addRow("Topic of the articles:", self.inp_domain)
        f.addRow("What will you do with the table?", self.cmb_analysis)
        l.addLayout(f)
        l.addWidget(QLabel("What do you want to find out? (one or two sentences)"))
        l.addWidget(self.inp_goal, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 2 · Columns (the heart of the prompt) ---------------------------------------------
        w, l = self._make_step_card(
            2, "What information do you want from each article?",
            "Each line below becomes <b>one column of your Excel table</b>. Write the column name (with the unit in "
            "parentheses) and, in plain words, what the AI should write there. The AI fills only these columns. "
            "<span style='color:#A6A29A;'>Title, authors, year, DOI and IDs are added automatically: no need to list them.</span>",
            ["Temperature (°C)  →  The temperature of the test, as a single number.",
             "Country  →  The country where the data were collected, exactly as written in the article."],
        )
        # Column 0 holds a checkbox per row; the others are the column definition (one schema row).
        self.tbl_cols = QTableWidget(0, len(self.COL_HEADERS))
        self.tbl_cols.setAlternatingRowColors(True)
        self.tbl_cols.setHorizontalHeaderLabels(self.COL_HEADERS)
        for c, tip in (
            (self.COL_NAME, "The column title in Excel. Put the unit in parentheses, e.g. 'Temperature (°C)'."),
            (self.COL_RULE, "In plain words: what the AI should write here, and how (e.g. 'as a single number')."),
            (self.COL_GROUP, "Optional heading that groups related columns (e.g. 'Sample', 'Results')."),
            (self.COL_KEY, "JSON key the AI writes. Filled from the column name (grey) unless you type your own."),
            (self.COL_TYPE, "text, number (decimal) or integer. Number columns accept a single number only: no units, ±, ranges."),
            (self.COL_ALLOWED, "Closed list of values separated by '; '. Empty = free text or number."),
            (self.COL_REQ, "Optional condition checked by ALDET, e.g. 'Design = RCT', 'Comparator != None' or 'Dose filled'."),
        ):
            self.tbl_cols.horizontalHeaderItem(c).setToolTip(tip)
        hh = self.tbl_cols.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        for c in range(1, len(self.COL_HEADERS)):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
        hh.setStretchLastSection(True)  # Required if takes the rest; the rule gets a wide fixed share
        for c, width in ((0, 34), (self.COL_GROUP, 120), (self.COL_NAME, 240), (self.COL_KEY, 150),
                         (self.COL_TYPE, 72), (self.COL_ALLOWED, 140), (self.COL_RULE, 360), (self.COL_REQ, 150)):
            self.tbl_cols.setColumnWidth(c, width)
        self.tbl_cols.setSelectionBehavior(QAbstractItemView.SelectRows)
        # Click a selected cell, press F2 or just start typing to edit; Tab moves to the next cell.
        self.tbl_cols.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
            | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.tbl_cols.setItemDelegate(ColumnTableDelegate(self.tbl_cols))
        self.tbl_cols.verticalHeader().setDefaultSectionSize(34)
        self.tbl_cols.itemChanged.connect(self._on_col_item_changed)
        for c in self.COL_ADVANCED:
            self.tbl_cols.setColumnHidden(c, True)
        col_btns = QHBoxLayout()
        self.chk_cols_all = QCheckBox("Select all")
        self.chk_cols_all.setToolTip("Check or uncheck every column in the table.")
        self.chk_cols_all.clicked.connect(self._on_select_all_cols)
        b_add_c = QPushButton("+ Add Column")
        b_add_c.clicked.connect(self._add_blank_col_row)
        self.btn_rem_cols = QPushButton("Remove Checked")
        self.btn_rem_cols.setToolTip("Removes the checked columns (or, if none is checked, the selected rows).")
        self.btn_rem_cols.clicked.connect(self._remove_selected_col_rows)
        b_add_c.setObjectName("PrimaryBtn")
        self.chk_cols_advanced = QCheckBox("Show advanced settings")
        self.chk_cols_advanced.setToolTip(
            "Also show Group, Key, Type (text / number), a closed list of allowed values and "
            "'Required only if' conditions. ALDET checks them after every answer."
        )
        self.chk_cols_advanced.toggled.connect(self._on_cols_advanced_toggled)
        self.lbl_cols_count = QLabel("")
        self.lbl_cols_count.setObjectName("Muted")
        self.lbl_cols_count.setTextFormat(Qt.RichText)
        self.lbl_cols_count.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col_btns.addWidget(b_add_c)
        col_btns.addWidget(self.btn_rem_cols)
        col_btns.addWidget(self.chk_cols_all)
        col_btns.addStretch(1)
        col_btns.addWidget(self.chk_cols_advanced)
        l.addLayout(col_btns)
        l.addWidget(self.tbl_cols, 1)
        l.addWidget(self.lbl_cols_count)
        self.wiz_stack.addWidget(w)  # no scroll wrapper: the table scrolls itself and takes all the height

        # 3 · Records ------------------------------------------------------------------------
        w, l = self._make_step_card(
            3, "What does one row of your table represent?",
            "One article often reports several samples, groups or conditions. Tell the AI when to write a separate row.",
            ["Drug trial: one row = one patient group (a new row for each dose).",
             "Lab study: one row = one tested sample (a new row when the recipe or test conditions change).",
             "Survey study: one row = one article (one summary row)."],
            why="Mixing several samples in one row, or splitting repeated measurements into many rows, "
                "are the most common extraction errors.",
            optional=True,
        )
        self.inp_unit = QLineEdit()
        self.inp_unit.setPlaceholderText("e.g. patient group, tested sample, interview participant, policy case")
        self.inp_prefix = QLineEdit()
        self.inp_prefix.setPlaceholderText("REC")
        self.inp_prefix.setMaximumWidth(160)
        self.cmb_arm_split = FitComboBox()
        self.cmb_arm_split.addItem("One row for EVERY group, dose & condition (Recommended)", "disaggregate_all")
        self.cmb_arm_split.addItem("Only primary groups + controls", "primary_and_control")
        self.cmb_arm_split.addItem("One summary row per article", "study_level_summary")
        self.inp_newrow = self._lines_box(
            "e.g. the dose, the material or the patient group changes. Empty = a general rule that fits any study."
        )
        self.inp_notnewrow = self._lines_box(
            "e.g. the same sample measured at several times; replicates. Empty = a general rule that fits any study."
        )
        self.inp_special = self._lines_box(
            "One rule per line, e.g. Keep control groups as their own rows. "
            "Empty = general rules (controls, null results, missing data)."
        )
        f = QFormLayout()
        f.setSpacing(8)
        f.addRow("One row = one:", self.inp_unit)
        f.addRow("Articles with several groups:", self.cmb_arm_split)
        f.addRow("Row ID prefix (2–5 letters):", self.inp_prefix)
        l.addLayout(f)
        for label, box in (("Start a new row when this changes:", self.inp_newrow),
                           ("Do NOT start a new row for:", self.inp_notnewrow),
                           ("Special cases (one per line):", self.inp_special)):
            l.addWidget(QLabel(label))
            l.addWidget(box, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 4 · Screening ----------------------------------------------------------------------
        w, l = self._make_step_card(
            4, "Which articles count for your review?",
            "Articles that do not fit are skipped and listed in the <b>Screening</b> sheet, so you can check them. "
            "Leave a box empty to keep the default shown in grey.",
            ["Include: original studies that measure the outcome you are studying.",
             "Skip: review articles, editorials, conference abstracts.",
             "Borderline: only a subgroup matches your topic -> include, extract that subgroup only"],
            optional=True,
        )
        self.inp_inc = self._lines_box("Default if empty: primary studies reporting original findings on the topic.")
        self.inp_exc = self._lines_box("Default if empty: reviews without original data, editorials, and off-topic studies.")
        self.inp_borderline = self._lines_box("e.g. Only the abstract is available -> Out of scope")
        for label, box in (("Include articles that:", self.inp_inc), ("Skip articles that:", self.inp_exc),
                           ("Doubtful cases, one per line as 'case -> decision':", self.inp_borderline)):
            l.addWidget(QLabel(label))
            l.addWidget(box, 1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 5 · Rules --------------------------------------------------------------------------
        w, l = self._make_step_card(
            5, "Rules of your field",
            "Choose how careful the AI must be. The other rules are for when a pilot run shows a recurring "
            "mistake: write one rule per line, in plain words.",
            [],
            why="Telling the AI what it must never assume, and which look-alike measurements it must never mix, "
                "removes the errors AI models make most often.",
            optional=True,
        )
        self.cmb_rigor = FitComboBox()
        self.cmb_rigor.addItem("Strict literal only — zero inference (Recommended)", "strict_literal")
        self.cmb_rigor.addItem("Allow exact calculations (formula noted)", "deterministic_math")
        self.cmb_rigor.addItem("Anchored qualitative synthesis (each tied to a verbatim quote)", "qualitative_synthesis")
        self.inp_assumptions = self._lines_box(
            "e.g. Never assume 'room temperature' means 25 °C. Empty = general rules (no unstated defaults, "
            "no outside knowledge)."
        )
        self.inp_confusable = self._lines_box("Measurement A vs. measurement B (e.g. baseline value vs. follow-up value)")
        self.inp_locations = self._lines_box(
            "One line per group of columns, e.g. Results: droplet size tables, microscopy figures and vial photos. "
            "Sample: Methods, section 'Materials'."
        )
        self.inp_domain_rules = self._lines_box(
            "e.g. Treatment failure = relapse or death within 12 months; loss to follow-up is not failure."
        )
        self.inp_pitfalls = self._lines_box(
            "Traps specific to your field, e.g. Never mix values per person with values per household. "
            "Empty = general rules (no cited results, no merged groups)."
        )
        self.inp_fewshot = self._lines_box(
            "Optional worked example: a tricky source sentence and the exact values you expect."
        )
        self.tbl_derived = QTableWidget(0, 2)
        self.tbl_derived.setAlternatingRowColors(True)
        self.tbl_derived.setHorizontalHeaderLabels(["Derived column", "Decision rule (values, conditions, null cases)"])
        self.tbl_derived.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tbl_derived.setColumnWidth(0, 220)
        self.tbl_derived.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl_derived.setSelectionBehavior(QAbstractItemView.SelectRows)
        d_btns = QHBoxLayout()
        b_add_d = QPushButton("+ Add Derived Column")
        b_add_d.clicked.connect(lambda: self._add_table_row(self.tbl_derived, ["", ""]))
        b_rem_d = QPushButton("Remove Selected")
        b_rem_d.clicked.connect(lambda: self._remove_selected_rows(self.tbl_derived))
        d_btns.addWidget(b_add_d)
        d_btns.addWidget(b_rem_d)
        d_btns.addStretch(1)
        f = QFormLayout()
        f.addRow("How careful should the AI be?", self.cmb_rigor)
        l.addLayout(f)
        more, ml = self._collapsible(l, "More rules (for experienced users, or after a pilot run)")
        for label, box in (
            ("Never assume (e.g. 'room temperature' does not mean 25 °C):", self.inp_assumptions),
            ("Measurements that must never be mixed up:", self.inp_confusable),
            ("Where the article usually reports each group of columns:", self.inp_locations),
            ("Definitions of your field (e.g. what counts as a failure):", self.inp_domain_rules),
            ("Other common mistakes to avoid:", self.inp_pitfalls),
        ):
            ml.addWidget(QLabel(label))
            ml.addWidget(box)
        ml.addWidget(QLabel("Columns calculated from other columns, with a fixed rule:"))
        ml.addLayout(d_btns)
        ml.addWidget(self.tbl_derived)
        ml.addWidget(QLabel("A worked example (a tricky sentence and the values you expect):"))
        ml.addWidget(self.inp_fewshot)
        for box in (self.inp_assumptions, self.inp_confusable, self.inp_locations, self.inp_domain_rules,
                    self.inp_pitfalls, self.inp_fewshot):
            box.setMinimumHeight(74)
            box.setMaximumHeight(120)
        self.tbl_derived.setMinimumHeight(110)
        self.tbl_derived.setMaximumHeight(180)
        l.addStretch(1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

        # 6 · Options and save ---------------------------------------------------------------
        w, l = self._make_step_card(
            6, "Name your files and save",
            "Give the Excel table and the prompt a name, then click <b>Save Prompt</b>. "
            "The other options already have safe defaults.",
            [],
        )
        self.chk_units = QCheckBox("Convert units automatically when the conversion is exact (e.g. h → days)")
        self.chk_figs = QCheckBox("Read numbers printed on figures and diagrams")
        self.chk_charts = QCheckBox("Estimate values from plotted charts (noted for human review)")
        self.cmb_vocab = FitComboBox()
        self.cmb_vocab.addItem("Standardize synonyms into one label", "controlled_synonyms")
        self.cmb_vocab.addItem("Keep each paper's exact terms", "verbatim_terms")
        self.cmb_dispersion = FitComboBox()
        self.cmb_dispersion.addItem("Value + typed dispersion columns (SD / SE / 95% CI / IQR)", "explicit_typed")
        self.cmb_dispersion.addItem("Value only; spread noted in Notes", "point_only")
        self.cmb_supp = FitComboBox()
        self.cmb_supp.addItem("Read main text + supplements together (prefer exact tables)", "cross_check_prefer_tables")
        self.cmb_supp.addItem("Main article first; supplements only to fill gaps", "main_primary_supp_fill")
        self.cmb_conflict = FitComboBox()
        self.cmb_conflict.addItem("Flag as conflict (null + note in Pending_Issues)", "flag_never_guess")
        self.cmb_conflict.addItem("Prefer the Results table; note the discrepancy", "prefer_results_table")
        # The fields hold only the name; the extension is fixed and shown beside them.
        self.inp_xlsx_name = QLineEdit()
        self.inp_docx_name = QLineEdit()
        f = QFormLayout()
        f.setSpacing(10)
        for label, field, ext in (
            ("Excel file (in Results/):", self.inp_xlsx_name, ".xlsx"),
            ("Prompt file (in Prompts/):", self.inp_docx_name, ".md"),
        ):
            field.setPlaceholderText("File name, without extension")
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(field, 1)
            suffix = QLabel(ext)
            suffix.setObjectName("Muted")
            suffix.setToolTip("The file type is fixed.")
            suffix.setFixedWidth(suffix.fontMetrics().horizontalAdvance(".xlsx.") + 4)
            row.addWidget(suffix)
            f.addRow(label, row)
        l.addLayout(f)
        btn_save_here = QPushButton("Save Prompt")
        btn_save_here.setObjectName("PrimaryBtn")
        btn_save_here.setStyleSheet("font-size: 15px;")
        btn_save_here.setMinimumSize(220, 42)
        btn_save_here.setToolTip("Builds the prompt and the extraction program, and saves them in Prompts/.")
        btn_save_here.clicked.connect(lambda: self.action_save_wizard_prompt())
        save_row = QHBoxLayout()
        save_row.addWidget(btn_save_here)
        save_row.addStretch(1)
        l.addLayout(save_row)
        adv, al = self._collapsible(l, "Advanced options (optional)")
        for cb in (self.chk_units, self.chk_figs, self.chk_charts):
            al.addWidget(cb)
        f2 = QFormLayout()
        f2.setSpacing(10)
        f2.addRow("Different words for the same thing:", self.cmb_vocab)
        f2.addRow("Values with ± (spread):", self.cmb_dispersion)
        f2.addRow("Supplementary files:", self.cmb_supp)
        f2.addRow("When the article contradicts itself:", self.cmb_conflict)
        al.addLayout(f2)
        nxt = QLabel(
            "<b style='color:#E3B65E;'>After saving — the best way to get good results:</b><br>"
            "<b>1.</b> Run a small test (pilot) on 5–10 articles first.<br>"
            "<b>2.</b> Check the results in step 08 (Audit sheet and <b>Column Accuracy</b>).<br>"
            "<b>3.</b> Come back here, make the instructions of the weakest columns clearer, and save again."
        )
        nxt.setTextFormat(Qt.RichText)
        nxt.setWordWrap(True)
        nxt.setStyleSheet("background-color: #3A3936; border: 1px solid #45443F; border-radius: 8px; padding: 10px;")
        l.addWidget(nxt)
        l.addStretch(1)
        self.wiz_stack.addWidget(_wrap_vertical_scroll(w))

    @staticmethod
    def _collapsible(parent: QVBoxLayout, title: str) -> Tuple[QWidget, QVBoxLayout]:
        """A section folded away by default: a button that shows or hides the widgets put in its layout."""
        btn = QPushButton(f"▸  {title}")
        btn.setCheckable(True)
        btn.setStyleSheet("text-align: left;")
        body = QWidget()
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(12, 4, 0, 4)
        body_l.setSpacing(8)
        body.setVisible(False)

        def _toggle(on: bool) -> None:
            body.setVisible(on)
            btn.setText(f"{'▾' if on else '▸'}  {title}")

        btn.toggled.connect(_toggle)
        parent.addWidget(btn)
        parent.addWidget(body)
        return body, body_l

    def _show_designer_help(self) -> None:
        QMessageBox.information(
            self, "How the Prompt Designer Works",
            "The Prompt Designer writes, for you, the instructions the AI follows to read your articles "
            "and fill an Excel table.\n\n"
            "1. Topic — say what your articles are about and what you want to find out.\n"
            "2. Columns — list the information you want. Each line becomes one column of the Excel table.\n"
            "3–5. Optional — fine-tune rows, which articles count and the rules of your field. "
            "The defaults are safe; skip them if unsure.\n"
            "6. Name the files and click Save Prompt.\n\n"
            "Tips\n"
            "• Each box shows a grey example; empty optional boxes keep a safe default.\n"
            "• To change a prompt you saved, pick it in 'Start from' and click Use.\n"
            "• Not finished? 'Save Draft' keeps your answers for later.\n"
            "• 'Preview' shows the full text the AI will receive.\n"
            "• Test on a few articles first, check the results, then improve the columns with errors.",
        )

    def _on_cols_advanced_toggled(self, on: bool) -> None:
        for c in self.COL_ADVANCED:
            self.tbl_cols.setColumnHidden(c, not on)
        self._sync_col_checks()

    def _cols_with_advanced_settings(self) -> int:
        n = 0
        for r in range(self.tbl_cols.rowCount()):
            cell = lambda c: (self.tbl_cols.item(r, c).text() if self.tbl_cols.item(r, c) else "").strip()
            if cell(self.COL_ALLOWED) or cell(self.COL_REQ) or cell(self.COL_TYPE) not in ("", "text"):
                n += 1
        return n

    @staticmethod
    def _strip_ext(name: str, ext: str) -> str:
        name = str(name or "").strip()
        return name[: -len(ext)] if name.lower().endswith(ext) else name

    @staticmethod
    def _add_table_row(tbl: QTableWidget, values: List[str]) -> None:
        r = tbl.rowCount()
        tbl.insertRow(r)
        for c, v in enumerate(values):
            it = QTableWidgetItem(str(v))
            it.setToolTip(str(v))
            tbl.setItem(r, c, it)

    @staticmethod
    def _remove_selected_rows(tbl: QTableWidget) -> None:
        for r in sorted({idx.row() for idx in tbl.selectedIndexes()}, reverse=True):
            tbl.removeRow(r)

    @staticmethod
    def _table_values(tbl: QTableWidget) -> List[List[str]]:
        rows: List[List[str]] = []
        for r in range(tbl.rowCount()):
            rows.append([(tbl.item(r, c).text() if tbl.item(r, c) else "").strip() for c in range(tbl.columnCount())])
        return rows

    def _add_col_row(self, name: str, desc: str, group: str = "", ctype: str = "text",
                     allowed: str = "", required_if: str = "", key: str = "") -> None:
        """Appends one schema row. An empty or derived key stays automatic (grey) and follows the name."""
        tbl = self.tbl_cols
        tbl.blockSignals(True)
        self._add_table_row(tbl, ["", group, name, "", ctype or "text", allowed, desc, required_if])
        r = tbl.rowCount() - 1
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        check.setCheckState(Qt.Unchecked)
        check.setToolTip("Check to select this column.")
        tbl.setItem(r, 0, check)
        auto = not key or key == prompt_builder.column_key(name)
        self._set_key_cell(r, key, auto)
        tbl.blockSignals(False)
        self._sync_col_checks()

    def _set_key_cell(self, row: int, key: str, auto: bool) -> None:
        """Key cell: automatic keys are grey and recomputed from the column name; typed keys are kept."""
        tbl = self.tbl_cols
        name_item = tbl.item(row, self.COL_NAME)
        name = name_item.text().strip() if name_item else ""
        it = tbl.item(row, self.COL_KEY)
        if it is None:
            it = QTableWidgetItem()
            tbl.setItem(row, self.COL_KEY, it)
        was = tbl.signalsBlocked()
        tbl.blockSignals(True)
        it.setText(prompt_builder.column_key(name) if auto and name else ("" if auto else key))
        it.setData(Qt.UserRole, "auto" if auto else "manual")
        it.setForeground(QColor(COLORS["text_disabled"]) if auto else QColor(COLORS["text"]))
        it.setToolTip("Automatic key (from the column name). Type to set your own." if auto else "Your own key.")
        tbl.blockSignals(was)

    def _add_blank_col_row(self) -> None:
        """Adds an empty row and puts the cursor in its name cell. Empty group and rule fall back to
        the defaults when the prompt is built."""
        tbl = self.tbl_cols
        self._add_col_row("", "", "", "text")
        r = tbl.rowCount() - 1
        tbl.scrollToBottom()
        tbl.setCurrentCell(r, self.COL_NAME)
        tbl.setFocus()
        tbl.editItem(tbl.item(r, self.COL_NAME))

    def _checked_col_rows(self) -> List[int]:
        return [
            r for r in range(self.tbl_cols.rowCount())
            if self.tbl_cols.item(r, 0) and self.tbl_cols.item(r, 0).checkState() == Qt.Checked
        ]

    def _sync_col_checks(self) -> None:
        """Keeps 'Select all' and the remove button in step with the row checkboxes."""
        total = self.tbl_cols.rowCount()
        n = len(self._checked_col_rows())
        self.chk_cols_all.blockSignals(True)
        self.chk_cols_all.setTristate(0 < n < total)
        self.chk_cols_all.setCheckState(
            Qt.Checked if total and n == total else (Qt.PartiallyChecked if n else Qt.Unchecked)
        )
        self.chk_cols_all.blockSignals(False)
        self.chk_cols_all.setEnabled(total > 0)
        self.btn_rem_cols.setText(f"Remove Checked ({n})" if n else "Remove Checked")
        if hasattr(self, "lbl_cols_count"):
            txt = (f"{total} column(s) · click a cell and type to edit" if total else
                   "<span style='color:#E3B65E;'>No columns yet.</span> Click <b>+ Add Column</b> and write your "
                   "first one, like the examples above.")
            adv = self._cols_with_advanced_settings()
            if adv and hasattr(self, "chk_cols_advanced") and not self.chk_cols_advanced.isChecked():
                txt += f" · <span style='color:#E3B65E;'>{adv} with advanced settings (hidden)</span>"
            self.lbl_cols_count.setText(txt)

    def _on_col_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._sync_col_checks()
        elif item.column() == self.COL_NAME:
            key_item = self.tbl_cols.item(item.row(), self.COL_KEY)
            if key_item is None or str(key_item.data(Qt.UserRole) or "auto") == "auto":
                self._set_key_cell(item.row(), "", True)
        elif item.column() == self.COL_KEY and str(item.data(Qt.UserRole) or "") != "":
            typed = re.sub(r"[^0-9A-Za-z_]+", "_", item.text().strip()).strip("_")
            self._set_key_cell(item.row(), typed, not typed)

    def _col_rows(self) -> List[List[str]]:
        """[name, rule, group, type, allowed, required_if, key] for every named row (key '' = automatic)."""
        cols: List[List[str]] = []
        for r in range(self.tbl_cols.rowCount()):
            cell = lambda c: (self.tbl_cols.item(r, c).text() if self.tbl_cols.item(r, c) else "").strip()
            name = cell(self.COL_NAME)
            if not name:
                continue
            key_item = self.tbl_cols.item(r, self.COL_KEY)
            key = "" if key_item is None or str(key_item.data(Qt.UserRole) or "auto") == "auto" else cell(self.COL_KEY)
            cols.append([name, cell(self.COL_RULE) or "Extract strictly as reported.",
                         cell(self.COL_GROUP) or prompt_builder.DEFAULT_GROUP, cell(self.COL_TYPE) or "text",
                         cell(self.COL_ALLOWED), cell(self.COL_REQ), key])
        return cols

    def _on_select_all_cols(self) -> None:
        # A click on a partly checked box selects everything; otherwise it toggles.
        state = Qt.Unchecked if len(self._checked_col_rows()) == self.tbl_cols.rowCount() else Qt.Checked
        self.tbl_cols.blockSignals(True)
        for r in range(self.tbl_cols.rowCount()):
            it = self.tbl_cols.item(r, 0)
            if it:
                it.setCheckState(state)
        self.tbl_cols.blockSignals(False)
        self._sync_col_checks()

    def _remove_selected_col_rows(self) -> None:
        rows = self._checked_col_rows()
        if rows:
            for r in reversed(rows):
                self.tbl_cols.removeRow(r)
        else:
            self._remove_selected_rows(self.tbl_cols)
        self._sync_col_checks()

    def _goto_wizard_step(self, idx: int) -> None:
        last = len(self.WIZ_STEPS) - 1
        self.wizard_step = idx
        self.wiz_stack.setCurrentIndex(idx)
        self.btn_wiz_prev.setEnabled(idx > 0)
        self.btn_wiz_next.setEnabled(idx < last)  # saving lives only in the top bar
        if idx == last:
            self.lbl_wiz_pos.setText("<b style='color:#E3B65E;'>Last step.</b> Click <b>Save Prompt</b> to finish.")
        else:
            self.lbl_wiz_pos.setText(f"Step {idx + 1} of {len(self.WIZ_STEPS)} · {self.WIZ_STEPS[idx].split(' ', 1)[1]}")
        self.btn_wiz_save.setProperty("attention", "true" if idx == last else "false")
        self.btn_wiz_save.style().unpolish(self.btn_wiz_save)
        self.btn_wiz_save.style().polish(self.btn_wiz_save)
        if idx == last:
            self._autofill_file_names()
        for i, b in enumerate(self.step_pills):
            b.setProperty("active", "true" if i == idx else "false")
            b.style().unpolish(b)
            b.style().polish(b)

    # Names that only stand in for a real one: the topic-based names replace them.
    _PLACEHOLDER_XLSX = ("", "Extracted_Research_Database")
    _PLACEHOLDER_PROMPT = ("", "prompt_data_extraction_custom")

    def _autofill_file_names(self) -> None:
        """Names the Excel table and the prompt after the topic (step 1) while the researcher has not
        typed names of their own. A loaded prompt keeps its names, so its progress and files stay linked."""
        slug = filenames.topic_slug(self.inp_domain.text()) or filenames.topic_slug(self.inp_field.text())
        if not slug:
            return
        for field, placeholders, name in (
            (self.inp_xlsx_name, self._PLACEHOLDER_XLSX, f"{slug}_Database"),
            (self.inp_docx_name, self._PLACEHOLDER_PROMPT, f"{slug}_Prompt"),
        ):
            cur = field.text().strip()
            if cur in placeholders or cur == str(field.property("autoName") or ""):
                field.setText(name)
                field.setProperty("autoName", name)

    def _wizard_signature(self) -> str:
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
        except Exception:
            return ""
        cfg.pop("date", None)
        return json.dumps([cfg, fname], sort_keys=True, ensure_ascii=False)

    def _wizard_is_dirty(self) -> bool:
        return bool(self._wiz_saved_sig) and self._wizard_signature() != self._wiz_saved_sig

    def _refresh_wizard_save_status(self) -> None:
        if self._wizard_is_dirty():
            self.lbl_wiz_saved.setText("<span style='color:#E3B65E;font-weight:700;'>● Unsaved changes</span>")
            self.lbl_wiz_saved.setToolTip("Your answers are not saved yet. Click Save Prompt.")
        elif self._wiz_saved_name:
            self.lbl_wiz_saved.setText("<span style='color:#8CC490;font-weight:700;'>✓ Saved</span>")
            self.lbl_wiz_saved.setToolTip(f"Saved as Prompts/{self._wiz_saved_name}")
        else:
            self.lbl_wiz_saved.setText("")
            self.lbl_wiz_saved.setToolTip("")

    def _confirm_leave_unsaved(self, what: str, save_cb: Any) -> bool:
        """Asks before leaving a page with unsaved work. Returns True when leaving is fine."""
        box = QMessageBox(self)
        box.setWindowTitle("Unsaved Changes")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"{what} has unsaved changes.")
        box.setInformativeText("Save them before you continue? If you leave without saving, the changes are lost.")
        b_save = box.addButton("Save and Continue", QMessageBox.AcceptRole)
        b_leave = box.addButton("Leave Without Saving", QMessageBox.DestructiveRole)
        box.addButton("Stay Here", QMessageBox.RejectRole)
        box.setDefaultButton(b_save)
        box.exec()
        clicked = box.clickedButton()
        if clicked == b_save:
            return bool(save_cb())
        return clicked == b_leave

    def _on_wizard_next(self) -> None:
        if self.wizard_step < len(self.WIZ_STEPS) - 1:
            self._goto_wizard_step(self.wizard_step + 1)

    def refresh_wizard_prompt_selector(self) -> None:
        cur = self.cmb_start_from.currentData()
        self.cmb_start_from.blockSignals(True)
        self.cmb_start_from.clear()
        listed = set()
        for p, _, ed in launcher.find_existing_prompts():
            cfg_p = p.with_suffix(".config.json")
            if cfg_p.exists():
                listed.add(cfg_p.resolve())
                self.cmb_start_from.addItem(f"My prompt: {p.name}  ({ed})", ("saved", str(cfg_p)))
        # Answers saved without building a prompt (see action_save_wizard_answers).
        if launcher.PROMPTS_DIR.exists():
            answers = [c for c in launcher.PROMPTS_DIR.glob("*.config.json") if c.resolve() not in listed]
            for cfg_p in sorted(answers, key=lambda c: c.stat().st_mtime, reverse=True):
                ed = datetime.datetime.fromtimestamp(cfg_p.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
                name = cfg_p.name[: -len(".config.json")]
                self.cmb_start_from.addItem(f"My answers (no prompt yet): {name}  ({ed})", ("saved", str(cfg_p)))
        self.cmb_start_from.addItem("Blank form", ("blank", ""))
        if cur is not None:
            i = self.cmb_start_from.findData(cur)
            if i >= 0:
                self.cmb_start_from.setCurrentIndex(i)
        self.cmb_start_from.blockSignals(False)

    def action_wizard_start_from(self) -> None:
        data = self.cmb_start_from.currentData()
        if not data:
            return
        kind, value = data
        try:
            if kind == "saved":
                cfg_p = Path(value)
                cfg = prompt_builder.get_default_config()
                cfg.update(json.loads(cfg_p.read_text(encoding="utf-8")))
                self.wizard_cfg = cfg
                self.wizard_filename = cfg_p.with_suffix("").with_suffix(".md").name
                self._load_cfg_into_wizard_widgets()
                self.lbl_wiz_loaded.setText(f"Loaded {self.wizard_filename} — saving updates it.")
            else:
                self.wizard_cfg = prompt_builder.get_default_config()
                self.wizard_filename = "prompt_data_extraction_custom.md"
                self._load_cfg_into_wizard_widgets()
                self.lbl_wiz_loaded.setText("Blank form.")
            # A saved prompt already answers the topic: open it on its columns.
            self._goto_wizard_step(0 if kind == "blank" else self.WIZ_COLUMNS_STEP)
        except Exception as e:
            show_structured_error(self, "Load Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def _set_combo_by_data(self, cmb: QComboBox, val: str) -> None:
        idx = cmb.findData(val)
        if idx >= 0:
            cmb.setCurrentIndex(idx)

    @staticmethod
    def _as_lines(value: Any) -> str:
        if isinstance(value, str):
            return value
        return "\n".join(str(v) for v in (value or []))

    @staticmethod
    def _from_lines(box: QPlainTextEdit) -> List[str]:
        return [ln.strip().lstrip("•-").strip() for ln in box.toPlainText().splitlines() if ln.strip().lstrip("•-").strip()]

    def _load_cfg_into_wizard_widgets(self) -> None:
        cfg = self.wizard_cfg
        base = prompt_builder.get_default_config()

        def _own(key: str) -> str:
            # Defaults stay out of the boxes (empty boxes keep them), so the researcher never has to delete them first.
            val = str(cfg.get(key, "") or "")
            return "" if val.strip() == str(base.get(key, "")).strip() else val

        def _own_lines(key: str) -> str:
            val = [str(v).strip() for v in (cfg.get(key) or [])] if not isinstance(cfg.get(key), str) else [cfg[key]]
            return "" if val == [str(v).strip() for v in base.get(key, [])] else self._as_lines(val)

        self.inp_field.setText(_own("research_field"))
        self.inp_domain.setText(_own("research_domain"))
        self.inp_goal.setPlainText(_own("research_goal"))
        self._set_combo_by_data(self.cmb_analysis, cfg.get("intended_analysis", "descriptive_mapping"))
        self.inp_inc.setPlainText(_own("inclusion_criteria"))
        self.inp_exc.setPlainText(_own("exclusion_criteria"))
        self.inp_borderline.setPlainText(self._as_lines(cfg.get("borderline_cases", [])))

        self.inp_unit.setText(_own("unit_of_observation"))
        self.inp_prefix.setText(_own("record_id_prefix"))
        self._set_combo_by_data(self.cmb_arm_split, cfg.get("arm_splitting_policy", "disaggregate_all"))
        self.inp_newrow.setPlainText(_own("new_row_triggers"))
        self.inp_notnewrow.setPlainText(_own("not_new_row"))
        self.inp_special.setPlainText(_own_lines("special_cases"))

        self.tbl_cols.setRowCount(0)
        for col in prompt_builder.get_schema_columns(cfg):
            self._add_col_row(col["header"], col["rule"], col["group"] or prompt_builder.DEFAULT_GROUP,
                              col["type"], col["allowed"], col["required_if"], col["key"])
        self._sync_col_checks()

        self.inp_confusable.setPlainText(self._as_lines(cfg.get("confusable_measurements", [])))
        self.inp_locations.setPlainText(self._as_lines(cfg.get("value_locations", [])))
        self.inp_domain_rules.setPlainText(self._as_lines(cfg.get("domain_rules", [])))

        self.tbl_derived.setRowCount(0)
        for dname, drule in prompt_builder._get_derived_outcomes(cfg):
            self._add_table_row(self.tbl_derived, [dname, drule])

        self._set_combo_by_data(self.cmb_rigor, cfg.get("extraction_rigor", "strict_literal"))
        self.inp_assumptions.setPlainText(_own_lines("forbidden_assumptions"))

        self.chk_units.setChecked(bool(cfg.get("auto_convert_units", True)))
        self._set_combo_by_data(self.cmb_vocab, cfg.get("vocabulary_normalization", "controlled_synonyms"))
        self._set_combo_by_data(self.cmb_dispersion, cfg.get("dispersion_handling", "explicit_typed"))

        self.chk_figs.setChecked(bool(cfg.get("extract_from_figures", True)))
        self.chk_charts.setChecked(bool(cfg.get("extract_from_charts", False)))
        self._set_combo_by_data(self.cmb_supp, cfg.get("supplement_priority", "cross_check_prefer_tables"))
        self._set_combo_by_data(self.cmb_conflict, cfg.get("conflict_resolution", "flag_never_guess"))

        self.inp_pitfalls.setPlainText(_own_lines("custom_pitfalls"))
        self.inp_fewshot.setPlainText(cfg.get("few_shot_example", ""))

        self.inp_xlsx_name.setText(self._strip_ext(cfg.get("excel_filename", "Extracted_Research_Database.xlsx"), ".xlsx"))
        self.inp_docx_name.setText(self._strip_ext(self._strip_ext(self.wizard_filename, ".docx"), ".md"))
        for field in (self.inp_xlsx_name, self.inp_docx_name):
            field.setProperty("autoName", "")
        self._autofill_file_names()  # only replaces placeholder names (blank form or draft)
        self._wiz_saved_sig = self._wizard_signature()

    def _collect_cfg_from_wizard_widgets(self) -> Tuple[Dict[str, Any], str]:
        cfg = prompt_builder.get_default_config()
        cfg["research_field"] = self.inp_field.text().strip() or cfg["research_field"]
        cfg["research_domain"] = self.inp_domain.text().strip() or cfg["research_domain"]
        cfg["project_title"] = f"Data Extraction Protocol: {cfg['research_domain']}"
        cfg["research_goal"] = self.inp_goal.toPlainText().strip() or cfg["research_goal"]
        cfg["intended_analysis"] = self.cmb_analysis.currentData() or "descriptive_mapping"
        cfg["inclusion_criteria"] = self.inp_inc.toPlainText().strip() or cfg["inclusion_criteria"]
        cfg["exclusion_criteria"] = self.inp_exc.toPlainText().strip() or cfg["exclusion_criteria"]
        cfg["borderline_cases"] = self._from_lines(self.inp_borderline)

        cfg["unit_of_observation"] = self.inp_unit.text().strip() or cfg["unit_of_observation"]
        cfg["record_id_prefix"] = re.sub(r"[^A-Za-z0-9]", "", self.inp_prefix.text()).upper() or "REC"
        cfg["arm_splitting_policy"] = self.cmb_arm_split.currentData() or "disaggregate_all"
        cfg["new_row_triggers"] = " ".join(self.inp_newrow.toPlainText().split()) or cfg["new_row_triggers"]
        cfg["not_new_row"] = " ".join(self.inp_notnewrow.toPlainText().split()) or cfg["not_new_row"]
        cfg["special_cases"] = self._from_lines(self.inp_special) or cfg["special_cases"]

        cols = self._col_rows()
        cfg["custom_columns"] = cols

        cfg["confusable_measurements"] = self._from_lines(self.inp_confusable)
        cfg["value_locations"] = self._from_lines(self.inp_locations)
        cfg["domain_rules"] = self._from_lines(self.inp_domain_rules)
        # Answers without a widget any more (closed schema) keep a loaded prompt's values.
        for k in ("excluded_columns", "data_focus", "classify_variable_roles"):
            if k in self.wizard_cfg:
                cfg[k] = self.wizard_cfg[k]
        cfg["derived_outcomes"] = [[n, r] for n, r in self._table_values(self.tbl_derived) if n]

        cfg["extraction_rigor"] = self.cmb_rigor.currentData() or "strict_literal"
        cfg["auto_create_new_columns"] = False  # the Markdown prompt is a closed schema
        cfg["forbidden_assumptions"] = self._from_lines(self.inp_assumptions) or cfg["forbidden_assumptions"]

        cfg["auto_convert_units"] = self.chk_units.isChecked()
        cfg["vocabulary_normalization"] = self.cmb_vocab.currentData() or "controlled_synonyms"
        cfg["dispersion_handling"] = self.cmb_dispersion.currentData() or "explicit_typed"

        cfg["extract_from_figures"] = self.chk_figs.isChecked()
        cfg["extract_from_charts"] = self.chk_charts.isChecked()
        cfg["supplement_priority"] = self.cmb_supp.currentData() or "cross_check_prefer_tables"
        cfg["conflict_resolution"] = self.cmb_conflict.currentData() or "flag_never_guess"

        cfg["custom_pitfalls"] = self._from_lines(self.inp_pitfalls) or cfg["custom_pitfalls"]
        cfg["few_shot_example"] = " ".join(self.inp_fewshot.toPlainText().split())

        cfg["output_language"] = "English"  # all extracted text is always written in English
        # The audit share is chosen in the Audit & Results step; keep a loaded prompt's value.
        cfg["audit_sample_percent"] = int(self.wizard_cfg.get("audit_sample_percent", 20) or 20)
        cfg["excel_filename"] = prompt_builder._sanitize_filename(
            self.inp_xlsx_name.text(), ".xlsx", "Extracted_Research_Database.xlsx"
        ).replace(" ", "_")
        safe_docx = prompt_builder._sanitize_filename(
            self._strip_ext(self.inp_docx_name.text(), ".docx"), ".md", "prompt_data_extraction_custom.md"
        )
        return cfg, safe_docx

    def action_preview_prompt(self) -> None:
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            text = prompt_builder.build_markdown_prompt(cfg, Path(fname).with_suffix(".config.json").name)
            dlg = QDialog(self)
            dlg.setWindowTitle(f"Full Prompt Preview — {fname}")
            dlg.resize(820, 620)
            dl = QVBoxLayout(dlg)
            viewer = QPlainTextEdit(text)
            viewer.setReadOnly(True)
            viewer.setFont(QFont("Monospace", 10))
            btn_c = QPushButton("Close Preview")
            btn_c.clicked.connect(dlg.accept)
            dl.addWidget(viewer, 1)
            dl.addWidget(btn_c)
            polish_interaction(dlg)
            dlg.exec()
        except Exception as e:
            show_structured_error(self, "Preview Prompt", e, exc=e, open_logs_cb=self.open_developer_logs_tab)

    def action_save_wizard_answers(self) -> bool:
        """Saves only the answers (Prompts/<name>.config.json): no prompt text, no extraction script."""
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            launcher.ensure_workspace_dirs()
            out_docx = launcher.PROMPTS_DIR / fname
            if not launcher._is_within_dir(out_docx, launcher.PROMPTS_DIR):
                raise ValueError("Invalid target prompt filename.")
            out_cfg = out_docx.with_suffix(".config.json")
            out_cfg.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            self.wizard_filename = out_docx.name
            self.refresh_wizard_prompt_selector()
            self._wiz_saved_sig = self._wizard_signature()
            self._wiz_saved_name = out_cfg.name
            self._refresh_wizard_save_status()
            self.lbl_wiz_loaded.setText(
                f"Answers saved as Prompts/{out_cfg.name}. Click Save Prompt when you want to build the prompt."
            )
            return True
        except Exception as e:
            show_structured_error(self, "Save Answers", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return False

    def action_save_wizard_prompt(self, quiet: bool = False) -> bool:
        """Saves the designer answers as a prompt. quiet=True skips the 'what next' dialog."""
        if not self._col_rows():
            QMessageBox.warning(
                self, "No Columns Yet",
                "Add at least one column in step 2: each one becomes a column of your Excel table.\n\n"
                "Not finished? Use Save Draft to keep your answers for later.",
            )
            self._goto_wizard_step(self.WIZ_COLUMNS_STEP)
            return False
        try:
            cfg, fname = self._collect_cfg_from_wizard_widgets()
            launcher.ensure_workspace_dirs()
            out_docx = launcher.PROMPTS_DIR / fname
            if not launcher._is_within_dir(out_docx, launcher.PROMPTS_DIR):
                raise ValueError("Invalid target prompt filename.")
            saved_docx, _, _ = prompt_builder.save_prompt_artifacts(cfg, out_docx)
            settings = launcher.load_settings()
            script_path = launcher.GENERATED_SCRIPTS_DIR / f"extract_{saved_docx.stem}.py"
            if not launcher.generate_script_from_prompt(saved_docx, script_path, settings):
                raise RuntimeError(f"Failed to compile extraction script from '{saved_docx.name}'.")
            self.wizard_filename = saved_docx.name
            self.editor_current_docx = saved_docx
            self._ext_pick_prompt = saved_docx
            self.refresh_wizard_prompt_selector()
            self._wiz_saved_sig = self._wizard_signature()
            self._wiz_saved_name = saved_docx.name
            self._refresh_wizard_save_status()
            if quiet:
                return True
            box = QMessageBox(self)
            box.setWindowTitle("Prompt Saved")
            box.setIcon(QMessageBox.Information)
            box.setText(f"Your prompt is saved: Prompts/{saved_docx.name}")
            box.setInformativeText(
                "What next?\n• Run Extraction — start extracting data with this prompt (recommended).\n"
                "• Open in Prompt Editor — optional: read and fine-tune the text first.\n"
                "• Stay Here — keep changing your answers (save again afterwards)."
            )
            b_run = box.addButton("Run Extraction", QMessageBox.AcceptRole)
            b_edit = box.addButton("Open in Prompt Editor", QMessageBox.ActionRole)
            box.addButton("Stay Here", QMessageBox.RejectRole)
            box.setDefaultButton(b_run)
            box.exec()
            if box.clickedButton() == b_run:
                self.switch_page(PAGE_EXTRACTION)
            elif box.clickedButton() == b_edit:
                self.switch_page(PAGE_EDITOR)
            return True
        except Exception as e:
            show_structured_error(self, "Save Protocol", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return False
