"""
resources.py
============

Centralized resource manager for NAS Monitor.

Manages icons, colors, fonts, geometry constants, theme stylesheets, and cached asset lookups.
Works identically from source and from a PyInstaller frozen executable.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Optional, Tuple

import qtawesome as qta
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

import paths

logger = logging.getLogger("nasmonitor.resources")

# ==============================================================================
# PATHS
# ==============================================================================
BASE_DIR = paths.get_resource_dir()
ICONS_DIR = BASE_DIR / "assets" / "icons"
FONTS_DIR = BASE_DIR / "assets" / "fonts"
UI_DIR = BASE_DIR / "ui"

# ==============================================================================
# CORES / PALETA CENTRAL
# ==============================================================================
DARK_ICON_COLOR = "#e6e6e6"
LIGHT_ICON_COLOR = "#1f1f1f"
ACCENT_COLOR = "#3ba0ff"
GREEN = "#3ddc84"
RED = "#ff5c5c"
WARNING = "#ffb020"
BLUE = "#4aa3ff"

PRIMARY = "#0066cc"
SECONDARY = "#5c6bc0"
SUCCESS = GREEN
ERROR = RED
BACKGROUND = "#121212"
SURFACE = "#1e1e1e"
CARD = "#252526"
TEXT = "#e6e6e6"
TEXT_SECONDARY = "#aaaaaa"

# ==============================================================================
# TAMANHOS E ESPAÇAMENTOS
# ==============================================================================
ICON_SMALL = 16
ICON_NORMAL = 24
ICON_LARGE = 32

BORDER_RADIUS = 6
CARD_MARGIN = 8
CARD_SPACING = 12
PADDING = 10

# ==============================================================================
# TEMAS
# ==============================================================================
LIGHT_THEME = "light"
DARK_THEME = "dark"
GRAY_THEME = "gray"
UMBRELLA_THEME = "umbrella"

VALID_THEMES = (DARK_THEME, GRAY_THEME, LIGHT_THEME, UMBRELLA_THEME)
THEME_LABELS = {
    DARK_THEME: "Escuro (Midnight)",
    GRAY_THEME: "Cinza (Space Gray)",
    LIGHT_THEME: "Claro (Light)",
    UMBRELLA_THEME: "Umbrela (umbrelOS)",
}

UMBREL_ACCENT = "#5351f3"
UMBREL_ACCENT_LIGHT = "#7b79ff"


def normalize_theme(theme: Optional[str]) -> str:
    t = str(theme or DARK_THEME).strip().lower()
    if t in ("umbrela", "umbrel", "umbrelos"):
        return UMBRELLA_THEME
    return t if t in VALID_THEMES else DARK_THEME


def icon_color_for_theme(theme: Optional[str]) -> str:
    norm = normalize_theme(theme)
    if norm == LIGHT_THEME:
        return LIGHT_ICON_COLOR
    if norm == UMBRELLA_THEME:
        return "#e5e7ff"
    return DARK_ICON_COLOR

# ==============================================================================
# CONSTANTES DE ÍCONES (FontAwesome / Glyphs)
# ==============================================================================
ICON_REFRESH = "fa5s.redo"
ICON_SETTINGS = "fa5s.cog"
ICON_POWER = "fa5s.power-off"
ICON_REBOOT = "fa5s.sync"
ICON_SHUTDOWN = "fa5s.power-off"
ICON_NETWORK = "fa5s.network-wired"
ICON_CPU = "fa5s.microchip"
ICON_MEMORY = "fa5s.memory"
ICON_DISK = "fa5s.hdd"
ICON_RAID = "fa5s.server"
ICON_DOCKER = "fa5b.docker"
ICON_TORRENT = "fa5s.download"
ICON_SYSTEM = "fa5s.desktop"
ICON_WARNING = "fa5s.exclamation-triangle"
ICON_ERROR = "fa5s.times-circle"
ICON_SUCCESS = "fa5s.check-circle"
ICON_GLOBE = "fa5s.globe"
ICON_BOLT = "fa5s.bolt"
ICON_PDF = "fa5s.file-pdf"
ICON_ADJUST = "fa5s.adjust"
ICON_SHIELD = "fa5s.shield-alt"
ICON_PLAY = "fa5s.play"
ICON_STOP = "fa5s.stop"
ICON_WRENCH = "fa5s.wrench"
ICON_FILM = "fa5s.film"
ICON_BELL = "fa5s.bell"
ICON_HOME = "fa5s.th-large"
ICON_CLOCK = "fa5s.clock"
ICON_SLIDERS = "fa5s.sliders-h"
ICON_PALETTE = "fa5s.palette"
ICON_CUBE = "fa5s.cubes"
ICON_UMBRELLA = "ph.umbrella"
ICON_CHART = "fa5s.chart-line"
ICON_TERMINAL = "fa5s.terminal"
ICON_CODE = "fa5s.code"
ICON_LOGS = "fa5s.file-alt"
ICON_PLUS = "fa5s.plus"
ICON_FOLDER = "fa5s.folder"
ICON_INFO = "fa5s.info-circle"

# Crisp rounded Phosphor icon mappings for the umbrelOS ("Umbrela") theme
_UMBRELLA_ICON_MAP: Dict[str, str] = {
    ICON_HOME: "ph.squares-four",
    ICON_DISK: "ph.hard-drives",
    ICON_NETWORK: "ph.globe-hemisphere-west",
    ICON_CUBE: "ph.cube",
    ICON_GLOBE: "ph.globe",
    ICON_CLOCK: "ph.clock",
    ICON_PALETTE: "ph.palette",
    ICON_SETTINGS: "ph.gear-six",
    ICON_REFRESH: "ph.arrows-clockwise",
    ICON_PDF: "ph.file-pdf",
    ICON_BELL: "ph.bell",
    ICON_ADJUST: "ph.umbrella",
    ICON_BOLT: "ph.lightning",
    ICON_REBOOT: "ph.arrow-clockwise",
    ICON_SHUTDOWN: "ph.power",
    ICON_POWER: "ph.power",
    ICON_WRENCH: "ph.wrench",
    ICON_SHIELD: "ph.shield-check",
    ICON_FILM: "ph.film-strip",
    ICON_TORRENT: "ph.download-simple",
    ICON_CPU: "ph.cpu",
    ICON_SYSTEM: "ph.desktop",
    ICON_SLIDERS: "ph.sliders",
    ICON_DOCKER: "ph.cube",
    ICON_CHART: "ph.chart-line",
    ICON_TERMINAL: "ph.terminal-window",
    ICON_CODE: "ph.code",
    ICON_LOGS: "ph.file-text",
    ICON_PLUS: "ph.plus",
    ICON_FOLDER: "ph.folder",
    ICON_INFO: "ph.info",
}

DEFAULT_FALLBACK_ICON = "fa5s.server"

# ==============================================================================
# CACHE INTERNO
# ==============================================================================
_ICON_CACHE: Dict[Tuple[str, str], QIcon] = {}
_TILE_ICON_CACHE: Dict[Tuple[str, str, str, int], QIcon] = {}
_STYLESHEET_CACHE: Dict[str, str] = {}
_FONTS_LOADED: bool = False


def ensure_fonts_loaded() -> None:
    """Register bundled Inter variable font (official umbrelOS typeface) with Qt."""
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    try:
        if FONTS_DIR.exists():
            for font_file in sorted(FONTS_DIR.glob("*.ttf")):
                QFontDatabase.addApplicationFont(str(font_file))
        _FONTS_LOADED = True
    except Exception as exc:
        logger.debug("Falha ao carregar fontes embutidas: %s", exc)


def theme_icon(name: str, theme: Optional[str] = None, color: Optional[str] = None) -> QIcon:
    """Return an icon styled for the active theme (Phosphor rounded icons for Umbrela)."""
    norm = normalize_theme(theme)
    resolved_color = color or icon_color_for_theme(norm)
    resolved_name = _UMBRELLA_ICON_MAP.get(name, name) if norm == UMBRELLA_THEME else name
    return get_icon(resolved_name, resolved_color)


def umbrel_tile_icon(
    icon_name: str,
    color_start: str = "#5351f3",
    color_end: str = "#7b79ff",
    size: int = 34,
) -> QIcon:
    """Paint an umbrelOS App-Store glossy rounded-squircle badge with a crisp white glyph."""
    resolved_name = _UMBRELLA_ICON_MAP.get(icon_name, icon_name)
    cache_key = (resolved_name, color_start, color_end, size)
    if cache_key in _TILE_ICON_CACHE:
        return _TILE_ICON_CACHE[cache_key]

    scale = 2
    px = size * scale
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    rect = QRectF(1, 1, px - 2, px - 2)
    radius = px * 0.27
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)

    grad = QLinearGradient(0, 0, px, px)
    grad.setColorAt(0.0, QColor(color_start))
    grad.setColorAt(1.0, QColor(color_end))
    painter.fillPath(path, grad)

    # Subtle glass specular top rim (umbrelOS squircle polish)
    painter.setPen(QPen(QColor(255, 255, 255, 58), 2.0))
    painter.drawPath(path)

    glyph_size = int(px * 0.56)
    glyph_pm = get_icon(resolved_name, "#ffffff").pixmap(QSize(glyph_size, glyph_size))
    if not glyph_pm.isNull():
        gx = (px - glyph_pm.width()) // 2
        gy = (px - glyph_pm.height()) // 2
        painter.drawPixmap(gx, gy, glyph_pm)

    painter.end()
    pixmap.setDevicePixelRatio(scale)

    ico = QIcon(pixmap)
    _TILE_ICON_CACHE[cache_key] = ico
    return ico


# ==============================================================================
# FONTES (instanciadas sob demanda para evitar uso antes da QApplication)
# ==============================================================================
def font_small() -> QFont:
    return QFont("Segoe UI", 9)


def font_normal() -> QFont:
    return QFont("Segoe UI", 10)


def font_title() -> QFont:
    return QFont("Segoe UI", 12, QFont.Weight.Bold)


def font_mono() -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    if font.pointSize() <= 0:
        font.setPointSize(10)
    return font


# WCAG AA (>= 4.5:1) semantic colors adapted per theme
_SEMANTIC_PALETTES: Dict[str, Dict[str, str]] = {
    LIGHT_THEME: {
        "ok": "#15803d",
        "warning": "#b45309",
        "danger": "#c7282e",
        "info": "#0066cc",
        "muted": "#64748b",
    },
    GRAY_THEME: {
        "ok": "#4ade80",
        "warning": "#fbbf24",
        "danger": "#ff6b6b",
        "info": "#60a5fa",
        "muted": "#a1a9b8",
    },
    DARK_THEME: {
        "ok": "#3ddc84",
        "warning": "#f5a623",
        "danger": "#ff5c5c",
        "info": "#4da6ff",
        "muted": "#94a3b8",
    },
    UMBRELLA_THEME: {
        "ok": "#3ddc84",
        "warning": "#f5a623",
        "danger": "#ff5c5c",
        "info": "#60a5fa",
        "muted": "#94a3b8",
    },
}


def semantic_color(tone: str, theme: str = DARK_THEME) -> str:
    """Return a WCAG-AA-legible hex color for ``tone`` (ok/warning/danger/info/muted) on ``theme``."""
    norm = normalize_theme(theme)
    pal = _SEMANTIC_PALETTES.get(norm, _SEMANTIC_PALETTES[DARK_THEME])
    return pal.get(tone, pal["info"])


# ==============================================================================
# HELPERS E GERENCIAMENTO DE RECURSOS
# ==============================================================================
def resource_exists(path_or_name: str | Path) -> bool:
    """Verifica se um arquivo de recurso físico existe no disco."""
    try:
        path = Path(path_or_name)
        if not path.is_absolute():
            path = ICONS_DIR / path
        return path.exists() and path.is_file()
    except Exception as exc:
        logger.debug("Erro ao verificar existência do recurso '%s': %s", path_or_name, exc)
        return False


def get_svg(name: str) -> Optional[Path]:
    """Retorna o caminho de um arquivo SVG caso ele exista no diretório de ícones."""
    try:
        filename = name if name.endswith(".svg") else f"{name}.svg"
        svg_path = ICONS_DIR / filename
        if svg_path.exists() and svg_path.is_file():
            return svg_path
    except Exception as exc:
        logger.debug("Erro ao buscar SVG '%s': %s", name, exc)
    return None


def get_icon(name: str, color: str = DARK_ICON_COLOR) -> QIcon:
    """Obtém um QIcon com suporte a SVG local, FontAwesome e cache de ícones."""
    cache_key = (name, color)
    if cache_key in _ICON_CACHE:
        return _ICON_CACHE[cache_key]

    # 1. Tenta carregar arquivo SVG físico
    svg_path = get_svg(name)
    if svg_path:
        try:
            ico = QIcon(str(svg_path))
            if not ico.isNull():
                _ICON_CACHE[cache_key] = ico
                return ico
        except Exception as exc:
            logger.warning("Falha ao carregar ícone SVG '%s': %s", svg_path, exc)

    # 2. Tenta carregar via FontAwesome / qtawesome
    try:
        ico = qta.icon(name, color=color)
        if not ico.isNull():
            _ICON_CACHE[cache_key] = ico
            return ico
    except Exception as exc:
        logger.debug("Ícone qtawesome '%s' não encontrado: %s", name, exc)

    # 3. Fallback seguro para evitar exceções
    try:
        if name != DEFAULT_FALLBACK_ICON:
            fallback_ico = qta.icon(DEFAULT_FALLBACK_ICON, color=color)
            _ICON_CACHE[cache_key] = fallback_ico
            return fallback_ico
    except Exception:
        pass

    logger.warning("Recurso de ícone indisponível para '%s'. Retornando ícone vazio.", name)
    empty_icon = QIcon()
    _ICON_CACHE[cache_key] = empty_icon
    return empty_icon


def icon(name: str, color: str = DARK_ICON_COLOR) -> QIcon:
    """Alias mantido para compatibilidade total com chamadas existentes."""
    return get_icon(name, color)


def get_pixmap(name: str, size: int = ICON_NORMAL, color: str = DARK_ICON_COLOR) -> QPixmap:
    """Retorna um QPixmap gerado a partir de um ícone centralizado."""
    try:
        ico = get_icon(name, color)
        pixmap = ico.pixmap(QSize(size, size))
        if not pixmap.isNull():
            return pixmap
    except Exception as exc:
        logger.warning("Erro ao gerar pixmap para '%s': %s", name, exc)

    return QPixmap(QSize(size, size))


def app_icon() -> QIcon:
    """Retorna o ícone principal da aplicação (usado na janela e na bandeja)."""
    svg_path = ICONS_DIR / "app_icon.svg"
    if svg_path.exists():
        try:
            ico = QIcon(str(svg_path))
            if not ico.isNull():
                return ico
        except Exception as exc:
            logger.warning("Erro ao carregar app_icon.svg: %s", exc)

    return get_icon(DEFAULT_FALLBACK_ICON, BLUE)


def load_stylesheet(theme: str = DARK_THEME) -> str:
    """Carrega o texto da folha de estilo (.qss) para o tema indicado (dark/gray/light), com cache."""
    normalized_theme = normalize_theme(theme)

    if normalized_theme in _STYLESHEET_CACHE:
        return _STYLESHEET_CACHE[normalized_theme]

    filenames = {
        LIGHT_THEME: "style_light.qss",
        GRAY_THEME: "style_gray.qss",
        DARK_THEME: "style_dark.qss",
        UMBRELLA_THEME: "style_umbrella.qss",
    }
    path = UI_DIR / filenames[normalized_theme]

    if path.exists():
        try:
            content = path.read_text(encoding="utf-8")
            _STYLESHEET_CACHE[normalized_theme] = content
            return content
        except Exception as exc:
            logger.error("Erro ao ler folha de estilo '%s': %s", path, exc)

    logger.warning("Folha de estilo para tema '%s' não encontrada.", normalized_theme)
    return ""


# ==============================================================================
# MODAL BACKDROP (CLICAR FORA DA JANELA FECHA O DIÁLOGO)
# ==============================================================================
def exec_dismissible_dialog(dialog, parent=None) -> int:
    """Execute ``dialog`` with a translucent backdrop over ``parent`` that closes on outside click.

    Works consistently across Linux (X11/Wayland), Windows, and macOS because the dialog runs
    non-modally relative to the window manager while the backdrop blocks background interaction
    and dismisses the dialog cleanly on any left-click outside its bounds.
    """
    from PySide6.QtCore import QEvent, QEventLoop
    from PySide6.QtWidgets import QApplication, QWidget

    host = parent.window() if parent is not None else (
        dialog.parentWidget().window() if dialog.parentWidget() is not None else None
    )
    if host is None or not host.isVisible():
        return int(dialog.exec())

    class _ModalBackdrop(QWidget):
        def __init__(self, target_host: QWidget, target_dialog) -> None:
            super().__init__(target_host)
            self._host = target_host
            self._dialog = target_dialog
            self.setObjectName("ModalBackdrop")
            self.setGeometry(target_host.rect())
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._host.installEventFilter(self)

        def paintEvent(self, _event) -> None:  # noqa: N802
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(4, 7, 15, 138))

        def mousePressEvent(self, event) -> None:  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton:
                if QApplication.activePopupWidget() is not None:
                    return
                active_modal = QApplication.activeModalWidget()
                if active_modal is not None and active_modal is not self._dialog:
                    return
                self._dialog.reject()
                event.accept()
                return
            super().mousePressEvent(event)

        def eventFilter(self, watched, event) -> bool:  # noqa: N802
            if watched is self._host and event.type() == QEvent.Type.Resize:
                self.setGeometry(self._host.rect())
                self.raise_()
            return False

        def cleanup(self) -> None:
            try:
                self._host.removeEventFilter(self)
            except Exception:
                pass
            self.hide()
            self.deleteLater()

    backdrop = _ModalBackdrop(host, dialog)
    dialog._dismiss_backdrop = backdrop
    backdrop.show()
    backdrop.raise_()

    # Center dialog smoothly over the host window
    host_geo = host.frameGeometry()
    dlg_w = dialog.width() or dialog.sizeHint().width()
    dlg_h = dialog.height() or dialog.sizeHint().height()
    dialog.move(
        host_geo.x() + max(0, (host_geo.width() - dlg_w) // 2),
        host_geo.y() + max(0, (host_geo.height() - dlg_h) // 2),
    )

    dialog.setWindowModality(Qt.WindowModality.NonModal)
    loop = QEventLoop()
    dialog.finished.connect(loop.quit)
    host.destroyed.connect(loop.quit)

    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    try:
        loop.exec()
    finally:
        try:
            dialog.finished.disconnect(loop.quit)
        except Exception:
            pass
        backdrop.cleanup()
        dialog._dismiss_backdrop = None

    return int(dialog.result())
