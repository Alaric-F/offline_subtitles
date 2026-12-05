#include "../progress_estimate.h"

#include <iostream>
#include <stdexcept>

static void require(bool value, const char* message) {
    if (!value) throw std::runtime_error(message);
}

int main() {
    try {
        ProgressEstimate estimate;
        require(!estimate.remaining(0), "idle task estimated");
        estimate.start(1000);
        estimate.observe(L"初始化 PyTorch 推理引擎", 14, 2000);
        require(!estimate.remaining(60000), "initialization was extrapolated");
        estimate.observe(L"语音转录 · cpu", 15, 61000);
        estimate.observe(L"语音转录 · cpu", 19, 67000);
        require(!estimate.remaining(67000), "one window produced premature estimate");
        estimate.observe(L"语音转录 · cpu", 23, 73000);
        require(estimate.remaining(73000) && *estimate.remaining(73000) > 100 &&
            *estimate.remaining(73000) < 120, "model loading contaminated transcription rate");
        const auto previous = *estimate.remaining(73000);
        require(*estimate.remaining(78000) < previous, "estimate did not account for time since progress");
        estimate.observe(L"语音转录 · cpu", 23, 105000);
        require(!estimate.remaining(105000), "duplicate heartbeat hid stalled progress");
        estimate.observe(L"语音转录 · cpu", 30, 110000);
        require(estimate.remaining(110000).has_value(), "new progress did not recover estimate");
        estimate.cancel(110500);
        require(!estimate.remaining(111000) && estimate.elapsed(111000) == 110, "cancel froze elapsed or retained ETA");
        estimate.stop(112000);
        require(estimate.elapsed(150000) == 111, "completed elapsed kept increasing");
        estimate.start(200000);
        require(!estimate.remaining(201000), "new task inherited old speed");
        estimate.observe(L"语音转录 · cuda", 15, 201000);
        estimate.observe(L"语音转录 · cuda", 55, 211000);
        estimate.observe(L"语音转录 · cuda", 90, 221000);
        require(estimate.remaining(221000).has_value(), "normal estimate unavailable");
        require(!estimate.remaining(230000), "overdue estimate counted through zero");
        estimate.observe(L"语音转录 · cuda", 20, 230500);
        require(!estimate.remaining(231000), "reset progress inherited stale estimate");
        estimate.observe(L"整理并保存字幕", 98, 232000);
        require(!estimate.remaining(232500), "saving stage extrapolated decoder progress");
        require(estimate.label(232500).find(L"收尾") != std::wstring::npos, "saving status missing");
        std::cout << "PASS transcription ETA, stale progress, cancellation and repeat runs\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
