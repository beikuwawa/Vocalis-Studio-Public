using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.6.2")]
[assembly: AssemblyProduct("Vocalis Studio ver 1")]
[assembly: AssemblyTitle("Vocalis Studio ver 1")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]
[assembly: AssemblyInformationalVersion("1")]

namespace VocalisPortable
{
    // Only the companion allocates a console. Closing it cannot send a console
    // close event to the launcher, Qt, or the Python service.
    internal static class Diagnostics
    {
        public const string Variable = "VOCALIS_DIAGNOSTIC_LOG";
        public static readonly bool Offscreen = Environment.GetEnvironmentVariable("VOCALIS_QA_OFFSCREEN") == "1"
            && Environment.GetEnvironmentVariable("QT_QPA_PLATFORM") == "offscreen";
        private const int Limit = 4 * 1024 * 1024;
        private static readonly Stopwatch Clock = Stopwatch.StartNew();
        private static readonly int Pid = Process.GetCurrentProcess().Id;
        private static readonly Encoding Utf8 = new UTF8Encoding(false);
        private static readonly string Folder = Path.Combine(Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location),
            "user_data", "logs");
        public static string FileName { get; private set; }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AllocConsole();

        public static void Begin()
        {
            try
            {
                Directory.CreateDirectory(Folder);
                FileName = Path.Combine(Folder, "diagnostic-" + DateTime.Now.ToString("yyyyMMdd-HHmmss",
                    System.Globalization.CultureInfo.InvariantCulture) + "-" + Pid + ".log");
                Write("launcher.start", "正在启动 Vocalis Studio ver 1。");
                string guide = Path.Combine(Folder, "日志说明.txt");
                if (!File.Exists(guide))
                    File.WriteAllText(guide,
                        "Vocalis Studio ver 1 测试版日志\r\n\r\n" +
                        "每次启动会在 EXE 旁的 user_data\\logs 生成 diagnostic-日期-时间-启动器进程号.log。" +
                        "按启动时间选择对应文件。单份诊断日志最多 4 MiB，达到上限后停止追加。\r\n" +
                        "每行依次为本机时间、写入进程号 PID、操作名和说明。启动器、主窗口和后台服务的 PID 不同。\r\n" +
                        "launcher.start / launcher.ready 表示启动及程序准备情况。launcher.frontend 记录主窗口进程，" +
                        "launcher.exit 记录退出码。退出码为 0 表示进程正常退出。\r\n" +
                        "launcher.console 记录实时窗口状态。关闭这个窗口不影响制作，文件仍会继续记录。\r\n" +
                        "遇到设置读取、保存或模型检测异常时，请记下操作时间，查看同一操作的开始和结果。" +
                        "如提示占用，先等上一个操作结束。若提示权限不足，请核对程序所在目录是否可写。\r\n" +
                        "elapsed_ms 单位为毫秒。启动器从进程启动计时，服务请求从开始处理到回执计时，识别任务从运行到结束计时。\r\n" +
                        "settings.get 读取设置，settings.save 保存设置。settings_busy 表示占用，python_lock 为服务内竞争，LockFileEx 为文件锁冲突。可先关闭设置再打开，不要删除锁文件。\r\n" +
                        "settings_invalid 表示资料或访问异常。若有 permission_denied，请检查文件夹写权限。settings_conflict 表示版本变化，请重新打开核对再保存。\r\n" +
                        "train.session.set_project 或 train.draft.get 失败会影响说话人就绪。解除占用后可点重试读取。internal_error 请保留出现时的操作名与错误码。\r\n" +
                        "components.asr.models.state 为模型列表。available=0 时请关联本地来源或导入组件包。capabilities 为设备检查，不能证明识别成功。\r\n" +
                        "flow.asr.start 表示发起打标。task.changed 的 succeeded 表示成功，failed 请核对所选引擎和运行环境。只看到开始处理时，请保留当时的日志。\r\n" +
                        "启动失败可在同目录查看 portable-launcher.log 和 portable-application-stderr.log。" +
                        "反馈问题时请附操作步骤、出错时间和相关日志片段。\r\n" +
                        "日志仅保存在本机，不会自动上传。分享前请检查并遮盖用户名、路径、项目名及其他隐私信息。\r\n",
                        Utf8);
            }
            catch (Exception) { /* Logging must not prevent startup. */ }
        }

        public static void Write(string operation, string detail)
        {
            if (String.IsNullOrEmpty(FileName)) return;
            try
            {
                byte[] line = Utf8.GetBytes(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff",
                    System.Globalization.CultureInfo.InvariantCulture) + " PID=" + Pid + " "
                    + operation + " elapsed_ms=" + Clock.ElapsedMilliseconds + " " + detail + Environment.NewLine);
                using (var output = new FileStream(FileName, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
                    if (output.Length + line.Length <= Limit) output.Write(line, 0, line.Length);
            }
            catch (Exception) { /* The diagnostic channel is optional. */ }
        }

        public static void StartViewer(int frontendPid)
        {
            try
            {
                if (!File.Exists(FileName)) return;
                var start = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,
                    "--diagnostic-console " + frontendPid) { UseShellExecute = false, CreateNoWindow = true };
                start.EnvironmentVariables[Variable] = FileName;
                using (Process viewer = Process.Start(start))
                    Write("launcher.console", "启动日志伴随进程 PID=" + viewer.Id + "，跟随主窗口 PID=" + frontendPid + "。");
            }
            catch (Exception error)
            {
                Write("launcher.console", "无法启动实时窗口，继续记录文件。错误码 " + error.HResult);
            }
        }

        public static int Follow(string id)
        {
            try
            {
                int pid;
                string file = Environment.GetEnvironmentVariable(Variable);
                if (!Int32.TryParse(id, out pid) || pid <= 0 || String.IsNullOrEmpty(file)
                    || !String.Equals(Path.GetDirectoryName(Path.GetFullPath(file)), Folder, StringComparison.OrdinalIgnoreCase)
                    || !System.Text.RegularExpressions.Regex.IsMatch(Path.GetFileName(file),
                        @"^diagnostic-\d{8}-\d{6}-\d+\.log$")) return 1;
                FileName = file;
                using (Process frontend = Process.GetProcessById(pid))
                {
                    if (!Offscreen)
                    {
                        if (!AllocConsole())
                        {
                            Write("launcher.console", "无法创建实时窗口，继续记录文件。系统错误 " + Marshal.GetLastWin32Error());
                            return 1;
                        }
                        Console.OutputEncoding = Utf8;
                        Console.Title = "Vocalis Studio ver 1 · 实时诊断";
                        Console.WriteLine("实时诊断 · 关闭本窗口不影响 Vocalis Studio。");
                        Console.WriteLine("日志文件  user_data\\logs\\" + Path.GetFileName(file));
                    }
                    // A console with a text selection can block a write. Keep
                    // process lifetime independent of the console's output.
                    Task display = Task.Run((Action)Tail);
                    while (!frontend.WaitForExit(150) && !display.IsCompleted) { }
                    if (display.IsFaulted) throw display.Exception.GetBaseException();
                }
                return 0;
            }
            catch (Exception error)
            {
                Write("launcher.console", "实时窗口已停止，不影响主程序。错误码 " + error.HResult);
                return 1;
            }
        }

        private static void Tail()
        {
            using (var input = new FileStream(FileName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            using (var reader = new StreamReader(input, Utf8))
            {
                bool first = true;
                var buffer = new char[2048];
                for (;;)
                {
                    int count = reader.Read(buffer, 0, buffer.Length);
                    if (count == 0) { Thread.Sleep(100); continue; }
                    if (!Offscreen) Console.Write(buffer, 0, count);
                    if (first)
                    {
                        first = false;
                        Write("launcher.console", Offscreen ? "离屏测试已读取首批日志，未显示控制台。" : "实时诊断窗口已显示。");
                    }
                }
            }
        }

        public static void ConfigureOffscreen(ProcessStartInfo start)
        {
            string screenshot = Environment.GetEnvironmentVariable("VOCALIS_QA_SCREENSHOT");
            int settle;
            if (String.IsNullOrEmpty(screenshot) || !String.Equals(Path.GetFullPath(screenshot), screenshot,
                    StringComparison.OrdinalIgnoreCase) || !screenshot.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("离屏测试需要指定 PNG 截图的绝对路径。");
            if (!Int32.TryParse(Environment.GetEnvironmentVariable("VOCALIS_QA_SETTLE_MS"), out settle)
                || settle < 0) settle = 2000;
            start.EnvironmentVariables["QT_QPA_PLATFORM"] = "offscreen";
            start.EnvironmentVariables["QT_QUICK_BACKEND"] = "software";
            string plugins = Environment.GetEnvironmentVariable("QT_QPA_PLATFORM_PLUGIN_PATH");
            if (!String.IsNullOrEmpty(plugins)) start.EnvironmentVariables["QT_QPA_PLATFORM_PLUGIN_PATH"] = plugins;
            start.Arguments += " --screenshot \"" + screenshot + "\" --settle " + settle;
        }
    }

    internal sealed class BuildIdentity
    {
        public string payload_sha256 { get; set; }
        public long payload_bytes { get; set; }
        public string build { get; set; }
        public long number { get; set; }
        public long unpacked { get; set; }
        public string slot { get; set; }
        public bool native_runtime { get; set; }
    }

    internal sealed class PreparationProgress
    {
        public readonly string Message;
        public readonly int Percent;
        public PreparationProgress(string message, int percent)
        {
            Message = message;
            Percent = percent;
        }
    }

    internal sealed partial class PortableApplication
    {
        private const string MarkerName = ".vocalis-portable-complete.json";
        private readonly Assembly assembly = Assembly.GetExecutingAssembly();
        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private readonly string executableDirectory;
        private readonly BuildIdentity identity;
        public readonly string ApplicationDirectory;
        public readonly string UserDataDirectory;
        public readonly string LogPath;

        public PortableApplication()
        {
            executableDirectory = Path.GetDirectoryName(assembly.Location);
            ApplicationDirectory = Path.Combine(executableDirectory, "VocalisStudio");
            UserDataDirectory = Path.Combine(executableDirectory, "user_data");
            LogPath = Path.Combine(UserDataDirectory, "logs", "portable-launcher.log");
            using (Stream stream = assembly.GetManifestResourceStream("Vocalis.Identity.json"))
            using (StreamReader reader = new StreamReader(stream, Encoding.UTF8))
                identity = json.Deserialize<BuildIdentity>(reader.ReadToEnd());
            if (identity == null || !identity.native_runtime || identity.number <= 0 || identity.unpacked <= 0 || String.IsNullOrEmpty(identity.build) || identity.payload_bytes <= 0
                || identity.payload_sha256 == null || identity.payload_sha256.Length != 64)
                throw new InvalidDataException("启动器的内置构建身份无效。");
            foreach (char value in identity.payload_sha256)
                if (!Uri.IsHexDigit(value))
                    throw new InvalidDataException("启动器的内置摘要格式无效。");
        }

        public void Log(string message)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LogPath));
            File.AppendAllText(LogPath, DateTimeOffset.Now.ToString("o") + " " + message
                + Environment.NewLine, new UTF8Encoding(false));
        }

        private void ExtractPayload(CheckedPayload payload, string stage, IProgress<PreparationProgress> progress)
        {
            using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read, true))
            {
                string stagePrefix = Path.GetFullPath(stage) + Path.DirectorySeparatorChar;
                var targets = new Dictionary<ZipArchiveEntry, string>();
                var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                long total = 0;
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    string name = entry.FullName.Replace('\\', '/');
                    if (!name.StartsWith("VocalisStudio/runtime/", StringComparison.Ordinal))
                        throw new InvalidDataException("应用包含非预期的顶层路径：" + name);
                    string relative = name.Substring("VocalisStudio/".Length);
                    if (relative.Length == 0) continue;
                    foreach (string part in relative.Split('/'))
                        if (part.Length == 0 || part.TrimEnd('.', ' ') != part || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0
                            || part.Equals("user_data", StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("应用包路径不安全：" + name);
                    string destination = Path.GetFullPath(Path.Combine(stage, relative.Replace('/', Path.DirectorySeparatorChar)));
                    int unixKind = (entry.ExternalAttributes >> 16) & 0xF000;
                    if (!destination.StartsWith(stagePrefix, StringComparison.OrdinalIgnoreCase)
                        || (unixKind != 0 && unixKind != 0x8000 && unixKind != 0x4000)
                        || (entry.ExternalAttributes & (int)FileAttributes.ReparsePoint) != 0)
                        throw new InvalidDataException("应用包包含越界路径或链接：" + name);
                    if (!names.Add(destination.TrimEnd(Path.DirectorySeparatorChar)))
                        throw new InvalidDataException("应用包包含重复路径：" + name);
                    targets.Add(entry, destination);
                    total = checked(total + entry.Length);
                }
                if (total != identity.unpacked
                    || !names.Contains(Path.Combine(stage, "runtime", "vocalis_frontend.exe"))
                    || !names.Contains(Path.Combine(stage, "runtime", "python", "python.exe")))
                    throw new InvalidDataException("应用包不完整。");
                payload.Extracting = true;
                byte[] buffer = new byte[1024 * 1024];
                long completed = 0;
                int lastPercent = -1;
                foreach (var item in targets)
                {
                    if (item.Key.FullName.EndsWith("/", StringComparison.Ordinal))
                    {
                        Directory.CreateDirectory(item.Value);
                        continue;
                    }
                    Directory.CreateDirectory(Path.GetDirectoryName(item.Value));
                    using (Stream source = item.Key.Open())
                    using (FileStream destination = new FileStream(item.Value, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        int read;
                        while ((read = source.Read(buffer, 0, buffer.Length)) > 0)
                        {
                            if (destination.Position + read > item.Key.Length)
                                throw new InvalidDataException("解包大小不符：" + item.Key.FullName);
                            destination.Write(buffer, 0, read);
                            completed += read;
                            int percent = total == 0 ? 99 : (int)(completed * 99 / total);
                            if (progress != null && percent != lastPercent)
                            {
                                progress.Report(new PreparationProgress("正在准备应用和运行环境（" + (completed / 1048576)
                                    + " / " + (total / 1048576) + " MiB）…", percent));
                                lastPercent = percent;
                            }
                        }
                        if (destination.Position != item.Key.Length)
                            throw new InvalidDataException("解包不完整：" + item.Key.FullName);
                    }
                }
            }
        }

        private int Launch()
        {
            Diagnostics.Begin();
            string action = Updating ? "updated" : installed == null ? "prepared" : "reused";
            Log(action + " " + identity.build + " " + active);
            Diagnostics.Write("launcher.ready", action + " · " + identity.build);
            string temporary = Path.Combine(UserDataDirectory, "temp");
            Directory.CreateDirectory(temporary);
            string runtime = Path.Combine(active, "runtime");
            string python = Path.Combine(runtime, "python", "python.exe");
            var start = new ProcessStartInfo
            {
                FileName = identity.native_runtime ? Path.Combine(runtime, "vocalis_frontend.exe") : python,
                Arguments = identity.native_runtime ? "--python \"" + python + "\""
                    : "-B \"" + Path.Combine(ApplicationDirectory, "main.py") + "\"",
                WorkingDirectory = identity.native_runtime ? runtime : ApplicationDirectory,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true
            };
            var inherited = new List<string>();
            foreach (string key in start.EnvironmentVariables.Keys) inherited.Add(key);
            foreach (string key in inherited)
                if (key.StartsWith("PYTHON", StringComparison.OrdinalIgnoreCase)
                    || key.StartsWith("QT_", StringComparison.OrdinalIgnoreCase)
                    || key.StartsWith("QTWEBENGINE", StringComparison.OrdinalIgnoreCase)
                    || key.StartsWith("QML", StringComparison.OrdinalIgnoreCase))
                    start.EnvironmentVariables.Remove(key);
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            start.EnvironmentVariables["PATH"] = Path.Combine(windows, "System32") + ";" + windows;
            start.EnvironmentVariables["VOCALIS_TEST_BUILD"] = identity.number.ToString(System.Globalization.CultureInfo.InvariantCulture);
            start.EnvironmentVariables["VOCALIS_SETTINGS_DIR"] = UserDataDirectory;
            start.EnvironmentVariables.Remove(Diagnostics.Variable);
            if (File.Exists(Diagnostics.FileName))
                start.EnvironmentVariables[Diagnostics.Variable] = Diagnostics.FileName;
            start.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            start.EnvironmentVariables["TEMP"] = temporary;
            start.EnvironmentVariables["TMP"] = temporary;
            start.EnvironmentVariables["TMPDIR"] = temporary;
            if (Diagnostics.Offscreen && identity.native_runtime) Diagnostics.ConfigureOffscreen(start);
            using (Process child = Process.Start(start))
            {
                processStarted = true;
                Diagnostics.Write("launcher.frontend", "主窗口进程已启动，PID=" + child.Id + "。");
                Diagnostics.StartViewer(child.Id);
                Log("started " + identity.build + " pid=" + child.Id);
                using (FileStream errors = new FileStream(Path.Combine(Path.GetDirectoryName(LogPath),
                    "portable-application-stderr.log"), FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
                {
                    Task copying = child.StandardError.BaseStream.CopyToAsync(errors);
                    child.WaitForExit();
                    Diagnostics.Write("launcher.exit", "主窗口进程已结束，退出码 " + child.ExitCode + "。");
                    copying.GetAwaiter().GetResult();
                }
                if (child.ExitCode != 0)
                    throw new IOException("Vocalis Studio 启动或运行失败，退出码 " + child.ExitCode
                        + "。具体原因见日志：" + LogPath);
                return child.ExitCode;
            }
        }
    }

    internal sealed class PreparationWindow : Form
    {
        private readonly PortableApplication application;
        private readonly Label status;
        private readonly ProgressBar progress;
        private bool preparing = true;
        public int ExitCode = 1;

        public PreparationWindow(PortableApplication application)
        {
            this.application = application;
            Text = "Vocalis Studio ver 1";
            Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(460, 164);
            BackColor = Color.FromArgb(250, 248, 245);
            Font = new Font("Microsoft YaHei UI", 9F);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            var title = new Label { Text = "准备 Vocalis Studio ver 1", AutoSize = true,
                Location = new Point(24, 22), Font = new Font(Font.FontFamily, 15F, FontStyle.Bold) };
            status = new Label { Text = application.Updating ? "正在安全准备新版，完成后切换本体…" : "首次运行：即将在程序旁准备运行环境…", AutoSize = false,
                Location = new Point(24, 64), Size = new Size(412, 36) };
            progress = new ProgressBar { Location = new Point(24, 114), Size = new Size(412, 10),
                Minimum = 0, Maximum = 100, Style = ProgressBarStyle.Continuous };
            Controls.Add(title);
            Controls.Add(status);
            Controls.Add(progress);
            FormClosing += delegate(object sender, FormClosingEventArgs e) { if (preparing) e.Cancel = true; };
            Shown += Run;
        }

        private async void Run(object sender, EventArgs e)
        {
            try
            {
                var updates = new Progress<PreparationProgress>(delegate(PreparationProgress update)
                {
                    status.Text = update.Message;
                    progress.Value = update.Percent;
                });
                await Task.Run(delegate { application.Prepare(updates); });
                Hide();
                ExitCode = await Task.Run(delegate { return application.RunApplication(); });
            }
            catch (Exception error)
            {
                Program.ReportFailure(application, error, false);
            }
            finally
            {
                preparing = false;
                Close();
            }
        }
    }

    internal static class Program
    {
        [STAThread]
        public static int Main(string[] args)
        {
            if (args.Length == 2 && args[0] == "--diagnostic-console")
                return Diagnostics.Follow(args[1]);
            bool prepareOnly = args.Length == 1 && args[0] == "--prepare-only";
            bool noWindow = prepareOnly || Diagnostics.Offscreen;
            PortableApplication application = null;
            try
            {
                if (args.Length > 0 && !prepareOnly)
                    throw new ArgumentException("本启动器仅支持正常启动或 --prepare-only。");
                application = new PortableApplication();
                if (!application.SelectInstallation(prepareOnly)) return 0;
                if (noWindow)
                {
                    application.Prepare(null);
                    return prepareOnly ? 0 : application.RunApplication();
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                if (!application.NeedsPreparation) return application.RunApplication();
                using (var window = new PreparationWindow(application))
                {
                    Application.Run(window);
                    return window.ExitCode;
                }
            }
            catch (Exception error)
            {
                ReportFailure(application, error, noWindow);
                return 1;
            }
            finally { if (application != null) application.Dispose(); }
        }

        public static void ReportFailure(PortableApplication application, Exception error, bool prepareOnly)
        {
            Diagnostics.Write("launcher.error", "启动或运行出错，类型 " + error.GetType().Name
                + "，错误码 " + error.HResult + "。请检查同目录的启动日志。");
            string message = error.Message;
            if (error.InnerException != null) message += Environment.NewLine + error.InnerException.Message;
            if (Diagnostics.FileName != null && application != null)
                try { application.Log("error " + error); } catch (Exception) { }
            if (prepareOnly)
            {
                Console.Error.WriteLine(message);
            }
            else MessageBox.Show(message, "Vocalis Studio ver 1 无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
