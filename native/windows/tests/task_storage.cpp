#include "../task_storage.h"

#include <aclapi.h>
#include <sddl.h>
#include <winioctl.h>
#include <nlohmann/json.hpp>
#include <chrono>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>

namespace {
using nlohmann::json;
constexpr std::uint64_t MiB = 1024 * 1024;
constexpr std::int64_t Day = 86400;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

std::int64_t now() {
    return std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

void write(const fs::path& path, const std::string& value) {
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    output.exceptions(std::ios::badbit | std::ios::failbit);
    output << value;
}

void set_age(const fs::path& path, std::int64_t age) {
    std::ifstream input(path / L".task.json");
    json marker = json::parse(input);
    input.close();
    marker["finished_at"] = now() - age;
    marker["status"] = "failed";
    write(path / L".task.json", marker.dump());
}

std::uint64_t tree_bytes(const fs::path& path) {
    if (!fs::exists(path)) return 0;
    std::uint64_t result = 0;
    for (const auto& entry : fs::recursive_directory_iterator(path))
        if (entry.is_regular_file()) result += entry.file_size();
    return result;
}

bool sparse_file(const fs::path& path, std::uint64_t size) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, 0, nullptr);
    require(file != INVALID_HANDLE_VALUE, "could not create sparse quota fixture");
    DWORD returned = 0;
    const bool sparse = DeviceIoControl(file, FSCTL_SET_SPARSE, nullptr, 0, nullptr, 0, &returned, nullptr) != FALSE;
    if (sparse) {
        LARGE_INTEGER length{};
        length.QuadPart = static_cast<LONGLONG>(size);
        const bool sized = SetFilePointerEx(file, length, nullptr, FILE_BEGIN) && SetEndOfFile(file);
        CloseHandle(file);
        require(sized, "could not size sparse quota fixture");
    } else {
        CloseHandle(file);
        DeleteFileW(path.c_str());
    }
    return sparse;
}

std::wstring named_dacl(const fs::path& path) {
    PACL acl = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    DWORD error = GetNamedSecurityInfoW(const_cast<wchar_t*>(path.c_str()), SE_FILE_OBJECT,
        DACL_SECURITY_INFORMATION, nullptr, nullptr, &acl, nullptr, &descriptor);
    require(error == ERROR_SUCCESS, "could not read scope-test DACL");
    LPWSTR text = nullptr;
    const BOOL converted = ConvertSecurityDescriptorToStringSecurityDescriptorW(
        descriptor, SDDL_REVISION_1, DACL_SECURITY_INFORMATION, &text, nullptr);
    LocalFree(descriptor);
    require(converted != FALSE, "could not format scope-test DACL");
    std::wstring result(text);
    LocalFree(text);
    return result;
}

struct ClassicSecurityView {
    std::wstring sddl;
    SECURITY_DESCRIPTOR_CONTROL control = 0;
};

ClassicSecurityView classic_security_view(const fs::path& path) {
    DWORD needed = 0;
    GetFileSecurityW(path.c_str(), DACL_SECURITY_INFORMATION, nullptr, 0, &needed);
    require(GetLastError() == ERROR_INSUFFICIENT_BUFFER && needed != 0,
        "could not size classic GetFileSecurity view");
    std::vector<BYTE> storage(needed);
    require(GetFileSecurityW(path.c_str(), DACL_SECURITY_INFORMATION, storage.data(), needed, &needed) != FALSE,
        "could not read classic GetFileSecurity view");
    ClassicSecurityView result;
    DWORD revision = 0;
    require(GetSecurityDescriptorControl(storage.data(), &result.control, &revision) != FALSE,
        "could not read classic GetFileSecurity control flags");
    LPWSTR text = nullptr;
    require(ConvertSecurityDescriptorToStringSecurityDescriptorW(storage.data(), SDDL_REVISION_1,
        DACL_SECURITY_INFORMATION, &text, nullptr) != FALSE, "could not format classic GetFileSecurity view");
    result.sddl = text;
    LocalFree(text);
    return result;
}

struct ScopeSecuritySnapshot {
    ClassicSecurityView classic;
    std::wstring named_sddl;
};

ScopeSecuritySnapshot security_snapshot(const fs::path& path) {
    return {classic_security_view(path), named_dacl(path)};
}

void require_same_dacl(const fs::path& path, const ScopeSecuritySnapshot& before, const char* message) {
    const auto after = security_snapshot(path);
    // GetNamedSecurityInfo may re-present inheritance using the current parent,
    // without rewriting this object. Its P/ID presentation is diagnostic only.
    // Keep strict equality of BOTH classic control flags and complete SDDL.
    const bool changed = after.classic.control != before.classic.control ||
        after.classic.sddl != before.classic.sddl;
    if (changed || after.named_sddl != before.named_sddl) {
        std::cerr << (changed ? message : "GetNamed inheritance presentation changed; classic descriptor unchanged")
                  << "\nGetNamed before SDDL: " << utf8(before.named_sddl)
                  << "\nGetNamed after SDDL:  " << utf8(after.named_sddl)
                  << "\nclassic GetFileSecurity before control: " << before.classic.control
                  << "\nclassic GetFileSecurity before SDDL: " << utf8(before.classic.sddl)
                  << "\nclassic GetFileSecurity after control: " << after.classic.control
                  << "\nclassic GetFileSecurity after SDDL: " << utf8(after.classic.sddl) << '\n';
    }
    if (changed) throw std::runtime_error(message);
}

bool user_modify(const fs::path& path, const std::wstring& sid_text, BYTE required_flags) {
    PSID sid = nullptr;
    require(ConvertStringSidToSidW(sid_text.c_str(), &sid) != FALSE, "could not parse test user SID");
    PACL acl = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    const DWORD result = GetNamedSecurityInfoW(const_cast<wchar_t*>(path.c_str()), SE_FILE_OBJECT,
        DACL_SECURITY_INFORMATION, nullptr, nullptr, &acl, nullptr, &descriptor);
    bool found = false;
    const DWORD modify = FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE;
    if (result == ERROR_SUCCESS && acl) {
        for (DWORD index = 0; index < acl->AceCount; ++index) {
            void* raw = nullptr;
            if (!GetAce(acl, index, &raw)) continue;
            const auto* ace = static_cast<const ACCESS_ALLOWED_ACE*>(raw);
            if (ace->Header.AceType == ACCESS_ALLOWED_ACE_TYPE &&
                (ace->Header.AceFlags & required_flags) == required_flags &&
                (ace->Mask & modify) == modify && EqualSid(sid, const_cast<DWORD*>(&ace->SidStart))) found = true;
        }
    }
    if (descriptor) LocalFree(descriptor);
    LocalFree(sid);
    return found;
}

void cleanup_in_other_process() {
    std::wstring exe(32768, L'\0');
    const DWORD length = GetModuleFileNameW(nullptr, exe.data(), static_cast<DWORD>(exe.size()));
    require(length != 0 && length < exe.size(), "could not resolve test executable");
    exe.resize(length);
    std::wstring command = L"\"" + exe + L"\" --cleanup";
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    require(CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE, 0,
        nullptr, nullptr, &startup, &process) != FALSE, "could not start second-instance cleanup");
    CloseHandle(process.hThread);
    const DWORD waited = WaitForSingleObject(process.hProcess, 10000);
    DWORD exit_code = 1;
    GetExitCodeProcess(process.hProcess, &exit_code);
    CloseHandle(process.hProcess);
    require(waited == WAIT_OBJECT_0 && exit_code == 0, "second-instance cleanup failed");
}

void test_storage() {
    require(storage_override_active(), "isolated storage override not active");
    require(TaskStorage::logs_root() == app_data_directory() / L"logs", "incorrect log root");
    require(TaskStorage::cache_root() == app_data_directory() / L"cache", "incorrect cache root");
    auto active = TaskStorage::create();
    require(active.config_path() == active.log_dir() / L"job.json", "job config escaped log directory");
    write(active.work_dir() / L"audio.wav", "active audio");
    write(active.config_path(), "{}");
    set_age(active.log_dir(), 20 * Day);
    set_age(active.work_dir(), 20 * Day);
    cleanup_in_other_process();
    require(fs::exists(active.work_dir() / L"audio.wav") && fs::exists(active.config_path()),
        "another instance deleted a task with an exclusive active lock");

    active.append_log(std::string(4 * MiB, 'a'));
    active.append_log(std::string(2 * MiB, 'b'));
    require(fs::file_size(active.log_dir() / L"run.log.1") == 4 * MiB, "first rotation lost old log");
    active.append_log(std::string(6 * MiB, 'c') + "\xe4\xb8\xad\n");
    require(fs::file_size(active.log_dir() / L"run.log") <= 5 * MiB &&
        fs::file_size(active.log_dir() / L"run.log.1") <= 5 * MiB, "run log rotation exceeded 5 MiB");
    require(!fs::exists(active.log_dir() / L"run.log.2"), "more than one run-log backup created");
    active.finish(false);
    require(fs::exists(active.work_dir() / L"audio.wav"), "failed task audio was removed immediately");
    set_age(active.log_dir(), 4 * Day);
    set_age(active.work_dir(), 4 * Day);
    TaskStorage::cleanup();
    require(!fs::exists(active.log_dir()) && fs::exists(active.work_dir() / L"audio.wav"),
        "3-day logs and 7-day failed cache retention were not independent");
    set_age(active.work_dir(), 8 * Day);
    TaskStorage::cleanup();
    require(!fs::exists(active.work_dir()), "cache-only task marker was not expired after 7 days");

    auto success = TaskStorage::create();
    write(success.work_dir() / L"audio.wav", "exported separately by caller");
    success.finish(true);
    require(!fs::exists(success.work_dir()) && fs::exists(success.log_dir()), "successful task cache was not removed");

    auto unknown = TaskStorage::create();
    write(unknown.work_dir() / L"user-model.pt", "never remove user content");
    unknown.finish(false);
    set_age(unknown.log_dir(), 9 * Day);
    set_age(unknown.work_dir(), 9 * Day);
    TaskStorage::cleanup();
    require(fs::exists(unknown.work_dir() / L"user-model.pt"), "cleanup removed an unknown file");
    const auto unmanaged = TaskStorage::cache_root() / L"user-download";
    fs::create_directory(unmanaged);
    write(unmanaged / L"audio.wav", "not an application task");
    TaskStorage::cleanup();
    require(fs::exists(unmanaged / L"audio.wav"), "cleanup removed an unmanaged directory");
}

void test_quotas() {
    std::vector<fs::path> logs;
    for (int index = 0; index < 6; ++index) {
        auto task = TaskStorage::create();
        task.finish(false);
        write(task.log_dir() / L"run.log", std::string(5 * MiB, 'l'));
        write(task.log_dir() / L"run.log.1", std::string(5 * MiB, 'l'));
        set_age(task.log_dir(), 100 + (6 - index) * 10);
        set_age(task.work_dir(), 100 + (6 - index) * 10);
        logs.push_back(task.log_dir());
    }
    TaskStorage::cleanup();
    require(tree_bytes(TaskStorage::logs_root()) <= 50 * MiB, "finished logs exceeded 50 MiB after cleanup");
    require(!fs::exists(logs.front()), "log budget did not evict the oldest finished task");

    auto older = TaskStorage::create();
    auto newer = TaskStorage::create();
    older.finish(false);
    newer.finish(false);
    const bool sparse = sparse_file(older.work_dir() / L"audio.wav", 600 * MiB);
    if (sparse) {
        require(sparse_file(newer.work_dir() / L"audio.wav", 600 * MiB), "sparse support changed mid-test");
        set_age(older.log_dir(), 200);
        set_age(older.work_dir(), 200);
        set_age(newer.log_dir(), 100);
        set_age(newer.work_dir(), 100);
        TaskStorage::cleanup();
        require(!fs::exists(older.work_dir()) && fs::exists(newer.work_dir() / L"audio.wav"),
            "cache budget did not evict oldest finished task");
        require(tree_bytes(TaskStorage::cache_root()) <= 1024 * MiB, "finished cache exceeded 1 GiB");
    } else std::cout << "SKIP sparse 1-GiB cache quota fixture: filesystem does not support sparse files\n";
}

void test_reparse() {
    const auto target = app_data_directory() / L"outside";
    fs::create_directory(target);
    write(target / L"audio.wav", "keep this target");
    write(target / L".task.json", json{{"schema", 1}, {"application", "OfflineSubtitles"},
        {"id", "job-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}, {"created_at", now() - 10 * Day},
        {"finished_at", now() - 9 * Day}, {"status", "failed"}}.dump());
    const auto link = TaskStorage::cache_root() / L"job-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    DWORD flags = SYMBOLIC_LINK_FLAG_DIRECTORY | 0x2; // ALLOW_UNPRIVILEGED_CREATE on supported Windows.
    bool linked = CreateSymbolicLinkW(link.c_str(), target.c_str(), flags) != FALSE;
    if (!linked && GetLastError() == ERROR_INVALID_PARAMETER)
        linked = CreateSymbolicLinkW(link.c_str(), target.c_str(), SYMBOLIC_LINK_FLAG_DIRECTORY) != FALSE;
    if (linked) {
        try {
            TaskStorage::cleanup();
            require(fs::exists(target / L"audio.wav"), "cleanup traversed a directory reparse point");
        } catch (...) { RemoveDirectoryW(link.c_str()); throw; }
        require(RemoveDirectoryW(link.c_str()) != FALSE, "could not remove test-only symlink");
    } else std::cout << "SKIP directory symlink fixture: Windows denied symlink creation\n";
}

void test_settings() {
    const auto legacy = json{{"markers", {"obsolete"}}, {"language", "zh"}};
    write(app_data_directory() / L"settings.json", legacy.dump());
    std::wstring warning;
    auto defaults = Settings::load(warning);
    require(warning.empty() && defaults.language == "en", "Qwen inherited incompatible legacy settings");
    write(app_data_directory() / L"settings-qwen3.json", legacy.dump());
    auto settings = Settings::load(warning);
    require(warning.empty() && settings.language == "zh", "Qwen settings no longer load");
    require(settings.save(warning), "isolated settings save failed");
    std::ifstream input(app_data_directory() / L"settings-qwen3.json");
    const auto saved = json::parse(input);
    require(!saved.contains("markers"), "removed marker setting was persisted");
    std::ifstream original(app_data_directory() / L"settings.json");
    require(json::parse(original) == legacy, "Qwen changed the released version's settings");
}

void test_acl_scope() {
    const auto root = executable_directory();
    const auto logs = root / L"logs", cache = root / L"cache";
    // Never change existing application data when someone runs this test manually.
    if (fs::exists(logs) || fs::exists(cache)) {
        std::cout << "SKIP helper ACL scope fixture: executable already has logs/cache\n";
        return;
    }
    struct Cleanup {
        fs::path logs, cache;
        ~Cleanup() {
            DeleteFileW((logs / L"scope-sentinel.txt").c_str());
            DeleteFileW((logs / L"scope-future.txt").c_str());
            RemoveDirectoryW(logs.c_str());
            RemoveDirectoryW(cache.c_str());
        }
    } cleanup{logs, cache};
    std::wstring exe(32768, L'\0');
    exe.resize(GetModuleFileNameW(nullptr, exe.data(), static_cast<DWORD>(exe.size())));
    const auto root_before = security_snapshot(root), exe_before = security_snapshot(exe);
    const auto isolated_before = security_snapshot(app_data_directory());
    require(prepare_data_directories_for_user(L"not-a-sid") != ERROR_SUCCESS, "invalid SID was accepted");
    require(prepare_data_directories_for_user(L"S-1-5-32-544") != ERROR_SUCCESS, "group SID was accepted");
    fs::create_directory(logs);
    const auto existing = logs / L"scope-sentinel.txt";
    write(existing, "existing children must not receive helper ACL propagation");
    const auto existing_before = security_snapshot(existing);
    const auto sid = current_user_sid();
    HANDLE conflict = CreateFileW(logs.c_str(), FILE_LIST_DIRECTORY,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    require(conflict != INVALID_HANDLE_VALUE, "could not open directory sharing-conflict fixture");
    const DWORD blocked = prepare_data_directories_for_user(sid);
    CloseHandle(conflict);
    require(blocked == ERROR_SHARING_VIOLATION &&
        !is_storage_permission_error(std::error_code(blocked, std::system_category())),
        "exclusive target sharing conflict was mistaken for a permission error");
    require_same_dacl(existing, existing_before, "failed exclusive open changed an existing child ACL");
    const DWORD result = prepare_data_directories_for_user(sid);
    require(result == ERROR_SUCCESS, "limited logs/cache ACL helper failed in writable test-executable directory");
    require(fs::is_directory(logs) && fs::is_directory(cache), "helper did not prepare actual-executable data directories");
    require_same_dacl(root, root_before, "helper changed its executable directory ACL");
    require_same_dacl(exe, exe_before, "helper changed its executable ACL");
    require_same_dacl(app_data_directory(), isolated_before, "helper incorrectly used the environment override");
    require_same_dacl(existing, existing_before, "helper changed an existing child descriptor");
    const BYTE inherit_flags = OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE;
    require(user_modify(logs, sid, inherit_flags) && user_modify(cache, sid, inherit_flags),
        "helper omitted inheritable user Modify rights");
    const auto future = logs / L"scope-future.txt";
    write(future, "new children inherit user Modify rights");
    require(user_modify(future, sid, INHERITED_ACE), "new child did not inherit user Modify rights");
    const auto future_before = security_snapshot(future);
    require(prepare_data_directories_for_user(sid) == ERROR_SUCCESS, "repeat helper call failed");
    require_same_dacl(existing, existing_before, "helper changed an existing child descriptor");
    require_same_dacl(future, future_before, "repeat helper changed a child created after the first grant");
    require(DeleteFileW(existing.c_str()) != FALSE, "could not remove helper scope sentinel");
    require(DeleteFileW(future.c_str()) != FALSE, "could not remove future-inheritance sentinel");
    require(RemoveDirectoryW(logs.c_str()) && RemoveDirectoryW(cache.c_str()), "could not remove empty helper test directories");
    require(is_storage_permission_error(std::error_code(ERROR_ACCESS_DENIED, std::system_category())) &&
        !is_storage_permission_error(std::error_code(ERROR_SHARING_VIOLATION, std::system_category())),
        "permission prompt classification was too broad");
}
}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--cleanup") {
        try { TaskStorage::cleanup(); return 0; }
        catch (const std::exception& error) { std::cerr << error.what() << '\n'; return 1; }
    }
    fs::path fixture;
    std::wstring previous;
    const DWORD needed = GetEnvironmentVariableW(L"SUBTITLE_APP_DATA", nullptr, 0);
    if (needed) {
        previous.resize(needed);
        previous.resize(GetEnvironmentVariableW(L"SUBTITLE_APP_DATA", previous.data(), needed));
    }
    try {
        fixture = fs::temp_directory_path() / (L"OfflineSubtitles-storage-test-" +
            std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(GetTickCount64()));
        fs::create_directory(fixture);
        require(SetEnvironmentVariableW(L"SUBTITLE_APP_DATA", fixture.c_str()) != FALSE, "could not isolate storage tests");
        test_storage();
        test_quotas();
        test_reparse();
        test_settings();
        test_acl_scope();
        SetEnvironmentVariableW(L"SUBTITLE_APP_DATA", needed ? previous.c_str() : nullptr);
        fs::remove_all(fixture);
        std::cout << "PASS task storage: exclusive active locks, rotation, 3-day/50-MiB logs, 7-day/1-GiB cache, no-follow and ACL scope\n";
        return 0;
    } catch (const std::exception& error) {
        SetEnvironmentVariableW(L"SUBTITLE_APP_DATA", needed ? previous.c_str() : nullptr);
        std::cerr << error.what() << " (test files retained at " << utf8(fixture.wstring()) << ")\n";
        return 1;
    }
}
