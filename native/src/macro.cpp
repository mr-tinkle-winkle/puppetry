#include "macro.hpp"
#include "input_profile.hpp"
#include "primitives.hpp"
#include "keycodes.hpp"
#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <regex>
#include <sstream>
#include <thread>

namespace puppetry {

std::string sanitize_macro_name(const std::string& name) {
    std::string src = name.empty() ? "macro" : name;
    std::string ident;
    ident.reserve(src.size());
    for (char c : src) {
        bool word_char = std::isalnum((unsigned char)c) || c == '_';
        ident += word_char ? c : '_';
    }
    if (ident.empty() || std::isdigit((unsigned char)ident[0])) {
        ident = "m_" + ident;
    }
    return ident;
}

// Splits `s` on top-level commas (not inside (), [], {}, or quotes) --
// enough to separate "hits=3, key=KEY_A" into its two parameter specs
// without a full expression parser.
static std::vector<std::string> split_top_level(const std::string& s, char sep) {
    std::vector<std::string> parts;
    int depth = 0;
    bool in_squote = false, in_dquote = false;
    std::string current;
    for (size_t i = 0; i < s.size(); ++i) {
        char c = s[i];
        if (in_squote) {
            current += c;
            if (c == '\'' && (i == 0 || s[i - 1] != '\\')) in_squote = false;
            continue;
        }
        if (in_dquote) {
            current += c;
            if (c == '"' && (i == 0 || s[i - 1] != '\\')) in_dquote = false;
            continue;
        }
        if (c == '\'') { in_squote = true; current += c; continue; }
        if (c == '"') { in_dquote = true; current += c; continue; }
        if (c == '(' || c == '[' || c == '{') { ++depth; current += c; continue; }
        if (c == ')' || c == ']' || c == '}') { --depth; current += c; continue; }
        if (c == sep && depth == 0) {
            parts.push_back(current);
            current.clear();
            continue;
        }
        current += c;
    }
    if (!current.empty() || !parts.empty()) parts.push_back(current);
    return parts;
}

static std::string trim(const std::string& s) {
    size_t start = s.find_first_not_of(" \t\r\n");
    if (start == std::string::npos) return "";
    size_t end = s.find_last_not_of(" \t\r\n");
    return s.substr(start, end - start + 1);
}

// Splits on '\n' the way Python's str.split("\n") does: N newlines
// always produce N+1 elements, including a trailing "" if the string
// ends with '\n' -- unlike std::getline, which silently drops that
// trailing empty element. Matters here because the body text is
// rejoined with "\n" afterward, and losing that element would silently
// eat the macro's own trailing newline on every compile.
static std::vector<std::string> split_lines_python_style(const std::string& s) {
    std::vector<std::string> lines;
    size_t start = 0;
    while (true) {
        size_t nl = s.find('\n', start);
        if (nl == std::string::npos) {
            lines.push_back(s.substr(start));
            break;
        }
        lines.push_back(s.substr(start, nl - start));
        start = nl + 1;
    }
    return lines;
}

ExtractedBody extract_arguments_signature(const std::string& body) {
    std::vector<std::string> lines = split_lines_python_style(body);

    int first_idx = -1;
    for (size_t i = 0; i < lines.size(); ++i) {
        if (!trim(lines[i]).empty()) { first_idx = (int)i; break; }
    }

    static const std::regex arguments_line_re(R"(^\s*arguments\s*\((.*)\)\s*$)");
    static const std::regex arguments_call_re(R"((?:^|[^\w.])arguments\s*\()");

    ExtractedBody result;
    if (first_idx >= 0) {
        std::smatch m;
        std::string first_line = lines[first_idx];
        if (std::regex_match(first_line, m, arguments_line_re)) {
            std::string param_source = trim(m[1].str());
            result.has_arguments_decl = true;
            if (!param_source.empty()) {
                for (const auto& raw_part : split_top_level(param_source, ',')) {
                    std::string part = trim(raw_part);
                    if (part.empty()) continue;
                    size_t eq = part.find('=');
                    if (eq == std::string::npos) {
                        throw MacroCompileError(
                            "Every parameter in arguments(...) needs a default value "
                            "(e.g. arguments(hits=3, key=KEY_A)) -- a macro can always "
                            "be triggered with no arguments at all (hotkey combo, "
                            "puppetry --name=...), so there has to be a fallback value.");
                    }
                    std::string pname = trim(part.substr(0, eq));
                    std::string pdefault = trim(part.substr(eq + 1));
                    if (pname.rfind("*", 0) == 0) {
                        throw MacroCompileError(
                            "arguments(...) only supports plain name=default parameters "
                            "-- no *args, **kwargs, or keyword-only markers");
                    }
                    result.params.push_back({pname, pdefault});
                }
            }
            lines.erase(lines.begin() + first_idx);
        }
    }

    std::ostringstream remaining;
    for (size_t i = 0; i < lines.size(); ++i) {
        remaining << lines[i];
        if (i + 1 < lines.size()) remaining << "\n";
    }
    std::string remaining_str = remaining.str();

    if (std::regex_search(remaining_str, arguments_call_re)) {
        throw MacroCompileError("arguments(...) is only allowed on the very first line of a macro");
    }

    result.body = remaining_str;
    return result;
}

CoercedArg coerce_macro_arg(const std::string& raw, ArgKind wanted) {
    CoercedArg out;
    std::string t = trim(raw);
    if (wanted == ArgKind::Bool) {
        if (t == "True" || t == "true" || t == "1") { out.kind = ArgKind::Bool; out.b = true; }
        else if (t == "False" || t == "false" || t == "0") { out.kind = ArgKind::Bool; out.b = false; }
        return out;
    }
    if (wanted == ArgKind::Int) {
        int code;
        if (resolve_key_name(t, code)) { out.kind = ArgKind::Int; out.i = code; return out; }
        try {
            size_t used = 0;
            long long v = std::stoll(t, &used);
            if (used == t.size() && !t.empty()) { out.kind = ArgKind::Int; out.i = v; return out; }
        } catch (...) {}
        // "2.5" for an int parameter: a float is more useful than a string
        try {
            size_t used = 0;
            double v = std::stod(t, &used);
            if (used == t.size() && !t.empty()) { out.kind = ArgKind::Float; out.d = v; }
        } catch (...) {}
        return out;
    }
    if (wanted == ArgKind::Float) {
        try {
            size_t used = 0;
            double v = std::stod(t, &used);
            if (used == t.size() && !t.empty()) { out.kind = ArgKind::Float; out.d = v; }
        } catch (...) {}
    }
    return out;
}

RepeatMode parse_repeat_mode(const std::string& s) {
    if (s == "hold") return RepeatMode::Hold;
    if (s == "toggle") return RepeatMode::Toggle;
    return RepeatMode::None;
}

TriggerEdge parse_trigger_edge(const std::string& s) {
    return s == "up" ? TriggerEdge::Up : TriggerEdge::Down;
}

bool Macro::combo_is_subset_of(const std::vector<int>& held_set) const {
    for (int c : combo) {
        if (std::find(held_set.begin(), held_set.end(), c) == held_set.end()) return false;
    }
    return true;
}

MacroThreadHooks& macro_thread_hooks() {
    static MacroThreadHooks hooks;
    return hooks;
}

namespace {
struct ThreadHookScope {
    ThreadHookScope() { if (macro_thread_hooks().enter) macro_thread_hooks().enter(); }
    ~ThreadHookScope() { if (macro_thread_hooks().exit) macro_thread_hooks().exit(); }
};
} // namespace

namespace {
thread_local Macro* t_current_macro = nullptr;
PauseHook hook_for(Macro* m) {
    PauseHook h;
    if (m) { h.paused = &m->runtime->paused; h.stop = &m->runtime->stop_flag; }
    return h;
}
struct CurrentMacroScope {
    Macro* prev;
    PauseHook prev_hook;
    explicit CurrentMacroScope(Macro* m) : prev(t_current_macro), prev_hook(Runtime::pause_hook()) {
        t_current_macro = m;
        Runtime::pause_hook() = hook_for(m);
    }
    ~CurrentMacroScope() { t_current_macro = prev; Runtime::pause_hook() = prev_hook; }
};
} // namespace

Macro* current_macro() { return t_current_macro; }
void set_current_macro(Macro* m) { t_current_macro = m; Runtime::pause_hook() = hook_for(m); }
const std::atomic<bool>* current_macro_paused_flag() {
    return t_current_macro ? &t_current_macro->runtime->paused : nullptr;
}

void block_while_paused(const Runtime& rt, const PauseHook& hook) {
    // Parked here, at the macro's next primitive / abort check, until it
    // resumes. Abort and stopping a looping macro still work.
    const MacroThreadHooks& hooks = macro_thread_hooks();
    void* parked = hooks.park_begin ? hooks.park_begin() : nullptr;
    struct Unpark {
        const MacroThreadHooks& h; void* p;
        ~Unpark() { if (h.park_end) h.park_end(p); }
    } unpark{hooks, parked};
    while (hook.paused->load(std::memory_order_relaxed)) {
        if (rt.abort_flag.load(std::memory_order_relaxed)) throw MacroAborted{};
        if (hook.stop && hook.stop->load(std::memory_order_relaxed)) throw MacroAborted{};
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
}

void wait_for_reactivation(Runtime& rt, bool repress) {
    Macro* m = current_macro();
    if (!m) throw std::runtime_error("waitForReactivation() only works in a macro started by its trigger");
    auto rs = m->runtime;
    rs->reactivated.store(false);
    std::vector<int> codes = repress ? m->combo : std::vector<int>{};
    if (!codes.empty()) add_repress(rt, codes);
    rs->reactivation_waiters.fetch_add(1);
    struct Cleanup {
        Runtime& rt; std::shared_ptr<RunningMacroState> rs; std::vector<int> codes;
        ~Cleanup() {
            rs->reactivation_waiters.fetch_sub(1);
            if (!codes.empty()) remove_repress(rt, codes);
        }
    } cleanup{rt, rs, codes};
    while (!rs->reactivated.exchange(false)) {
        rt.check_abort();
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
}

static void run_guarded(Runtime& rt, MacroRegistry& registry, Macro& macro, const std::vector<std::string>& args) {
    try {
        macro.func->run(rt, registry, args);
    } catch (const MacroAborted&) {
        throw;
    } catch (const std::exception& exc) {
        std::fprintf(stderr, "Macro '%s' failed: %s\n", macro.name.c_str(), exc.what());
    }
}

static void fire_once(Runtime& rt, MacroRegistry& registry, Macro& macro, std::vector<std::string> args) {
    std::thread([&rt, &registry, &macro, args = std::move(args)]() {
        ThreadHookScope scope;
        CurrentMacroScope current(&macro);
        Runtime::speed_multiplier() = 1.0;
        try {
            run_guarded(rt, registry, macro, args);
        } catch (const MacroAborted&) {
            // clean stop, not an error -- same as the Python version
        }
    }).detach();
}

static void loop_until_stopped(Runtime& rt, MacroRegistry& registry, Macro* macro, std::vector<std::string> args,
                                std::shared_ptr<std::atomic<bool>> my_stop, std::thread previous) {
    // The previous loop of this macro may still be finishing its last pass.
    if (previous.joinable()) previous.join();
    ThreadHookScope scope;
    CurrentMacroScope current(macro);
    Runtime::pause_hook().stop = my_stop.get();   // a paused loop unwinds on ITS stop request
    auto rts = macro->runtime;
    try {
        while (!my_stop->load(std::memory_order_relaxed)) {
            Runtime::speed_multiplier() = 1.0;
            run_guarded(rt, registry, *macro, args);
        }
    } catch (const MacroAborted&) {
    }
    std::lock_guard<std::mutex> lock(rts->loop_mutex);
    if (rts->run_stop == my_stop) rts->active_hold.store(false);   // not if a newer loop has taken over
}

bool macro_is_looping(const Macro& macro) {
    return macro.runtime->active_hold.load();
}

void stop_macro_loop(Macro& macro) {
    auto rts = macro.runtime;
    std::lock_guard<std::mutex> lock(rts->loop_mutex);
    rts->stop_flag.store(true);
    if (rts->run_stop) rts->run_stop->store(true);
    rts->active_hold.store(false);
}

static void start_loop(Runtime& rt, MacroRegistry& registry, Macro& macro, std::vector<std::string> args) {
    auto rts = macro.runtime;
    std::lock_guard<std::mutex> lock(rts->loop_mutex);
    if (rts->active_hold.load()) return;          // two triggers at once (keyboard + control socket)
    auto stop = std::make_shared<std::atomic<bool>>(false);
    rts->stop_flag.store(false);
    rts->run_stop = stop;
    rts->active_hold.store(true);
    std::thread previous = std::move(rts->thread);
    // Macro objects live in a container that outlives the daemon's whole
    // run (see main.cpp), so a plain pointer is safe here.
    rts->thread = std::thread(loop_until_stopped, std::ref(rt), std::ref(registry), &macro, std::move(args),
                              stop, std::move(previous));
}

void trigger_macro(Runtime& rt, MacroRegistry& registry, Macro& macro, const std::vector<std::string>& args) {
    if (macro.type == MacroType::InputProfile) {
        // its combo (or FIRE) switches it; a paused one still switches --
        // pausing only makes its keys act as themselves for now
        toggle_input_profile(rt, macro);
        return;
    }
    if (macro.runtime->paused.load()) {
        // Paused: nothing new starts. A looping toggle macro can still be
        // switched off (it stops where it is parked).
        if (macro.repeat_mode == RepeatMode::Toggle && macro_is_looping(macro)) stop_macro_loop(macro);
        else std::printf("Macro '%s' is paused -- not started\n", macro.name.c_str());
        std::fflush(stdout);
        return;
    }
    if (macro.runtime->reactivation_waiters.load() > 0) {
        macro.runtime->reactivated.store(true); // consumed by waitForReactivation()
        return;
    }
    switch (macro.repeat_mode) {
        case RepeatMode::None:
            fire_once(rt, registry, macro, args);
            break;
        case RepeatMode::Hold:
            if (!macro_is_looping(macro)) start_loop(rt, registry, macro, args);
            break;
        case RepeatMode::Toggle:
            if (macro_is_looping(macro)) stop_macro_loop(macro);
            else start_loop(rt, registry, macro, args);
            break;
    }
}

} // namespace puppetry
