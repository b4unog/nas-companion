"""
main.py
=======

Entry point for NAS Monitor.

Sets up logging, configures global exception handling, initializes the
QApplication, applies stylesheets/resources, and manages clean startup/shutdown
lifecycle for GUI execution (both from source and as a frozen executable).
"""

from __future__ import annotations

import getpass
import logging
from logging.handlers import RotatingFileHandler
import re
import sys
from typing import Any, Type

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

import paths


def _single_instance_key() -> str:
    try:
        user = re.sub(r"[^a-zA-Z0-9_-]", "_", getpass.getuser())
    except Exception:
        user = "default"
    return f"NASCompanion_SingleInstance_IPC_{user}"


def _configure_logging() -> None:
    """Configure structured logging for file and standard console output."""
    log_dir = paths.get_log_dir()
    log_file = log_dir / "nasmonitor.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    if sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)


def _handle_exception(
    exc_type: Type[BaseException],
    exc_value: BaseException,
    exc_traceback: Any,
) -> None:
    """Global exception hook to prevent silent crashes and log unhandled errors."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    logger = logging.getLogger("nasmonitor")
    logger.critical("Exceção não tratada capturada:", exc_info=(exc_type, exc_value, exc_traceback))

    if QApplication.instance():
        try:
            msg_box = QMessageBox()
            msg_box.setIcon(QMessageBox.Icon.Critical)
            msg_box.setWindowTitle(f"Erro Inesperado - {paths.APP_NAME}")
            msg_box.setText("Ocorreu um erro inesperado na aplicação.")
            msg_box.setInformativeText(str(exc_value))
            msg_box.exec()
        except Exception as msg_exc:
            logger.error("Erro ao exibir diálogo de exceção: %s", msg_exc)


def main() -> int:
    """Configure logging, initialize Qt environment, and start the application event loop."""
    if "--version" in sys.argv:
        print(f"{paths.APP_NAME} v{paths.APP_VERSION}")
        return 0

    _configure_logging()
    logger = logging.getLogger("nasmonitor")
    logger.info(
        "Iniciando %s v%s (frozen=%s, data_dir=%s)...",
        paths.APP_NAME,
        paths.APP_VERSION,
        paths.is_frozen(),
        paths.get_data_dir(),
    )

    sys.excepthook = _handle_exception

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName(paths.APP_NAME)
    app.setApplicationVersion(paths.APP_VERSION)
    app.setOrganizationName("NASCompanion")

    # Single-instance guard (scoped per OS user)
    ipc_key = _single_instance_key()
    probe_socket = QLocalSocket()
    probe_socket.connectToServer(ipc_key)
    if probe_socket.waitForConnected(250):
        probe_socket.write(b"SHOW")
        probe_socket.flush()
        probe_socket.waitForBytesWritten(250)
        probe_socket.disconnectFromServer()
        logger.info("Outra instância do %s já está em execução; trazendo janela ao foco.", paths.APP_NAME)
        return 0
    probe_socket.abort()

    QLocalServer.removeServer(ipc_key)
    ipc_server = QLocalServer(app)
    try:
        ipc_server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    except Exception:
        pass
    if not ipc_server.listen(ipc_key):
        logger.warning("Não foi possível iniciar servidor IPC de instância única: %s", ipc_server.errorString())

    from config import ConfigManager
    import resources

    theme = "dark"
    loaded_config = None
    try:
        cfg_mgr = ConfigManager()
        loaded_config = cfg_mgr.load()
        theme = loaded_config.theme
    except Exception as exc:
        logger.warning("Falha ao carregar preferências de tema, utilizando padrão 'dark': %s", exc)

    stylesheet = resources.load_stylesheet(theme)
    if stylesheet:
        app.setStyleSheet(stylesheet)

    app.setWindowIcon(resources.app_icon())

    from gui import MainWindow

    window = MainWindow(initial_config=loaded_config)

    def _on_new_ipc_connection() -> None:
        conn = ipc_server.nextPendingConnection()
        if conn:
            conn.waitForReadyRead(200)
            conn.close()
            conn.deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    ipc_server.newConnection.connect(_on_new_ipc_connection)

    def _cleanup() -> None:
        logger.info("Encerrando recursos e finalizando aplicação...")
        try:
            ipc_server.close()
            window.cleanup()
        except Exception as exc:
            logger.error("Erro durante encerramento da aplicação: %s", exc)

    app.aboutToQuit.connect(_cleanup)

    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
