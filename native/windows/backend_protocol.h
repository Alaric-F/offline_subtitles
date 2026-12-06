#pragma once

#include <nlohmann/json.hpp>
#include <algorithm>
#include <filesystem>
#include <string>
#include <vector>
#include <stdexcept>

struct WorkerCapabilities {
    bool recognized = false;
    bool whisper_pt = false;
    bool custom_whisper_pt = false;
    bool qwen3_directory = false;
    bool output_options = false;
    bool overwrite_confirmation = false;
    std::vector<std::string> devices;

    static WorkerCapabilities parse(const nlohmann::json& data) {
        WorkerCapabilities result;
        if (!data.is_object() || !data.contains("type") || data["type"] != "capabilities" ||
            !data.contains("protocol_version") || !data["protocol_version"].is_number_integer() ||
            data["protocol_version"] != 1) return result;
        auto contains = [&](const char* key, const char* value) {
            auto item = data.find(key);
            return item != data.end() && item->is_array() &&
                std::find(item->begin(), item->end(), value) != item->end();
        };
        result.recognized = true;
        result.whisper_pt = contains("recognizers", "whisper") && contains("model_formats", "pt");
        result.custom_whisper_pt = result.whisper_pt &&
            data.contains("supports_model_path") && data["supports_model_path"].is_boolean() &&
            data["supports_model_path"].get<bool>();
        result.qwen3_directory = contains("recognizers", "qwen3") && contains("model_formats", "qwen3-directory") &&
            data.contains("supports_model_path") && data["supports_model_path"].is_boolean() &&
            data["supports_model_path"].get<bool>();
        result.output_options = data.contains("supports_output_options") && data["supports_output_options"].is_boolean() &&
            data["supports_output_options"].get<bool>();
        result.overwrite_confirmation = result.output_options &&
            data.contains("supports_overwrite_confirmation") && data["supports_overwrite_confirmation"].is_boolean() &&
            data["supports_overwrite_confirmation"].get<bool>();
        for (const char* device : {"auto", "cpu", "cuda"})
            if (contains("device_requests", device)) result.devices.emplace_back(device);
        return result;
    }

    bool supports_device(const std::string& device) const {
        return !recognized || std::find(devices.begin(), devices.end(), device) != devices.end();
    }
};

inline std::wstring subtitle_filename(std::wstring value) {
    auto blank = [](wchar_t ch) { return ch == L' ' || ch == L'\t' || ch == L'\r' || ch == L'\n'; };
    value.erase(value.begin(), std::find_if_not(value.begin(), value.end(), blank));
    value.erase(std::find_if_not(value.rbegin(), value.rend(), blank).base(), value.end());
    if (value.empty()) throw std::invalid_argument("请输入字幕文件名。");
    if (value.find_first_of(L"<>:\"/\\|?*") != std::wstring::npos ||
        std::any_of(value.begin(), value.end(), [](wchar_t ch) { return ch < 32; }))
        throw std::invalid_argument("字幕文件名不能包含路径或 Windows 保留字符。");
    if (value.back() == L'.' || value.back() == L' ')
        throw std::invalid_argument("字幕文件名不能以点或空格结尾。");
    std::wstring ending = value.size() >= 4 ? value.substr(value.size() - 4) : L"";
    std::transform(ending.begin(), ending.end(), ending.begin(), [](wchar_t ch) {
        return ch >= L'A' && ch <= L'Z' ? ch - L'A' + L'a' : ch;
    });
    if (ending != L".srt") value += L".srt";
    if (value.size() == 4) throw std::invalid_argument("请输入字幕文件名，不能只填写 .srt 后缀。");
    std::wstring stem = value.substr(0, value.find(L'.'));
    std::transform(stem.begin(), stem.end(), stem.begin(), [](wchar_t ch) {
        return ch >= L'a' && ch <= L'z' ? ch - L'a' + L'A' : ch;
    });
    if (stem == L"CON" || stem == L"PRN" || stem == L"AUX" || stem == L"NUL" ||
        (stem.size() == 4 && (stem.substr(0, 3) == L"COM" || stem.substr(0, 3) == L"LPT") && stem[3] >= L'1' && stem[3] <= L'9'))
        throw std::invalid_argument("请更换 Windows 保留的字幕文件名。");
    if (value.size() > 240) throw std::invalid_argument("字幕文件名过长，请缩短后重试。");
    return value;
}

inline void add_output_selection(nlohmann::json& config, const WorkerCapabilities& capabilities,
    const std::string& filename, const std::string& work_dir, const std::string& log_dir, bool overwrite,
    const std::string& overwrite_expected_sha256) {
    if (!capabilities.output_options)
        throw std::invalid_argument("请更新语音组件，以支持自定义字幕文件名和独立日志目录。");
    if (overwrite && !capabilities.overwrite_confirmation)
        throw std::invalid_argument("所选语音组件不支持覆盖确认校验，请更新组件或更换字幕文件名。");
    if (overwrite ? overwrite_expected_sha256.size() != 64 ||
        overwrite_expected_sha256.find_first_not_of("0123456789abcdef") != std::string::npos :
        !overwrite_expected_sha256.empty())
        throw std::invalid_argument("覆盖确认缺少有效的字幕指纹，请重新确认。");
    config["output_name"] = filename;
    config["work_dir"] = work_dir;
    config["log_dir"] = log_dir;
    config["overwrite"] = overwrite;
    config["overwrite_expected_sha256"] = overwrite ? nlohmann::json(overwrite_expected_sha256) : nlohmann::json(nullptr);
}

inline bool legacy_whisper_name(const std::string& name) {
    static const std::vector<std::string> names{"tiny", "base", "small", "medium", "large-v3"};
    return std::find(names.begin(), names.end(), name) != names.end();
}

inline void add_model_selection(nlohmann::json& config, const WorkerCapabilities& capabilities,
    const std::string& model_name, const std::string& absolute_model_utf8) {
    // A custom path is the source of truth. The legacy name is retained only for old clients.
    if (capabilities.qwen3_directory) {
        config["recognizer"] = "qwen3";
        config["model_path"] = absolute_model_utf8;
        return;
    }
    config["model"] = legacy_whisper_name(model_name) ? model_name : "base";
    if (capabilities.custom_whisper_pt) {
        config["recognizer"] = "whisper";
        config["model_path"] = absolute_model_utf8;
    }
}
