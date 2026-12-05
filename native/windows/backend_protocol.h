#pragma once

#include <nlohmann/json.hpp>
#include <algorithm>
#include <filesystem>
#include <string>
#include <vector>

struct WorkerCapabilities {
    bool recognized = false;
    bool whisper_pt = false;
    bool custom_whisper_pt = false;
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
        for (const char* device : {"auto", "cpu", "cuda"})
            if (contains("device_requests", device)) result.devices.emplace_back(device);
        return result;
    }

    bool supports_device(const std::string& device) const {
        return !recognized || std::find(devices.begin(), devices.end(), device) != devices.end();
    }
};

inline bool legacy_whisper_name(const std::string& name) {
    static const std::vector<std::string> names{"tiny", "base", "small", "medium", "large-v3"};
    return std::find(names.begin(), names.end(), name) != names.end();
}

inline void add_model_selection(nlohmann::json& config, const WorkerCapabilities& capabilities,
    const std::string& model_name, const std::string& absolute_model_utf8) {
    // A custom path is the source of truth. The legacy name is retained only for old clients.
    config["model"] = legacy_whisper_name(model_name) ? model_name : "base";
    if (capabilities.custom_whisper_pt) {
        config["recognizer"] = "whisper";
        config["model_path"] = absolute_model_utf8;
    }
}
