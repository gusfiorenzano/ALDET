"""AI & API Key step: provider, model, plan limits, API key and connection test."""

from html import escape as html_escape
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

import aldet_shared
import launcher
from gui.common import (
    _make_card, _page_header, _wrap_vertical_scroll, ApiPingThread, FitComboBox, PAGE_SETTINGS,
    show_structured_error,
)
from gui.theme import COLORS, SPACE


class AiSettingsPage:
    """MainWindow methods of this page (mixed into gui_app.MainWindow)."""

    def _build_settings_page(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(SPACE["page_x"], SPACE["page_y"], SPACE["page_x"], SPACE["page_y"])
        lay.setSpacing(12)

        _page_header(lay, PAGE_SETTINGS, "Choose the AI that will read your articles and paste its API key. The key is stored only on this computer (.env).")

        card = _make_card()
        form = QFormLayout(card)
        form.setContentsMargins(20, 18, 20, 18)
        form.setSpacing(12)

        self.cmb_prov = FitComboBox()
        for pk, pv in launcher.PROVIDERS.items():
            self.cmb_prov.addItem(pv["name"], pk)
        self.cmb_prov.currentIndexChanged.connect(self._on_provider_changed)

        # Non-editable QComboBox guarantees clicking anywhere ALWAYS opens the dropdown on any OS!
        self.cmb_model = FitComboBox()
        self.cmb_model.setEditable(False)
        self.cmb_model.currentIndexChanged.connect(self._on_model_combo_changed)

        self.inp_custom_model = QLineEdit()
        self.inp_custom_model.setPlaceholderText("Type exact custom model ID (e.g., claude-sonnet-5-5)")
        self.inp_custom_model.setVisible(False)

        model_box = QVBoxLayout()
        model_box.setSpacing(6)
        model_box.addWidget(self.cmb_model)
        model_box.addWidget(self.inp_custom_model)

        self.inp_baseurl = QLineEdit()
        self.inp_baseurl.setPlaceholderText("http://localhost:11434/v1")

        fb_h = QHBoxLayout()
        self.inp_fallbacks = QLineEdit()
        self.inp_fallbacks.setPlaceholderText("Comma-separated backup model IDs (leave blank to disable)")
        btn_auto_fb = QPushButton("Suggest Free Backups")
        btn_auto_fb.setToolTip("Fill in free models to use automatically when the main model hits its limit.")
        btn_auto_fb.clicked.connect(self.action_fill_free_fallback_chain)
        fb_h.addWidget(self.inp_fallbacks, 1)
        fb_h.addWidget(btn_auto_fb)

        self.cmb_plan = FitComboBox()
        self.cmb_plan.currentIndexChanged.connect(self._on_plan_or_model_changed)

        self.free_setup_box = QWidget()
        free_h = QHBoxLayout(self.free_setup_box)
        free_h.setContentsMargins(0, 0, 0, 0)
        self.btn_free_setup = QPushButton("Best Setup for the Free API")
        self.btn_free_setup.setToolTip(
            "Ready-made setup for extracting articles with a free Gemini API key: Gemini 3.8 Flash as the main model, "
            "then backups with their own daily quota (3.6 Flash, 4 Hydrogen, 3.5 Flash-Lite, 3.1 Flash-Lite) and the "
            "Free Tier limits. Gemini 4 Neon is left out: free keys have little or no quota for it. Sends no request: "
            "during the extraction a model this key cannot use, or whose daily quota is used up, is skipped and the "
            "next one takes over.")
        self.btn_free_setup.clicked.connect(self.action_free_gemini_setup)
        self.lbl_free_setup = QLabel("Main model, backups and limits optimized for extracting on the free plan.")
        self.lbl_free_setup.setWordWrap(True)
        free_h.addWidget(self.btn_free_setup)
        free_h.addWidget(self.lbl_free_setup, 1)

        caps_h = QHBoxLayout()
        self.spn_rpm = QSpinBox()
        self.spn_rpm.setRange(1, 5000)
        self.spn_tpm = QSpinBox()
        self.spn_tpm.setRange(1000, 50000000)
        self.spn_tpm.setSingleStep(10000)
        self.spn_rpd = QSpinBox()
        self.spn_rpd.setRange(1, 1000000)
        caps_h.addWidget(QLabel("RPM:"))
        caps_h.addWidget(self.spn_rpm)
        caps_h.addWidget(QLabel("TPM:"))
        caps_h.addWidget(self.spn_tpm)
        caps_h.addWidget(QLabel("RPD:"))
        caps_h.addWidget(self.spn_rpd)
        caps_h.addStretch(1)

        key_h = QHBoxLayout()
        self.inp_apikey = QLineEdit()
        self.inp_apikey.setEchoMode(QLineEdit.Password)
        self.inp_apikey.setPlaceholderText("Paste your API key here...")
        self.btn_toggle_key = QPushButton("Show")
        self.btn_toggle_key.setCheckable(True)
        self.btn_toggle_key.toggled.connect(self._on_toggle_apikey_visibility)
        btn_get_k = QPushButton("Get a Key")
        btn_get_k.setToolTip("Opens the provider's page where you can create an API key.")
        btn_get_k.clicked.connect(self.action_open_key_url)
        key_h.addWidget(self.inp_apikey, 1)
        key_h.addWidget(self.btn_toggle_key)
        key_h.addWidget(btn_get_k)

        self.lbl_key_status = QLabel("")
        self.lbl_key_status.setWordWrap(True)

        form.addRow("AI Provider:", self.cmb_prov)
        form.addRow("Free Gemini API:", self.free_setup_box)
        form.addRow("Primary Model:", model_box)
        form.addRow("Custom Base URL:", self.inp_baseurl)
        form.addRow("Fallback Models:", fb_h)
        form.addRow("API Plan Preset:", self.cmb_plan)
        form.addRow("Rate Limits:", caps_h)
        form.addRow("API Key (.env):", key_h)
        form.addRow("", self.lbl_key_status)
        lay.addWidget(card)

        btns_h = QHBoxLayout()
        btn_save_s = QPushButton("Save")
        btn_save_s.clicked.connect(self.action_save_settings)
        self.btn_ping = QPushButton("Test Connection")
        self.btn_ping.setObjectName("PrimaryBtn")
        self.btn_ping.setToolTip("Saves your settings first, then sends one tiny request to check the key and model.")
        self.btn_ping.clicked.connect(self.action_test_connection)
        self.lbl_ping_res = QLabel("")
        self.lbl_ping_res.setWordWrap(True)
        btns_h.addWidget(self.btn_ping)
        btns_h.addWidget(btn_save_s)
        btns_h.addWidget(self.lbl_ping_res, 1)
        lay.addLayout(btns_h)
        lay.addStretch(1)
        return _wrap_vertical_scroll(container)

    def _on_toggle_apikey_visibility(self, checked: bool) -> None:
        self.inp_apikey.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.btn_toggle_key.setText("Hide" if checked else "Show")
        if checked and not self.inp_apikey.text().strip():
            self.lbl_key_status.setText(
                f"<span style='color:{COLORS['warning']};font-weight:700;'>API key field is empty — paste your key above and click Save.</span>"
            )

    def _current_model_id_clean(self) -> str:
        data = self.cmb_model.currentData()
        if data == "__custom__":
            return self.inp_custom_model.text().strip()
        return str(data or "").strip()

    def _on_model_combo_changed(self) -> None:
        is_custom = (self.cmb_model.currentData() == "__custom__")
        self.inp_custom_model.setVisible(is_custom)
        self._on_plan_or_model_changed()

    def _on_provider_changed(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        pinfo = launcher.PROVIDERS[pkey]
        self.cmb_model.blockSignals(True)
        self.cmb_model.clear()
        for mid, desc in pinfo["models"]:
            self.cmb_model.addItem(f"{mid}  —  {desc}", mid)
        self.cmb_model.addItem("Custom model ID (type manually)...", "__custom__")
        self.cmb_model.blockSignals(False)
        self.inp_custom_model.setVisible(False)
        self.inp_custom_model.clear()

        self.free_setup_box.setVisible(pkey == "gemini")
        self.inp_baseurl.setEnabled(pkey == "custom")
        self.inp_baseurl.setText(pinfo.get("base_url", ""))

        self.cmb_plan.blockSignals(True)
        self.cmb_plan.clear()
        for pl_k, pl_v in pinfo["plans"].items():
            self.cmb_plan.addItem(pl_v["label"], pl_k)
        self.cmb_plan.addItem("Custom rate limits", "custom")
        self.cmb_plan.blockSignals(False)

        saved_k = launcher.get_saved_api_key(pkey)
        self.inp_apikey.setText(saved_k)
        self.btn_toggle_key.setChecked(False)
        self.inp_apikey.setEchoMode(QLineEdit.Password)
        self.btn_toggle_key.setText("Show")

        self._on_plan_or_model_changed()
        self._refresh_key_badge(pkey)
        self.refresh_requirements_page(force=True, provider_override=pkey)

    def _refresh_key_badge(self, pkey: str) -> None:
        pinfo = launcher.PROVIDERS[pkey]
        has_k = bool(launcher.get_saved_api_key(pkey))
        if has_k:
            self.lbl_key_status.setText(
                f"<span style='color:{COLORS['success']};font-weight:700;'>{pinfo['env_key']} is saved in .env (click 'Show' to view or paste a new key to replace it)</span>"
            )
        else:
            self.lbl_key_status.setText(
                f"<span style='color:{COLORS['warning']};font-weight:700;'>No {pinfo['env_key']} saved in .env yet</span>"
            )

    def _on_plan_or_model_changed(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        pl_k = self.cmb_plan.currentData()
        if not pl_k or pl_k == "custom" or pl_k not in launcher.PROVIDERS[pkey]["plans"]:
            return
        rates_map = launcher.PROVIDERS[pkey]["plans"][pl_k]["rates"]
        mid = self._current_model_id_clean()
        preset = rates_map.get(mid, rates_map["_default"])
        self.spn_rpm.setValue(preset["rpm"])
        self.spn_tpm.setValue(preset["tpm"])
        self.spn_rpd.setValue(preset["rpd"])

    def load_settings_into_form(self) -> None:
        s = launcher.load_settings()
        prov = s["provider"] if s.get("provider") in launcher.PROVIDERS else "gemini"
        pi = self.cmb_prov.findData(prov)
        self.cmb_prov.blockSignals(True)
        self.cmb_prov.setCurrentIndex(max(0, pi))
        self.cmb_prov.blockSignals(False)
        self._on_provider_changed()

        mi = self.cmb_model.findData(s["model"])
        if mi >= 0:
            self.cmb_model.setCurrentIndex(mi)
            self.inp_custom_model.setVisible(False)
        else:
            ci = self.cmb_model.findData("__custom__")
            self.cmb_model.setCurrentIndex(max(0, ci))
            self.inp_custom_model.setVisible(True)
            self.inp_custom_model.setText(s["model"])

        if s.get("base_url"):
            self.inp_baseurl.setText(s["base_url"])
        self.inp_fallbacks.setText(", ".join(s.get("fallback_models", [])))

        pli = self.cmb_plan.findData(s.get("plan", "free"))
        self.cmb_plan.setCurrentIndex(pli if pli >= 0 else self.cmb_plan.count() - 1)
        self.spn_rpm.setValue(int(s.get("rpm", 6)))
        self.spn_tpm.setValue(int(s.get("tpm", 180000)))
        self.spn_rpd.setValue(int(s.get("rpd", 450)))

    def action_fill_free_fallback_chain(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        chain = launcher.PROVIDERS[pkey].get("free_fallback_chain", [])
        primary = self._current_model_id_clean()
        filtered = [m for m in chain if m != primary]
        if not filtered:
            filtered = [m for m, _ in launcher.PROVIDERS[pkey]["models"] if m != primary]
        # Only models this key can use (some are released to a few users only).
        key = self.inp_apikey.text().strip() or launcher.get_saved_api_key(pkey)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            available = launcher.models_for_key(pkey, key)
        finally:
            QApplication.restoreOverrideCursor()
        if available:
            filtered = [m for m in filtered if m in available]
        self.inp_fallbacks.setText(", ".join(filtered))

    def action_free_gemini_setup(self) -> None:
        if (self.cmb_prov.currentData() or "gemini") != "gemini":
            return
        setup = launcher.free_gemini_setup()
        mi = self.cmb_model.findData(setup["model"])
        self.cmb_model.setCurrentIndex(mi if mi >= 0 else max(0, self.cmb_model.findData("__custom__")))
        if mi < 0:
            self.inp_custom_model.setText(setup["model"])
        self.inp_fallbacks.setText(", ".join(setup["fallback_models"]))
        pli = self.cmb_plan.findData(setup["plan"])
        if pli >= 0:
            self.cmb_plan.setCurrentIndex(pli)
        self._on_plan_or_model_changed()
        if self._gather_and_persist_settings():
            self.lbl_free_setup.setText(
                f"<span style='color:{COLORS['success']};font-weight:700;'>Saved: main {html_escape(setup['model'])} · backups "
                f"{html_escape(', '.join(setup['fallback_models']))} · Free Tier limits</span>")

    def action_open_key_url(self) -> None:
        pkey = self.cmb_prov.currentData() or "gemini"
        url = launcher.PROVIDERS[pkey].get("key_url", "")
        if url.startswith("http"):
            QDesktopServices.openUrl(QUrl(url))

    def _gather_and_persist_settings(self) -> Optional[Dict[str, Any]]:
        try:
            pkey = self.cmb_prov.currentData() or "gemini"
            mid = self._current_model_id_clean()
            if not mid:
                raise ValueError("Primary Model ID cannot be empty.")
            burl = self.inp_baseurl.text().strip()
            if pkey == "custom" and burl and not aldet_shared.validate_http_url(burl):
                raise ValueError("Custom Base URL must start with http:// or https://")
            fbs = [x.strip() for x in self.inp_fallbacks.text().split(",") if x.strip() and x.strip() != mid]
            pl_k = self.cmb_plan.currentData() or "custom"
            settings = {
                "provider": pkey,
                "model": mid,
                "fallback_models": fbs,
                "base_url": burl if pkey == "custom" else launcher.PROVIDERS[pkey].get("base_url", ""),
                "plan": pl_k,
                "plan_label": self.cmb_plan.currentText(),
                "rpm": self.spn_rpm.value(),
                "tpm": self.spn_tpm.value(),
                "rpd": self.spn_rpd.value(),
            }
            launcher.save_settings(settings)
            entered_k = self.inp_apikey.text().strip()
            if entered_k:
                launcher.save_api_key_to_env(pkey, entered_k)
            self._refresh_key_badge(pkey)
            self._refresh_top_ai_badge()
            self.refresh_requirements_page(force=True, provider_override=pkey)
            self.refresh_overview()
            return settings
        except Exception as e:
            show_structured_error(self, "Save AI Settings", e, exc=e, open_logs_cb=self.open_developer_logs_tab)
            return None

    def action_save_settings(self) -> None:
        s = self._gather_and_persist_settings()
        if s:
            self.lbl_ping_res.setText(f"<span style='color:{COLORS['success']};font-weight:700;'>Settings saved successfully.</span>")

    def action_test_connection(self) -> None:
        s = self._gather_and_persist_settings()
        if not s:
            return
        self.btn_ping.setEnabled(False)
        self.lbl_ping_res.setText(f"<span style='color:{COLORS['accent_text']};'>Testing live API connection...</span>")
        self.ping_thread = ApiPingThread(s)
        self.ping_thread.finished_ping.connect(self._on_ping_done)
        self.ping_thread.start()

    def _on_ping_done(self, ok: bool, msg: str, dt: float) -> None:
        self.btn_ping.setEnabled(True)
        self._refresh_top_ai_badge()
        if ok:
            self.lbl_ping_res.setText(f"<span style='color:{COLORS['success']};font-weight:700;'>Connection OK ({dt:.1f}s) — {msg}</span>")
        else:
            self.lbl_ping_res.setText(f"<span style='color:{COLORS['danger']};font-weight:700;'>Connection test failed.</span>")
            show_structured_error(self, "API Connection Test", msg, open_logs_cb=self.open_developer_logs_tab)
