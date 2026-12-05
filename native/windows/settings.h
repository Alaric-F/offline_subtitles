#pragma once

#include <windows.h>
#include <filesystem>
#include <string>

namespace fs = std::filesystem;

std::string utf8(const std::wstring& value);
std::wstring wide(const std::string& value);
std::wstring windows_error(DWORD code);
fs::path executable_directory();
// SUBTITLE_APP_DATA may override the complete application-data directory for
// isolated integration tests. A nonempty override must be an absolute path.
fs::path app_data_directory();

struct Settings {
    std::wstring backend;
    std::wstring model;
    std::wstring output;
    std::string device = "auto";
    std::string language = "en";
    bool keep_wav = false;

    static Settings load(std::wstring& warning);
    bool save(std::wstring& error) const;
};
