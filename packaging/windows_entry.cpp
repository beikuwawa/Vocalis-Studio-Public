#include <windows.h>

#include <string>

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR arguments, int) {
    std::wstring image(32768, L'\0');
    const DWORD count = GetModuleFileNameW(nullptr, image.data(), static_cast<DWORD>(image.size()));
    if (count == 0 || count >= image.size()) {
        MessageBoxW(nullptr, L"无法定位 Vocalis Studio 安装目录。", L"Vocalis Studio", MB_ICONERROR);
        return 1;
    }
    image.resize(count);
    const std::wstring root = image.substr(0, image.find_last_of(L'\\'));
    const std::wstring runtime = root + L"\\runtime";
    const std::wstring frontend = runtime + L"\\vocalis_frontend.exe";
    const std::wstring data = root + L"\\user_data";
    if (!SetEnvironmentVariableW(L"VOCALIS_SETTINGS_DIR", data.c_str())) {
        MessageBoxW(nullptr, L"无法设置 Vocalis Studio 用户数据目录。", L"Vocalis Studio", MB_ICONERROR);
        return 1;
    }
    // Each bundled Qt runtime uses its own qt.conf, including the backend's PySide.
    for (const auto* name : {L"QT_PLUGIN_PATH", L"QT_QPA_PLATFORM_PLUGIN_PATH",
                              L"QML_IMPORT_PATH", L"QML2_IMPORT_PATH"}) {
        SetEnvironmentVariableW(name, nullptr);
    }
    std::wstring command = L"\"" + frontend + L"\" --python \"" + runtime + L"\\python\\python.exe\"";
    if (arguments && *arguments) {
        command += L" ";
        command += arguments;
    }
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION child{};
    if (!CreateProcessW(frontend.c_str(), command.data(), nullptr, nullptr, FALSE, 0, nullptr,
                        runtime.c_str(), &startup, &child)) {
        const DWORD error = GetLastError();
        std::wstring message = L"无法启动 " + frontend + L"\nWindows 错误 " + std::to_wstring(error);
        MessageBoxW(nullptr, message.c_str(), L"Vocalis Studio", MB_ICONERROR);
        return 1;
    }
    AllowSetForegroundWindow(child.dwProcessId);
    CloseHandle(child.hThread);
    CloseHandle(child.hProcess);
    return 0;
}
