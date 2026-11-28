"""
Puppetry's Qt (PySide6) editor. Talks to the C++ daemon only through
shared on-disk config + `systemctl --user restart` and the control
socket, exactly like the old GTK app did with the Python daemon.

Sidebar: Macros / Input Visualizer / Settings. The macro editor opens
over the Macros page (Close returns to it).

CLI (no GUI): `puppetry --name="Macro Name" [args...]`, `puppetry --abort`.
"""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QHBoxLayout, QMainWindow, QStackedWidget, QVBoxLayout, QWidget,
)

import puppetry_config as cfg
from editor_page import MacroEditorPage
from macro_list_page import MacroListPage
from model import AppModel
from settings_page import SettingsPage
from ui_kit import theme_config
from ui_kit.icons import icon_pixmap
from ui_kit.scale_reveal import crossfade_to_index
from ui_kit.segment_button import SegmentButton
from ui_kit.theme import Theme
from dictionary_page import DictionaryPage
from visualizer_page import VisualizerPage
from widgets import ask, install_wheel_guard

PAGE_MACROS, PAGE_VISUALIZER, PAGE_SETTINGS, PAGE_EDITOR, PAGE_DICTIONARY = range(5)


def install_theme_provider() -> None:
    theme_config.set_settings_provider(cfg.load_theme_settings)


def apply_window_palette(widget: QWidget, theme: Theme) -> None:
    """Checklist step 4: background + text roles via QPalette, never an
    unscoped stylesheet (pitfall #2); text roles set so plain QLabels are
    readable on any system palette (pitfall #3)."""
    pal = widget.palette()
    pal.setColor(QPalette.Window, theme.app_background())
    pal.setColor(QPalette.Base, theme.page_background())
    pal.setColor(QPalette.AlternateBase, theme.surface())
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(role, theme.text())
    widget.setPalette(pal)
    widget.setAutoFillBackground(True)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        import font_catalog
        font_catalog.register_qt_fonts()          # the overlay's bundled fonts (picker, previews, visualizer)
        self.setWindowTitle("Puppetry")
        icon = QIcon.fromTheme("puppetry")
        if icon.isNull():                          # not installed (running from the source tree): the logo file
            from pathlib import Path
            logo = Path(__file__).resolve().parent.parent / "assets" / "puppetry_small_logo.png"
            if logo.exists():
                icon = QIcon(str(logo))
        self.setWindowIcon(icon)
        theme = Theme()
        apply_window_palette(self, theme)
        install_wheel_guard(QApplication.instance())
        self.model = AppModel()

        # the look decides the frame around the pages and where / how the navigation is drawn (look_chrome.py)
        import look_chrome
        central = look_chrome.LookFrame()
        central.status_text = self._status_line
        self.frame = central
        self.setCentralWidget(central)
        pad = theme.padding
        position = getattr(theme.settings, "nav_position", "left") or "left"
        root = QHBoxLayout(central) if position in ("left", "right") else QVBoxLayout(central)
        root.setContentsMargins(*central.margins(pad))
        root.setSpacing(pad)

        self.stack = QStackedWidget()
        self.macro_page = MacroListPage(self.model, self.open_editor)
        self.visualizer_page = VisualizerPage()
        self.settings_page = SettingsPage(self.model)
        self.editor_page = MacroEditorPage(self.model, self.close_editor)
        self.dictionary_page = DictionaryPage()
        for page in (self.macro_page, self.visualizer_page, self.settings_page, self.editor_page, self.dictionary_page):
            self.stack.addWidget(page)

        self.nav = QButtonGroup(self)
        self.nav.setExclusive(True)
        nav_icons = {PAGE_MACROS: "nav_macros", PAGE_EDITOR: "nav_editor", PAGE_VISUALIZER: "nav_visualizer",
                     PAGE_SETTINGS: "nav_settings", PAGE_DICTIONARY: "nav_dictionary"}

        def make_segment(idx: int, label: str):
            # icon beside the label once mrtw's art exists (ui_kit/icons.py
            # lists the file names); text-only until then. The visualizer
            # reads real input, so its icon is tinted input-orange.
            tint = theme.input_color() if idx == PAGE_VISUALIZER else theme.text()
            b = SegmentButton(icon_pixmap=icon_pixmap(nav_icons[idx], 22, tint), text=label, position="full")
            b.set_icon_target_size(22)
            b.setMinimumHeight(40)
            return b

        labels = [(PAGE_MACROS, "Macros"), (PAGE_EDITOR, "Macro Editor"), (PAGE_VISUALIZER, "Input Visualizer"),
                  (PAGE_DICTIONARY, "Dictionary"), (PAGE_SETTINGS, "Settings")]
        sidebar, buttons = look_chrome.build_nav(theme.settings, labels, make_segment)
        self.nav_strip = sidebar
        for idx, b in buttons.items():
            self.nav.addButton(b, idx)
        self.nav.button(PAGE_MACROS).setChecked(True)
        self.nav.idClicked.connect(self._nav_clicked)
        self.editor_page.open_dictionary = lambda: self.nav.button(PAGE_DICTIONARY).click()

        if position in ("left", "top"):
            root.addWidget(sidebar)
            root.addWidget(self.stack, stretch=1)
        else:
            root.addWidget(self.stack, stretch=1)
            root.addWidget(sidebar)
        if position in ("top", "bottom"):
            root.setSpacing(0 if getattr(theme.settings, "nav_style", "") in ("taped", "sewn", "rod", "sheets") else pad)
        self.resize(1400, 850)
        from PySide6.QtGui import QKeySequence, QShortcut
        self._fullscreen_key = QShortcut(QKeySequence(Qt.Key_F11), self)
        self._fullscreen_key.setContext(Qt.ApplicationShortcut)
        self._fullscreen_key.activated.connect(self.toggle_fullscreen)

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _status_line(self) -> str:
        """Console's status line: the profile and whether macros are live."""
        try:
            prof = self.model.profile.get("name") or self.model.profile_id
        except Exception:
            prof = ""
        return f"profile: {prof}" if prof else ""

    def _nav_clicked(self, idx: int) -> None:
        if idx == PAGE_EDITOR:
            self._open_editor_from_nav()
            return
        if self.stack.currentIndex() == PAGE_EDITOR:
            # Leaving the editor via the sidebar goes through its own
            # unsaved-changes check first.
            if self.editor_page.has_unsaved_changes():
                choice = ask(self, "Unsaved changes", "Save the macro before leaving the editor?",
                             ["Cancel", "Discard", "Save"], default=2)
                if choice == 0 or choice == -1 or (choice == 2 and not self.editor_page.save()):
                    self.nav.button(PAGE_EDITOR).setChecked(True)  # stay put -- still on the editor
                    return
            self.editor_page.stop_threads()
        if self.stack.currentIndex() != idx:
            crossfade_to_index(self.stack, idx)

    def _open_editor_from_nav(self) -> None:
        """The sidebar's own "Macro Editor" entry: shows whatever macro
        the editor already has loaded (same persistence as reopening it
        via Edit), or, if nothing's been selected yet, bounces back to
        the Macros page with a toast instead of opening an empty editor."""
        if self.editor_page.macro.get("id") is None:
            self.nav.button(PAGE_MACROS).setChecked(True)
            if self.stack.currentIndex() != PAGE_MACROS:
                crossfade_to_index(self.stack, PAGE_MACROS)
            self.macro_page.show_toast("Please select a macro.")
            return
        if self.stack.currentIndex() != PAGE_EDITOR:
            crossfade_to_index(self.stack, PAGE_EDITOR)

    def open_editor(self, macro_id: str | None, kind: str = "macro") -> None:
        macro = self.model.find(macro_id)
        if macro is not None and macro.get("locked"):
            return  # belt-and-braces; the row's Edit is already disabled
        same_macro_open = macro_id is not None and self.editor_page.macro.get("id") == macro_id
        if same_macro_open and self.editor_page.has_unsaved_changes():
            # Already holding this exact macro with edits in progress --
            # e.g. it was left open via the sidebar (Settings/Input
            # Visualizer) rather than Save/Close. Show it as-is instead of
            # reloading from the model and losing them. (If it's the same
            # macro but nothing's unsaved, falling through to a fresh
            # load below is harmless and catches edits made elsewhere,
            # like renaming it from the macro list.)
            self.nav.button(PAGE_EDITOR).setChecked(True)
            crossfade_to_index(self.stack, PAGE_EDITOR)
            return
        if not same_macro_open and self.editor_page.has_unsaved_changes():
            choice = ask(self, "Unsaved changes", "Save the macro you were editing before opening this one?",
                         ["Cancel", "Discard", "Save"], default=2)
            if choice == 0 or choice == -1 or (choice == 2 and not self.editor_page.save()):
                return
        self.editor_page.load_macro(macro_id, kind)
        self.nav.button(PAGE_EDITOR).setChecked(True)
        crossfade_to_index(self.stack, PAGE_EDITOR)

    def close_editor(self) -> None:
        self.nav.button(PAGE_MACROS).setChecked(True)
        crossfade_to_index(self.stack, PAGE_MACROS)

    def closeEvent(self, event) -> None:
        self.model.flush_pending_save()   # a batched autosave still waiting
        self.visualizer_page.overlay.flush()
        if self.stack.currentIndex() == PAGE_EDITOR and self.editor_page.has_unsaved_changes():
            if ask(self, "Unsaved changes", "Quit without saving this macro?", ["Cancel", "Quit"]) != 1:
                event.ignore()
                return
        if self.model.dirty and not self.model.state.get("autosave"):
            choice = ask(self, "Unsaved changes", "Save before quitting?", ["Cancel", "Discard", "Save"], default=2)
            if choice == 2:
                self.model.save()
            elif choice != 1:
                event.ignore()
                return
        self.editor_page.stop_threads()
        for row in self.macro_page.rows:
            row.stop_threads()
        super().closeEvent(event)


def run_gui() -> int:
    cfg.ensure_config_exists()
    install_theme_provider()
    app = QApplication(sys.argv)
    app.setApplicationName("puppetry")
    app.setDesktopFileName("puppetry")
    import themes
    themes.ensure_default_look(cfg)                        # Marionette for anyone who never picked a look
    themes.apply_fonts(app, cfg.load_theme_settings())    # the look's fonts, before any widget measures text
    window = MainWindow()
    if window.model.state.get("start_fullscreen"):      # Settings > Window > Open in fullscreen
        window.showFullScreen()
    else:
        window.show()
    code = app.exec()
    if app.property("puppetry_restart"):                   # Settings > Theme > Apply: come back up in the new look
        import os
        os.execv(sys.executable, [sys.executable] + sys.argv)
    return code


def run_cli(argv: list[str]) -> int | None:
    """`--abort`, or `--name="Macro Name" [args...]` (other `--flags` are
    ignored, anything else becomes a macro argument). None = not a CLI call."""
    if "--abort" in argv:
        ok, msg = cfg.send_control_command({"cmd": "ABORT"})
        print("Aborted." if ok else f"puppetry --abort failed: {msg}")
        return 0 if ok else 1
    name, extra = None, []
    for arg in argv:
        if arg.startswith("--name="):
            name = arg[len("--name="):]
        elif not arg.startswith("--"):
            extra.append(arg)
    if name is None:
        return None
    ok, msg = cfg.send_control_command({"cmd": "FIRE", "name": name, "args": extra})
    print(f"Triggered {name!r}." if ok else f"puppetry --name failed: {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    result = run_cli(sys.argv[1:])
    if result is not None:
        sys.exit(result)
    sys.exit(run_gui())
