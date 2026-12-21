using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

namespace VocalisPortable
{
    internal sealed class ManagedRelease
    {
        public BuildIdentity identity { get; set; }
        public Dictionary<string, long> files { get; set; }
    }

    internal sealed partial class PortableApplication : IDisposable
    {
        [System.Runtime.InteropServices.DllImport("kernel32.dll", EntryPoint = "CreateDirectoryW",
            CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
        private static extern bool CreateDirectory(string path, IntPtr security);

        private static void CreateNewDirectory(string path)
        {
            if (!CreateDirectory(path, IntPtr.Zero))
                throw new IOException("无法创建独立的程序目录，未覆盖已有内容：" + path,
                    new System.ComponentModel.Win32Exception(System.Runtime.InteropServices.Marshal.GetLastWin32Error()));
        }

        private BuildIdentity installed;
        private Mutex gate;
        private FileStream previousExe;
        private string active;
        private string marker;
        private static readonly Regex Slot = new Regex(@"\A\.v-[0-9a-f]{12}\z");
        private const string LocationHelp =
            "请先退出旧版，把新版 EXE 放到原来 VocalisStudio 文件夹旁再运行。无需移动 user_data 或项目。";

        public void Dispose()
        {
            if (previousExe != null) previousExe.Dispose();
            if (gate != null) gate.Dispose();
        }

        private static void CheckPlain(string path, bool directory)
        {
            var a = File.GetAttributes(path);
            if ((a & FileAttributes.ReparsePoint) != 0 || ((a & FileAttributes.Directory) != 0) != directory)
                throw new IOException("程序路径类型不符或含链接，未更新：" + path);
        }

        private static bool Same(BuildIdentity a, BuildIdentity b)
        {
            return a != null && b != null && a.native_runtime && b.native_runtime
                && a.number == b.number && a.build == b.build && a.payload_bytes == b.payload_bytes
                && String.Equals(a.payload_sha256, b.payload_sha256, StringComparison.OrdinalIgnoreCase);
        }

        // Called once on the launcher thread. The handle stays alive through child exit.
        public bool SelectInstallation(bool prepareOnly)
        {
            var dir = new DirectoryInfo(executableDirectory);
            for (; dir != null; dir = dir.Parent)
            {
                if (dir.Name.Equals("user_data", StringComparison.OrdinalIgnoreCase) ||
                    dir.Name.Equals("VocalisStudio", StringComparison.OrdinalIgnoreCase)
                    && File.Exists(Path.Combine(dir.FullName, MarkerName)))
                    throw new IOException(LocationHelp);
                CheckPlain(dir.FullName, true);
            }
            if (new DriveInfo(Path.GetPathRoot(executableDirectory)).DriveType == DriveType.Network)
                throw new IOException("请使用本机磁盘上的程序目录。");
            bool created;
            using (var sha = SHA256.Create())
                gate = new Mutex(false, @"Local\VocalisPortable-" + BitConverter.ToString(
                    sha.ComputeHash(Encoding.UTF8.GetBytes(ApplicationDirectory.ToUpperInvariant()))), out created);
            if (!created) throw new IOException("此目录的 Vocalis 正在运行或更新，请先正常退出。");

            marker = Path.Combine(ApplicationDirectory, MarkerName);
            if (!Directory.Exists(ApplicationDirectory))
            {
                if (File.Exists(ApplicationDirectory) || Directory.Exists(UserDataDirectory))
                    throw new IOException("无法确认原运行目录，未改动现有数据。" + LocationHelp);
                if (prepareOnly) return true; // Explicit, unattended preparation, never launches the app.
                if (Diagnostics.Offscreen) throw new IOException(LocationHelp);
                return MessageBox.Show("当前位置没有可确认的旧版。若要更新，请选「否」。\r\n" +
                    LocationHelp + "\r\n\r\n仅首次使用时选「是」。在这里全新安装？\r\n" + executableDirectory,
                    "Vocalis Studio · 确认安装位置", MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
            }
            CheckPlain(ApplicationDirectory, true);
            if (!File.Exists(marker)) throw new IOException("VocalisStudio 缺少完成标记，未覆盖。" + LocationHelp);
            CheckPlain(marker, false);
            if (new FileInfo(marker).Length > 4096) throw new IOException("旧版标记异常，未更新。");
            installed = json.Deserialize<BuildIdentity>(File.ReadAllText(marker, Encoding.UTF8));
            if (installed == null || !installed.native_runtime ||
                (installed.number == 0 ? installed.slot != null : !Slot.IsMatch(installed.slot ?? "")))
                throw new IOException("旧版标记无效，未更新。");
            active = installed.slot == null ? ApplicationDirectory : Path.Combine(ApplicationDirectory, installed.slot);
            if (installed.slot != null) CheckPlain(active, true);
            string runtime = Path.Combine(active, "runtime");
            CheckPlain(runtime, true);
            string frontend = Path.Combine(runtime, "vocalis_frontend.exe");
            CheckPlain(frontend, false);
            CheckPlain(Path.Combine(runtime, "python"), true);
            CheckPlain(Path.Combine(runtime, "python", "python.exe"), false);
            if (Same(installed, identity)) return true;
            if (installed.number >= identity.number)
                throw new IOException("此处已有相同编号的不同包或更高版本，未降级。请使用对应的新版 EXE。");

            ManagedRelease known = null;
            json.MaxJsonLength = 16 * 1024 * 1024; // Embedded historical file lists, not user input.
            using (Stream stream = assembly.GetManifestResourceStream("Vocalis.Previous.json"))
            using (var reader = new StreamReader(stream, Encoding.UTF8))
                foreach (var candidate in json.Deserialize<ManagedRelease[]>(reader.ReadToEnd()))
                    if (Same(installed, candidate.identity)) { known = candidate; break; }
            if (known == null) throw new IOException("未能确认旧版的受管文件清单，已保留原版。请使用支持此构建的更新包。");
            try
            {
                // Older launchers predate the mutex. The executable must be idle even there.
                previousExe = new FileStream(frontend, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
            }
            catch (IOException e) { throw new IOException("旧程序仍在运行或被占用，请先正常退出。", e); }
            previousFiles = known.files;
            return true;
        }

        private Dictionary<string, long> previousFiles;
        public bool NeedsPreparation { get { return previousFiles != null || installed == null; } }
        public bool Updating { get { return previousFiles != null; } }

        // Only follow directories named in the archived release, never an unexpected subtree.
        private void CheckInventory()
        {
            var dirs = new HashSet<string>();
            foreach (string f in previousFiles.Keys)
                for (int i = f.IndexOf('/'); i >= 0; i = f.IndexOf('/', i + 1))
                    dirs.Add(f.Substring(0, i));
            foreach (string p in Directory.EnumerateFileSystemEntries(ApplicationDirectory))
            {
                string key = Path.GetFileName(p);
                if (key == MarkerName || key == "runtime" || Slot.IsMatch(key)) continue;
                throw new IOException("程序目录含无法确认归属的文件，已保留：" + key);
            }
            string root = Path.Combine(active, "runtime");
            var paths = new Stack<string>();
            paths.Push(root);
            int count = 0;
            while (paths.Count > 0)
            {
                foreach (var item in new DirectoryInfo(paths.Pop()).EnumerateFileSystemInfos())
                {
                    string key = item.FullName.Substring(root.Length + 1).Replace('\\', '/');
                    long length;
                    if ((item.Attributes & FileAttributes.ReparsePoint) != 0)
                        throw new IOException("运行目录含链接，未更新：" + key);
                    if (item is DirectoryInfo && dirs.Contains(key))
                        paths.Push(item.FullName);
                    else if (item is FileInfo && previousFiles.TryGetValue(key, out length)
                             && ((FileInfo)item).Length == length)
                    {
                        if (key != "vocalis_frontend.exe")
                        {
                            try { using (File.Open(item.FullName, FileMode.Open, FileAccess.Read, FileShare.None)) { } }
                            catch (IOException e) { throw new IOException("运行文件被占用或无法读取，未更新：" + key, e); }
                        }
                        count++;
                    }
                    else throw new IOException("运行目录含未知或已修改的内容，未更新：" + key);
                }
            }
            if (count != previousFiles.Count) throw new IOException("旧版文件不完整，已保留原目录。");
        }

        // The containing runtime directory is immutable. The marker is the only commit point.
        // Even a process interruption prior to File.Replace leaves the previous launcher usable.
        private bool processStarted;
        public int RunApplication()
        {
            try { return Launch(); }
            catch
            {
                if (Updating && !processStarted)
                    File.Replace(Path.Combine(active, "previous.json"), marker, null);
                throw;
            }
        }

        public void Prepare(IProgress<PreparationProgress> progress)
        {
            if (!NeedsPreparation) return;
            if (Updating)
            {
                if (progress != null) progress.Report(new PreparationProgress("正在确认旧版程序文件…", 0));
                CheckInventory();
            }
            identity.slot = ".v-" + Guid.NewGuid().ToString("N").Substring(0,12);
            string stage = Path.Combine(ApplicationDirectory, identity.slot);
            if (!Updating) CreateNewDirectory(ApplicationDirectory);
            CreateNewDirectory(stage);
            using (var payload = new CheckedPayload(assembly.GetManifestResourceStream("Vocalis.Application.zip"), identity))
            {
                ExtractPayload(payload, stage, progress);
                payload.Finish();
            }
            string ready = Path.Combine(stage, "ready.json");
            using (var file = new FileStream(ready, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                var bytes = Encoding.UTF8.GetBytes(json.Serialize(identity));
                file.Write(bytes, 0, bytes.Length);
                file.Flush(true);
            }
            for (int attempt=0; ; attempt++)
            {
                try
                {
                    if (Updating) File.Replace(ready, marker, Path.Combine(stage, "previous.json"));
                    else File.Move(ready, marker);
                    break;
                }
                catch (IOException e)
                {
                    int code = e.HResult & 0xffff;
                    if (Updating || (code != 5 && code != 32 && code != 33) || attempt >= 16 || File.Exists(marker)) throw;
                    Thread.Sleep(100 << Math.Min(attempt,4));
                }
            }
            active = stage;
            if (progress != null) progress.Report(new PreparationProgress("准备完成，正在打开 Vocalis Studio…", 100));
        }
    }

    // ZipArchive seeks to the central directory before reading entries. Hash compressed
    // data as it is consumed, filling only unread headers/gaps in archive order.
    internal sealed class CheckedPayload : Stream
    {
        private readonly Stream source;
        private readonly SHA256 sha = SHA256.Create();
        private readonly byte[] buffer = new byte[65536];
        private readonly BuildIdentity expected;
        private long hashed;
        public bool Extracting;

        public CheckedPayload(Stream payload, BuildIdentity identity)
        {
            if (payload == null || payload.Length != identity.payload_bytes)
                throw new InvalidDataException("内置应用包长度与构建身份不一致。");
            source = payload;
            expected = identity;
        }
        private void FillTo(long end)
        {
            if (end <= hashed) return;
            source.Position = hashed;
            while (hashed < end)
            {
                int n = source.Read(buffer, 0, (int)Math.Min(buffer.Length, end - hashed));
                if (n == 0) throw new EndOfStreamException();
                sha.TransformBlock(buffer, 0, n, buffer, 0);
                hashed += n;
            }
        }
        public override int Read(byte[] data, int start, int count)
        {
            long pos = Position;
            if (Extracting) FillTo(pos);
            int n = source.Read(data, start, count);
            if (Extracting && pos + n > hashed)
            {
                int skip = (int)(hashed - pos);
                sha.TransformBlock(data, start + skip, n - skip, data, start + skip);
                hashed += n - skip;
            }
            return n;
        }
        public void Finish()
        {
            FillTo(Length);
            sha.TransformFinalBlock(buffer, 0, 0);
            if (!String.Equals(BitConverter.ToString(sha.Hash).Replace("-", ""),
                               expected.payload_sha256, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("应用包 SHA-256 不匹配，未切换程序版本。");
        }
        protected override void Dispose(bool disposing)
        {
            if (disposing) { source.Dispose(); sha.Dispose(); }
            base.Dispose(disposing);
        }
        public override bool CanRead { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override bool CanSeek { get { return true; } }
        public override long Length { get { return source.Length; } }
        public override long Position { get { return source.Position; } set { source.Position = value; } }
        public override long Seek(long offset, SeekOrigin origin) { return source.Seek(offset, origin); }
        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] data, int start, int count) { throw new NotSupportedException(); }
    }
}
