#include "../backend_protocol.h"

#include <iostream>
#include <stdexcept>

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

int main() {
    try {
        using nlohmann::json;
        json data{{"type", "capabilities"}, {"protocol_version", 1}, {"recognizers", {"whisper"}},
            {"model_formats", {"pt"}}, {"supports_model_path", true}, {"device_requests", {"cpu"}}};
        auto caps = WorkerCapabilities::parse(data);
        require(caps.custom_whisper_pt && caps.supports_device("cpu") && !caps.supports_device("cuda"),
            "declared model/device capabilities were not respected");
        json config;
        const std::string path = "D:\\我的模型\\official-whisper-custom-name.pt";
        add_model_selection(config, caps, "official-whisper-custom-name", path);
        require(config["model_path"] == path && config["recognizer"] == "whisper", "custom model path was changed or omitted");
        config = json::object();
        add_model_selection(config, {}, "base", path);
        require(config["model"] == "base" && !config.contains("model_path") && !config.contains("recognizer"),
            "legacy jobs contained unsupported optional fields");
        data["supports_model_path"] = "true";
        require(!WorkerCapabilities::parse(data).custom_whisper_pt, "string capability accepted as boolean");
        data["supports_model_path"] = true;
        data["model_formats"] = {"json", "onnx"};
        require(!WorkerCapabilities::parse(data).whisper_pt, "unsupported formats enabled official .pt loading");
        data["model_formats"] = {"pt"};
        data["protocol_version"] = 2;
        require(!WorkerCapabilities::parse(data).recognized, "unknown protocol version accepted");
        require(!WorkerCapabilities::parse(json::parse("broken", nullptr, false)).recognized, "invalid JSON accepted");
        std::cout << "PASS backend capability and model routing\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
