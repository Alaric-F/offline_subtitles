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
            {"model_formats", {"pt"}}, {"supports_model_path", true}, {"supports_output_options", true},
            {"supports_overwrite_confirmation", true}, {"device_requests", {"cpu"}}};
        auto caps = WorkerCapabilities::parse(data);
        auto qwen_data = data;
        qwen_data["recognizers"] = {"qwen3"};
        qwen_data["model_formats"] = {"qwen3-directory"};
        auto qwen = WorkerCapabilities::parse(qwen_data);
        require(qwen.qwen3_directory && !qwen.whisper_pt, "Qwen model directory capability lost");
        json qwen_job;
        add_model_selection(qwen_job, qwen, "Qwen3-ASR-0.6B", "D:\\models\\Qwen3-ASR-0.6B");
        require(qwen_job["recognizer"] == "qwen3" && qwen_job["model_path"] == "D:\\models\\Qwen3-ASR-0.6B",
            "Qwen selection fell back to Whisper");
        qwen_data["supports_model_path"] = "true";
        require(!WorkerCapabilities::parse(qwen_data).qwen3_directory, "String capability was accepted");
        require(caps.custom_whisper_pt && caps.supports_device("cpu") && !caps.supports_device("cuda"),
            "declared model/device capabilities were not respected");
        json config;
        const std::string path = "D:\\我的模型\\official-whisper-custom-name.pt";
        add_model_selection(config, caps, "official-whisper-custom-name", path);
        require(config["model_path"] == path && config["recognizer"] == "whisper", "custom model path was changed or omitted");
        const std::string expected = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
        add_output_selection(config, caps, "海绵宝宝.srt", "D:\\cache\\job", "D:\\logs\\job", false, "");
        require(config["output_name"] == "海绵宝宝.srt" && config["work_dir"] == "D:\\cache\\job" &&
            config["log_dir"] == "D:\\logs\\job" && config["overwrite"] == false &&
            config["overwrite_expected_sha256"].is_null(), "output settings were changed or omitted");
        add_output_selection(config, caps, "海绵宝宝.srt", "D:\\cache\\job", "D:\\logs\\job", true, expected);
        require(config["overwrite"] == true && config["overwrite_expected_sha256"] == expected,
            "confirmed overwrite fingerprint was changed or omitted");
        for (const auto& invalid : {std::string(), std::string(64, 'g'), std::string(63, 'a')}) {
            bool rejected = false;
            try { add_output_selection(config, caps, "video.srt", "work", "logs", true, invalid); }
            catch (const std::invalid_argument&) { rejected = true; }
            require(rejected, "overwrite without a valid confirmed fingerprint was accepted");
        }
        bool refused = false;
        try { add_output_selection(config, {}, "video.srt", "work", "logs", false, ""); }
        catch (const std::invalid_argument&) { refused = true; }
        require(refused, "legacy backend silently ignored output options");
        auto older_data = data;
        older_data.erase("supports_overwrite_confirmation");
        const auto older_caps = WorkerCapabilities::parse(older_data);
        require(older_caps.output_options && !older_caps.overwrite_confirmation, "legacy output capability was misread");
        refused = false;
        try { add_output_selection(config, older_caps, "video.srt", "work", "logs", true, expected); }
        catch (const std::invalid_argument&) { refused = true; }
        require(refused, "older backend accepted an overwrite it cannot protect");
        add_output_selection(config, older_caps, "new.srt", "work", "logs", false, "");
        require(config["overwrite"] == false && config["overwrite_expected_sha256"].is_null(),
            "non-overwrite jobs were blocked for older output-capable backends");
        older_data["supports_overwrite_confirmation"] = "true";
        require(!WorkerCapabilities::parse(older_data).overwrite_confirmation, "string overwrite capability accepted as boolean");
        older_data["supports_overwrite_confirmation"] = true;
        older_data["supports_output_options"] = false;
        require(!WorkerCapabilities::parse(older_data).overwrite_confirmation, "overwrite capability requires output support");
        require(subtitle_filename(L" Episode 1 ") == L"Episode 1.srt" && subtitle_filename(L"自选字幕.SRT") == L"自选字幕.SRT",
            "subtitle filename extension handling failed");
        for (const auto* invalid : {L"", L".srt", L"../video.srt", L"sub\\video.srt", L"a:b.srt", L"NUL.srt", L"COM1.srt", L"a."}) {
            bool rejected = false;
            try { subtitle_filename(invalid); } catch (const std::invalid_argument&) { rejected = true; }
            require(rejected, "unsafe subtitle filename accepted");
        }
        config = json::object();
        add_model_selection(config, {}, "base", path);
        require(config["model"] == "base" && !config.contains("model_path") && !config.contains("recognizer"),
            "legacy jobs contained unsupported optional fields");
        data["supports_model_path"] = "true";
        require(!WorkerCapabilities::parse(data).custom_whisper_pt, "string capability accepted as boolean");
        data["supports_model_path"] = true;
        data["supports_output_options"] = "true";
        require(!WorkerCapabilities::parse(data).output_options, "string output capability accepted as boolean");
        data["supports_output_options"] = true;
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
