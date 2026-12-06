#include "settings.h"

#include <shlobj.h>
#include <nlohmann/json.hpp>
#include <fstream>
#include <stdexcept>

using nlohmann::json;

std::string utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (!size) throw std::runtime_error("Invalid Unicode text");
    std::string result(size, '\0');
    WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), result.data(), size, nullptr, nullptr);
    return result;
}

std::wstring wide(const std::string& value) {
    if (value.empty()) return {};
    int size = MultiByteToWideChar(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), nullptr, 0);
    std::wstring result(size, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), result.data(), size);
    return result;
}

std::wstring windows_error(DWORD code) {
    wchar_t* message = nullptr;
    DWORD length = FormatMessageW(FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM |
        FORMAT_MESSAGE_IGNORE_INSERTS, nullptr, code, 0, reinterpret_cast<wchar_t*>(&message), 0, nullptr);
    std::wstring result = length ? std::wstring(message, length) : L"Windows 错误 " + std::to_wstring(code);
    if (message) LocalFree(message);
    while (!result.empty() && (result.back() == L'\r' || result.back() == L'\n')) result.pop_back();
    return result;
}

fs::path executable_directory() {
    std::wstring path(32768, L'\0');
    DWORD size = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
    if (!size || size >= path.size()) throw std::runtime_error("Cannot locate application directory");
    path.resize(size);
    return fs::path(path).parent_path();
}

fs::path app_data_directory() {
    DWORD needed = GetEnvironmentVariableW(L"SUBTITLE_APP_DATA", nullptr, 0);
    if (needed) {
        std::wstring value(needed, L'\0');
        DWORD length = GetEnvironmentVariableW(L"SUBTITLE_APP_DATA", value.data(), needed);
        if (!length || length >= needed) throw std::runtime_error("Cannot read SUBTITLE_APP_DATA");
        value.resize(length);
        fs::path path(value);
        if (!path.is_absolute()) throw std::runtime_error("SUBTITLE_APP_DATA must be an absolute directory");
        return path.lexically_normal();
    }
    PWSTR raw = nullptr;
    HRESULT result = SHGetKnownFolderPath(FOLDERID_LocalAppData, KF_FLAG_CREATE, nullptr, &raw);
    if (FAILED(result)) throw std::runtime_error("Cannot locate LocalAppData");
    fs::path path = fs::path(raw) / L"OfflineSubtitles";
    CoTaskMemFree(raw);
    return path;
}

static fs::path settings_path() {
    // Keep the released Whisper client's settings intact for rollback.
    bool qwen = fs::is_regular_file(executable_directory() / L"backends/qwen3/subtitle-worker.exe");
    return app_data_directory() / (qwen ? L"settings-qwen3.json" : L"settings.json");
}

Settings Settings::load(std::wstring& warning) {
    Settings result;
    fs::path root = executable_directory();
    fs::path component = root / L"backends/whisper/subtitle-worker.exe";
    fs::path qwen_component = root / L"backends/qwen3/subtitle-worker.exe";
    if (fs::is_regular_file(qwen_component)) component = qwen_component;
    fs::path legacy = root / L"subtitle-worker.exe";
    result.backend = (fs::is_regular_file(component) || !fs::is_regular_file(legacy) ? component : legacy).wstring();
    for (const auto& candidate : {root / L"models/whisper/base.pt",
        fs::path(result.backend).parent_path() / L"assets/models/whisper/base.pt", root / L"assets/models/whisper/base.pt"}) {
        if (fs::is_regular_file(candidate)) { result.model = candidate.wstring(); break; }
    }
    if (component == qwen_component) {
        auto qwen_model = root / L"models/qwen3/Qwen3-ASR-0.6B";
        result.model = fs::is_directory(qwen_model) ? qwen_model.wstring() : L"";
    }
    try {
        fs::path path = settings_path();
        fs::path user_model = path.parent_path() / L"models/whisper/base.pt";
        if (component != qwen_component && result.model.empty() && fs::is_regular_file(user_model)) result.model = user_model.wstring();
        if (!fs::exists(path)) return result;
        std::ifstream stream(path, std::ios::binary);
        json data = json::parse(stream);
        Settings parsed = result;
        parsed.backend = wide(data.value("backend", utf8(result.backend)));
        parsed.model = wide(data.value("model", utf8(result.model)));
        parsed.output = wide(data.value("output", ""));
        parsed.device = data.value("device", "auto");
        parsed.language = data.value("language", "en");
        parsed.keep_wav = data.value("keep_wav", false);
        if (parsed.device != "cpu" && parsed.device != "cuda") parsed.device = "auto";
        if (parsed.language != "zh") parsed.language = "en";
        result = std::move(parsed);
    } catch (const std::exception& ex) {
        warning = L"设置读取失败，已使用默认值。" + wide(ex.what());
        try {
            fs::path path = settings_path(), backup = path;
            backup += L".invalid-" + std::to_wstring(GetTickCount64()) + L".json";
            if (CopyFileW(path.c_str(), backup.c_str(), TRUE)) warning += L"\n原设置已备份至：" + backup.wstring();
            else warning += L"\n设置备份失败，请手动保留原设置文件。";
        } catch (...) { warning += L"\n设置备份失败，请手动保留原设置文件。"; }
    }
    return result;
}

bool Settings::save(std::wstring& error) const {
    fs::path temporary;
    try {
        fs::path path = settings_path();
        fs::create_directories(path.parent_path());
        temporary = path;
        temporary += L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
        json data{{"schema", 1}, {"backend", utf8(backend)}, {"model", utf8(model)},
            {"output", utf8(output)}, {"device", device},
            {"language", language}, {"keep_wav", keep_wav}};
        {
            std::ofstream stream(temporary, std::ios::binary | std::ios::trunc);
            stream.exceptions(std::ios::badbit | std::ios::failbit);
            stream << data.dump(2) << '\n';
            stream.close();
        }
        if (!MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
            throw std::runtime_error(utf8(windows_error(GetLastError())));
        return true;
    } catch (const std::exception& ex) {
        error = L"无法保存设置：" + wide(ex.what());
        std::error_code ignored;
        if (!temporary.empty()) fs::remove(temporary, ignored);
        return false;
    }
}
