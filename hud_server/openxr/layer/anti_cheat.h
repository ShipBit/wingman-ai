// Is this a game with an anti-cheat? We do not know how one reacts to an input action that is not the game's own, so
// there the HUD never asks for the hands. Only names are looked at: nothing of an anti-cheat is opened or asked.
#pragma once

#include <algorithm>
#include <filesystem>
#include <string>
#include <vector>

#ifdef _WIN32
#include <windows.h>
#else
#include <fstream>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif

namespace anti_cheat {

namespace fs = std::filesystem;

// Small letters, for plain English names. Everything else becomes a question mark and matches nothing.
inline std::string simple(const fs::path& name) {
    std::string result;
    for (const auto letter : name.native()) {
        const bool big = letter >= 'A' && letter <= 'Z';
        result += letter > 0 && letter < 128 ? char(big ? letter - 'A' + 'a' : letter) : '?';
    }
    return result;
}

// The program of the running game. Under Wine and Proton it is the Windows program, not Wine itself. Empty: unknown.
inline std::vector<fs::path> programs() {
#ifdef _WIN32
    std::wstring path(32768, L'\0');
    const DWORD length = GetModuleFileNameW(nullptr, path.data(), DWORD(path.size()));
    if (!length || length >= path.size()) return {};
    path.resize(length);
    return {path};
#elif defined(__APPLE__)
    char path[4096];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size)) return {};
    return {path};
#else
    // Wine maps the Windows program from its file, so its place on the disk is in the list of mapped files.
    std::vector<fs::path> found;
    std::ifstream maps("/proc/self/maps");
    for (std::string line; std::getline(maps, line);) {
        const size_t start = line.find('/');
        if (start == std::string::npos) continue;
        const fs::path path = line.substr(start);
        if (simple(path.extension()) == ".exe" && std::find(found.begin(), found.end(), path) == found.end()) {
            found.push_back(path);
        }
    }
    if (!found.empty()) return found;
    std::error_code error;
    const fs::path own = fs::read_symlink("/proc/self/exe", error);
    if (error || simple(own.filename()).rfind("wine", 0) == 0) return {};
    return {own};
#endif
}

inline bool lies_in(const fs::path& folder) {
    std::error_code error;
#ifdef _WIN32
    for (const wchar_t* name : {L"EasyAntiCheat", L"BattlEye"}) {
        if (fs::is_directory(folder / name, error)) return true;
    }
#else
    // Here the spelling counts for the system, but not for a game made for Windows.
    for (fs::directory_iterator item(folder, error), end; !error && item != end; item.increment(error)) {
        const std::string name = simple(item->path().filename());
        std::error_code unreadable;
        if ((name == "easyanticheat" || name == "battleye") && item->is_directory(unreadable)) return true;
    }
#endif
    return false;
}

// Also true when the game cannot be told: the HUD stays in the view then, which always works.
inline bool expected() {
    // Unreal keeps the program three folders below the one with the anti-cheat: Game/Project/Binaries/Win64.
    constexpr int kFoldersAbove = 3;
    const auto games = programs();
    for (const auto& game : games) {
        if (simple(game.filename()) == "starcitizen.exe") return true;
        fs::path folder = game.parent_path();
        for (int above = 0; above <= kFoldersAbove; ++above) {
            if (lies_in(folder)) return true;
            if (folder == folder.parent_path()) break;
            folder = folder.parent_path();
        }
    }
    return games.empty();
}

}  // namespace anti_cheat
