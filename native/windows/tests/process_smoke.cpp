#include "../process_controller.h"
#include "../settings.h"
#include "../backend_protocol.h"

#include <iostream>
#include <memory>
#include <stdexcept>
#include <vector>

namespace {
LRESULT CALLBACK receive(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == WM_BACKEND_EVENT) return 0;
    return DefWindowProcW(window, message, wparam, lparam);
}

fs::path self() {
    std::wstring path(32768, L'\0');
    path.resize(GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size())));
    return path;
}

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void descendant() {
    std::wstring path = self().wstring();
    std::wstring command = L"\"" + path + L"\" --fixture descendant";
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    PROCESS_INFORMATION process{};
    require(CreateProcessW(path.c_str(), command.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW,
        nullptr, nullptr, &startup, &process) != FALSE, "fixture child launch failed");
    std::cout << "child_pid:" << process.dwProcessId << std::endl;
    CloseHandle(process.hProcess);
    CloseHandle(process.hThread);
}

int fixture(const std::wstring& mode) {
    if (mode == L"capabilities" || mode == L"capabilities-fail") {
        std::cout << R"({"type":"capabilities","protocol_version":1,"recognizers":["qwen3"],"model_formats":["qwen3-directory"],"supports_model_path":true,"supports_output_options":true,"device_requests":["auto","cpu","cuda"]})" << '\n' << std::flush;
        for (int index = 0; index < 3000; ++index) std::cerr << "component log " << index << '\n';
        return mode == L"capabilities" ? 0 : 9;
    }
    if (mode == L"legacy-capabilities") {
        std::cout << R"({"type":"error","message":"unsupported argument"})" << '\n' << std::flush;
        return 1;
    }
    if (mode == L"descendant") { Sleep(60000); return 0; }
    if (mode == L"happy") {
        std::cout << "{\"type\":\"progress\",\"stage\":\"";
        std::cout.flush();
        Sleep(30);
        std::cout << "初始化\",\"percent\":14}\n" << std::flush;
        std::cerr << "stderr diagnostics\n" << std::flush;
        Sleep(80);
        std::cout << "{\"type\":\"done\",\"output\":\"字幕.srt\",\"segments\":1}\n" << std::flush;
        return 0;
    }
    if (mode == L"cooperative") {
        std::cout << "ready\n" << std::flush;
        std::string command;
        std::getline(std::cin, command);
        if (command == "cancel") { std::cout << "{\"type\":\"cancelled\"}\n" << std::flush; return 2; }
        return 3;
    }
    if (mode == L"burst") {
        for (int index = 0; index < 30000; ++index) std::cerr << "burst diagnostic " << index << '\n';
        std::cerr.flush();
        std::cout << "{\"type\":\"done\",\"output\":\"字幕.srt\",\"segments\":1}\n" << std::flush;
        return 0;
    }
    descendant();
    if (mode == L"crash") ExitProcess(17);
    Sleep(60000);
    return 1;
}

void verify_case(HWND window, const std::wstring& mode, std::uint64_t generation) {
    ProcessController process;
    std::wstring error;
    require(process.start(window, generation, self().wstring(), {L"--fixture", mode}, error),
        "controller failed to start fixture");
    if (mode == L"burst" || mode == L"capabilities") Sleep(500); // Exercise coalesced delivery.
    ULONGLONG started = GetTickCount64();
    bool sent = false, killed = false, exited = false, stdout_seen = false, stderr_seen = false;
    bool fragmented_unicode_seen = false;
    WorkerCapabilities declared_capabilities;
    DWORD exit_code = 0, descendant_pid = 0;
    ULONGLONG cancel_at = 0;
    while (!exited && GetTickCount64() - started < 12000) {
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 20, QS_ALLINPUT);
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
        for (const auto& event : process.drain_events()) {
            require(event->generation == generation, "stale generation delivered");
            if (event->kind == BackendEvent::Kind::stdout_line) {
                stdout_seen = true;
                if (event->text.find("初始化") != std::string::npos) fragmented_unicode_seen = true;
                if (event->text.rfind("child_pid:", 0) == 0) descendant_pid = std::stoul(event->text.substr(10));
                auto data = nlohmann::json::parse(event->text, nullptr, false);
                auto declared = WorkerCapabilities::parse(data);
                if (declared.recognized) declared_capabilities = std::move(declared);
            } else if (event->kind == BackendEvent::Kind::stderr_line) stderr_seen = true;
            else { exited = true; exit_code = event->exit_code; }
        }
        if (!sent && (mode == L"cooperative" || mode == L"hang") && GetTickCount64() - started >= 300) {
            require(process.request_cancel(error), "cancel write failed");
            sent = true;
            cancel_at = GetTickCount64();
        }
        if (sent && !killed && mode == L"hang" && GetTickCount64() - cancel_at >= 5000) {
            process.terminate();
            killed = true;
        }
    }
    if (!exited) process.terminate();
    process.finish();
    require(exited, "process or inherited pipe remained alive after timeout");
    require(stdout_seen, "stdout was not drained");
    if (mode == L"happy") {
        require(exit_code == 0 && stderr_seen && fragmented_unicode_seen,
            "normal/fragmented UTF-8/stdout/stderr handling failed");
    } else if (mode == L"capabilities") require(exit_code == 0 && declared_capabilities.qwen3_directory && declared_capabilities.output_options,
        "capability declaration was lost or not recognized");
    else if (mode == L"capabilities-fail") require(exit_code == 9 && declared_capabilities.recognized,
        "capability declaration followed by failure was not distinguished");
    else if (mode == L"legacy-capabilities") require(exit_code != 0 && !declared_capabilities.qwen3_directory,
        "legacy backend incorrectly enabled custom model paths");
    else if (mode == L"burst") require(exit_code == 0, "terminal event was lost during log burst");
    else if (mode == L"cooperative") {
        require(sent && exit_code == 2 && GetTickCount64() - started < 3000, "cooperative cancel was slow or unsuccessful");
    } else if (mode == L"hang") require(killed && exit_code == ERROR_CANCELLED, "forced cancel failed");
    else if (mode == L"crash") require(exit_code == 17, "crash exit code was lost");
    if (mode == L"hang" || mode == L"crash") {
        require(descendant_pid != 0, "fixture descendant PID was not received");
        HANDLE child = OpenProcess(SYNCHRONIZE, FALSE, descendant_pid);
        if (child) {
            DWORD state = WaitForSingleObject(child, 1000);
            CloseHandle(child);
            require(state == WAIT_OBJECT_0, "descendant survived worker cancellation/crash");
        } else require(GetLastError() == ERROR_INVALID_PARAMETER, "cannot establish descendant state");
    }
    std::cout << "PASS " << utf8(mode) << " elapsed_ms=" << GetTickCount64() - started << std::endl;
}
} // namespace

int wmain(int count, wchar_t** args) {
    try {
        if (count == 3 && std::wstring(args[1]) == L"--fixture") return fixture(args[2]);
        WNDCLASSW type{};
        type.hInstance = GetModuleHandleW(nullptr);
        type.lpfnWndProc = receive;
        type.lpszClassName = L"OfflineSubtitlesNativeProtocolTest";
        require(RegisterClassW(&type) != 0, "test window registration failed");
        HWND window = CreateWindowExW(0, type.lpszClassName, L"", 0, 0, 0, 0, 0,
            HWND_MESSAGE, nullptr, type.hInstance, nullptr);
        require(window != nullptr, "test message window failed");
        verify_case(window, L"happy", 1);
        verify_case(window, L"happy", 2);
        verify_case(window, L"cooperative", 3);
        verify_case(window, L"hang", 4);
        verify_case(window, L"crash", 5);
        verify_case(window, L"burst", 6);
        verify_case(window, L"capabilities", 7);
        verify_case(window, L"capabilities-fail", 8);
        verify_case(window, L"legacy-capabilities", 9);
        DestroyWindow(window);
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "FAIL " << ex.what() << std::endl;
        return 1;
    }
}
