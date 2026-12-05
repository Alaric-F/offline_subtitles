#pragma once

#include "settings.h"

#include <cstdint>
#include <system_error>

// Production storage is beside the actual executable: logs/<job-id> and
// cache/<job-id>. SUBTITLE_APP_DATA supplies an absolute test-only override.
// No fallback changes the production location when access is denied.
//
// Finished logs expire after 3 days or oldest-first above 50 MiB. Failed,
// cancelled and abandoned task audio expires after 7 days or above 1 GiB.
// Active tasks are always excluded from deletion, even above a size budget.
// Cleanup recognizes versioned task markers and removes only application-owned
// filenames. Unknown files, user output/model paths and reparse points survive.
class TaskStorage {
public:
    static TaskStorage create();
    static fs::path logs_root();
    static fs::path cache_root();
    static void cleanup();

    TaskStorage(const TaskStorage&) = delete;
    TaskStorage& operator=(const TaskStorage&) = delete;
    TaskStorage(TaskStorage&& other) noexcept;
    TaskStorage& operator=(TaskStorage&& other) noexcept;
    ~TaskStorage();

    const fs::path& log_dir() const noexcept { return logs_; }
    const fs::path& work_dir() const noexcept { return work_; }
    const std::wstring& job_id() const noexcept { return id_; }
    fs::path config_path() const { return logs_ / L"job.json"; }

    // Append on the owning UI thread, including any desired newline. run.log
    // stays at most 5 MiB, with exactly one run.log.1 rotation. Oversized entries
    // retain their UTF-8-aligned tail with a truncation notice.
    void append_log(const std::string& text);

    // Call only after the backend and its process tree have exited. On success,
    // the caller must first export any requested WAV to the user's output.
    // finish(true) clears managed cache files. An unfinished object's destructor
    // records failure, so it must never be destroyed while a backend is active.
    void finish(bool success);

private:
    TaskStorage() = default;
    void close_lock() noexcept;
    std::wstring id_;
    fs::path logs_;
    fs::path work_;
    std::int64_t created_ = 0;
    HANDLE lock_ = INVALID_HANDLE_VALUE;
};

bool storage_override_active() noexcept;
std::wstring current_user_sid();
// The elevated entry point ignores overrides. It creates/grants Modify only to
// actual-executable-directory/logs and /cache for a validated user SID. It uses
// directory handles to reject reparse points and never changes the executable,
// its parent directory ACL, models, settings or user output locations.
DWORD prepare_data_directories_for_user(const std::wstring& sid) noexcept;
bool is_storage_permission_error(const std::error_code& error) noexcept;
