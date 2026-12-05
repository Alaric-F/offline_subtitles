#include "process_controller.h"
#include "settings.h"

#include <array>
#include <algorithm>
#include <memory>
#include <mutex>
#include <deque>
#include <stdexcept>
#include <nlohmann/json.hpp>

struct BackendMailbox {
    HWND target;
    std::uint64_t generation;
    std::mutex mutex;
    std::deque<std::unique_ptr<BackendEvent>> pending;
    bool notified = false;
    size_t discarded = 0;
};

namespace {
class Handle {
public:
    HANDLE value = nullptr;
    Handle() = default;
    explicit Handle(HANDLE handle) : value(handle) {}
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    HANDLE release() { HANDLE result = value; value = nullptr; return result; }
};

std::wstring quote_argument(const std::wstring& value) {
    std::wstring result = L"\"";
    size_t slashes = 0;
    for (wchar_t ch : value) {
        if (ch == L'\\') { ++slashes; continue; }
        result.append(slashes * (ch == L'"' ? 2 : 1), L'\\');
        slashes = 0;
        if (ch == L'"') result += L'\\';
        result += ch;
    }
    result.append(slashes * 2, L'\\');
    result += L'"';
    return result;
}

bool important(const BackendEvent& event) {
    if (event.kind == BackendEvent::Kind::exited) return true;
    if (event.kind != BackendEvent::Kind::stdout_line) return false;
    auto data = nlohmann::json::parse(event.text, nullptr, false);
    if (!data.is_object()) return false;
    const auto type = data.find("type");
    if (type == data.end() || !type->is_string()) return false;
    const auto value = type->get<std::string>();
    return value == "probe" || value == "done" || value == "error" || value == "cancelled" || value == "capabilities";
}

void post(const std::shared_ptr<BackendMailbox>& mailbox, std::unique_ptr<BackendEvent> event) {
    std::lock_guard<std::mutex> guard(mailbox->mutex);
    if (mailbox->pending.size() >= 1024) {
        auto replaceable = std::find_if(mailbox->pending.begin(), mailbox->pending.end(),
            [](const auto& pending) { return !important(*pending); });
        if (replaceable != mailbox->pending.end()) {
            mailbox->pending.erase(replaceable);
            ++mailbox->discarded;
        } else if (!important(*event)) {
            ++mailbox->discarded;
            return;
        } else {
            mailbox->pending.pop_front();
            ++mailbox->discarded;
        }
    }
    mailbox->pending.push_back(std::move(event));
    if (!mailbox->notified)
        mailbox->notified = PostMessageW(mailbox->target, WM_BACKEND_EVENT, 0, 0) != FALSE;
    // The host timer also drains the mailbox if posting fails because of unrelated queue traffic.
}

void read_pipe(HANDLE pipe, const std::shared_ptr<BackendMailbox>& mailbox, BackendEvent::Kind kind) {
    Handle owner(pipe);
    std::array<char, 4096> buffer{};
    std::string pending;
    DWORD received = 0;
    while (ReadFile(pipe, buffer.data(), static_cast<DWORD>(buffer.size()), &received, nullptr) && received) {
        pending.append(buffer.data(), received);
        size_t end;
        while ((end = pending.find('\n')) != std::string::npos) {
            std::string line = pending.substr(0, end);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            post(mailbox, std::make_unique<BackendEvent>(BackendEvent{kind, mailbox->generation, std::move(line)}));
            pending.erase(0, end + 1);
        }
        // A broken backend cannot grow an unterminated log line without limit.
        if (pending.size() > 64 * 1024) {
            post(mailbox, std::make_unique<BackendEvent>(BackendEvent{kind, mailbox->generation, std::move(pending)}));
            pending.clear();
        }
    }
    if (!pending.empty())
        post(mailbox, std::make_unique<BackendEvent>(BackendEvent{kind, mailbox->generation, std::move(pending)}));
}
} // namespace

ProcessController::~ProcessController() {
    terminate();
    finish();
}

bool ProcessController::start(HWND target, std::uint64_t generation, const std::wstring& executable,
    const std::vector<std::wstring>& arguments, std::wstring& error) {
    if (active()) { error = L"已有后端任务正在运行。"; return false; }
    mailbox_ = std::make_shared<BackendMailbox>();
    mailbox_->target = target;
    mailbox_->generation = generation;
    SECURITY_ATTRIBUTES security{sizeof(SECURITY_ATTRIBUTES), nullptr, TRUE};
    Handle child_input, parent_input, parent_output, child_output, parent_error, child_error;
    if (!CreatePipe(&child_input.value, &parent_input.value, &security, 4096) ||
        !CreatePipe(&parent_output.value, &child_output.value, &security, 0) ||
        !CreatePipe(&parent_error.value, &child_error.value, &security, 0) ||
        !SetHandleInformation(parent_input.value, HANDLE_FLAG_INHERIT, 0) ||
        !SetHandleInformation(parent_output.value, HANDLE_FLAG_INHERIT, 0) ||
        !SetHandleInformation(parent_error.value, HANDLE_FLAG_INHERIT, 0)) {
        error = L"创建后端通信管道失败：" + windows_error(GetLastError());
        return false;
    }
    Handle job(CreateJobObjectW(nullptr, nullptr));
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!job.value || !SetInformationJobObject(job.value, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        error = L"创建任务进程组失败：" + windows_error(GetLastError());
        return false;
    }
    SIZE_T bytes = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &bytes);
    std::vector<unsigned char> storage(bytes);
    auto attributes = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(storage.data());
    if (!InitializeProcThreadAttributeList(attributes, 1, 0, &bytes)) {
        error = L"初始化后端句柄列表失败：" + windows_error(GetLastError());
        return false;
    }
    struct AttributeGuard {
        LPPROC_THREAD_ATTRIBUTE_LIST value;
        ~AttributeGuard() { DeleteProcThreadAttributeList(value); }
    } guard{attributes};
    HANDLE inherited[] = {child_input.value, child_output.value, child_error.value};
    if (!UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
        inherited, sizeof(inherited), nullptr, nullptr)) {
        error = L"设置后端句柄列表失败：" + windows_error(GetLastError());
        return false;
    }
    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = child_input.value;
    startup.StartupInfo.hStdOutput = child_output.value;
    startup.StartupInfo.hStdError = child_error.value;
    startup.lpAttributeList = attributes;
    std::wstring command = quote_argument(executable);
    for (const auto& argument : arguments) command += L" " + quote_argument(argument);
    std::wstring directory = fs::path(executable).parent_path().wstring();
    PROCESS_INFORMATION info{};
    if (!CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, TRUE,
        CREATE_NO_WINDOW | CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT,
        nullptr, directory.empty() ? nullptr : directory.c_str(), &startup.StartupInfo, &info)) {
        error = L"启动后端失败：" + windows_error(GetLastError());
        return false;
    }
    Handle process(info.hProcess), thread(info.hThread);
    if (!AssignProcessToJobObject(job.value, process.value)) {
        DWORD code = GetLastError();
        TerminateProcess(process.value, ERROR_CANCELLED);
        WaitForSingleObject(process.value, INFINITE);
        error = L"后端无法加入可取消的进程组：" + windows_error(code);
        return false;
    }
    if (ResumeThread(thread.value) == static_cast<DWORD>(-1)) {
        error = L"启动后端线程失败：" + windows_error(GetLastError());
        TerminateJobObject(job.value, ERROR_CANCELLED);
        WaitForSingleObject(process.value, INFINITE);
        return false;
    }
    process_ = process.release();
    input_ = parent_input.release();
    job_ = job.release();
    HANDLE output = parent_output.release(), errors = parent_error.release(), process_handle = process_, job_handle = job_;
    auto mailbox = mailbox_;
    try {
        supervisor_ = std::thread([generation, output, errors, process_handle, job_handle, mailbox] {
            std::thread output_reader;
            std::thread error_reader;
            try {
                output_reader = std::thread(read_pipe, output, mailbox, BackendEvent::Kind::stdout_line);
                error_reader = std::thread(read_pipe, errors, mailbox, BackendEvent::Kind::stderr_line);
            } catch (...) {
                if (!output_reader.joinable()) CloseHandle(output);
                if (!error_reader.joinable()) CloseHandle(errors);
                TerminateJobObject(job_handle, ERROR_NOT_ENOUGH_MEMORY);
            }
            WaitForSingleObject(process_handle, INFINITE);
            DWORD exit_code = 1;
            GetExitCodeProcess(process_handle, &exit_code);
            // A crashed worker must not leave ffmpeg or an inference child holding our pipes open.
            TerminateJobObject(job_handle, exit_code);
            if (output_reader.joinable()) output_reader.join();
            if (error_reader.joinable()) error_reader.join();
            post(mailbox, std::make_unique<BackendEvent>(BackendEvent{BackendEvent::Kind::exited, generation, {}, exit_code}));
        });
    } catch (const std::exception& ex) {
        CloseHandle(output);
        CloseHandle(errors);
        terminate();
        finish();
        error = L"创建后端监视线程失败：" + wide(ex.what());
        return false;
    }
    return true;
}

bool ProcessController::request_cancel(std::wstring& error) {
    if (!input_) return true;
    constexpr char command[] = "cancel\n";
    DWORD written = 0;
    if (!WriteFile(input_, command, sizeof(command) - 1, &written, nullptr) || written != sizeof(command) - 1) {
        error = L"取消命令未送达，将在 5 秒后结束整个任务进程组。";
        return false;
    }
    return true;
}

void ProcessController::terminate() {
    if (job_) TerminateJobObject(job_, ERROR_CANCELLED);
}

void ProcessController::finish() {
    if (supervisor_.joinable()) supervisor_.join();
    if (input_) CloseHandle(input_);
    if (process_) CloseHandle(process_);
    if (job_) CloseHandle(job_);
    input_ = process_ = job_ = nullptr;
}

std::vector<std::unique_ptr<BackendEvent>> ProcessController::drain_events() {
    std::vector<std::unique_ptr<BackendEvent>> result;
    if (!mailbox_) return result;
    std::lock_guard<std::mutex> guard(mailbox_->mutex);
    if (mailbox_->discarded) {
        result.push_back(std::make_unique<BackendEvent>(BackendEvent{BackendEvent::Kind::stderr_line,
            mailbox_->generation, "后端输出过量，已合并显示并略去部分中间日志。完整终止事件仍保留。"}));
        mailbox_->discarded = 0;
    }
    while (!mailbox_->pending.empty()) {
        result.push_back(std::move(mailbox_->pending.front()));
        mailbox_->pending.pop_front();
    }
    mailbox_->notified = false;
    return result;
}
