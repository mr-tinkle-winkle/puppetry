"""Macro types, and the editor for the "input profile" type.

A macros.json entry's "type":
    "macro"          code that runs when its combo is pressed (the default;
                     entries without "type" are macros)
    "input_profile"  no code: a list of remaps that is switched on and off
                     as a whole -- by its combo (the toggle key), by the
                     switch on the Macros page, or `puppetry --name=...`

    "remaps": [{"from": ["KEY_A"], "to": ["KEY_B"]},
               {"from": ["KEY_CAPSLOCK"], "to": ["KEY_LEFTCTRL", "KEY_C"]},
               {"from": ["KEY_LEFTCTRL", "KEY_Q"], "to": ["KEY_LEFTALT", "KEY_F4"]},
               {"from": ["KEY_F1"], "to": []}]          # "to" empty: the input is off

One input in "from" acts as the output for as long as it is held; a
combo in "from" is caught when the whole combo is pressed and sent as
the output instead. The daemon does the remapping (native/src/
input_profile.*); on/off lives in <config dir>/input_profiles.json
({"active": [ids]}), which the daemon keeps up to date while it runs.
"""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtWidgets import QCompleter, QHBoxLayout, QLabel, QVBoxLayout, QWidget

import puppetry_config as cfg
from ui_kit.custom_button import CustomButton
from ui_kit.custom_line_edit import CustomLineEdit
from widgets import dim_label, mark_disable, mark_enable, mark_input, mark_output

TYPE_MACRO = "macro"
TYPE_INPUT_PROFILE = "input_profile"
TYPES = [TYPE_MACRO, TYPE_INPUT_PROFILE]
TYPE_LABELS = ["Macro", "Input profile"]

INPUT_PROFILES_FILE = cfg.CONFIG_DIR / "input_profiles.json"


def macro_type(macro: dict) -> str:
    t = (macro or {}).get("type")
    return t if t in TYPES else TYPE_MACRO


def is_input_profile(macro: dict) -> bool:
    return macro_type(macro) == TYPE_INPUT_PROFILE


def split_keys(text: str) -> list[str]:
    """'KEY_LEFTCTRL + KEY_C' (or commas / spaces) -> ['KEY_LEFTCTRL', 'KEY_C'], no repeats."""
    out: list[str] = []
    for part in text.replace(",", "+").replace(" ", "+").split("+"):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def resolve_names(names: list[str], simplified: dict | None = None) -> list[str]:
    """Simplified names (A, ctrl, ...) -> the KEY_*/BTN_* names the daemon reads."""
    simplified = simplified or {}
    out = []
    for n in names:
        full = n if n.upper().startswith(("KEY_", "BTN_")) else simplified.get(n, simplified.get(n.lower(), n))
        full = full.upper() if full.upper().startswith(("KEY_", "BTN_")) else full
        if full not in out:
            out.append(full)
    return out


def clean_remaps(remaps) -> list:
    """Drops rows with nothing in "from" so they never reach the daemon."""
    out = []
    for r in remaps or []:
        if not isinstance(r, dict):
            continue
        frm = [k for k in r.get("from", []) if isinstance(k, str) and k]
        to = [k for k in r.get("to", []) if isinstance(k, str) and k]
        if frm:
            out.append({"from": frm, "to": to})
    return out


def describe_remap(r: dict) -> str:
    to = " + ".join(r.get("to", [])) or "nothing"
    return f"{' + '.join(r.get('from', []))} → {to}"


def check_remaps(remaps, known: list[str] | None = None) -> str:
    """'' if fine, else what's wrong -- the GUI-side check for when the
    daemon binary isn't there to do it (puppetry-daemon --check)."""
    singles, combos = set(), []
    known_set = set(known or [])
    for i, r in enumerate(clean_remaps(remaps), 1):
        for k in r["from"] + r["to"]:
            if known_set and k not in known_set:
                return f"remap {i}: unknown key \"{k}\""
        if len(r["from"]) == 1:
            if r["from"][0] in singles:
                return f"remap {i}: {r['from'][0]} is remapped twice"
            singles.add(r["from"][0])
        else:
            s = sorted(r["from"])
            if s in combos:
                return f"remap {i}: that combo is remapped twice"
            combos.append(s)
    return ""


# ---------------------------------------------------------------- on / off

def load_active() -> list[str]:
    try:
        data = json.loads(INPUT_PROFILES_FILE.read_text())
        return [i for i in data.get("active", []) if isinstance(i, str)]
    except (OSError, ValueError, AttributeError):
        return []


def active_mtime() -> float:
    try:
        return os.stat(INPUT_PROFILES_FILE).st_mtime
    except OSError:
        return 0.0


def _write_active(ids: list[str]) -> None:
    INPUT_PROFILES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = INPUT_PROFILES_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"active": ids}) + "\n")
    os.replace(tmp, INPUT_PROFILES_FILE)


def set_active(macro_id: str, on: bool) -> tuple[bool, bool, str]:
    """Switches an input profile on/off. Returns (ok, is_on_now, message).
    The daemon does it when it's running (and records it); otherwise the
    state file is written here and the daemon picks it up at its start."""
    ok, resp = cfg.send_control_request({"cmd": "INPUT_PROFILE", "id": macro_id, "state": "on" if on else "off"})
    if ok:
        return True, bool(resp.get("active", on)), ""
    if isinstance(resp, dict):          # the daemon answered: it said no
        return False, macro_id in load_active(), resp.get("error", "the daemon refused")
    ids = load_active()                 # no daemon: next start applies it
    if on and macro_id not in ids:
        ids.append(macro_id)
    elif not on and macro_id in ids:
        ids.remove(macro_id)
    try:
        _write_active(ids)
    except OSError as exc:
        return False, not on, f"couldn't save: {exc}"
    return True, on, "the daemon isn't running -- it takes effect when it starts"


def forget(macro_id: str) -> None:
    """A deleted input profile: off the list."""
    ids = load_active()
    if macro_id in ids:
        ids.remove(macro_id)
        try:
            _write_active(ids)
        except OSError:
            pass


# ---------------------------------------------------------------- editor widgets

class KeySlot(QWidget):
    """One side of a remap: the key names (typed or recorded)."""

    changed = Signal()

    def __init__(self, keys: list, placeholder: str, record, completer: QCompleter | None, output: bool,
                 parent=None):
        super().__init__(parent)
        self._record = record
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.edit = CustomLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.edit.setToolTip("Key names joined with +, e.g. KEY_LEFTCTRL + KEY_C (BTN_LEFT etc. for mouse buttons). "
                             "Or press Record and hold the input still.")
        if completer is not None:
            self.edit.setCompleter(completer)
        self.edit.setText(" + ".join(keys))
        self.edit.textChanged.connect(lambda _t: self.changed.emit())
        lay.addWidget(self.edit, stretch=1)
        self.record_btn = CustomButton("Record")
        (mark_output if output else mark_input)(self.record_btn)
        self.record_btn.clicked.connect(lambda: self._record(self))
        lay.addWidget(self.record_btn)
        self._recording = False

    def keys(self) -> list[str]:
        return split_keys(self.edit.text())

    def set_keys(self, names: list) -> None:
        self.edit.setText(" + ".join(names))

    def set_recording(self, on: bool, text: str = "") -> None:
        self.record_btn.setText("Cancel" if on else "Record")
        if on and not self._recording:
            self._saved_text = self.edit.text()
        if on:
            self.edit.setReadOnly(True)
            self.edit.blockSignals(True)
            self.edit.setText(text or "(listening… hold it still)")
            self.edit.blockSignals(False)
        elif self._recording:
            self.edit.setReadOnly(False)
            self.edit.blockSignals(True)
            self.edit.setText(getattr(self, "_saved_text", ""))
            self.edit.blockSignals(False)
        self._recording = on


class RemapRow(QWidget):
    changed = Signal()
    removed = Signal(object)

    def __init__(self, remap: dict, record, completer, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.src = KeySlot(list(remap.get("from", [])), "input or combo", record, completer, output=False)
        self.dst = KeySlot(list(remap.get("to", [])), "nothing (turns it off)", record, completer, output=True)
        arrow = QLabel("→")
        arrow.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.src, stretch=1)
        lay.addWidget(arrow)
        lay.addWidget(self.dst, stretch=1)
        rm = CustomButton("✕")
        rm.setToolTip("Remove this remap")
        mark_disable(rm)
        rm.clicked.connect(lambda: self.removed.emit(self))
        lay.addWidget(rm)
        self.src.changed.connect(self.changed.emit)
        self.dst.changed.connect(self.changed.emit)

    def value_dict(self, simplified: dict | None = None) -> dict:
        return {"from": resolve_names(self.src.keys(), simplified), "to": resolve_names(self.dst.keys(), simplified)}


class RemapEditor(QWidget):
    """The remap table that replaces the code view for an input profile.
    `record(slot)` is provided by the editor page (it owns the recorder)."""

    changed = Signal()

    def __init__(self, record, parent=None):
        super().__init__(parent)
        self._record = record
        self.rows: list[RemapRow] = []
        self._simplified: dict = {}
        self._completer = QCompleter(self)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchContains)
        self._completer_model = QStringListModel(self)
        self._completer.setModel(self._completer_model)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        h1, h2 = QLabel("Input"), QLabel("Acts as")
        head.addWidget(h1, stretch=1)
        head.addWidget(h2, stretch=1)
        col.addLayout(head)
        self._rows_box = QVBoxLayout()
        col.addLayout(self._rows_box)
        add_row = QHBoxLayout()
        add = CustomButton("+ Add remap")
        mark_enable(add)
        add.clicked.connect(lambda: self._add({"from": [], "to": []}, emit=True))
        add_row.addWidget(add)
        add_row.addStretch(1)
        col.addLayout(add_row)
        col.addWidget(dim_label(
            "While this profile is on, each input on the left acts as what's on the right: one key, a combo, "
            "or nothing (leave the right side empty to turn the input off). A single input is held for as "
            "long as you hold it. A combo on the left is caught when the whole combo is pressed and sent as "
            "the right side instead. Mouse buttons and controller buttons count as inputs. The toggle key "
            "(left) and the switch on the Macros page turn the profile on and off; it stays as it was across "
            "restarts. Pause conditions suspend it (inputs act as themselves meanwhile), and the abort key "
            "turns it off."))
        col.addStretch(1)

    def set_key_names(self, keys: list[str], simplified: dict) -> None:
        self._simplified = dict(simplified or {})
        self._completer_model.setStringList(sorted(set(keys) | set(self._simplified)))

    def set_remaps(self, remaps) -> None:
        for r in list(self.rows):
            self._remove(r, emit=False)
        for r in remaps or []:
            if isinstance(r, dict):
                self._add(r, emit=False)
        if not self.rows:
            self._add({"from": [], "to": []}, emit=False)

    def remaps(self) -> list:
        return clean_remaps([r.value_dict(self._simplified) for r in self.rows])

    def _add(self, remap: dict, emit: bool) -> None:
        row = RemapRow(remap, self._record, self._completer)
        row.changed.connect(self.changed.emit)
        row.removed.connect(lambda r: self._remove(r, emit=True))
        self.rows.append(row)
        self._rows_box.addWidget(row)
        if emit:
            self.changed.emit()

    def _remove(self, row, emit: bool) -> None:
        if row in self.rows:
            self.rows.remove(row)
        row.setParent(None)
        row.deleteLater()
        if emit:
            self.changed.emit()
