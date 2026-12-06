#include "process_controller.h"
#include "settings.h"
#include "backend_protocol.h"
#include "progress_estimate.h"
#include "task_storage.h"
#include "file_hash.h"

#include <commctrl.h>
#include <commdlg.h>
#include <shellapi.h>
#include <shobjidl.h>
#include <nlohmann/json.hpp>
#include <algorithm>
#include <fstream>
#include <memory>
#include <sstream>
#include <vector>
#include <cwctype>
#include <cctype>
#include <utility>
#include <optional>

using nlohmann::json;

namespace {
constexpr UINT_PTR TIMER_STATUS = 1, TIMER_SMOKE = 2, TIMER_LAYOUT_SMOKE = 3;
constexpr UINT WM_CHECK_COMPONENT = WM_APP + 13;
enum ControlId {
    OPEN_MEDIA = 100, BACKEND_EDIT, OPEN_BACKEND, MODEL_EDIT, OPEN_MODEL, TRACK,
    REPROBE, LANGUAGE, DEVICE, OUTPUT_EDIT = 110, OPEN_FOLDER, KEEP_WAV,
    GENERATE, CANCEL, REVEAL, ADVANCED, OUTPUT_FILENAME, OPEN_LOGS
};

std::wstring text(HWND control) {
    int length = GetWindowTextLengthW(control);
    std::wstring value(static_cast<size_t>(length) + 1, L'\0');
    GetWindowTextW(control, value.data(), length + 1);
    value.resize(length);
    return value;
}

std::wstring trim(std::wstring value) {
    auto blank = [](wchar_t ch) { return std::iswspace(ch) != 0; };
    value.erase(value.begin(), std::find_if_not(value.begin(), value.end(), blank));
    value.erase(std::find_if_not(value.rbegin(), value.rend(), blank).base(), value.end());
    return value;
}

std::wstring time_label() {
    SYSTEMTIME value{};
    GetLocalTime(&value);
    wchar_t result[16];
    swprintf_s(result, L"%02u:%02u:%02u", value.wHour, value.wMinute, value.wSecond);
    return result;
}

std::wstring choose_file(HWND owner, const wchar_t* title, const wchar_t* filter) {
    std::wstring buffer(32768, L'\0');
    OPENFILENAMEW dialog{};
    dialog.lStructSize = sizeof(dialog);
    dialog.hwndOwner = owner;
    dialog.lpstrFilter = filter;
    dialog.lpstrFile = buffer.data();
    dialog.nMaxFile = static_cast<DWORD>(buffer.size());
    dialog.lpstrTitle = title;
    dialog.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER;
    if (!GetOpenFileNameW(&dialog)) return {};
    buffer.resize(wcslen(buffer.c_str()));
    return buffer;
}

std::wstring choose_folder(HWND owner) {
    IFileOpenDialog* dialog = nullptr;
    if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
        IID_PPV_ARGS(&dialog)))) return {};
    DWORD options = 0;
    dialog->GetOptions(&options);
    dialog->SetOptions(options | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST);
    dialog->SetTitle(L"选择字幕输出目录");
    std::wstring result;
    if (SUCCEEDED(dialog->Show(owner))) {
        IShellItem* item = nullptr;
        if (SUCCEEDED(dialog->GetResult(&item))) {
            PWSTR path = nullptr;
            if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path))) {
                result = path;
                CoTaskMemFree(path);
            }
            item->Release();
        }
    }
    dialog->Release();
    return result;
}

bool capture_window(HWND window, const fs::path& path) {
    RECT bounds{};
    GetWindowRect(window, &bounds);
    int width = bounds.right - bounds.left, height = bounds.bottom - bounds.top;
    HDC source = GetWindowDC(window);
    HDC target = CreateCompatibleDC(source);
    HBITMAP bitmap = CreateCompatibleBitmap(source, width, height);
    if (!source || !target || !bitmap) {
        if (bitmap) DeleteObject(bitmap);
        if (target) DeleteDC(target);
        if (source) ReleaseDC(window, source);
        return false;
    }
    HGDIOBJ previous = SelectObject(target, bitmap);
    BOOL painted = PrintWindow(window, target, 2 /* PW_RENDERFULLCONTENT */);
    if (!painted) painted = BitBlt(target, 0, 0, width, height, source, 0, 0, SRCCOPY | CAPTUREBLT);
    SelectObject(target, previous);
    BITMAPINFO info{};
    info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    info.bmiHeader.biWidth = width;
    info.bmiHeader.biHeight = -height;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    info.bmiHeader.biCompression = BI_RGB;
    std::vector<unsigned char> pixels(static_cast<size_t>(width) * height * 4);
    bool ok = painted && GetDIBits(target, bitmap, 0, height, pixels.data(), &info, DIB_RGB_COLORS);
    if (ok) {
        BITMAPFILEHEADER header{};
        header.bfType = 0x4d42;
        header.bfOffBits = sizeof(header) + sizeof(info.bmiHeader);
        header.bfSize = header.bfOffBits + static_cast<DWORD>(pixels.size());
        std::ofstream stream(path, std::ios::binary | std::ios::trunc);
        stream.write(reinterpret_cast<const char*>(&header), sizeof(header));
        stream.write(reinterpret_cast<const char*>(&info.bmiHeader), sizeof(info.bmiHeader));
        stream.write(reinterpret_cast<const char*>(pixels.data()), static_cast<std::streamsize>(pixels.size()));
        ok = stream.good();
    }
    DeleteObject(bitmap);
    DeleteDC(target);
    ReleaseDC(window, source);
    return ok;
}

struct AudioTrack {
    int index;
    std::string language;
};

class Application {
public:
    HWND window = nullptr;
    fs::path smoke_path, layout_report;
    int result = 0;

    ~Application() {
        // Keep the task's exclusive storage lock until every worker process has exited,
        // including exceptional message-loop shutdowns that do not send WM_DESTROY.
        process.terminate();
        process.finish();
        finish_storage(false);
        if (permission_helper) CloseHandle(permission_helper);
    }

    bool keyboard(const MSG& message) {
        if (message.message != WM_KEYDOWN) return false;
        try {
            if (message.wParam == VK_ESCAPE) {
                if (process.active()) { cancel_job(); return true; }
                return false;
            }
            if (message.wParam != VK_RETURN) return false;
            HWND focus = GetFocus();
            if (focus == log_view || focus == media) return true;
            for (HWND combo : {tracks, language, device})
                if (SendMessageW(combo, CB_GETDROPPEDSTATE, 0, 0)) return false;
            wchar_t class_name[32]{};
            GetClassNameW(focus, class_name, 32);
            if (_wcsicmp(class_name, L"Button") == 0) {
                LONG_PTR type = GetWindowLongPtrW(focus, GWL_STYLE) & BS_TYPEMASK;
                if (type == BS_PUSHBUTTON || type == BS_DEFPUSHBUTTON) {
                    if (IsWindowEnabled(focus)) SendMessageW(focus, BM_CLICK, 0, 0);
                    return true;
                }
                return false;
            }
            if (!process.active() && focus == backend && !capabilities_checked) check_component();
            else if (!process.active() && IsWindowEnabled(generate)) start_job();
            return true;
        } catch (const std::exception& error) {
            log(L"操作未完成：" + wide(error.what()));
            set_phase(L"操作未完成，详情见日志");
            return true;
        }
    }

    static LRESULT CALLBACK procedure(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
        Application* app = reinterpret_cast<Application*>(GetWindowLongPtrW(window, GWLP_USERDATA));
        if (message == WM_NCCREATE) {
            app = static_cast<Application*>(reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
            app->window = window;
            SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(app));
        }
        if (!app) return DefWindowProcW(window, message, wparam, lparam);
        try { return app->handle(message, wparam, lparam); }
        catch (const std::exception& ex) {
            if (message == WM_CREATE) return -1;
            app->log(L"界面错误：" + wide(ex.what()));
            app->set_phase(L"操作未完成，详情见日志");
            return 0;
        }
    }

private:
    HWND form_panel = nullptr;
    int form_scroll = 0, form_content = 0;
    bool layout_testing = false;
    RECT layout_work_area{};
    HWND title{}, subtitle{}, media{}, media_button{}, backend{}, backend_button{},
        model{}, model_button{}, tracks{}, reprobe{}, language{}, device{}, filename{},
        output{}, output_button{}, keep_wav{}, note{}, generate{}, cancel{}, reveal{},
        status{}, timing{}, logs_button{}, progress{}, log_view{}, advanced{}, advanced_note{};
    std::vector<HWND> labels;
    HFONT font = nullptr, title_font = nullptr;
    int dpi = 96;
    bool initialized = false, probe_ok = false, probe_seen = false, done = false,
        cancelling = false, forced = false, close_after_cancel = false, diagnostic_logged = false;
    bool advanced_open = false, capabilities_checked = false, capabilities_seen = false,
        pending_probe = false, pending_component = false;
    WorkerCapabilities capabilities;
    std::wstring capabilities_backend;
    enum class Kind { none, capabilities, probe, worker } kind = Kind::none;
    std::uint64_t generation = 0;
    ULONGLONG last_event = 0, cancel_deadline = 0, capability_deadline = 0;
    std::wstring phase = L"选择视频或音频文件", error_message;
    fs::path video, result_directory;
    std::vector<AudioTrack> audio_tracks;
    ProcessController process;
    ProgressEstimate estimate;
    std::optional<TaskStorage> storage;
    bool log_write_failed = false;
    struct PreparedJob {
        json config;
        fs::path target, model;
        std::wstring component;
    };
    std::optional<PreparedJob> pending_job;
    HANDLE permission_helper = nullptr;

    static LRESULT CALLBACK form_procedure(HWND panel, UINT message, WPARAM wparam, LPARAM lparam,
        UINT_PTR, DWORD_PTR reference) {
        auto app = reinterpret_cast<Application*>(reference);
        if (message == WM_COMMAND || message == WM_DROPFILES)
            return SendMessageW(app->window, message, wparam, lparam);
        if (message >= WM_CTLCOLORMSGBOX && message <= WM_CTLCOLORSTATIC)
            return SendMessageW(app->window, message, wparam, lparam);
        if (message == WM_VSCROLL) { app->scroll_form(LOWORD(wparam)); return 0; }
        if (message == WM_MOUSEWHEEL) {
            app->scroll_form(GET_WHEEL_DELTA_WPARAM(wparam) > 0 ? SB_LINEUP : SB_LINEDOWN, 3);
            return 0;
        }
        return DefSubclassProc(panel, message, wparam, lparam);
    }

    static LRESULT CALLBACK focus_procedure(HWND child, UINT message, WPARAM wparam, LPARAM lparam,
        UINT_PTR, DWORD_PTR reference) {
        if (message == WM_SETFOCUS) reinterpret_cast<Application*>(reference)->reveal_form_control(child);
        return DefSubclassProc(child, message, wparam, lparam);
    }

    RECT work_area() const {
        if (layout_testing) return layout_work_area;
        MONITORINFO monitor{};
        monitor.cbSize = sizeof(monitor);
        if (GetMonitorInfoW(MonitorFromWindow(window, MONITOR_DEFAULTTONEAREST), &monitor)) return monitor.rcWork;
        RECT fallback{};
        SystemParametersInfoW(SPI_GETWORKAREA, 0, &fallback, 0);
        return fallback;
    }

    int scale(int value) const { return MulDiv(value, dpi, 96); }

    HWND control(const wchar_t* type, const wchar_t* value, DWORD style, int id = 0, DWORD extended = 0) {
        HWND handle = CreateWindowExW(extended, type, value, WS_CHILD | WS_VISIBLE | style,
            0, 0, 1, 1, window, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)),
            GetModuleHandleW(nullptr), nullptr);
        if (!handle) throw std::runtime_error("Cannot create Windows control");
        return handle;
    }

    void create() {
        dpi = static_cast<int>(GetDpiForWindow(window));
        form_panel = CreateWindowExW(WS_EX_CONTROLPARENT, L"STATIC", L"", WS_CHILD | WS_VISIBLE | WS_VSCROLL | WS_CLIPCHILDREN,
            0, 0, 1, 1, window, nullptr, GetModuleHandleW(nullptr), nullptr);
        if (!form_panel || !SetWindowSubclass(form_panel, form_procedure, 1, reinterpret_cast<DWORD_PTR>(this)))
            throw std::runtime_error("Cannot create scrollable input area");
        title = control(L"STATIC", L"离线字幕工坊", SS_LEFT);
        subtitle = control(L"STATIC", L"本地转录 · 中文 / 英文 · 原文 SRT", SS_LEFT);
        media = control(L"EDIT", L"将视频或音频拖入窗口，或选择本地文件", ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL,
            0, WS_EX_CLIENTEDGE);
        media_button = control(L"BUTTON", L"选择文件…", BS_PUSHBUTTON | WS_TABSTOP, OPEN_MEDIA);
        for (const auto* label : {L"语音组件", L"语音模型", L"音轨", L"原音语言", L"输出位置", L"字幕文件名"})
            labels.push_back(control(L"STATIC", label, SS_LEFT | SS_CENTERIMAGE));
        backend = control(L"EDIT", L"", ES_AUTOHSCROLL | WS_TABSTOP, BACKEND_EDIT, WS_EX_CLIENTEDGE);
        backend_button = control(L"BUTTON", L"选择组件…", BS_PUSHBUTTON | WS_TABSTOP, OPEN_BACKEND);
        advanced = control(L"BUTTON", L"高级设置", BS_PUSHBUTTON | WS_TABSTOP, ADVANCED);
        advanced_note = control(L"STATIC", L"组件、模型和字幕分别保留。模型直接读取原文件，设置保存在本机用户目录。", SS_LEFT);
        model = control(L"EDIT", L"", ES_AUTOHSCROLL | WS_TABSTOP, MODEL_EDIT, WS_EX_CLIENTEDGE);
        SendMessageW(model, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"选择已下载的官方 Whisper .pt 文件"));
        model_button = control(L"BUTTON", L"选择模型…", BS_PUSHBUTTON | WS_TABSTOP, OPEN_MODEL);
        tracks = control(WC_COMBOBOXW, L"", CBS_DROPDOWNLIST | WS_TABSTOP | WS_VSCROLL, TRACK);
        reprobe = control(L"BUTTON", L"读取音轨", BS_PUSHBUTTON | WS_TABSTOP, REPROBE);
        language = control(WC_COMBOBOXW, L"", CBS_DROPDOWNLIST | WS_TABSTOP, LANGUAGE);
        device = control(WC_COMBOBOXW, L"", CBS_DROPDOWNLIST | WS_TABSTOP, DEVICE);
        SendMessageW(language, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"英语 · 生成英文 SRT"));
        SendMessageW(language, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"中文 · 生成中文 SRT"));
        SendMessageW(device, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"自动 · CUDA 优先"));
        SendMessageW(device, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"CPU"));
        SendMessageW(device, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(L"NVIDIA CUDA"));
        output = control(L"EDIT", L"", ES_AUTOHSCROLL | WS_TABSTOP, OUTPUT_EDIT, WS_EX_CLIENTEDGE);
        SendMessageW(output, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"默认保存到视频所在目录"));
        output_button = control(L"BUTTON", L"选择目录…", BS_PUSHBUTTON | WS_TABSTOP, OPEN_FOLDER);
        filename = control(L"EDIT", L"", ES_AUTOHSCROLL | WS_TABSTOP, OUTPUT_FILENAME, WS_EX_CLIENTEDGE);
        SendMessageW(filename, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"选择文件后自动填入，可自行修改"));
        keep_wav = control(L"BUTTON", L"成功后保留 WAV（16 kHz / 单声道）", BS_AUTOCHECKBOX | WS_TABSTOP, KEEP_WAV);
        note = control(L"STATIC", L"直接读取本地模型，全程离线。覆盖同名字幕前会询问，日志与临时音频单独保存。", SS_LEFT);
        for (HWND item : {title, subtitle, media, media_button, backend, backend_button, advanced, advanced_note,
            model, model_button, tracks, reprobe, language, device, filename, output, output_button, keep_wav, note})
            SetParent(item, form_panel);
        for (HWND label : labels) SetParent(label, form_panel);
        for (HWND child = GetWindow(form_panel, GW_CHILD); child; child = GetWindow(child, GW_HWNDNEXT))
            SetWindowSubclass(child, focus_procedure, 1, reinterpret_cast<DWORD_PTR>(this));
        generate = control(L"BUTTON", L"生成字幕", BS_DEFPUSHBUTTON | WS_TABSTOP, GENERATE);
        cancel = control(L"BUTTON", L"取消任务", BS_PUSHBUTTON | WS_TABSTOP, CANCEL);
        reveal = control(L"BUTTON", L"打开输出目录", BS_PUSHBUTTON | WS_TABSTOP, REVEAL);
        status = control(L"STATIC", phase.c_str(), SS_LEFT | SS_CENTERIMAGE);
        timing = control(L"STATIC", L"已用 — · 预计剩余 —", SS_LEFT | SS_CENTERIMAGE);
        logs_button = control(L"BUTTON", L"打开日志", BS_PUSHBUTTON | WS_TABSTOP, OPEN_LOGS);
        progress = control(PROGRESS_CLASSW, L"", PBS_SMOOTH);
        SendMessageW(progress, PBM_SETRANGE32, 0, 100);
        log_view = control(L"EDIT", L"", ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL | WS_VSCROLL | WS_TABSTOP,
            0, WS_EX_CLIENTEDGE);
        SendMessageW(log_view, EM_SETLIMITTEXT, 1024 * 1024, 0);
        set_fonts();
        std::wstring warning;
        Settings settings = Settings::load(warning);
        SetWindowTextW(backend, settings.backend.c_str());
        SetWindowTextW(model, settings.model.c_str());
        SetWindowTextW(output, settings.output.c_str());
        SendMessageW(language, CB_SETCURSEL, settings.language == "zh" ? 1 : 0, 0);
        SendMessageW(device, CB_SETCURSEL, settings.device == "cpu" ? 1 : settings.device == "cuda" ? 2 : 0, 0);
        SendMessageW(keep_wav, BM_SETCHECK, settings.keep_wav ? BST_CHECKED : BST_UNCHECKED, 0);
        DragAcceptFiles(window, TRUE);
        DragAcceptFiles(form_panel, TRUE);
        initialized = true;
        refresh_controls();
        layout();
        if (!warning.empty()) log(warning);
        SetTimer(window, TIMER_STATUS, 500, nullptr);
        if (!smoke_path.empty()) SetTimer(window, TIMER_SMOKE, 700, nullptr);
        else if (!layout_report.empty()) SetTimer(window, TIMER_LAYOUT_SMOKE, 100, nullptr);
        else PostMessageW(window, WM_CHECK_COMPONENT, 0, 0);
    }

    void set_fonts() {
        HFONT old = font, old_title = title_font;
        font = CreateFontW(-scale(15), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
            OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
        title_font = CreateFontW(-scale(27), 0, 0, 0, FW_SEMIBOLD, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
            OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
        EnumChildWindows(window, [](HWND child, LPARAM reference) -> BOOL {
            auto app = reinterpret_cast<Application*>(reference);
            SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(child == app->title ? app->title_font : app->font), TRUE);
            return TRUE;
        }, reinterpret_cast<LPARAM>(this));
        if (old) DeleteObject(old);
        if (old_title) DeleteObject(old_title);
    }

    void layout() {
        if (!title) return;
        RECT bounds{};
        GetClientRect(window, &bounds);
        int width = bounds.right, height = bounds.bottom;
        int margin = scale(16), gap = scale(8), available = std::max(1, width - 2 * margin);
        int button = std::min(scale(118), std::max(scale(85), (available - scale(120) - 2 * gap) / 2));
        int footer = scale(166);
        int preferred_form = std::min(scale(160), height * 45 / 100);
        int log_height = std::clamp(height - footer - preferred_form, scale(32), scale(120));
        if (height - footer - log_height < scale(40)) log_height = 0;
        int form_height = std::max(1, height - footer - log_height);
        MoveWindow(form_panel, 0, 0, width, form_height, TRUE);
        layout_form();
        auto move = [&](HWND item, int left, int top, int w, int h) { MoveWindow(item, left, top, std::max(1, w), h, TRUE); };
        int y = form_height + scale(12);
        move(generate, margin, y, available - 2 * button - 2 * gap, scale(40));
        move(cancel, width - margin - 2 * button - gap, y, button, scale(40));
        move(reveal, width - margin - button, y, button, scale(40)); y += scale(48);
        move(status, margin, y, available - button - gap, scale(26));
        move(logs_button, width - margin - button, y, button, scale(26)); y += scale(32);
        move(timing, margin, y, available, scale(26)); y += scale(32);
        move(progress, margin, y, available, scale(18)); y += scale(26);
        ShowWindow(log_view, log_height ? SW_SHOW : SW_HIDE);
        if (log_height) move(log_view, margin, y, available, log_height);
    }

    void layout_form() {
        RECT bounds{};
        GetClientRect(form_panel, &bounds);
        int width = bounds.right;
        int margin = scale(22), gap = scale(10), button = scale(118), label = scale(104), row = scale(32);
        int available = width - 2 * margin, x = margin + label + gap, field = available - label - gap;
        auto move = [&](HWND item, int left, int top, int w, int h) {
            MoveWindow(item, left, top - form_scroll, std::max(1, w), h, TRUE);
        };
        int y = margin;
        move(title, margin, y, available, scale(36)); y += scale(40);
        move(subtitle, margin, y, available - button - gap, scale(24));
        move(advanced, width - margin - button, y - scale(4), button, row); y += scale(34);
        move(media, margin, y, available - button - gap, scale(54));
        move(media_button, width - margin - button, y + scale(10), button, row); y += scale(66);
        auto field_row = [&](size_t index, HWND field_handle, HWND button_handle) {
            move(labels[index], margin, y, label, row);
            move(field_handle, x, y, field - button - gap, row);
            move(button_handle, width - margin - button, y, button, row);
            y += row + gap;
        };
        for (HWND item : {labels[0], backend, backend_button, advanced_note}) ShowWindow(item, advanced_open ? SW_SHOW : SW_HIDE);
        if (advanced_open) {
            field_row(0, backend, backend_button);
            move(advanced_note, x, y, field, scale(35)); y += scale(40);
        }
        field_row(1, model, model_button);
        field_row(2, tracks, reprobe);
        // Combo boxes need a taller native drop-down rectangle than edit controls.
        SetWindowPos(tracks, nullptr, 0, 0, field - button - gap, scale(250), SWP_NOMOVE | SWP_NOZORDER);
        move(labels[3], margin, y, label, row);
        int first = (field - gap) * 3 / 5;
        move(language, x, y, first, scale(150));
        move(device, x + first + gap, y, field - first - gap, scale(180)); y += row + gap;
        field_row(4, output, output_button);
        move(labels[5], margin, y, label, row);
        move(filename, x, y, field, row); y += row + gap;
        move(keep_wav, x, y, field, scale(28)); y += scale(34);
        move(note, margin, y, available, scale(38)); y += scale(43);
        form_content = y + margin;
        int clamped = std::clamp(form_scroll, 0, std::max(0, form_content - static_cast<int>(bounds.bottom)));
        SCROLLINFO info{};
        info.cbSize = sizeof(info);
        info.fMask = SIF_RANGE | SIF_PAGE | SIF_POS | SIF_DISABLENOSCROLL;
        info.nMin = 0;
        info.nMax = std::max(0, form_content - 1);
        info.nPage = static_cast<UINT>(std::max(1L, bounds.bottom));
        info.nPos = clamped;
        SetScrollInfo(form_panel, SB_VERT, &info, TRUE);
        if (clamped != form_scroll) { form_scroll = clamped; layout_form(); }
    }

    void scroll_form(int action, int lines = 1) {
        RECT bounds{};
        GetClientRect(form_panel, &bounds);
        SCROLLINFO info{};
        info.cbSize = sizeof(info);
        info.fMask = SIF_TRACKPOS;
        GetScrollInfo(form_panel, SB_VERT, &info);
        int position = form_scroll;
        switch (action) {
        case SB_LINEUP: position -= scale(32) * lines; break;
        case SB_LINEDOWN: position += scale(32) * lines; break;
        case SB_PAGEUP: position -= bounds.bottom; break;
        case SB_PAGEDOWN: position += bounds.bottom; break;
        case SB_TOP: position = 0; break;
        case SB_BOTTOM: position = form_content; break;
        case SB_THUMBTRACK: case SB_THUMBPOSITION: position = info.nTrackPos; break;
        default: return;
        }
        form_scroll = std::clamp(position, 0, std::max(0, form_content - static_cast<int>(bounds.bottom)));
        layout_form();
    }

    void reveal_form_control(HWND child) {
        RECT rect{}, viewport{};
        GetWindowRect(child, &rect);
        MapWindowPoints(HWND_DESKTOP, form_panel, reinterpret_cast<POINT*>(&rect), 2);
        GetClientRect(form_panel, &viewport);
        int offset = rect.top < 0 ? rect.top - scale(8) :
            rect.bottom > viewport.bottom ? rect.bottom - viewport.bottom + scale(8) : 0;
        if (!offset) return;
        form_scroll = std::clamp(form_scroll + offset, 0, std::max(0, form_content - static_cast<int>(viewport.bottom)));
        layout_form();
    }

    void verify_layout() {
        json report{{"test", "native_control_geometry"}, {"actual_windows_dpi", GetDpiForWindow(window)},
            {"dpi_is_simulated_for_layout", true}, {"cases", json::array()}, {"passed", true}};
        RECT actual_work = work_area();
        layout_testing = true;
        capabilities_checked = true;
        refresh_controls();
        for (int test_dpi : {96, 144, 192}) {
            dpi = test_dpi;
            set_fonts();
            for (const auto& requested : {SIZE{1366, 768}, SIZE{1024, 640}, SIZE{800, 600}}) {
                int width = std::min(requested.cx, actual_work.right - actual_work.left);
                int height = std::min(requested.cy, actual_work.bottom - actual_work.top);
                layout_work_area = {actual_work.left, actual_work.top, actual_work.left + width, actual_work.top + height};
                SetWindowPos(window, nullptr, actual_work.left, actual_work.top, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
                for (bool expanded : {false, true}) {
                    advanced_open = expanded;
                    layout();
                    RECT client{};
                    GetClientRect(window, &client);
                    json entry{{"configured_dpi", dpi}, {"scale_percent", dpi * 100 / 96}, {"advanced", expanded},
                        {"workarea_width", width}, {"workarea_height", height},
                        {"client_width", client.right}, {"client_height", client.bottom}, {"controls", json::array()}, {"passed", true}};
                    auto contained = [](const RECT& inner, const RECT& outer) {
                        return inner.left >= outer.left && inner.top >= outer.top && inner.right <= outer.right &&
                            inner.bottom <= outer.bottom && inner.right > inner.left && inner.bottom > inner.top;
                    };
                    for (const auto& item : {std::pair<const char*, HWND>{"generate", generate}, {"cancel", cancel},
                        {"open_output", reveal}, {"status", status}, {"timing", timing}, {"open_logs", logs_button},
                        {"progress", progress}, {"log", log_view}}) {
                        RECT rect{};
                        GetWindowRect(item.second, &rect);
                        MapWindowPoints(HWND_DESKTOP, window, reinterpret_cast<POINT*>(&rect), 2);
                        bool visible = IsWindowVisible(item.second) && contained(rect, client);
                        entry["controls"].push_back({{"name", item.first}, {"visible", visible},
                            {"rect", {rect.left, rect.top, rect.right, rect.bottom}}});
                        if (!visible) entry["passed"] = false;
                    }
                    scroll_form(SB_BOTTOM);
                    int bottom = form_scroll;
                    RECT bottom_note{}, viewport{};
                    GetWindowRect(note, &bottom_note);
                    MapWindowPoints(HWND_DESKTOP, form_panel, reinterpret_cast<POINT*>(&bottom_note), 2);
                    GetClientRect(form_panel, &viewport);
                    bool bottom_visible = contained(bottom_note, viewport);
                    entry["bottom_note_visible"] = bottom_visible;
                    scroll_form(SB_TOP);
                    GetClientRect(form_panel, &viewport);
                    bool scroll_ok = form_scroll == 0 && bottom == std::max(0, form_content - static_cast<int>(viewport.bottom));
                    entry["form_scrollable"] = form_content > viewport.bottom;
                    entry["scroll_range_passed"] = scroll_ok;
                    SetFocus(advanced);
                    SetFocus(model);
                    RECT model_rect{};
                    GetWindowRect(model, &model_rect);
                    MapWindowPoints(HWND_DESKTOP, form_panel, reinterpret_cast<POINT*>(&model_rect), 2);
                    bool focus_visible = contained(model_rect, viewport);
                    entry["focused_model_visible"] = focus_visible;
                    SetFocus(filename);
                    RECT filename_rect{};
                    GetWindowRect(filename, &filename_rect);
                    MapWindowPoints(HWND_DESKTOP, form_panel, reinterpret_cast<POINT*>(&filename_rect), 2);
                    bool filename_visible = contained(filename_rect, viewport);
                    entry["focused_filename_visible"] = filename_visible;
                    if (!scroll_ok || !focus_visible || !filename_visible || !bottom_visible) entry["passed"] = false;
                    if (!entry["passed"].get<bool>()) report["passed"] = false;
                    report["cases"].push_back(std::move(entry));
                }
            }
        }
        std::ofstream stream(layout_report, std::ios::binary | std::ios::trunc);
        stream << report.dump(2) << '\n';
        stream.close();
        result = stream.fail() || !report["passed"].get<bool>() ? 1 : 0;
        DestroyWindow(window);
    }

    Settings settings() const {
        Settings value;
        value.backend = trim(text(backend));
        value.model = trim(text(model));
        value.output = trim(text(output));
        value.language = SendMessageW(language, CB_GETCURSEL, 0, 0) == 1 ? "zh" : "en";
        LRESULT selection = SendMessageW(device, CB_GETCURSEL, 0, 0);
        value.device = selection == 1 ? "cpu" : selection == 2 ? "cuda" : "auto";
        value.keep_wav = SendMessageW(keep_wav, BM_GETCHECK, 0, 0) == BST_CHECKED;
        return value;
    }

    void save_settings() {
        std::wstring error;
        if (!settings().save(error)) log(error);
    }

    void log(const std::wstring& value) {
        if (value.empty()) return;
        std::wstring line = time_label() + L"  " + value + L"\r\n";
        int length = GetWindowTextLengthW(log_view);
        if (length > 900000) {
            SendMessageW(log_view, EM_SETSEL, 0, 200000);
            SendMessageW(log_view, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(L""));
        }
        SendMessageW(log_view, EM_SETSEL, static_cast<WPARAM>(-1), static_cast<LPARAM>(-1));
        SendMessageW(log_view, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(line.c_str()));
        SendMessageW(log_view, EM_SCROLLCARET, 0, 0);
        if (storage && !log_write_failed) {
            try { storage->append_log(utf8(line)); }
            catch (const std::exception& error) {
                log_write_failed = true;
                std::wstring warning = L"日志文件写入失败：" + wide(error.what()) + L"\r\n";
                SendMessageW(log_view, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(warning.c_str()));
            }
        }
    }

    void finish_storage(bool success) {
        if (!storage) return;
        auto ended = std::move(storage);
        storage.reset();
        try { ended->finish(success); }
        catch (const std::exception& error) { log(L"任务目录整理失败：" + wide(error.what())); }
    }

    void set_phase(const std::wstring& value) {
        phase = value;
        SetWindowTextW(status, phase.c_str());
    }

    void set_progress(int percent) {
        SendMessageW(progress, PBM_SETMARQUEE, FALSE, 0);
        SetWindowLongPtrW(progress, GWL_STYLE, GetWindowLongPtrW(progress, GWL_STYLE) & ~PBS_MARQUEE);
        SendMessageW(progress, PBM_SETPOS, std::clamp(percent, 0, 100), 0);
    }

    void refresh_controls() {
        bool idle = !process.active() && !permission_helper;
        for (HWND item : {media_button, backend, backend_button, model, model_button, tracks,
            reprobe, language, device, filename, output, output_button, keep_wav}) EnableWindow(item, idle);
        EnableWindow(reprobe, idle && !video.empty());
        bool model_ready = idle && capabilities_checked && (!capabilities.recognized || capabilities.whisper_pt || capabilities.qwen3_directory);
        EnableWindow(model, model_ready);
        EnableWindow(model_button, model_ready);
        EnableWindow(media_button, idle || kind == Kind::capabilities);
        EnableWindow(backend_button, idle || kind == Kind::capabilities);
        EnableWindow(generate, model_ready && probe_ok && capabilities.output_options);
        EnableWindow(cancel, permission_helper ? pending_job.has_value() : !idle && !cancelling);
        EnableWindow(reveal, !result_directory.empty());
    }

    bool validate_backend(bool quiet = false) {
        fs::path path(trim(text(backend)));
        if (path.empty() || !fs::is_regular_file(path)) {
            if (!quiet) MessageBoxW(window, L"找不到语音组件。请在高级设置中选择已安装的 subtitle-worker.exe。运行时不会自动下载组件。",
                L"缺少离线组件", MB_OK | MB_ICONWARNING);
            return false;
        }
        return true;
    }

    void open_media(const fs::path& path) {
        if (permission_helper) return;
        if (process.active() && kind != Kind::capabilities) return;
        if (!fs::is_regular_file(path)) {
            MessageBoxW(window, L"请选择可读取的本地视频或音频文件。", L"无法打开", MB_OK | MB_ICONWARNING);
            return;
        }
        video = fs::absolute(path);
        SetWindowTextW(media, video.c_str());
        SetWindowTextW(filename, (video.stem().wstring() + L".srt").c_str());
        std::wstring output_hint = L"默认：" + video.parent_path().wstring();
        SendMessageW(output, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(output_hint.c_str()));
        SetWindowTextW(log_view, L"");
        SetWindowTextW(timing, L"已用 — · 预计剩余 —");
        if (process.active()) { pending_probe = true; return; }
        read_tracks();
    }

    bool launch(Kind type, const std::vector<std::wstring>& arguments) {
        if (!validate_backend(type == Kind::capabilities)) return false;
        error_message.clear();
        done = false; cancelling = false; forced = false; diagnostic_logged = false;
        last_event = GetTickCount64();
        std::wstring error;
        ++generation;
        if (!process.start(window, generation, fs::absolute(fs::path(trim(text(backend)))).wstring(), arguments, error)) {
            log(error);
            set_phase(L"后端启动失败");
            refresh_controls();
            return false;
        }
        kind = type;
        SetWindowLongPtrW(progress, GWL_STYLE, GetWindowLongPtrW(progress, GWL_STYLE) | PBS_MARQUEE);
        SendMessageW(progress, PBM_SETMARQUEE, TRUE, 30);
        refresh_controls();
        save_settings();
        return true;
    }

    std::wstring current_component() const {
        auto value = trim(text(backend));
        return value.empty() ? L"" : fs::absolute(fs::path(value)).lexically_normal().wstring();
    }

    void check_component() {
        if (process.active() || permission_helper) return;
        capabilities = {};
        capabilities_checked = false;
        capabilities_seen = false;
        pending_component = false;
        capabilities_backend = current_component();
        set_phase(L"检查语音组件…");
        capability_deadline = GetTickCount64() + 15000;
        if (!launch(Kind::capabilities, {L"--capabilities"})) {
            advanced_open = true;
            layout();
            set_phase(L"未找到可用的语音组件，请在高级设置中选择");
            refresh_controls();
        }
    }

    void read_tracks() {
        if (video.empty() || process.active() || permission_helper) return;
        if (!capabilities_checked || capabilities_backend != current_component()) {
            pending_probe = true;
            check_component();
            return;
        }
        probe_ok = false; probe_seen = false;
        audio_tracks.clear();
        SendMessageW(tracks, CB_RESETCONTENT, 0, 0);
        set_progress(0);
        set_phase(L"读取音轨");
        launch(Kind::probe, {L"--probe", video.wstring()});
    }

    void suggest_language() {
        LRESULT index = SendMessageW(tracks, CB_GETCURSEL, 0, 0);
        if (index < 0 || static_cast<size_t>(index) >= audio_tracks.size()) return;
        std::string name = audio_tracks[static_cast<size_t>(index)].language;
        std::transform(name.begin(), name.end(), name.begin(), [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
        if (name == "zh" || name == "zho" || name == "chi" || name == "cmn" || name == "zh-cn" || name == "zh-tw")
            SendMessageW(language, CB_SETCURSEL, 1, 0);
        else if (name == "en" || name == "eng") SendMessageW(language, CB_SETCURSEL, 0, 0);
    }

    void probe_result(const json& data) {
        probe_seen = true;
        audio_tracks.clear();
        SendMessageW(tracks, CB_RESETCONTENT, 0, 0);
        for (const auto& stream : data.value("streams", json::array())) {
            if (stream.value("codec_type", "") != "audio") continue;
            AudioTrack track{stream.at("index").get<int>(), ""};
            std::string track_title;
            if (stream.contains("tags") && stream["tags"].is_object()) {
                for (auto item = stream["tags"].begin(); item != stream["tags"].end(); ++item) {
                    std::string key = item.key();
                    std::transform(key.begin(), key.end(), key.begin(), [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
                    if (key == "language" && item.value().is_string()) track.language = item.value().get<std::string>();
                    if (key == "title" && item.value().is_string()) track_title = item.value().get<std::string>();
                }
            }
            std::wstring label = L"#" + std::to_wstring(track.index) + L" · " +
                (track.language.empty() ? L"语言未标注" : wide(track.language)) + L" · " +
                wide(stream.value("codec_name", "?")) + L" · " +
                std::to_wstring(stream.value("channels", 0)) + L" 声道";
            if (!track_title.empty()) label += L" · " + wide(track_title);
            SendMessageW(tracks, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(label.c_str()));
            audio_tracks.push_back(track);
        }
        probe_ok = !audio_tracks.empty();
        if (probe_ok) {
            SendMessageW(tracks, CB_SETCURSEL, 0, 0);
            suggest_language();
            log(L"发现 " + std::to_wstring(audio_tracks.size()) + L" 条音轨，请核对原音语言。");
        } else error_message = L"该文件没有可读取的音轨。";
    }

    void start_job() {
        if (process.active() || permission_helper || !probe_ok || video.empty()) return;
        if (!capabilities_checked || capabilities_backend != current_component()) {
            check_component();
            return;
        }
        LRESULT index = SendMessageW(tracks, CB_GETCURSEL, 0, 0);
        if (index < 0 || static_cast<size_t>(index) >= audio_tracks.size()) return;
        Settings value = settings();
        if (!validate_backend()) return;
        if (!capabilities.output_options) {
            MessageBoxW(window, L"请更新语音组件，以支持自定义字幕文件名和独立日志目录。旧版软件仍可继续使用。",
                L"需要更新语音组件", MB_OK | MB_ICONWARNING);
            return;
        }
        fs::path model_path = fs::absolute(fs::path(value.model));
        if (capabilities.qwen3_directory) {
            if (value.model.empty() || !fs::is_regular_file(model_path / L"config.json")) {
                MessageBoxW(window, L"请选择完整的官方 Qwen3-ASR 模型目录（内含 config.json 和 safetensors 权重）。运行时不会自动下载。",
                    L"缺少离线模型", MB_OK | MB_ICONWARNING);
                return;
            }
            if (!fs::is_regular_file(model_path.parent_path() / L"Qwen3-ForcedAligner-0.6B/config.json")) {
                MessageBoxW(window, L"请将官方 Qwen3-ForcedAligner-0.6B 模型目录与所选 ASR 目录放在同一个父目录下。生成字幕需要识别模型和对齐模型。",
                    L"缺少时间戳对齐模型", MB_OK | MB_ICONWARNING);
                return;
            }
        } else if (value.model.empty() || !fs::is_regular_file(model_path)) {
            MessageBoxW(window, L"请选择已下载的官方 Whisper .pt 权重。运行时不会自动下载模型。",
                L"缺少离线模型", MB_OK | MB_ICONWARNING);
            return;
        }
        std::string model_name = utf8(model_path.stem().wstring());
        std::wstring extension = model_path.extension().wstring();
        std::transform(extension.begin(), extension.end(), extension.begin(), [](wchar_t ch) { return static_cast<wchar_t>(std::towlower(ch)); });
        if (!capabilities.qwen3_directory && extension != L".pt") {
            MessageBoxW(window, L"当前仅支持直接读取官方 Whisper .pt 权重。暂不支持 JSON 描述文件或其他模型格式。",
                L"模型格式不支持", MB_OK | MB_ICONWARNING);
            return;
        }
        if (capabilities.recognized && !capabilities.whisper_pt && !capabilities.qwen3_directory) {
            MessageBoxW(window, L"所选语音组件不支持官方 Whisper .pt 模型。请更换组件。",
                L"组件与模型不兼容", MB_OK | MB_ICONWARNING);
            return;
        }
        if (!capabilities.supports_device(value.device)) {
            MessageBoxW(window, L"所选语音组件不支持当前计算设备，请选择其他设备或组件。",
                L"计算设备不支持", MB_OK | MB_ICONWARNING);
            return;
        }
        if (!capabilities.custom_whisper_pt && !capabilities.qwen3_directory) {
            fs::path bundled_model = fs::absolute(fs::path(value.backend)).parent_path() /
                L"assets/models/whisper" / (wide(model_name) + L".pt");
            std::error_code equivalent_error;
            bool same_model = fs::equivalent(model_path, bundled_model, equivalent_error);
            if (!legacy_whisper_name(model_name) || equivalent_error || !same_model) {
                MessageBoxW(window,
                    L"此旧版语音组件只能读取随附模型。请选择该组件目录 assets\\models\\whisper 下的 .pt 文件，或在高级设置中选择支持自定义模型的新组件。\n\n原始模型文件不会修改。",
                    L"该组件暂不支持自选模型", MB_OK | MB_ICONWARNING);
                return;
            }
        }
        std::wstring output_name = subtitle_filename(text(filename));
        SetWindowTextW(filename, output_name.c_str());
        fs::path output_directory = value.output.empty() ? video.parent_path() : fs::absolute(fs::path(value.output));
        if (!fs::is_directory(output_directory)) throw std::runtime_error("输出目录不存在，请先选择已有文件夹。");
        fs::path target = output_directory / output_name;
        bool overwrite = fs::exists(target);
        std::string overwrite_expected_sha256;
        if (overwrite) {
            if (!capabilities.overwrite_confirmation) {
                MessageBoxW(window, L"所选语音组件不支持覆盖确认校验。请更新组件，或改用尚不存在的字幕文件名。",
                    L"请更新语音组件", MB_OK | MB_ICONWARNING);
                return;
            }
            if (!fs::is_regular_file(target)) throw std::runtime_error("字幕目标不是普通文件，请更换文件名。");
            overwrite_expected_sha256 = file_sha256(target);
            std::wstring message = L"以下字幕已存在，是否覆盖？\n\n" + target.wstring() + L"\n\n选择“否”后可修改字幕文件名。";
            if (MessageBoxW(window, message.c_str(), L"确认覆盖字幕", MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) {
                SetFocus(filename);
                SendMessageW(filename, EM_SETSEL, 0, -1);
                set_phase(L"已保留现有字幕，请修改文件名后重试");
                return;
            }
        }
        json config{{"video", utf8(video.wstring())}, {"output_dir", utf8(output_directory.wstring())},
            {"track", audio_tracks[static_cast<size_t>(index)].index}, {"language", value.language},
            {"model", model_name},
            {"device", value.device}, {"keep_wav", value.keep_wav},
            {"output_name", utf8(output_name)}, {"overwrite", overwrite}};
        if (overwrite) config["overwrite_expected_sha256"] = overwrite_expected_sha256;
        add_model_selection(config, capabilities, model_name, utf8(model_path.wstring()));
        launch_prepared_job(PreparedJob{std::move(config), target, model_path, value.backend}, true);
    }

    void launch_prepared_job(PreparedJob job, bool allow_permission_request) {
        try {
            storage.emplace(TaskStorage::create());
            log_write_failed = false;
        } catch (const std::system_error& error) {
            if (!allow_permission_request || storage_override_active() || !is_storage_permission_error(error.code())) throw;
            std::wstring question = L"无法写入软件的日志与缓存目录：\n\n" + TaskStorage::logs_root().wstring() +
                L"\n" + TaskStorage::cache_root().wstring() +
                L"\n\n是否申请系统权限，允许当前用户写入这两个目录？授权只处理这两个目录，不会以管理员身份运行界面或模型。";
            if (MessageBoxW(window, question.c_str(), L"申请目录写入权限", MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) {
                set_phase(L"未获得日志目录写入权限，任务尚未启动");
                refresh_controls();
                return;
            }
            std::wstring executable(32768, L'\0');
            DWORD size = GetModuleFileNameW(nullptr, executable.data(), static_cast<DWORD>(executable.size()));
            if (!size || size >= executable.size()) throw std::runtime_error("无法定位目录授权程序。");
            executable.resize(size);
            std::wstring arguments = L"--prepare-data-dir " + current_user_sid();
            SHELLEXECUTEINFOW request{};
            request.cbSize = sizeof(request);
            request.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC;
            request.hwnd = window;
            request.lpVerb = L"runas";
            request.lpFile = executable.c_str();
            request.lpParameters = arguments.c_str();
            request.nShow = SW_HIDE;
            if (!ShellExecuteExW(&request)) {
                DWORD code = GetLastError();
                log(code == ERROR_CANCELLED ? L"已取消系统权限申请，任务尚未启动。" :
                    L"无法申请目录写入权限：" + windows_error(code));
                set_phase(L"任务尚未启动，可重试或关闭窗口");
                refresh_controls();
                return;
            }
            if (!request.hProcess) throw std::runtime_error("目录授权程序未返回进程句柄。");
            pending_job = std::move(job);
            permission_helper = request.hProcess;
            set_phase(L"正在准备日志与缓存目录，可取消本次任务");
            refresh_controls();
            return;
        }
        try {
            result_directory = job.target.parent_path();
            add_output_selection(job.config, capabilities, job.config.at("output_name").get<std::string>(),
                utf8(storage->work_dir().wstring()), utf8(storage->log_dir().wstring()), job.config.at("overwrite").get<bool>(),
                job.config.value("overwrite_expected_sha256", ""));
            fs::path config_path = storage->config_path();
            {
                std::ofstream stream(config_path, std::ios::binary | std::ios::trunc);
                stream.exceptions(std::ios::badbit | std::ios::failbit);
                stream << job.config.dump(2) << '\n';
            }
            SetWindowTextW(log_view, L"");
            log(L"字幕目标：" + job.target.wstring());
            log(L"日志目录：" + storage->log_dir().wstring());
            log(L"模型：" + job.model.wstring());
            log(L"语音组件：" + job.component + L" · " + wide(job.config.at("device").get<std::string>()));
            set_phase(L"启动独立推理任务");
            if (launch(Kind::worker, {L"--worker", config_path.wstring()})) {
                estimate.start(GetTickCount64());
                SetWindowTextW(timing, estimate.label(GetTickCount64()).c_str());
            } else {
                finish_storage(false);
            }
        } catch (...) {
            finish_storage(false);
            throw;
        }
    }

    void cancel_job() {
        if (permission_helper) {
            pending_job.reset();
            set_phase(L"本次任务已取消，目录准备结束后可继续操作");
            refresh_controls();
            return;
        }
        if (!process.active() || cancelling) return;
        cancelling = true;
        if (kind == Kind::worker) {
            estimate.cancel(GetTickCount64());
            SetWindowTextW(timing, estimate.label(GetTickCount64()).c_str());
        }
        cancel_deadline = GetTickCount64() + 5000;
        std::wstring error;
        if (!process.request_cancel(error)) log(error);
        log(L"已请求取消；后端未退出时，将在 5 秒后结束整个任务进程组。");
        set_phase(L"正在取消任务…");
        refresh_controls();
    }

    void process_event(std::unique_ptr<BackendEvent> event) {
        if (event->generation != generation) return;
        last_event = GetTickCount64();
        if (event->kind == BackendEvent::Kind::exited) {
            process.finish();
            if (kind == Kind::capabilities) {
                bool accepted = !cancelling && event->exit_code == 0 && capabilities_seen &&
                    capabilities.recognized && capabilities_backend == current_component();
                if (!accepted) capabilities = {};
                capabilities_checked = capabilities_backend == current_component();
                set_progress(0);
                if (!capabilities.output_options) {
                    log(L"此语音组件需要更新，才能支持字幕文件名与独立日志。旧版软件仍可继续使用。");
                    set_phase(L"请在高级设置中选择新版语音组件");
                } else if (accepted && capabilities.qwen3_directory) {
                    log(L"Qwen3 组件已就绪。识别模型与 Qwen3-ForcedAligner-0.6B 放在同一个父目录下。模型依次加载。");
                    SendMessageW(model, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"选择已下载的官方 Qwen3-ASR 模型目录"));
                    set_phase(video.empty() ? L"选择视频或音频文件" : L"语音组件已就绪");
                } else if (accepted && capabilities.custom_whisper_pt) {
                    SendMessageW(model, EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"选择已下载的官方 Whisper .pt 文件"));
                    log(L"语音组件已就绪，支持直接选择官方 Whisper .pt 文件。");
                    set_phase(video.empty() ? L"选择视频或音频文件" : L"语音组件已就绪");
                } else if (accepted && !capabilities.whisper_pt) {
                    log(L"所选语音组件不支持 Whisper .pt，请在高级设置中更换组件。");
                    set_phase(L"组件与 Whisper 模型不兼容");
                } else {
                    log(cancelling ? L"组件检查已结束。可重新选择语音组件。" : L"该语音组件使用兼容模式，仅支持其随附模型。");
                    set_phase(L"可选择随附模型，或在高级设置中更换组件");
                }
                bool should_probe = pending_probe && (!cancelling || pending_component) &&
                    (!capabilities.recognized || capabilities.whisper_pt || capabilities.qwen3_directory);
                bool should_check = pending_component || !capabilities_checked;
                pending_probe = should_probe;
                kind = Kind::none;
                error_message.clear();
                refresh_controls();
                if (close_after_cancel) { DestroyWindow(window); return; }
                if (should_check) check_component();
                else if (should_probe) { pending_probe = false; read_tracks(); }
                return;
            }
            set_progress(done ? 100 : static_cast<int>(SendMessageW(progress, PBM_GETPOS, 0, 0)));
            if (kind == Kind::worker) {
                estimate.stop(GetTickCount64());
                SetWindowTextW(timing, estimate.label(GetTickCount64()).c_str());
            }
            if (cancelling) {
                set_phase(forced ? L"任务已强制结束，音频与日志已保留" : L"任务已取消，音频与日志已保留");
                log(phase);
            } else if (!error_message.empty() || event->exit_code != 0) {
                if (error_message.empty()) error_message = L"后端异常退出，代码 " + std::to_wstring(event->exit_code);
                log(L"错误：" + error_message);
                set_phase(L"处理失败，详情见日志");
                if (kind == Kind::probe) probe_ok = false;
            } else if (kind == Kind::probe && probe_ok && probe_seen) {
                set_phase(L"音轨读取完成，可选择模型并生成字幕");
            } else if (kind == Kind::worker && done) {
                set_phase(L"字幕生成完成");
                set_progress(100);
            } else {
                log(L"后端未返回完整结果，请检查日志与后端版本。");
                set_phase(L"后端结果不完整");
                if (kind == Kind::probe) probe_ok = false;
            }
            if (kind == Kind::worker && storage) {
                finish_storage(!cancelling && error_message.empty() && event->exit_code == 0 && done);
            }
            kind = Kind::none;
            refresh_controls();
            if (close_after_cancel) DestroyWindow(window);
            return;
        }
        if (event->kind == BackendEvent::Kind::stderr_line) {
            if (kind == Kind::capabilities) return;
            if (!event->text.empty()) log(wide(event->text));
            return;
        }
        json data = json::parse(event->text, nullptr, false);
        if (data.is_discarded() || !data.is_object()) { log(wide(event->text)); return; }
        std::string type = data.value("type", "");
        if (kind == Kind::capabilities) {
            if (type == "capabilities") {
                capabilities = WorkerCapabilities::parse(data);
                capabilities_seen = true;
            }
            return;
        }
        if (type == "progress" && !cancelling) {
            std::wstring stage = wide(data.at("stage").get<std::string>());
            if (stage != phase) { log(stage); diagnostic_logged = false; }
            set_phase(stage);
            set_progress(data.at("percent").get<int>());
            if (kind == Kind::worker) {
                estimate.observe(stage, data.at("percent").get<int>(), GetTickCount64());
                SetWindowTextW(timing, estimate.label(GetTickCount64()).c_str());
            }
        } else if (type == "probe" && kind == Kind::probe) {
            probe_result(data.at("data"));
        } else if (type == "error") {
            error_message = wide(data.at("message").get<std::string>());
            log(L"错误：" + error_message);
        } else if (type == "done" && kind == Kind::worker) {
            fs::path result_path = wide(data.at("output").get<std::string>());
            if (!result_path.empty()) result_directory = result_path.parent_path();
            done = true;
            log(L"已生成 " + std::to_wstring(data.value("segments", 0)) + L" 条字幕：" + result_path.wstring());
            if (data.contains("kept_wav") && data["kept_wav"].is_string())
                log(L"已保留音频：" + wide(data["kept_wav"].get<std::string>()));
            if (data.contains("warnings") && data["warnings"].is_array())
                for (const auto& warning : data["warnings"]) if (warning.is_string()) log(wide(warning.get<std::string>()));
            if (!cancelling) set_phase(L"字幕已保存，等待后端退出");
        } else if (type == "cancelled") {
            cancelling = true;
            cancel_deadline = GetTickCount64() + 5000;
        } else if (type != "progress") log(wide(event->text));
    }

    void status_tick() {
        if (permission_helper && WaitForSingleObject(permission_helper, 0) == WAIT_OBJECT_0) {
            DWORD code = ERROR_GEN_FAILURE;
            GetExitCodeProcess(permission_helper, &code);
            CloseHandle(permission_helper);
            permission_helper = nullptr;
            auto job = std::move(pending_job);
            pending_job.reset();
            refresh_controls();
            if (code == ERROR_SUCCESS && job) launch_prepared_job(std::move(*job), false);
            else if (code != ERROR_SUCCESS) {
                log(L"日志目录权限准备失败：" + windows_error(code));
                set_phase(L"任务尚未启动，可重新申请目录权限");
            } else set_phase(L"目录准备已结束，本次任务未启动");
        }
        drain_backend();
        if (!process.active()) return;
        ULONGLONG now = GetTickCount64();
        if (kind == Kind::worker) SetWindowTextW(timing, estimate.label(now).c_str());
        if (kind == Kind::capabilities && !cancelling && now >= capability_deadline) {
            log(L"语音组件检查超时，正在结束检查。仍可更换组件或使用兼容模式。");
            cancel_job();
        } else if (cancelling && !forced && now >= cancel_deadline) {
            process.terminate();
            forced = true;
            log(L"取消等待已超时，已结束任务进程组。");
            set_phase(L"正在清理已结束的任务…");
        } else if (!cancelling) {
            ULONGLONG seconds = (now - last_event) / 1000;
            if (seconds >= 10) {
                std::wstring value = phase + L"（已等待 " + std::to_wstring(seconds) + L" 秒，可取消）";
                SetWindowTextW(status, value.c_str());
            }
            if (seconds >= 60 && !diagnostic_logged) {
                log(L"诊断：后端已有 60 秒没有新输出。当前阶段：" + phase + L"。界面仍可操作，可取消并保留日志。");
                diagnostic_logged = true;
            }
        }
    }

    void drain_backend() {
        for (auto& event : process.drain_events()) {
            try { process_event(std::move(event)); }
            catch (const std::exception& ex) { log(L"后端事件格式错误：" + wide(ex.what())); }
        }
    }

    void command(int id, int notification) {
        if (id == IDOK) {
            if (GetFocus() != log_view && GetFocus() != media && !process.active() && IsWindowEnabled(generate)) start_job();
            return;
        }
        if (id == IDCANCEL) {
            if (process.active()) cancel_job();
            return;
        }
        if (id == BACKEND_EDIT && notification == EN_CHANGE && initialized) {
            capabilities_checked = false;
            capabilities = {};
            probe_ok = false;
            if (process.active() && kind == Kind::capabilities) {
                pending_component = true;
                cancel_job();
            } else set_phase(L"语音组件已更改，离开输入框后检查组件");
            refresh_controls();
            return;
        }
        if (id == BACKEND_EDIT && notification == EN_KILLFOCUS && initialized && !capabilities_checked && !process.active()) {
            check_component();
            return;
        }
        if (id == TRACK && notification == CBN_SELCHANGE) { suggest_language(); return; }
        if (notification != BN_CLICKED) return;
        switch (id) {
        case OPEN_MEDIA: {
            auto path = choose_file(window, L"选择视频或音频", L"音视频文件\0*.mp4;*.mkv;*.mov;*.avi;*.webm;*.m4v;*.ts;*.m2ts;*.wmv;*.wav;*.mp3;*.flac;*.m4a;*.ogg\0所有文件\0*.*\0\0");
            if (!path.empty()) open_media(path);
            break;
        }
        case OPEN_BACKEND: {
            auto path = choose_file(window, L"选择离线语音组件", L"Windows 程序\0*.exe\0所有文件\0*.*\0\0");
            if (!path.empty()) {
                SetWindowTextW(backend, path.c_str());
                if (trim(text(model)).empty()) {
                    fs::path bundled = fs::path(path).parent_path() / L"assets/models/whisper/base.pt";
                    if (fs::is_regular_file(bundled)) SetWindowTextW(model, bundled.c_str());
                }
                pending_probe = !video.empty();
                if (!process.active()) check_component();
                save_settings();
            }
            break;
        }
        case OPEN_MODEL: {
            if (!capabilities_checked) { check_component(); break; }
            auto path = capabilities.qwen3_directory ? choose_folder(window) :
                choose_file(window, L"选择官方 Whisper 模型", L"Whisper 原始权重 (*.pt)\0*.pt\0所有文件\0*.*\0\0");
            if (!path.empty()) { SetWindowTextW(model, path.c_str()); save_settings(); }
            break;
        }
        case OPEN_FOLDER: {
            auto folder = choose_folder(window);
            if (!folder.empty()) { SetWindowTextW(output, folder.c_str()); save_settings(); }
            break;
        }
        case REPROBE: read_tracks(); break;
        case GENERATE: start_job(); break;
        case CANCEL: cancel_job(); break;
        case ADVANCED:
            advanced_open = !advanced_open;
            SetWindowTextW(advanced, advanced_open ? L"收起高级设置" : L"高级设置");
            layout();
            break;
        case OPEN_LOGS: {
            fs::path folder = storage ? storage->log_dir() : TaskStorage::logs_root();
            if (!fs::is_directory(folder)) {
                MessageBoxW(window, L"尚未生成日志。任务启动后会自动创建日志目录。", L"任务日志", MB_OK | MB_ICONINFORMATION);
                break;
            }
            auto code = reinterpret_cast<INT_PTR>(ShellExecuteW(window, L"open", folder.c_str(), nullptr, nullptr, SW_SHOWNORMAL));
            if (code <= 32) log(L"无法打开日志目录，Windows 返回 " + std::to_wstring(code));
            break;
        }
        case REVEAL:
            if (!result_directory.empty()) {
                auto code = reinterpret_cast<INT_PTR>(ShellExecuteW(window, L"open", result_directory.c_str(), nullptr, nullptr, SW_SHOWNORMAL));
                if (code <= 32) log(L"无法打开输出目录，Windows 返回 " + std::to_wstring(code));
            }
            break;
        }
    }

    LRESULT handle(UINT message, WPARAM wparam, LPARAM lparam) {
        switch (message) {
        case WM_CREATE: create(); return 0;
        case WM_CHECK_COMPONENT: check_component(); return 0;
        case WM_SIZE: layout(); return 0;
        case WM_GETMINMAXINFO: {
            auto info = reinterpret_cast<MINMAXINFO*>(lparam);
            RECT area = work_area();
            info->ptMinTrackSize = {std::min(scale(800), static_cast<int>(area.right - area.left)),
                std::min(scale(600), static_cast<int>(area.bottom - area.top))};
            return 0;
        }
        case DM_GETDEFID: return MAKELRESULT(GENERATE, DC_HASDEFID);
        case DM_SETDEFID: return TRUE;
        case WM_DPICHANGED: {
            dpi = HIWORD(wparam);
            set_fonts();
            RECT suggested = *reinterpret_cast<RECT*>(lparam);
            MONITORINFO monitor{};
            monitor.cbSize = sizeof(monitor);
            GetMonitorInfoW(MonitorFromRect(&suggested, MONITOR_DEFAULTTONEAREST), &monitor);
            RECT area = monitor.rcWork;
            int width = std::min(suggested.right - suggested.left, area.right - area.left);
            int height = std::min(suggested.bottom - suggested.top, area.bottom - area.top);
            int left = std::clamp(suggested.left, area.left, area.right - width);
            int top = std::clamp(suggested.top, area.top, area.bottom - height);
            SetWindowPos(window, nullptr, left, top, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
            layout();
            return 0;
        }
        case WM_COMMAND: command(LOWORD(wparam), HIWORD(wparam)); return 0;
        case WM_DROPFILES: {
            HDROP drop = reinterpret_cast<HDROP>(wparam);
            UINT length = DragQueryFileW(drop, 0, nullptr, 0);
            std::wstring path(static_cast<size_t>(length) + 1, L'\0');
            DragQueryFileW(drop, 0, path.data(), length + 1);
            DragFinish(drop);
            path.resize(length);
            if (!path.empty()) open_media(path);
            return 0;
        }
        case WM_BACKEND_EVENT:
            drain_backend();
            return 0;
        case WM_TIMER:
            if (wparam == TIMER_STATUS) status_tick();
            else if (wparam == TIMER_SMOKE) {
                KillTimer(window, TIMER_SMOKE);
                UpdateWindow(window);
                result = capture_window(window, smoke_path) ? 0 : 1;
                DestroyWindow(window);
            }
            else if (wparam == TIMER_LAYOUT_SMOKE) {
                KillTimer(window, TIMER_LAYOUT_SMOKE);
                verify_layout();
            }
            return 0;
        case WM_CLOSE:
            save_settings();
            if (process.active()) { close_after_cancel = true; cancel_job(); }
            else DestroyWindow(window);
            return 0;
        case WM_DESTROY: {
            KillTimer(window, TIMER_STATUS);
            KillTimer(window, TIMER_SMOKE);
            KillTimer(window, TIMER_LAYOUT_SMOKE);
            process.terminate();
            process.finish();
            finish_storage(false);
            if (permission_helper) { CloseHandle(permission_helper); permission_helper = nullptr; }
            pending_job.reset();
            if (font) DeleteObject(font);
            if (title_font) DeleteObject(title_font);
            font = title_font = nullptr;
            PostQuitMessage(result);
            return 0;
        }
        }
        return DefWindowProcW(window, message, wparam, lparam);
    }
};
} // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int show) {
    int early_count = 0;
    LPWSTR* early_args = CommandLineToArgvW(GetCommandLineW(), &early_count);
    if (!early_args) return ERROR_NOT_ENOUGH_MEMORY;
    if (early_count > 1 && wcscmp(early_args[1], L"--prepare-data-dir") == 0) {
        DWORD code = ERROR_INVALID_PARAMETER;
        if (early_count == 3) {
            try { code = storage_override_active() ? ERROR_ACCESS_DENIED : prepare_data_directories_for_user(early_args[2]); }
            catch (...) { code = ERROR_GEN_FAILURE; }
        }
        LocalFree(early_args);
        return static_cast<int>(code);
    }
    LocalFree(early_args);
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HRESULT com = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    INITCOMMONCONTROLSEX controls{sizeof(controls), ICC_STANDARD_CLASSES | ICC_PROGRESS_CLASS};
    InitCommonControlsEx(&controls);
    int result = 1;
    try {
        Application app;
        int count = 0;
        LPWSTR* args = CommandLineToArgvW(GetCommandLineW(), &count);
        if (args) {
            if (count == 3 && std::wstring(args[1]) == L"--gui-smoke") app.smoke_path = fs::absolute(fs::path(args[2]));
            else if (count == 3 && std::wstring(args[1]) == L"--layout-smoke") app.layout_report = fs::absolute(fs::path(args[2]));
            else if (count != 1) { LocalFree(args); throw std::runtime_error("Usage: offline-subtitles-native.exe [--gui-smoke OUTPUT.bmp | --layout-smoke REPORT.json]"); }
            LocalFree(args);
        }
        WNDCLASSEXW type{};
        type.cbSize = sizeof(type);
        type.hInstance = instance;
        type.lpfnWndProc = Application::procedure;
        type.lpszClassName = L"OfflineSubtitlesNativeHost";
        type.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        type.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
        type.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        if (!RegisterClassExW(&type)) throw std::runtime_error("Cannot register window class");
        POINT cursor{};
        GetCursorPos(&cursor);
        MONITORINFO monitor{};
        monitor.cbSize = sizeof(monitor);
        if (!GetMonitorInfoW(MonitorFromPoint(cursor, MONITOR_DEFAULTTOPRIMARY), &monitor))
            SystemParametersInfoW(SPI_GETWORKAREA, 0, &monitor.rcWork, 0);
        UINT initial_dpi = GetDpiForSystem();
        int width = std::min(MulDiv(1180, initial_dpi, 96), static_cast<int>(monitor.rcWork.right - monitor.rcWork.left));
        int height = std::min(MulDiv(850, initial_dpi, 96), static_cast<int>(monitor.rcWork.bottom - monitor.rcWork.top));
        int left = monitor.rcWork.left + (monitor.rcWork.right - monitor.rcWork.left - width) / 2;
        int top = monitor.rcWork.top + (monitor.rcWork.bottom - monitor.rcWork.top - height) / 2;
        HWND window = CreateWindowExW(0, type.lpszClassName, L"离线字幕工坊 · 原生界面预览",
            WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, left, top, width, height,
            nullptr, nullptr, instance, &app);
        if (!window) throw std::runtime_error("Cannot create application window");
        ShowWindow(window, app.smoke_path.empty() ? show : SW_SHOWNORMAL);
        UpdateWindow(window);
        MSG message{};
        BOOL received;
        while ((received = GetMessageW(&message, nullptr, 0, 0)) > 0) {
            if (!app.keyboard(message) && !IsDialogMessageW(window, &message)) {
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
        }
        result = received == -1 ? 1 : static_cast<int>(message.wParam);
    } catch (const std::exception& ex) {
        MessageBoxW(nullptr, wide(ex.what()).c_str(), L"无法启动离线字幕工坊", MB_OK | MB_ICONERROR);
    }
    if (SUCCEEDED(com)) CoUninitialize();
    return result;
}
