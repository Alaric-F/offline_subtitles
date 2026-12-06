#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <optional>
#include <sstream>
#include <string>

// Estimate each Qwen phase separately; decoder speed cannot predict alignment.
// Callers supply monotonic milliseconds so time jumps and tests need no clock API.
class ProgressEstimate {
public:
    void start(std::uint64_t now) {
        *this = ProgressEstimate{};
        started_ = true;
        running_ = true;
        start_ = now;
    }

    void observe(const std::wstring& stage, int percent, std::uint64_t now) {
        if (!running_ || cancelling_) return;
        bool alignment = stage.rfind(L"逐词对齐", 0) == 0;
        bool transcription = stage.rfind(L"Qwen3 识别", 0) == 0 || alignment;
        finishing_ = stage.rfind(L"整理并保存", 0) == 0;
        if (!transcription) {
            in_transcription_ = false;
            rate_.reset();
            return;
        }
        int endpoint = alignment ? 95 : 71;
        percent = std::clamp(percent, 15, endpoint);
        if (!in_transcription_ || endpoint != endpoint_ || percent < progress_) {
            in_transcription_ = true;
            endpoint_ = endpoint;
            phase_start_ = last_progress_ = now;
            phase_initial_ = progress_ = percent;
            advances_ = 0;
            rate_.reset();
            last_interval_ = 0;
            return;
        }
        if (percent == progress_) return; // Heartbeats must not extend an estimate.
        const double delta_seconds = seconds(now, last_progress_);
        if (delta_seconds > 0) {
            const double measured = delta_seconds / (percent - progress_);
            rate_ = rate_ ? .3 * measured + .7 * *rate_ : measured;
            last_interval_ = delta_seconds;
            ++advances_;
        }
        progress_ = percent;
        last_progress_ = now;
    }

    void cancel(std::uint64_t) {
        cancelling_ = true;
        rate_.reset();
    }

    void stop(std::uint64_t now) {
        end_ = now;
        running_ = false;
        rate_.reset();
    }

    double elapsed(std::uint64_t now) const {
        return started_ ? seconds(running_ ? now : end_, start_) : 0;
    }

    std::optional<double> remaining(std::uint64_t now) const {
        if (!running_ || cancelling_ || !in_transcription_ || !rate_ || advances_ < 2 ||
            progress_ - phase_initial_ < 3 || seconds(now, phase_start_) < 12 || progress_ >= endpoint_)
            return std::nullopt;
        double since_progress = seconds(now, last_progress_);
        // A difficult window can take longer. Do not show
        // a countdown to zero while the recognizer has stopped advancing.
        if (since_progress > std::max(30., 2. * last_interval_)) return std::nullopt;
        double value = (endpoint_ - progress_) * *rate_ - since_progress;
        return value > 0 && std::isfinite(value) ? std::optional<double>(value) : std::nullopt;
    }

    std::wstring label(std::uint64_t now) const {
        if (!started_) return L"开始后显示已用时间和预计剩余时间";
        std::wstring value = L"已用 " + clock_text(elapsed(now));
        if (!running_) return value;
        if (cancelling_) return value + L" · 正在取消";
        if (finishing_ || (in_transcription_ && progress_ >= 95)) return value + L" · 正在完成收尾";
        if (auto estimate = remaining(now)) {
            // Round estimates upward to ten seconds; elapsed time remains exact.
            auto rounded = static_cast<std::uint64_t>(std::ceil(*estimate / 10.) * 10.);
            return value + (endpoint_ == 71 ? L" · 识别预计剩余约 " : L" · 对齐预计剩余约 ") + duration_text(rounded);
        }
        if (in_transcription_ && advances_ >= 2 && progress_ - phase_initial_ >= 3 &&
            seconds(now, phase_start_) >= 12)
            return value + L" · 仍在处理，剩余时间待更新";
        return value + L" · 预计剩余时间：正在估算";
    }

private:
    bool started_ = false, running_ = false, cancelling_ = false;
    bool in_transcription_ = false, finishing_ = false;
    std::uint64_t start_ = 0, end_ = 0, phase_start_ = 0, last_progress_ = 0;
    int phase_initial_ = 15, progress_ = 15, advances_ = 0, endpoint_ = 71;
    double last_interval_ = 0;
    std::optional<double> rate_;

    static double seconds(std::uint64_t now, std::uint64_t before) {
        return now > before ? static_cast<double>(now - before) / 1000. : 0;
    }

    static std::wstring clock_text(double seconds_value) {
        auto value = static_cast<std::uint64_t>(seconds_value);
        std::wostringstream stream;
        stream << std::setfill(L'0');
        if (value >= 3600) stream << std::setw(2) << value / 3600 << L":";
        stream << std::setw(2) << value / 60 % 60 << L":" << std::setw(2) << value % 60;
        return stream.str();
    }

    static std::wstring duration_text(std::uint64_t value) {
        if (value >= 3600) return std::to_wstring(value / 3600) + L" 小时 " +
            std::to_wstring(value / 60 % 60) + L" 分";
        if (value >= 60) return std::to_wstring(value / 60) + L" 分 " +
            std::to_wstring(value % 60) + L" 秒";
        return std::to_wstring(value) + L" 秒";
    }
};
