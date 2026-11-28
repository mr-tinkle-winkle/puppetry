#pragma once
// Input profiles: macros.json entries with "type": "input_profile". No
// code -- a list of remaps that is switched on and off as a whole, by the
// entry's combo, by the control socket (the GUI's switch) or by
// `puppetry --name=...`.
//
//   "remaps": [{"from": ["KEY_A"], "to": ["KEY_B"]},             one key -> one key
//              {"from": ["KEY_CAPSLOCK"], "to": ["KEY_LEFTCTRL", "KEY_C"]},   -> a combo
//              {"from": ["KEY_LEFTCTRL", "KEY_Q"], "to": ["KEY_LEFTALT", "KEY_F4"]},  combo -> ...
//              {"from": ["KEY_F1"], "to": []}]                  -> nothing (the key is off)
//
// A one-key "from" acts like remapProfile()'s keys (held for as long as
// the key is); a combo "from" is an intercept. While on, the profile is a
// remap profile named "input profile: <id>"; the entry's pause conditions
// suspend it (keys act as themselves while paused). The abort key turns
// every input profile off.
//
// On/off survives restarts: <config dir>/input_profiles.json
//   {"active": ["<macro id>", ...]}
// The daemon applies it at startup (enabled entries only) and rewrites it
// on every change; the GUI reads it for its switches and writes it itself
// only while the daemon isn't running.
#include <memory>
#include <vector>

#include "config.hpp"
#include "macro.hpp"

namespace puppetry {

MacroType parse_macro_type(const json& macro_def);
// Fills m.remap_keys / m.remap_combos from "remaps". Throws
// std::runtime_error naming the problem (unknown key, empty "from", the
// same key or combo remapped twice).
void parse_input_profile(const json& macro_def, Macro& m);

fs::path input_profiles_file();
std::vector<std::string> load_active_input_profiles();

std::string input_profile_layer_name(const Macro& m);
bool input_profile_is_on(Runtime& rt, const Macro& m);
// Switches it on/off (no-op if already so) and records the state.
void set_input_profile(Runtime& rt, Macro& m, bool on, bool persist = true);
void toggle_input_profile(Runtime& rt, Macro& m);

// Startup: turns on the enabled input profiles listed in the state file.
void restore_input_profiles(Runtime& rt, std::vector<std::unique_ptr<Macro>>& macros);
// After an abort (which drops every remap profile): marks them off.
void input_profiles_after_abort(Runtime& rt, std::vector<std::unique_ptr<Macro>>& macros);

} // namespace puppetry
