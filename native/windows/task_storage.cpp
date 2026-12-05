#include "task_storage.h"

#include <objbase.h>
#include <nlohmann/json.hpp>
#include <algorithm>
#include <array>
#include <chrono>
#include <cwctype>
#include <fstream>
#include <optional>
#include <set>
#include <vector>

namespace {
using nlohmann::json;
constexpr std::uint64_t MiB = 1024 * 1024;
constexpr std::uint64_t LogLimit = 50 * MiB;
constexpr std::uint64_t CacheLimit = 1024 * MiB;
constexpr std::uint64_t LogFileLimit = 5 * MiB;
constexpr std::int64_t Day = 24 * 60 * 60;
const std::array<const wchar_t*, 6> LogFiles{
    L"run.log", L"run.log.1", L"ffmpeg.log", L"ffmpeg.log.1", L"job.json", L".task.json.tmp"};
const std::array<const wchar_t*, 2> CacheFiles{L"audio.wav", L".task.json.tmp"};

class Handle {
public:
    explicit Handle(HANDLE value = INVALID_HANDLE_VALUE) : value_(value) {}
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    Handle(Handle&& other) noexcept : value_(other.release()) {}
    Handle& operator=(Handle&& other) noexcept {
        if (this != &other) { reset(); value_ = other.release(); }
        return *this;
    }
    ~Handle() { reset(); }
    HANDLE release() noexcept { HANDLE result = value_; value_ = INVALID_HANDLE_VALUE; return result; }
    void reset() noexcept { if (value_ != INVALID_HANDLE_VALUE) CloseHandle(value_); value_ = INVALID_HANDLE_VALUE; }
    bool valid() const noexcept { return value_ != INVALID_HANDLE_VALUE; }
private:
    HANDLE value_;
};

std::int64_t now_seconds() {
    return std::chrono::duration_cast<std::chrono::seconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

[[noreturn]] void fail(DWORD code, const char* message) {
    throw std::system_error(static_cast<int>(code), std::system_category(), message);
}

bool plain_directory(const fs::path& path) {
    DWORD attributes = GetFileAttributesW(path.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) &&
        !(attributes & FILE_ATTRIBUTE_REPARSE_POINT);
}

bool plain_file(const fs::path& path) {
    DWORD attributes = GetFileAttributesW(path.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
        !(attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT));
}

void require_plain_path(const fs::path& path) {
    for (fs::path current = fs::absolute(path); !current.empty();) {
        DWORD attributes = GetFileAttributesW(current.c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES) {
            DWORD error = GetLastError();
            if (error != ERROR_FILE_NOT_FOUND && error != ERROR_PATH_NOT_FOUND)
                fail(error, "Cannot inspect application storage");
        } else if (attributes & FILE_ATTRIBUTE_REPARSE_POINT) {
            fail(ERROR_REPARSE_TAG_INVALID, "Application storage cannot contain a reparse point");
        }
        fs::path parent = current.parent_path();
        if (parent == current) break;
        current = std::move(parent);
    }
}

fs::path storage_root() {
    return storage_override_active() ? app_data_directory() : executable_directory();
}

bool managed_id(const std::wstring& value) {
    if (value.size() != 40 || value.compare(0, 4, L"job-") != 0) return false;
    for (std::size_t i = 4; i < value.size(); ++i) {
        bool separator = i == 12 || i == 17 || i == 22 || i == 27;
        if (separator ? value[i] != L'-' : !std::iswxdigit(value[i])) return false;
    }
    return true;
}

std::wstring new_id() {
    GUID value{};
    if (FAILED(CoCreateGuid(&value))) fail(ERROR_GEN_FAILURE, "Cannot create a task identifier");
    wchar_t text[40]{};
    if (!StringFromGUID2(value, text, 40)) fail(ERROR_GEN_FAILURE, "Cannot format a task identifier");
    std::wstring id = L"job-" + std::wstring(text + 1, 36);
    std::transform(id.begin(), id.end(), id.begin(), [](wchar_t c) { return static_cast<wchar_t>(std::towlower(c)); });
    return id;
}

json state(const std::wstring& id, std::int64_t created, std::int64_t finished, const char* status) {
    return json{{"schema", 1}, {"application", "OfflineSubtitles"}, {"id", utf8(id)},
        {"created_at", created}, {"finished_at", finished}, {"status", status}};
}

std::optional<json> load_state(const fs::path& directory, const std::wstring& id) {
    if (!plain_directory(directory) || !plain_file(directory / L".task.json")) return {};
    try {
        std::ifstream input(directory / L".task.json", std::ios::binary);
        json value = json::parse(input);
        const auto status = value.at("status").get<std::string>();
        const auto finished = value.at("finished_at").get<std::int64_t>();
        if (value.at("schema") != 1 || value.at("application") != "OfflineSubtitles" ||
            value.at("id") != utf8(id) || value.at("created_at").get<std::int64_t>() <= 0 ||
            finished < 0 || (status != "active" && finished == 0) ||
            (status != "active" && status != "success" && status != "failed" && status != "abandoned")) return {};
        return value;
    } catch (...) { return {}; }
}

void save_state(const fs::path& directory, const json& value) {
    require_plain_path(directory);
    fs::path temporary = directory / L".task.json.tmp";
    fs::path destination = directory / L".task.json";
    for (const auto& path : {temporary, destination}) {
        DWORD attributes = GetFileAttributesW(path.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
            (attributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY)))
            fail(ERROR_REPARSE_TAG_INVALID, "Invalid task marker path");
    }
    {
        std::ofstream output(temporary, std::ios::binary | std::ios::trunc);
        output.exceptions(std::ios::badbit | std::ios::failbit);
        output << value.dump() << '\n';
        output.close();
    }
    if (!MoveFileExW(temporary.c_str(), destination.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        fail(GetLastError(), "Cannot save a task marker");
}

std::uint64_t file_bytes(const fs::path& path) {
    if (!plain_file(path)) return 0;
    std::error_code error;
    auto size = fs::file_size(path, error);
    return error ? 0 : size;
}

template<std::size_t N>
std::uint64_t managed_bytes(const fs::path& directory, const std::array<const wchar_t*, N>& names) {
    if (!plain_directory(directory)) return 0;
    std::uint64_t total = file_bytes(directory / L".task.json");
    for (auto name : names) total += file_bytes(directory / name);
    return total;
}

// Only known, direct child files are removed. Unexpected directories, models,
// subtitles and links are never traversed or removed.
template<std::size_t N>
void purge(const fs::path& directory, const std::array<const wchar_t*, N>& names, bool remove_lock = false) {
    if (!plain_directory(directory)) return;
    bool complete = true;
    for (auto name : names) {
        fs::path path = directory / name;
        DWORD attributes = GetFileAttributesW(path.c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES) {
            const DWORD error = GetLastError();
            if (error != ERROR_FILE_NOT_FOUND && error != ERROR_PATH_NOT_FOUND) complete = false;
            continue;
        }
        if (!plain_file(path) || !DeleteFileW(path.c_str())) complete = false;
    }
    if (!complete) return;
    if (remove_lock) {
        fs::path lock = directory / L".active.lock";
        if (GetFileAttributesW(lock.c_str()) != INVALID_FILE_ATTRIBUTES &&
            (!plain_file(lock) || !DeleteFileW(lock.c_str()))) return;
    }
    fs::path marker = directory / L".task.json";
    if (plain_file(marker)) DeleteFileW(marker.c_str());
    std::error_code ignored;
    fs::remove(directory, ignored);  // Unknown user files keep the directory nonempty.
}

struct Entry {
    std::wstring id;
    fs::path logs;
    fs::path cache;
    json marker;
    Handle lock;
    bool active = false;
    std::uint64_t log_bytes = 0;
    std::uint64_t cache_bytes = 0;
};
}  // namespace

fs::path TaskStorage::logs_root() { return storage_root() / L"logs"; }
fs::path TaskStorage::cache_root() { return storage_root() / L"cache"; }

TaskStorage TaskStorage::create() {
    try { cleanup(); } catch (...) {}  // Old housekeeping must not prevent a new task.
    const auto logs = logs_root(), cache = cache_root();
    require_plain_path(logs);
    require_plain_path(cache);
    fs::create_directories(logs);
    fs::create_directories(cache);
    require_plain_path(logs);
    require_plain_path(cache);
    TaskStorage task;
    task.id_ = new_id();
    task.created_ = now_seconds();
    task.logs_ = logs / task.id_;
    task.work_ = cache / task.id_;
    bool created_logs = false, created_cache = false;
    try {
        created_logs = fs::create_directory(task.logs_);
        if (!created_logs) fail(ERROR_ALREADY_EXISTS, "Task log directory already exists");
        task.lock_ = CreateFileW((task.logs_ / L".active.lock").c_str(), GENERIC_READ | GENERIC_WRITE,
            0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_HIDDEN, nullptr);
        if (task.lock_ == INVALID_HANDLE_VALUE) fail(GetLastError(), "Cannot lock task storage");
        created_cache = fs::create_directory(task.work_);
        if (!created_cache) fail(ERROR_ALREADY_EXISTS, "Task cache directory already exists");
        const auto marker = state(task.id_, task.created_, 0, "active");
        save_state(task.logs_, marker);
        save_state(task.work_, marker);
        return task;
    } catch (...) {
        task.close_lock();
        if (created_cache) purge(task.work_, CacheFiles);
        if (created_logs) purge(task.logs_, LogFiles, true);
        throw;
    }
}

TaskStorage::TaskStorage(TaskStorage&& other) noexcept
    : id_(std::move(other.id_)), logs_(std::move(other.logs_)), work_(std::move(other.work_)),
      created_(other.created_), lock_(other.lock_) {
    other.lock_ = INVALID_HANDLE_VALUE;
}

TaskStorage& TaskStorage::operator=(TaskStorage&& other) noexcept {
    if (this != &other) {
        if (lock_ != INVALID_HANDLE_VALUE) {
            try { finish(false); } catch (...) { close_lock(); }
        }
        id_ = std::move(other.id_);
        logs_ = std::move(other.logs_);
        work_ = std::move(other.work_);
        created_ = other.created_;
        lock_ = other.lock_;
        other.lock_ = INVALID_HANDLE_VALUE;
    }
    return *this;
}

TaskStorage::~TaskStorage() {
    if (lock_ != INVALID_HANDLE_VALUE) {
        try { finish(false); } catch (...) { close_lock(); }
    }
}

void TaskStorage::close_lock() noexcept {
    if (lock_ != INVALID_HANDLE_VALUE) CloseHandle(lock_);
    lock_ = INVALID_HANDLE_VALUE;
}

void TaskStorage::append_log(const std::string& text) {
    if (lock_ == INVALID_HANDLE_VALUE) throw std::logic_error("The task is already finished");
    if (text.empty()) return;
    std::string bytes = text;
    if (bytes.size() > LogFileLimit) {
        const std::string notice = "[oversized log entry truncated]\r\n";
        std::size_t start = bytes.size() - static_cast<std::size_t>(LogFileLimit) + notice.size();
        while (start < bytes.size() && (static_cast<unsigned char>(bytes[start]) & 0xc0) == 0x80) ++start;
        bytes = notice + bytes.substr(start);
    }
    const auto current = logs_ / L"run.log", rotated = logs_ / L"run.log.1";
    require_plain_path(current);
    require_plain_path(rotated);
    if (file_bytes(current) + bytes.size() > LogFileLimit) {
        if (plain_file(rotated) && !DeleteFileW(rotated.c_str())) fail(GetLastError(), "Cannot rotate task log");
        if (!MoveFileExW(current.c_str(), rotated.c_str(), MOVEFILE_WRITE_THROUGH))
            fail(GetLastError(), "Cannot rotate task log");
    }
    std::ofstream output(current, std::ios::binary | std::ios::app);
    output.exceptions(std::ios::badbit | std::ios::failbit);
    output.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    output.close();
}

void TaskStorage::finish(bool success) {
    if (lock_ == INVALID_HANDLE_VALUE) return;
    const auto marker = state(id_, created_, now_seconds(), success ? "success" : "failed");
    save_state(logs_, marker);
    save_state(work_, marker);
    close_lock();
    if (success) purge(work_, CacheFiles);
    try { cleanup(); } catch (...) {}
}

void TaskStorage::cleanup() {
    const auto logs = logs_root(), cache = cache_root();
    require_plain_path(logs);
    require_plain_path(cache);
    if (!plain_directory(logs)) return;
    const auto cleanup_lock = logs / L".cleanup.lock";
    require_plain_path(cleanup_lock);
    Handle global(CreateFileW(cleanup_lock.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
        OPEN_ALWAYS, FILE_ATTRIBUTE_HIDDEN, nullptr));
    if (!global.valid()) return;  // Another instance or a read-only location keeps its files.
    std::set<std::wstring> ids;
    for (const auto& root : {logs, cache}) {
        if (!plain_directory(root)) continue;
        for (const auto& child : fs::directory_iterator(root)) {
            auto id = child.path().filename().wstring();
            if (managed_id(id) && plain_directory(child.path())) ids.insert(std::move(id));
        }
    }
    std::vector<Entry> entries;
    std::uint64_t log_total = 0, cache_total = 0;
    const auto now = now_seconds();
    for (const auto& id : ids) {
        Entry entry;
        entry.id = id; entry.logs = logs / id; entry.cache = cache / id;
        auto marker = load_state(entry.logs, id);
        if (!marker) marker = load_state(entry.cache, id);
        if (!marker) continue;
        entry.marker = *marker;
        const DWORD log_attributes = GetFileAttributesW(entry.logs.c_str());
        if (log_attributes == INVALID_FILE_ATTRIBUTES) {
            const DWORD error = GetLastError();
            if (error != ERROR_FILE_NOT_FOUND && error != ERROR_PATH_NOT_FOUND) continue;
        } else {
            if (!plain_directory(entry.logs)) continue;
            fs::path lock = entry.logs / L".active.lock";
            if (GetFileAttributesW(lock.c_str()) != INVALID_FILE_ATTRIBUTES && !plain_file(lock)) continue;
            entry.lock = Handle(CreateFileW(lock.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                OPEN_ALWAYS, FILE_ATTRIBUTE_HIDDEN, nullptr));
            if (!entry.lock.valid()) {
                if (GetLastError() != ERROR_SHARING_VIOLATION && GetLastError() != ERROR_LOCK_VIOLATION) continue;
                entry.active = true;
            }
        }
        if (!entry.active && entry.marker.at("status") == "active") {
            entry.marker["status"] = "abandoned";
            entry.marker["finished_at"] = now;
            if (load_state(entry.logs, id)) save_state(entry.logs, entry.marker);
            if (load_state(entry.cache, id)) save_state(entry.cache, entry.marker);
        }
        entry.log_bytes = managed_bytes(entry.logs, LogFiles);
        entry.cache_bytes = managed_bytes(entry.cache, CacheFiles);
        log_total += entry.log_bytes; cache_total += entry.cache_bytes;
        entries.push_back(std::move(entry));
    }
    std::sort(entries.begin(), entries.end(), [](const Entry& a, const Entry& b) {
        return a.marker.at("finished_at").get<std::int64_t>() < b.marker.at("finished_at").get<std::int64_t>();
    });
    for (auto& entry : entries) {
        if (entry.active) continue;
        const auto finished = entry.marker.at("finished_at").get<std::int64_t>();
        if (entry.marker.at("status") == "success" || now - finished >= 7 * Day || cache_total > CacheLimit) {
            if (load_state(entry.cache, entry.id)) purge(entry.cache, CacheFiles);
            const auto remaining = managed_bytes(entry.cache, CacheFiles);
            cache_total -= entry.cache_bytes - std::min(entry.cache_bytes, remaining);
        }
        if (now - finished >= 3 * Day || log_total > LogLimit) {
            // A cache marker keeps failed-task retention valid after logs expire.
            if (load_state(entry.cache, entry.id)) save_state(entry.cache, entry.marker);
            entry.lock.reset();
            if (load_state(entry.logs, entry.id)) purge(entry.logs, LogFiles, true);
            const auto remaining = managed_bytes(entry.logs, LogFiles);
            log_total -= entry.log_bytes - std::min(entry.log_bytes, remaining);
        }
    }
}
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>
#include <filesystem>
#include <new>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

namespace {

struct PermissionHandle {
    HANDLE value = INVALID_HANDLE_VALUE;
    PermissionHandle() = default;
    explicit PermissionHandle(HANDLE handle) noexcept : value(handle) {}
    PermissionHandle(const PermissionHandle&) = delete;
    PermissionHandle& operator=(const PermissionHandle&) = delete;
    PermissionHandle(PermissionHandle&& other) noexcept
        : value(std::exchange(other.value, INVALID_HANDLE_VALUE)) {}
    ~PermissionHandle() {
        if (value != INVALID_HANDLE_VALUE && value != nullptr)
            CloseHandle(value);
    }
};

struct PermissionLocalMemory {
    void* value = nullptr;
    explicit PermissionLocalMemory(void* memory = nullptr) noexcept : value(memory) {}
    PermissionLocalMemory(const PermissionLocalMemory&) = delete;
    PermissionLocalMemory& operator=(const PermissionLocalMemory&) = delete;
    ~PermissionLocalMemory() {
        if (value != nullptr)
            LocalFree(value);
    }
};

[[noreturn]] void permission_failure(DWORD error) {
    throw std::system_error(
        static_cast<int>(error ? error : ERROR_GEN_FAILURE),
        std::system_category());
}

PermissionHandle open_permission_directory(
    const std::filesystem::path& path, DWORD access,
    DWORD sharing = FILE_SHARE_READ | FILE_SHARE_WRITE) {
    PermissionHandle handle(CreateFileW(
        path.c_str(), access, sharing, nullptr,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr));
    if (handle.value == INVALID_HANDLE_VALUE)
        permission_failure(GetLastError());
    FILE_ATTRIBUTE_TAG_INFO attributes{};
    if (!GetFileInformationByHandleEx(
            handle.value, FileAttributeTagInfo, &attributes, sizeof(attributes)))
        permission_failure(GetLastError());
    if ((attributes.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0)
        permission_failure(ERROR_CANT_ACCESS_FILE);
    if ((attributes.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) == 0)
        permission_failure(ERROR_DIRECTORY);
    return handle;
}

DWORD grant_data_directory_modify(HANDLE directory, const fs::path& path, PSID sid) {
    PACL existing = nullptr;
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    DWORD result = GetSecurityInfo(
        directory, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
        nullptr, nullptr, &existing, nullptr, &descriptor);
    PermissionLocalMemory owned_descriptor(descriptor);
    if (result != ERROR_SUCCESS)
        return result;
    // A NULL DACL already permits access. Replacing it with a single-user
    // DACL would remove existing access for everyone else.
    if (existing == nullptr)
        return ERROR_SUCCESS;
    EXPLICIT_ACCESSW access{};
    access.grfAccessPermissions =
        FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE;
    access.grfAccessMode = GRANT_ACCESS;
    access.grfInheritance = SUB_CONTAINERS_AND_OBJECTS_INHERIT;
    access.Trustee.TrusteeForm = TRUSTEE_IS_SID;
    access.Trustee.TrusteeType = TRUSTEE_IS_USER;
    access.Trustee.ptstrName = static_cast<LPWSTR>(sid);
    PACL updated = nullptr;
    result = SetEntriesInAclW(1, &access, existing, &updated);
    PermissionLocalMemory owned_updated(updated);
    if (result != ERROR_SUCCESS)
        return result;
    SECURITY_DESCRIPTOR target{};
    if (!InitializeSecurityDescriptor(&target, SECURITY_DESCRIPTOR_REVISION) ||
        !SetSecurityDescriptorDacl(&target, TRUE, updated, FALSE))
        return GetLastError();
    // SetFileSecurityW explicitly leaves existing children unchanged. Unlike
    // SetSecurityInfo, it does not convert their inherited ACEs to explicit ACEs
    // while this directory is exclusive. New children inherit the Modify ACE.
    // Both this target and its ancestors remain locked against path replacement.
    // https://learn.microsoft.com/windows/win32/api/securitybaseapi/nf-securitybaseapi-setfilesecurityw
    if (!SetFileSecurityW(path.c_str(), DACL_SECURITY_INFORMATION, &target))
        return GetLastError();
    return ERROR_SUCCESS;
}

}  // namespace

std::wstring current_user_sid() {
    PermissionHandle token;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token.value))
        permission_failure(GetLastError());
    DWORD bytes = 0;
    const BOOL queried = GetTokenInformation(
        token.value, TokenUser, nullptr, 0, &bytes);
    const DWORD size_error = queried ? ERROR_INVALID_DATA : GetLastError();
    if (size_error != ERROR_INSUFFICIENT_BUFFER || bytes < sizeof(TOKEN_USER))
        permission_failure(size_error);
    std::vector<BYTE> data(bytes);
    if (!GetTokenInformation(
            token.value, TokenUser, data.data(), bytes, &bytes))
        permission_failure(GetLastError());
    const auto* user = reinterpret_cast<const TOKEN_USER*>(data.data());
    LPWSTR text = nullptr;
    const BOOL converted = ConvertSidToStringSidW(user->User.Sid, &text);
    const DWORD convert_error = converted ? ERROR_SUCCESS : GetLastError();
    PermissionLocalMemory owned_text(text);
    if (!converted)
        permission_failure(convert_error);
    return std::wstring(text);
}

DWORD prepare_data_directories_for_user(const std::wstring& sid_text) noexcept {
    try {
        PSID sid = nullptr;
        const BOOL converted = ConvertStringSidToSidW(sid_text.c_str(), &sid);
        const DWORD convert_error = converted ? ERROR_SUCCESS : GetLastError();
        PermissionLocalMemory owned_sid(sid);
        if (!converted)
            return convert_error;
        if (!IsValidSid(sid))
            return ERROR_INVALID_SID;
        DWORD name_size = 0;
        DWORD domain_size = 0;
        SID_NAME_USE kind = SidTypeUnknown;
        if (!LookupAccountSidW(
                nullptr, sid, nullptr, &name_size, nullptr, &domain_size, &kind)) {
            const DWORD error = GetLastError();
            if (error != ERROR_INSUFFICIENT_BUFFER)
                return error;
        }
        std::vector<wchar_t> name(name_size ? name_size : 1);
        std::vector<wchar_t> domain(domain_size ? domain_size : 1);
        if (!LookupAccountSidW(
                nullptr, sid, name.data(), &name_size,
                domain.data(), &domain_size, &kind))
            return GetLastError();
        if (kind != SidTypeUser)
            return ERROR_INVALID_SID;

        // Resolve from the running executable only. An app-data environment
        // override never becomes a privileged ACL target.
        const std::filesystem::path root = executable_directory();
        if (root.empty() || !root.is_absolute())
            return ERROR_BAD_PATHNAME;
        std::vector<std::filesystem::path> ancestors;
        for (auto path = root; !path.empty();) {
            ancestors.push_back(path);
            const auto parent = path.parent_path();
            if (parent == path)
                break;
            path = parent;
        }
        std::vector<PermissionHandle> locks;
        locks.reserve(ancestors.size());
        for (auto path = ancestors.rbegin(); path != ancestors.rend(); ++path)
            locks.push_back(open_permission_directory(*path, FILE_READ_ATTRIBUTES));

        const auto logs = root / L"logs";
        const auto cache = root / L"cache";
        for (const auto& path : {logs, cache}) {
            if (!CreateDirectoryW(path.c_str(), nullptr)) {
                const DWORD error = GetLastError();
                if (error != ERROR_ALREADY_EXISTS)
                    return error;
            }
        }
        // Ancestors deny DELETE sharing and both targets are exclusive, keeping
        // the paths stable for SetFileSecurityW. Open both before either update:
        // a sharing conflict leaves both target DACLs unchanged.
        auto logs_handle = open_permission_directory(logs, MAXIMUM_ALLOWED, 0);
        auto cache_handle = open_permission_directory(cache, MAXIMUM_ALLOWED, 0);
        DWORD result = grant_data_directory_modify(logs_handle.value, logs, sid);
        if (result != ERROR_SUCCESS)
            return result;
        return grant_data_directory_modify(cache_handle.value, cache, sid);
    } catch (const std::bad_alloc&) {
        return ERROR_NOT_ENOUGH_MEMORY;
    } catch (const std::system_error& error) {
        if (error.code().category() == std::system_category() &&
            error.code().value() > 0)
            return static_cast<DWORD>(error.code().value());
        if (error.code() == std::errc::permission_denied)
            return ERROR_ACCESS_DENIED;
        return ERROR_GEN_FAILURE;
    } catch (...) {
        return ERROR_GEN_FAILURE;
    }
}

bool is_storage_permission_error(const std::error_code& error) noexcept {
    // Windows can map sharing violations to generic permission_denied. Those
    // require closing the conflicting handle, not a request for elevation.
    if (error.category() == std::system_category()) {
        return error.value() == ERROR_ACCESS_DENIED || error.value() == ERROR_PRIVILEGE_NOT_HELD;
    }
    return error == std::errc::permission_denied;
}

bool storage_override_active() noexcept {
    return GetEnvironmentVariableW(L"SUBTITLE_APP_DATA", nullptr, 0) > 1;
}
