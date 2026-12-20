using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: AssemblyTitle("桔子搜索安装程序")]
[assembly: AssemblyProduct("桔子搜索")]
[assembly: AssemblyCompany("金桔图文广告")]

internal sealed class AppInUseException : IOException
{
    internal AppInUseException() : base("请退出桔子搜索。如已接入聊天客户端，请先断开桔子搜索的 MCP 连接再重试。") {}
}

internal static class Package
{
    internal const string App = "桔子搜索", Exe = App + ".exe";
    const string Receipt = ".juzi-install", Owner = "Jinju.Search.Setup.1\n";
    static readonly Regex Device = new Regex(@"^(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]) *(?:\.|$)",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    internal static string Target
    {
        get
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!Path.IsPathRooted(local)) throw new IOException("找不到当前用户的本地程序目录。");
            return Path.Combine(local, "Programs", App);
        }
    }

    // Refuse existing symlinks, junctions and mount points including parent directories.
    static void CheckPath(string path)
    {
        for (string p = Path.GetFullPath(path); p != null; p = Path.GetDirectoryName(p))
        {
            try
            {
                if ((File.GetAttributes(p) & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("路径中含有链接，无法安全使用。\n" + p);
            }
            catch (FileNotFoundException) {}
            catch (DirectoryNotFoundException) {}
        }
    }

    static string FileName(ZipArchiveEntry entry)
    {
        string name = entry.FullName.Replace('\\', '/');
        if (!name.StartsWith(App + "/", StringComparison.Ordinal))
            throw new InvalidDataException("安装包目录不正确。");
        string relative = name.Substring(App.Length + 1);
        if (relative.Length == 0) return null;
        bool directory = relative.EndsWith("/");
        if (directory) relative = relative.Substring(0, relative.Length - 1);
        string[] parts = relative.Split('/');
        foreach (string part in parts)
            if (part.Length == 0 || part.EndsWith(".") || part.EndsWith(" ") ||
                part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || Device.IsMatch(part))
                throw new InvalidDataException("安装包中含有无效路径。");
        if ((entry.ExternalAttributes & 0x400) != 0 || ((entry.ExternalAttributes >> 16) & 0xf000) == 0xa000)
            throw new InvalidDataException("安装包中不能有链接。");
        bool internalFile = parts[0] == "_internal" && (directory || parts.Length > 1);
        bool mainFile = !directory && parts.Length == 1 && (relative == Exe ||
            relative.EndsWith(".txt", StringComparison.OrdinalIgnoreCase) ||
            relative.EndsWith(".md", StringComparison.OrdinalIgnoreCase));
        if (!internalFile && !mainFile) throw new InvalidDataException("安装包中含有未知文件。");
        return directory ? null : String.Join(@"\", parts);
    }

    static string Hash(Stream input)
    {
        using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "");
    }

    static void Extract(string root, IProgress<int> progress)
    {
        var assembly = Assembly.GetExecutingAssembly();
        using (var input = assembly.GetManifestResourceStream("payload.zip"))
        using (var expected = new StreamReader(assembly.GetManifestResourceStream("payload.sha256")))
        {
            if (Hash(input) != expected.ReadToEnd()) throw new InvalidDataException("安装包校验失败，请重新获取安装包。");
            input.Position = 0;
            using (var zip = new ZipArchive(input, ZipArchiveMode.Read, false, new UTF8Encoding(false, true)))
            {
                var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                long total = zip.Entries.Sum(e => e.Length), done = 0;
                if (total < 1 || total > 4L * 1024 * 1024 * 1024 || zip.Entries.Count > 50000)
                    throw new InvalidDataException("安装包大小异常。");
                byte[] buffer = new byte[131072];
                int reported = 0;
                foreach (var entry in zip.Entries)
                {
                    string relative = FileName(entry);
                    if (relative == null) continue;
                    string path = Path.GetFullPath(Path.Combine(root, relative));
                    if (!path.StartsWith(root + @"\", StringComparison.OrdinalIgnoreCase) || !files.Add(path))
                        throw new InvalidDataException("安装包中含有重复或越界的文件路径。");
                    CheckPath(path);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var source = entry.Open())
                    using (var target = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        int count;
                        while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                        {
                            if (target.Position + count > entry.Length) throw new InvalidDataException("文件大小异常。");
                            target.Write(buffer, 0, count);
                            done += count;
                            int percent = (int)(done * 90 / total);
                            if (progress != null && percent > reported) progress.Report(reported = percent);
                        }
                        if (target.Length != entry.Length) throw new InvalidDataException("文件解压不完整。");
                    }
                }
                string exe = Path.Combine(root, Exe);
                if (!File.Exists(exe) || new FileInfo(exe).Length == 0 || !Directory.Exists(Path.Combine(root, "_internal")))
                    throw new InvalidDataException("安装包缺少可执行程序或依赖文件。");
            }
        }
        File.WriteAllText(Path.Combine(root, Receipt), Owner + Fingerprint(root));
    }

    // An upgrade may clean up only an unmodified installation created by this installer.
    static string Fingerprint(string root)
    {
        var paths = new List<string>();
        var folders = new Stack<string>();
        folders.Push(root);
        while (folders.Count > 0)
        {
            foreach (string item in Directory.EnumerateFileSystemEntries(folders.Pop()))
            {
                FileAttributes attr = File.GetAttributes(item);
                if ((attr & FileAttributes.ReparsePoint) != 0) throw new IOException("程序目录中含有链接。");
                if ((attr & FileAttributes.Directory) != 0) folders.Push(item);
                if (item != Path.Combine(root, Receipt)) paths.Add(item);
            }
        }
        var entries = new StringBuilder();
        foreach (string path in paths.OrderBy(s => s, StringComparer.Ordinal))
        {
            entries.Append(path.Substring(root.Length)).Append('\t');
            if (!Directory.Exists(path))
                using (var file = File.OpenRead(path)) entries.Append(Hash(file));
            entries.Append('\n');
        }
        using (var contents = new MemoryStream(Encoding.UTF8.GetBytes(entries.ToString()))) return Hash(contents);
    }

    internal static string Run(bool verify, IProgress<int> progress)
    {
        // The verification branch never resolves or visits the actual installation directory.
        string parent = verify ? Path.GetFullPath(Path.GetTempPath()) : Path.GetDirectoryName(Target);
        CheckPath(parent);
        Directory.CreateDirectory(parent);
        string stage = Path.Combine(parent, ".juzi-" + Guid.NewGuid().ToString("N"));
        if (Directory.Exists(stage)) throw new IOException("临时目录已存在，请重试。");
        CheckPath(stage);
        Directory.CreateDirectory(stage);
        bool staged = true;
        try
        {
            Extract(stage, progress);
            if (verify) return null;
            string dest = Target, backup = null, receipt = null;
            CheckPath(dest);
            if (Directory.Exists(dest))
            {
                string marker = Path.Combine(dest, Receipt);
                CheckPath(marker);
                if (!File.Exists(marker) || new FileInfo(marker).Length != Owner.Length + 64 ||
                    !(receipt = File.ReadAllText(marker)).StartsWith(Owner, StringComparison.Ordinal))
                    throw new IOException("同名目录已有其他文件，请先将该目录移到别处。\n" + dest);
                string app = Path.Combine(dest, Exe);
                CheckPath(app);
                if (File.Exists(app))
                {
                    try { using (File.Open(app, FileMode.Open, FileAccess.Read, FileShare.None)) {} }
                    catch (IOException) { throw new AppInUseException(); }
                }
                backup = dest + "-旧版-" + Guid.NewGuid().ToString("N").Substring(0, 10);
                Directory.Move(dest, backup);
            }
            try
            {
                Directory.Move(stage, dest);
                staged = false;
            }
            catch
            {
                if (backup != null)
                {
                    try { Directory.Move(backup, dest); }
                    catch { throw new IOException("升级中断，原程序已保存在\n" + backup); }
                }
                throw;
            }
            if (backup != null)
            {
                try
                {
                    CheckPath(backup);
                    if (receipt != Owner + Fingerprint(backup)) return backup;
                    Directory.Delete(backup, true);
                }
                catch { return backup; }
            }
            return null;
        }
        finally
        {
            if (staged)
            {
                CheckPath(stage);
                Directory.Delete(stage, true);
            }
        }
    }

    internal static void Shortcut()
    {
        string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        if (!Directory.Exists(desktop)) throw new IOException("找不到桌面。");
        string path = Path.Combine(desktop, App + ".lnk"), exe = Path.Combine(Target, Exe);
        CheckPath(path);
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link = shell.CreateShortcut(path);
        if (File.Exists(path))
        {
            if (!String.Equals((string)link.TargetPath, exe, StringComparison.OrdinalIgnoreCase))
                throw new IOException("桌面上已有其他同名快捷方式，已保留原快捷方式。");
            return;
        }
        link.TargetPath = exe;
        link.WorkingDirectory = Target;
        link.IconLocation = exe + ",0";
        link.Save();
    }

    internal static void Launch()
    {
        string app = Path.Combine(Target, Exe);
        CheckPath(app);
        using (var process = Process.Start(new ProcessStartInfo(app)
            { WorkingDirectory = Target, UseShellExecute = false }))
        {
            if (process == null) throw new IOException("未能启动桔子搜索。");
        }
    }
}

internal sealed class Setup : Form
{
    readonly Button action = new Button();
    readonly CheckBox desktop = new CheckBox(), launch = new CheckBox();
    readonly Label status = new Label();
    readonly ProgressBar bar = new ProgressBar();
    bool busy, installed;

    Setup()
    {
        SuspendLayout();
        Text = "安装桔子搜索";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(480, 326);
        BackColor = Color.White;
        ForeColor = Color.FromArgb(30, 49, 79);
        Font = new Font("Microsoft YaHei UI", 10f);
        var logo = new PictureBox { Image = Icon.ToBitmap(), SizeMode = PictureBoxSizeMode.Zoom };
        logo.SetBounds(26, 26, 44, 44);
        var title = new Label { Text = Package.App, Font = new Font(Font.FontFamily, 17, FontStyle.Bold) };
        title.SetBounds(83, 20, 300, 34);
        var subtitle = new Label { Text = "搜索客户设计文件，支持 PDF、CDR、AI 和 PSD" };
        subtitle.SetBounds(85, 54, 380, 24);
        subtitle.ForeColor = Color.FromArgb(85, 105, 135);
        var label = new Label { Text = "安装到当前用户的程序目录", AutoSize = true };
        label.Location = new Point(24, 100);
        var path = new TextBox { ReadOnly = true, Text = Package.Target, TabStop = false };
        path.SetBounds(26, 127, 428, 28);
        desktop.Text = "创建桌面快捷方式";
        desktop.Checked = true;
        desktop.SetBounds(26, 168, 200, 28);
        launch.Text = "完成后启动桔子搜索";
        launch.Checked = true;
        launch.SetBounds(238, 168, 220, 28);
        bar.SetBounds(26, 214, 428, 9);
        status.SetBounds(26, 246, 270, 54);
        status.TextAlign = ContentAlignment.MiddleLeft;
        status.Text = "升级前请先退出桔子搜索。\n已有的客户和索引会保留。";
        action.Text = "安装";
        action.SetBounds(310, 251, 144, 44);
        action.BackColor = Color.FromArgb(38, 84, 222);
        action.ForeColor = Color.White;
        action.FlatStyle = FlatStyle.Flat;
        action.FlatAppearance.BorderSize = 0;
        action.Click += ClickAction;
        FormClosing += (s, e) => { e.Cancel = busy; };
        Controls.AddRange(new Control[] { logo, title, subtitle, label, path, desktop, launch, bar, status, action });
        AcceptButton = action;
        ResumeLayout(true);
    }

    async void ClickAction(object sender, EventArgs args)
    {
        if (installed)
        {
            if (launch.Checked)
            {
                try { Package.Launch(); }
                catch { MessageBox.Show(this, "启动失败，请从安装目录手动启动。", Text); }
            }
            Close();
            return;
        }
        if (busy) return;
        busy = true;
        desktop.Enabled = action.Enabled = false;
        action.Text = "安装中";
        status.Text = "正在校验并解压文件…";
        var progress = new Progress<int>(p => { if (busy) bar.Value = p; });
        try
        {
            string backup = await Task.Run(() => Package.Run(false, progress));
            installed = true;
            action.Text = "完成";
            status.Text = File.Exists(Path.Combine(Package.Target, "MCP使用说明.txt"))
                ? "安装完成\n打开“AI 接入”可查看 MCP 配置。"
                : "安装完成";
            bar.Value = 100;
            if (backup != null)
                MessageBox.Show(this, "原程序目录中有改动或文件被占用，旧版文件保存在\n" + backup, Text);
            if (desktop.Checked)
            {
                try { Package.Shortcut(); }
                catch (Exception ex) { MessageBox.Show(this, "已安装，未创建桌面快捷方式。\n" + ex.Message, Text); }
            }
        }
        catch (Exception ex)
        {
            status.Text = "未完成安装";
            action.Text = "重试";
            desktop.Enabled = true;
            bar.Value = 0;
            MessageBox.Show(this, ex.Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        finally { busy = false; action.Enabled = true; }
    }

    // Warnings are combinable. Callers can distinguish an installed program
    // with an optional step missing from a failure to install at all.
    const int ShortcutFailed = 8, LaunchFailed = 16, BackupPreserved = 32;

    static int Install(bool shortcut, bool start)
    {
        string backup = Package.Run(false, null);
        int result = backup == null ? 0 : BackupPreserved;
        if (shortcut)
        {
            try { Package.Shortcut(); }
            catch (Exception) { result |= ShortcutFailed; }
        }
        if (start)
        {
            try { Package.Launch(); }
            catch (Exception) { result |= LaunchFailed; }
        }
        return result;
    }

    [STAThread]
    static int Main(string[] args)
    {
        bool gui = args.Length == 0;
        try
        {
            if (!gui && args[0] == "--verify")
            {
                if (args.Length != 1) return 2;
                Package.Run(true, null);
                return 0;
            }
            bool shortcut = false, start = false;
            if (!gui)
            {
                if (args[0] != "--install") return 2;
                foreach (string arg in args.Skip(1))
                {
                    if (arg == "--desktop" && !shortcut) shortcut = true;
                    else if (arg == "--launch" && !start) start = true;
                    else return 2;
                }
            }
            bool first;
            using (var mutex = new Mutex(true, @"Local\Jinju.Search.Setup", out first))
            {
                if (!first) return 1;
                if (!gui) return Install(shortcut, start);
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new Setup());
                return 0;
            }
        }
        catch (InvalidDataException) { return 3; }
        catch (AppInUseException) { return 5; }
        catch (Exception ex)
        {
            if (gui) MessageBox.Show(ex.Message, "无法启动安装程序");
            return 4;
        }
    }
}
