"""
tools_dialogs.py
================

Modal utility dialogs and system helpers introduced in NAS Monitor v3.0.0:

* :class:`LogViewerDialog` — Live searchable viewer for ``journalctl`` and ``docker logs``.
* :class:`SnippetsDialog` — Save and execute favorite diagnostic SSH commands on the NAS.
* :class:`OnboardingDialog` — Clean first-run setup wizard (no hardcoded personal IPs).
* :func:`launch_ssh_terminal` — Open the OS native terminal connected directly to the NAS.
* :func:`check_github_latest_release` — Optional non-intrusive update checker.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import commands
from core.app_info import build_about_snapshot, format_diagnostics_text
import i18n
import paths
import resources
from config import AppConfig, missing_connection_fields
from workers import ActionWorker, ConnectionTestWorker, NetworkDiscoveryWorker, UpdateCheckWorker

logger = logging.getLogger("nasmonitor.tools")

_SAFE_SSH_HOST_RE = re.compile(r"^[a-zA-Z0-9._:\[\]-]{1,255}$")
_SAFE_SSH_USER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")


# --------------------------------------------------------------------------- #
# Native OS SSH Terminal Launcher (injection-safe across Windows/macOS/Linux)
# --------------------------------------------------------------------------- #
def launch_ssh_terminal(config: AppConfig) -> Tuple[bool, str]:
    """Open the operating system's native terminal directly connected to the NAS via SSH."""
    host = (config.host or "").strip()
    user = (config.username or "root").strip()
    port = int(config.port or 22)
    if not host:
        return False, "Configure o endereço IP/hostname da NAS primeiro."
    if not _SAFE_SSH_HOST_RE.match(host):
        return False, f"Endereço IP/hostname inválido para SSH: {host!r}"
    if not _SAFE_SSH_USER_RE.match(user):
        return False, f"Usuário SSH inválido: {user!r}"
    if not (1 <= port <= 65535):
        return False, f"Porta SSH inválida: {port}"

    ssh_args = ["ssh", "-p", str(port)]
    key_path = (config.ssh_key_path or "").strip()
    if key_path:
        if "\n" in key_path or "\r" in key_path or "\x00" in key_path:
            return False, "Caminho da chave SSH inválido."
        ssh_args += ["-i", key_path]
    ssh_args.append(f"{user}@{host}")
    posix_cmd = " ".join(shlex.quote(a) for a in ssh_args)

    try:
        if sys.platform.startswith("win"):
            if shutil.which("wt"):
                subprocess.Popen(["wt", "new-tab", "--", *ssh_args])
            else:
                win_cmd = subprocess.list2cmdline(ssh_args)
                subprocess.Popen(["cmd", "/c", "start", "NAS Monitor SSH", "cmd", "/k", win_cmd])
            return True, f"Terminal SSH aberto para {user}@{host}:{port}."

        if sys.platform == "darwin":
            apple_script = 'on run argv\ntell application "Terminal" to do script (item 1 of argv)\nend run'
            subprocess.Popen(["osascript", "-e", apple_script, posix_cmd])
            return True, f"Terminal.app aberto para {user}@{host}:{port}."

        linux_terms = [
            ("gnome-terminal", ["gnome-terminal", "--", *ssh_args]),
            ("konsole", ["konsole", "-e", *ssh_args]),
            ("xfce4-terminal", ["xfce4-terminal", "-x", *ssh_args]),
            ("kitty", ["kitty", *ssh_args]),
            ("alacritty", ["alacritty", "-e", *ssh_args]),
            ("x-terminal-emulator", ["x-terminal-emulator", "-e", *ssh_args]),
            ("xterm", ["xterm", "-e", *ssh_args]),
        ]
        for binary, argv in linux_terms:
            if shutil.which(binary):
                subprocess.Popen(argv)
                return True, f"Terminal ({binary}) aberto para {user}@{host}:{port}."

        return False, f"Nenhum emulador de terminal encontrado. Execute manualmente: {posix_cmd}"
    except Exception as exc:
        logger.warning("Falha ao abrir terminal SSH: %s", exc)
        return False, f"Não foi possível abrir o terminal: {exc}"


# --------------------------------------------------------------------------- #
# Live Log Viewer Dialog (systemd & Docker)
# --------------------------------------------------------------------------- #
class LogViewerDialog(QDialog):
    """Searchable, refreshable live log viewer for systemd units and Docker containers."""

    def __init__(
        self,
        config: AppConfig,
        title: str,
        fetcher: Callable[[object, int], str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._fetcher = fetcher
        self._raw_text: str = ""
        self._worker: Optional[ActionWorker] = None

        self.setWindowTitle(f"Logs — {title}")
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(920, int(avail.width() * 0.80)), min(640, int(avail.height() * 0.80)))
        else:
            self.resize(860, 580)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # Filter & controls row
        top = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filtrar linhas de log (ex.: error, warn, failed)...")
        self.search_input.textChanged.connect(self._apply_filter)

        self.lines_combo = QComboBox()
        for n in (80, 150, 300, 500):
            self.lines_combo.addItem(f"{n} linhas", n)
        self.lines_combo.setCurrentIndex(1)

        self.refresh_btn = QPushButton("Atualizar")
        self.refresh_btn.setObjectName("ActionButton")
        self.refresh_btn.setIcon(resources.theme_icon(resources.ICON_REFRESH, config.theme))
        self.refresh_btn.clicked.connect(self.reload_logs)

        top.addWidget(self.search_input, 1)
        top.addWidget(self.lines_combo)
        top.addWidget(self.refresh_btn)
        root.addLayout(top)

        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setFont(resources.font_mono())
        self.viewer.setPlainText("Carregando logs da NAS...")
        root.addWidget(self.viewer, 1)

        footer = QHBoxLayout()
        self.status_lbl = QLabel("Consultando...")
        self.status_lbl.setObjectName("CardHintLabel")
        copy_btn = QPushButton("Copiar")
        copy_btn.clicked.connect(self._copy_logs)
        close_btn = QPushButton("Fechar")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(self.status_lbl, 1)
        footer.addWidget(copy_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self.reload_logs()

    def reload_logs(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        lines = int(self.lines_combo.currentData() or 150)
        self.refresh_btn.setEnabled(False)
        self.status_lbl.setText(f"Buscando últimas {lines} linhas via SSH...")
        self._worker = ActionWorker(
            self._config,
            lambda ssh: self._fetcher(ssh, lines),
            parent=self,
        )
        self._worker.result_ready.connect(self._on_loaded)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_loaded(self, data: object) -> None:
        self.refresh_btn.setEnabled(True)
        self._raw_text = str(data or "")
        self._apply_filter()
        total = len(self._raw_text.splitlines())
        self.status_lbl.setText(f"{total} linhas carregadas.")

    def _on_failed(self, err: str) -> None:
        self.refresh_btn.setEnabled(True)
        self.status_lbl.setText("Erro ao buscar logs.")
        self.viewer.setPlainText(f"Falha ao obter logs:\n{err}")

    def _apply_filter(self) -> None:
        needle = self.search_input.text().strip().lower()
        if not needle:
            shown = self._raw_text
        else:
            shown = "\n".join(
                ln for ln in self._raw_text.splitlines() if needle in ln.lower()
            )
        self.viewer.setPlainText(shown or "(Nenhuma linha corresponde ao filtro.)")
        sb = self.viewer.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _copy_logs(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.viewer.toPlainText())
            self.status_lbl.setText("Logs copiados para a área de transferência.")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker and self._worker.isRunning():
            self._worker.stop()
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# Quick SSH Snippets Dialog (ServerBox-inspired)
# --------------------------------------------------------------------------- #
class SnippetsDialog(QDialog):
    """Run saved quick diagnostic SSH commands and manage custom snippets."""

    def __init__(
        self,
        config: AppConfig,
        on_snippets_changed: Optional[Callable[[List[Dict[str, str]]], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._on_changed = on_snippets_changed
        self._snippets: List[Dict[str, str]] = [dict(s) for s in config.effective_snippets()]
        self._worker: Optional[ActionWorker] = None

        self.setWindowTitle(f"Comandos Rápidos (Snippets SSH) — {config.host}")
        self.resize(840, 560)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(12)

        # Left list of snippets
        left = QVBoxLayout()
        self.list_widget = QListWidget()
        self.list_widget.setFixedWidth(250)
        self.list_widget.currentRowChanged.connect(self._on_select)
        left.addWidget(QLabel("Snippets salvos:"))
        left.addWidget(self.list_widget, 1)

        add_row = QHBoxLayout()
        add_btn = QPushButton("+ Novo")
        add_btn.clicked.connect(self._add_snippet)
        del_btn = QPushButton("Remover")
        del_btn.clicked.connect(self._delete_snippet)
        add_row.addWidget(add_btn)
        add_row.addWidget(del_btn)
        left.addLayout(add_row)
        body.addLayout(left)

        # Right editor + output
        right = QVBoxLayout()
        form = QFormLayout()
        self.name_input = QLineEdit()
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Ex.: df -hT -x tmpfs")
        form.addRow("Nome:", self.name_input)
        form.addRow("Comando SSH:", self.cmd_input)
        right.addLayout(form)

        act_row = QHBoxLayout()
        self.run_btn = QPushButton("Executar na NAS")
        self.run_btn.setObjectName("ActionButton")
        self.run_btn.clicked.connect(self._run_current)
        save_btn = QPushButton("Salvar Snippet")
        save_btn.clicked.connect(self._save_current)
        term_btn = QPushButton("Abrir Terminal SSH")
        term_btn.clicked.connect(self._open_native_term)
        act_row.addWidget(self.run_btn)
        act_row.addWidget(save_btn)
        act_row.addWidget(term_btn)
        act_row.addStretch(1)
        right.addLayout(act_row)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(resources.font_mono())
        self.output.setPlaceholderText("A saída do comando executado na NAS aparecerá aqui...")
        right.addWidget(self.output, 1)

        body.addLayout(right, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        self.status_lbl = QLabel("Pronto.")
        self.status_lbl.setObjectName("CardHintLabel")
        close_btn = QPushButton("Fechar")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(self.status_lbl, 1)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self._refresh_list(0)

    def _refresh_list(self, select_idx: int = 0) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for item in self._snippets:
            self.list_widget.addItem(QListWidgetItem(item["name"]))
        self.list_widget.blockSignals(False)
        if self._snippets:
            idx = max(0, min(select_idx, len(self._snippets) - 1))
            self.list_widget.setCurrentRow(idx)
            self._on_select(idx)

    def _on_select(self, row: int) -> None:
        if 0 <= row < len(self._snippets):
            self.name_input.setText(self._snippets[row]["name"])
            self.cmd_input.setText(self._snippets[row]["command"])

    def _add_snippet(self) -> None:
        self._snippets.append({"name": "Novo comando", "command": "uptime"})
        self._refresh_list(len(self._snippets) - 1)
        self.name_input.setFocus()

    def _delete_snippet(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._snippets) and len(self._snippets) > 1:
            self._snippets.pop(row)
            self._persist()
            self._refresh_list(max(0, row - 1))

    def _save_current(self) -> None:
        row = self.list_widget.currentRow()
        name = self.name_input.text().strip()
        cmd = self.cmd_input.text().strip()
        if not name or not cmd:
            QMessageBox.warning(self, "Snippets", "Informe nome e comando.")
            return
        if 0 <= row < len(self._snippets):
            self._snippets[row] = {"name": name, "command": cmd}
        else:
            self._snippets.append({"name": name, "command": cmd})
            row = len(self._snippets) - 1
        self._persist()
        self._refresh_list(row)
        self.status_lbl.setText(f"Snippet '{name}' salvo.")

    def _persist(self) -> None:
        if self._on_changed is not None:
            self._on_changed([dict(s) for s in self._snippets])

    def _run_current(self) -> None:
        cmd = self.cmd_input.text().strip()
        if not cmd:
            return
        if self._worker and self._worker.isRunning():
            return
        self.run_btn.setEnabled(False)
        self.status_lbl.setText("Executando na NAS via SSH...")
        self.output.setPlainText(f"$ {cmd}\n\nExecutando...")
        self._worker = ActionWorker(
            self._config,
            lambda ssh: commands.run_custom_snippet(ssh, cmd),
            parent=self,
        )
        self._worker.result_ready.connect(self._on_run_ok)
        self._worker.failed.connect(self._on_run_err)
        self._worker.start()

    def _on_run_ok(self, res: object) -> None:
        self.run_btn.setEnabled(True)
        if isinstance(res, tuple) and len(res) == 3:
            out, err, rc = res
            text = (out or "") + (f"\n[stderr]\n{err}" if err else "")
            self.output.setPlainText(text.strip() or "(Sem saída)")
            self.status_lbl.setText(f"Concluído (exit code {rc}).")
        else:
            self.output.setPlainText(str(res))
            self.status_lbl.setText("Concluído.")

    def _on_run_err(self, err: str) -> None:
        self.run_btn.setEnabled(True)
        self.status_lbl.setText("Falha na execução.")
        self.output.setPlainText(f"Erro: {err}")

    def _open_native_term(self) -> None:
        ok, msg = launch_ssh_terminal(self._config)
        self.status_lbl.setText(msg)
        if not ok:
            QMessageBox.information(self, "Terminal SSH", msg)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker and self._worker.isRunning():
            self._worker.stop()
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# First-Run Onboarding Wizard (Global, zero personal hardcoding)
# --------------------------------------------------------------------------- #
class OnboardingDialog(QDialog):
    """Interactive first-run & missing-data setup wizard with live SSH test & clear diagnostics."""

    def __init__(self, config: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = config
        self._test_worker: Optional[ConnectionTestWorker] = None
        self._scan_worker: Optional[NetworkDiscoveryWorker] = None
        self.setWindowTitle(f"Bem-vindo ao {paths.APP_NAME} v{paths.APP_VERSION}")
        self.setMinimumWidth(540)

        root = QVBoxLayout(self)
        root.setSpacing(12)

        hdr = QLabel(f"Configure sua NAS — {paths.APP_NAME}")
        hdr.setObjectName("PageHeaderTitle")
        sub = QLabel(
            "Informe os dados de acesso SSH da sua NAS para iniciar o monitoramento "
            "(não é necessário instalar nenhum agente no servidor)."
        )
        sub.setObjectName("PageHeaderSubtitle")
        sub.setWordWrap(True)
        root.addWidget(hdr)
        root.addWidget(sub)

        missing = missing_connection_fields(config)
        self.missing_banner = QLabel()
        self.missing_banner.setObjectName("InfoBanner")
        self.missing_banner.setWordWrap(True)
        if missing:
            self.missing_banner.setText(
                "⚠️ Dados obrigatórios pendentes: " + ", ".join(missing) + "."
            )
            root.addWidget(self.missing_banner)
        else:
            self.missing_banner.hide()

        form = QFormLayout()
        form.setSpacing(8)
        self.name_input = QLineEdit(config.profile_name or "Minha NAS")
        initial_host = "" if (config.host == "192.168.1.100" and not config.password and not config.ssh_key_path) else (config.host or "")
        host_row = QHBoxLayout()
        self.host_input = QLineEdit(initial_host)
        self.host_input.setPlaceholderText("Ex.: 192.168.1.100 ou nas.local")
        self.scan_btn = QPushButton(i18n.tr("act.discover_lan"))
        self.scan_btn.setToolTip("Varre a rede local procurando servidores NAS com SSH ativo")
        self.scan_btn.clicked.connect(self._on_scan_network)
        host_row.addWidget(self.host_input, 1)
        host_row.addWidget(self.scan_btn)

        self.discovered_combo = QComboBox()
        self.discovered_combo.hide()
        self.discovered_combo.currentIndexChanged.connect(self._on_discovered_selected)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(config.port or 22))
        self.user_input = QLineEdit(config.username or "root")
        self.user_input.setPlaceholderText("Ex.: root, admin ou seu usuário SSH")
        self.pass_input = QLineEdit(config.password or "")
        self.pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_input.setPlaceholderText("Senha SSH (ou passphrase da chave)")

        key_row = QHBoxLayout()
        self.key_input = QLineEdit(config.ssh_key_path or "")
        self.key_input.setPlaceholderText("Opcional: ~/.ssh/id_ed25519")
        browse_btn = QPushButton("Procurar...")
        browse_btn.clicked.connect(self._browse_ssh_key)
        key_row.addWidget(self.key_input, 1)
        key_row.addWidget(browse_btn)

        self.theme_combo = QComboBox()
        for key in resources.VALID_THEMES:
            self.theme_combo.addItem(resources.THEME_LABELS[key], key)
        idx = self.theme_combo.findData(resources.normalize_theme(config.theme))
        self.theme_combo.setCurrentIndex(idx if idx >= 0 else 0)

        self.lang_combo = QComboBox()
        for code, label in i18n.LANGUAGES.items():
            self.lang_combo.addItem(label, code)
        initial_lang = i18n.normalize_language(config.language or i18n.detect_system_language())
        lidx = self.lang_combo.findData(initial_lang)
        self.lang_combo.setCurrentIndex(lidx if lidx >= 0 else 0)

        form.addRow("Nome do perfil:", self.name_input)
        form.addRow("IP / Hostname *:", host_row)
        form.addRow("", self.discovered_combo)
        form.addRow("Porta SSH:", self.port_spin)
        form.addRow("Usuário SSH *:", self.user_input)
        form.addRow("Senha SSH:", self.pass_input)
        form.addRow("Chave SSH (Opcional):", key_row)
        form.addRow("Tema visual:", self.theme_combo)
        form.addRow("Idioma:", self.lang_combo)
        root.addLayout(form)

        # Live test feedback area
        test_row = QHBoxLayout()
        self.test_btn = QPushButton(i18n.tr("act.test_conn"))
        self.test_btn.setObjectName("ActionButton")
        self.test_btn.clicked.connect(self._on_test_connection)
        self.test_status_label = QLabel("")
        self.test_status_label.setWordWrap(True)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_status_label, 1)
        root.addLayout(test_row)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.cancel_btn = QPushButton(i18n.tr("act.later"))
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton(i18n.tr("act.save_connect"))
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_ok)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

    def _on_scan_network(self) -> None:
        if self._scan_worker and self._scan_worker.isRunning():
            return
        self.scan_btn.setEnabled(False)
        self.test_status_label.setText("🔍 Procurando servidores NAS / SSH na rede local...")
        self.test_status_label.setStyleSheet("")
        self._scan_worker = NetworkDiscoveryWorker(ssh_port=self.port_spin.value(), parent=self)
        self._scan_worker.finished_scan.connect(self._on_scan_finished)
        self._scan_worker.start()

    def _on_scan_finished(self, devices: list) -> None:
        self.scan_btn.setEnabled(True)
        theme = str(self.theme_combo.currentData() or self._config.theme)
        self.discovered_combo.blockSignals(True)
        self.discovered_combo.clear()
        if not devices:
            self.discovered_combo.hide()
            self.test_status_label.setText(
                "Nenhuma NAS com SSH encontrada na sub-rede local. Digite o IP manualmente."
            )
            self.test_status_label.setStyleSheet(
                f"color: {resources.semantic_color('warning', theme)}; font-weight: 600;"
            )
            self.discovered_combo.blockSignals(False)
            return

        self.discovered_combo.addItem(f"Selecione uma NAS encontrada ({len(devices)})...", "")
        for dev in devices:
            self.discovered_combo.addItem(dev.display_label, dev.ip)
        self.discovered_combo.show()
        self.discovered_combo.blockSignals(False)
        if len(devices) == 1:
            self.discovered_combo.setCurrentIndex(1)
        self.test_status_label.setText(
            f"✅ {len(devices)} dispositivo(s) com SSH encontrado(s) na rede local."
        )
        self.test_status_label.setStyleSheet(
            f"color: {resources.semantic_color('ok', theme)}; font-weight: 600;"
        )

    def _on_discovered_selected(self, index: int) -> None:
        if index <= 0:
            return
        ip = str(self.discovered_combo.itemData(index) or "").strip()
        if ip:
            self.host_input.setText(ip)

    def _browse_ssh_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar Chave Privada SSH",
            str(Path.home() / ".ssh") if (Path.home() / ".ssh").exists() else str(Path.home()),
        )
        if path:
            self.key_input.setText(path)

    def _collect_missing_inputs(self) -> List[str]:
        missing: List[str] = []
        if not self.host_input.text().strip():
            missing.append("IP / Hostname da NAS")
        if not self.user_input.text().strip():
            missing.append("Usuário SSH")
        if not self.pass_input.text() and not self.key_input.text().strip():
            missing.append("Senha ou Chave SSH")
        return missing

    def _build_preview_config(self) -> AppConfig:
        import copy
        cfg = copy.deepcopy(self._config)
        return self.apply_to_config(cfg)

    def _on_test_connection(self) -> None:
        missing = self._collect_missing_inputs()
        if missing:
            self.test_status_label.setText("⚠️ Preencha antes de testar: " + ", ".join(missing) + ".")
            self.test_status_label.setStyleSheet(
                f"color: {resources.semantic_color('warning', self._config.theme)}; font-weight: 600;"
            )
            return

        if self._test_worker and self._test_worker.isRunning():
            return

        self.test_btn.setEnabled(False)
        self.test_status_label.setText(f"Testando conexão SSH com {self.host_input.text().strip()}...")
        self.test_status_label.setStyleSheet("")

        preview_cfg = self._build_preview_config()
        self._test_worker = ConnectionTestWorker(preview_cfg, parent=self)
        self._test_worker.completed.connect(self._on_test_completed)
        self._test_worker.start()

    def _on_test_completed(self, ok: bool, msg: str) -> None:
        self.test_btn.setEnabled(True)
        theme = str(self.theme_combo.currentData() or self._config.theme)
        if ok:
            self.test_status_label.setText(f"✅ {msg}")
            self.test_status_label.setStyleSheet(
                f"color: {resources.semantic_color('ok', theme)}; font-weight: 600;"
            )
        else:
            self.test_status_label.setText(f"❌ {msg}")
            self.test_status_label.setStyleSheet(
                f"color: {resources.semantic_color('danger', theme)}; font-weight: 600;"
            )

    def _on_ok(self) -> None:
        missing = self._collect_missing_inputs()
        if missing:
            QMessageBox.warning(
                self,
                paths.APP_NAME,
                "Faltam dados obrigatórios para conectar à sua NAS:\n\n• "
                + "\n• ".join(missing)
                + "\n\nPreencha esses campos (ou clique em 'Configurar Depois').",
            )
            if not self.host_input.text().strip():
                self.host_input.setFocus()
            elif not self.user_input.text().strip():
                self.user_input.setFocus()
            else:
                self.pass_input.setFocus()
            return
        self.accept()

    def apply_to_config(self, config: AppConfig) -> AppConfig:
        config.profile_name = self.name_input.text().strip() or "Minha NAS"
        config.host = self.host_input.text().strip()
        config.port = self.port_spin.value()
        config.username = self.user_input.text().strip() or "root"
        config.password = self.pass_input.text()
        config.ssh_key_path = self.key_input.text().strip()
        config.theme = str(self.theme_combo.currentData() or resources.DARK_THEME)
        config.language = str(self.lang_combo.currentData() or i18n.DEFAULT_LANGUAGE)
        config.ensure_profiles_synced()
        return config

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._test_worker and self._test_worker.isRunning():
            self._test_worker.quit()
            self._test_worker.wait(1500)
        if self._scan_worker and self._scan_worker.isRunning():
            self._scan_worker.cancel()
            self._scan_worker.quit()
            self._scan_worker.wait(1500)
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# Dynamic Self-Updating About Dialog (mirrors pdf_report modular pattern)
# --------------------------------------------------------------------------- #
class AboutDialog(QDialog):
    """Dynamic About dialog populated live from ``core.app_info.build_about_snapshot``."""

    def __init__(self, config: Optional[AppConfig] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._config = config or AppConfig()
        self._snapshot = build_about_snapshot(self._config)
        self._update_worker: Optional[UpdateCheckWorker] = None
        self._found_update_url: str = ""

        self.setWindowTitle(
            f"{i18n.tr('about.title')} — {self._snapshot['app_name']} v{self._snapshot['version']}"
        )
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(680, int(avail.width() * 0.72)), min(560, int(avail.height() * 0.76)))
        else:
            self.resize(640, 520)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(12)

        # Header with app icon, title, version pill & companion tagline
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(14)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(56, 56)
        icon_lbl.setPixmap(resources.app_icon().pixmap(52, 52))
        hdr_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        title_lbl = QLabel(f"{self._snapshot['app_name']}  v{self._snapshot['version']}")
        title_lbl.setObjectName("PageHeaderTitle")
        tagline_lbl = QLabel(self._snapshot["tagline"])
        tagline_lbl.setObjectName("PageHeaderSubtitle")
        tagline_lbl.setWordWrap(True)

        stats = self._snapshot["dynamic_stats"]
        stats_lbl = QLabel(
            f"{self._snapshot['license']}  ·  "
            f"{stats['themes']} temas  ·  "
            f"{stats['languages']} idiomas  ·  "
            f"{stats['web_presets']} presets web  ·  "
            f"{stats['pdf_sections']} módulos PDF"
        )
        stats_lbl.setObjectName("CardHintLabel")
        stats_lbl.setWordWrap(True)

        title_col.addWidget(title_lbl)
        title_col.addWidget(tagline_lbl)
        title_col.addWidget(stats_lbl)
        hdr_row.addLayout(title_col, 1)
        root.addLayout(hdr_row)

        # 3 clean tabs: Overview & Features | What's New | System & License
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_overview_tab(), i18n.tr("about.tab_overview"))
        self.tabs.addTab(self._build_changelog_tab(), i18n.tr("about.tab_changelog"))
        self.tabs.addTab(self._build_system_tab(), i18n.tr("about.tab_system"))
        root.addWidget(self.tabs, 1)

        # Update status banner line
        self.update_status_lbl = QLabel("")
        self.update_status_lbl.setObjectName("CardHintLabel")
        self.update_status_lbl.setWordWrap(True)
        root.addWidget(self.update_status_lbl)

        # Action footer
        footer = QHBoxLayout()
        footer.setSpacing(8)

        self.github_btn = QPushButton(i18n.tr("about.open_github"))
        self.github_btn.clicked.connect(self._on_open_github)

        self.check_upd_btn = QPushButton(i18n.tr("about.check_updates"))
        self.check_upd_btn.setObjectName("ActionButton")
        self.check_upd_btn.clicked.connect(self._on_check_updates)

        self.copy_btn = QPushButton(i18n.tr("about.copy_diag"))
        self.copy_btn.clicked.connect(self._on_copy_diagnostics)

        close_btn = QPushButton(i18n.tr("act.close"))
        close_btn.setObjectName("PrimaryButton")
        close_btn.clicked.connect(self.accept)

        footer.addWidget(self.github_btn)
        footer.addWidget(self.check_upd_btn)
        footer.addWidget(self.copy_btn)
        footer.addStretch(1)
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def _build_overview_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setSpacing(10)

        desc = QLabel(self._snapshot["description"])
        desc.setObjectName("InfoBanner")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        for cap in self._snapshot["capabilities"]:
            card = QFrame()
            card.setObjectName("MacCard")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(10, 8, 10, 8)
            c_lay.setSpacing(3)
            t = QLabel(f"{cap.icon}  {cap.title}")
            t.setStyleSheet("font-weight: 600;")
            d = QLabel(cap.description)
            d.setObjectName("CardHintLabel")
            d.setWordWrap(True)
            c_lay.addWidget(t)
            c_lay.addWidget(d)
            lay.addWidget(card)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _build_changelog_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 8, 6, 8)
        lay.setSpacing(10)

        for ver, items in self._snapshot["release_notes"]:
            box = QFrame()
            box.setObjectName("MacCard")
            b_lay = QVBoxLayout(box)
            b_lay.setContentsMargins(10, 8, 10, 8)
            b_lay.setSpacing(4)
            badge = " (atual)" if ver == self._snapshot["version"] else ""
            vh = QLabel(f"v{ver}{badge}")
            vh.setStyleSheet("font-weight: 700;")
            b_lay.addWidget(vh)
            for bullet in items:
                bl = QLabel(f"• {bullet}")
                bl.setWordWrap(True)
                b_lay.addWidget(bl)
            lay.addWidget(box)

        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _build_system_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(10)

        rt = self._snapshot["runtime"]
        form = QFormLayout()
        form.setSpacing(8)
        for label, value in (
            ("Versão:", f"v{self._snapshot['version']}"),
            ("Sistema Operacional:", rt["os"]),
            ("Python:", rt["python"]),
            ("Interface (Qt):", rt["qt"]),
            ("Modo de Execução:", rt["mode"]),
            ("Pasta de Dados:", rt["data_dir"]),
            ("Repositório:", self._snapshot["repo_url"]),
            ("Licença:", self._snapshot["license"]),
        ):
            val_lbl = QLabel(str(value))
            val_lbl.setWordWrap(True)
            val_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(label, val_lbl)
        lay.addLayout(form)

        priv_note = QLabel(
            "🔒 Privacidade: o NAS Companion conecta-se diretamente à sua NAS via SSH local/VPN, "
            "criptografa senhas/tokens localmente com Fernet (permissão 0600) e não envia nenhuma telemetria."
        )
        priv_note.setObjectName("InfoBanner")
        priv_note.setWordWrap(True)
        lay.addWidget(priv_note)
        lay.addStretch(1)
        return page

    def _on_open_github(self) -> None:
        url = self._found_update_url or self._snapshot.get("repo_url", "")
        if url:
            webbrowser.open(url)

    def _on_copy_diagnostics(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(format_diagnostics_text(self._snapshot))
            self.update_status_lbl.setText(f"✅ {i18n.tr('about.copied')}")

    def _on_check_updates(self) -> None:
        if self._update_worker and self._update_worker.isRunning():
            return
        repo = self._snapshot.get("repo", "")
        if not repo or "/" not in repo:
            self.update_status_lbl.setText("Nenhum repositório GitHub configurado.")
            return
        self.check_upd_btn.setEnabled(False)
        self.update_status_lbl.setText(f"Consultando GitHub Releases ({repo})...")
        self._got_update = False
        self._update_worker = UpdateCheckWorker(repo, self._snapshot["version"], parent=self)
        self._update_worker.update_available.connect(self._on_update_found)
        self._update_worker.finished.connect(self._on_update_check_done)
        self._update_worker.start()

    def _on_update_found(self, tag: str, url: str) -> None:
        self._got_update = True
        self._found_update_url = url
        self.update_status_lbl.setText(
            f"⬆️ Nova versão disponível: {tag} — clique em '{i18n.tr('about.open_github')}' para baixar."
        )
        self.update_status_lbl.setStyleSheet(
            f"color: {resources.semantic_color('ok', self._config.theme)}; font-weight: 600;"
        )

    def _on_update_check_done(self) -> None:
        self.check_upd_btn.setEnabled(True)
        if not getattr(self, "_got_update", False):
            self.update_status_lbl.setText(f"✅ {i18n.tr('about.up_to_date')}")
            self.update_status_lbl.setStyleSheet("")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._update_worker and self._update_worker.isRunning():
            self._update_worker.quit()
            self._update_worker.wait(1500)
        super().closeEvent(event)


# --------------------------------------------------------------------------- #
# Lightweight GitHub Releases Update Checker (supports stable + beta releases)
# --------------------------------------------------------------------------- #
def check_github_latest_release(repo: str = "", timeout: float = 4.0) -> Optional[Tuple[str, str]]:
    """Query GitHub latest release (falling back to latest pre-release) for ``owner/name``."""
    if not repo or "/" not in repo:
        return None
    headers = {"User-Agent": f"NASCompanion/{paths.APP_VERSION}"}
    endpoints = (
        f"https://api.github.com/repos/{repo}/releases/latest",
        f"https://api.github.com/repos/{repo}/releases?per_page=1",
    )
    for url in endpoints:
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                data = raw[0] if isinstance(raw, list) and raw else raw
                if isinstance(data, dict):
                    tag = str(data.get("tag_name") or "").strip()
                    html_url = str(data.get("html_url") or "").strip()
                    if tag:
                        return tag, html_url
        except Exception:
            continue
    return None
