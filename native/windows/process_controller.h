#pragma once

#include <windows.h>
#include <cstdint>
#include <memory>
#include <string>
#include <thread>
#include <vector>

constexpr UINT WM_BACKEND_EVENT = WM_APP + 12;

struct BackendEvent {
    enum class Kind { stdout_line, stderr_line, exited };
    Kind kind;
    std::uint64_t generation;
    std::string text;
    DWORD exit_code = 0;
};

struct BackendMailbox;

class ProcessController {
public:
    ProcessController() = default;
    ~ProcessController();
    ProcessController(const ProcessController&) = delete;
    ProcessController& operator=(const ProcessController&) = delete;

    bool start(HWND target, std::uint64_t generation, const std::wstring& executable,
        const std::vector<std::wstring>& arguments, std::wstring& error);
    bool request_cancel(std::wstring& error);
    void terminate();
    void finish();
    std::vector<std::unique_ptr<BackendEvent>> drain_events();
    bool active() const { return process_ != nullptr; }

private:
    HANDLE process_ = nullptr;
    HANDLE input_ = nullptr;
    HANDLE job_ = nullptr;
    std::thread supervisor_;
    std::shared_ptr<BackendMailbox> mailbox_;
};
