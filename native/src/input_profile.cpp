#include "input_profile.hpp"

#include <algorithm>
#include <cstdio>
#include <fstream>
#include <mutex>
#include <stdexcept>

#include "keycodes.hpp"
#include "primitives.hpp"

namespace puppetry {

namespace {

std::mutex g_state_mutex;   // the state file + switching on/off

std::vector<int> parse_keys(const json& arr, const char* what, size_t index) {
    std::vector<int> out;
    if (arr.is_null()) return out;
    if (!arr.is_array()) throw std::runtime_error("remap " + std::to_string(index + 1) + ": \"" + what + "\" must be a list of keys");
    for (const auto& k : arr) {
        int code;
        if (!k.is_string() || !resolve_key_name(k.get<std::string>(), code))
            throw std::runtime_error("remap " + std::to_string(index + 1) + ": unknown key " + k.dump());
        if (std::find(out.begin(), out.end(), code) == out.end()) out.push_back(code);
    }
    return out;
}

void write_active(const std::vector<std::string>& ids) {
    std::error_code ec;
    fs::create_directories(config_dir(), ec);
    fs::path p = input_profiles_file();
    fs::path tmp = p;
    tmp += ".tmp";
    {
        std::ofstream f(tmp);
        if (!f) return;
        f << json{{"active", ids}}.dump() << "\n";
    }
    fs::rename(tmp, p, ec);
}

void record(const std::string& id, bool on) {
    auto ids = load_active_input_profiles();
    auto it = std::find(ids.begin(), ids.end(), id);
    if (on && it == ids.end()) ids.push_back(id);
    else if (!on && it != ids.end()) ids.erase(it);
    else return;
    write_active(ids);
}

} // namespace

MacroType parse_macro_type(const json& macro_def) {
    return json_str(macro_def, "type", "macro") == "input_profile" ? MacroType::InputProfile : MacroType::Macro;
}

void parse_input_profile(const json& macro_def, Macro& m) {
    m.type = MacroType::InputProfile;
    m.remap_keys.clear();
    m.remap_combos.clear();
    auto it = macro_def.find("remaps");
    if (it == macro_def.end() || it->is_null()) return;
    if (!it->is_array()) throw std::runtime_error("\"remaps\" must be a list");
    for (size_t i = 0; i < it->size(); ++i) {
        const json& e = (*it)[i];
        if (!e.is_object()) throw std::runtime_error("remap " + std::to_string(i + 1) + " isn't an object");
        std::vector<int> from = parse_keys(e.contains("from") ? e["from"] : json(), "from", i);
        std::vector<int> to = parse_keys(e.contains("to") ? e["to"] : json(), "to", i);
        if (from.empty()) throw std::runtime_error("remap " + std::to_string(i + 1) + " has no input to remap");
        if (from.size() == 1) {
            if (m.remap_keys.count(from[0]))
                throw std::runtime_error("remap " + std::to_string(i + 1) + ": " + key_code_name(from[0]) + " is remapped twice");
            m.remap_keys[from[0]] = to;
        } else {
            std::vector<int> sorted = from;
            std::sort(sorted.begin(), sorted.end());
            for (const auto& [t, o] : m.remap_combos) {
                std::vector<int> other = t;
                std::sort(other.begin(), other.end());
                if (other == sorted) throw std::runtime_error("remap " + std::to_string(i + 1) + ": that combo is remapped twice");
            }
            m.remap_combos.emplace_back(from, to);
        }
    }
}

fs::path input_profiles_file() { return config_dir() / "input_profiles.json"; }

std::vector<std::string> load_active_input_profiles() {
    std::vector<std::string> ids;
    std::ifstream f(input_profiles_file());
    if (!f) return ids;
    try {
        json j = json::parse(f);
        if (j.contains("active") && j["active"].is_array())
            for (const auto& v : j["active"]) if (v.is_string()) ids.push_back(v.get<std::string>());
    } catch (const std::exception&) {}
    return ids;
}

std::string input_profile_layer_name(const Macro& m) { return "input profile: " + m.id; }

bool input_profile_is_on(Runtime& rt, const Macro& m) {
    return m.profile_on->load() && remap_profile_active(rt, input_profile_layer_name(m));
}

void set_input_profile(Runtime& rt, Macro& m, bool on, bool persist) {
    std::lock_guard<std::mutex> lock(g_state_mutex);
    bool now = m.profile_on->load() && remap_profile_active(rt, input_profile_layer_name(m));
    if (now != on) {
        if (on && (!m.remap_keys.empty() || !m.remap_combos.empty())) {
            remap_profile_fn(rt, input_profile_layer_name(m), m.remap_keys, m.remap_combos, &m.runtime->paused);
        } else if (!on) {
            remap_profile_fn(rt, input_profile_layer_name(m), {}, {});
        }
        std::printf("Input profile '%s': %s\n", m.name.c_str(), on ? "on" : "off");
        std::fflush(stdout);
    }
    m.profile_on->store(on);
    if (persist) record(m.id, on);
}

void toggle_input_profile(Runtime& rt, Macro& m) {
    // remap_profile_active: an abort may have dropped it a moment ago
    set_input_profile(rt, m, !input_profile_is_on(rt, m));
}

void restore_input_profiles(Runtime& rt, std::vector<std::unique_ptr<Macro>>& macros) {
    auto ids = load_active_input_profiles();
    for (auto& m : macros) {
        if (m->type != MacroType::InputProfile || !m->enabled) continue;
        if (std::find(ids.begin(), ids.end(), m->id) != ids.end()) set_input_profile(rt, *m, true, false);
    }
}

void input_profiles_after_abort(Runtime& rt, std::vector<std::unique_ptr<Macro>>& macros) {
    for (auto& m : macros) {
        if (m->type != MacroType::InputProfile || !m->profile_on->load()) continue;
        if (!remap_profile_active(rt, input_profile_layer_name(*m))) set_input_profile(rt, *m, false);
    }
}

} // namespace puppetry
