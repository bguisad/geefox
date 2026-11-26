using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace GeeFoxHost
{
    internal static class Program
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern int SetCurrentProcessExplicitAppUserModelID(string appID);

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        private delegate bool EnumWindowsCallback(IntPtr hWnd, IntPtr context);

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsCallback callback, IntPtr context);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder buffer, int maxLength);

        private const int SW_RESTORE = 9;
        private const int SW_SHOW = 5;

        private static IntPtr FindHiddenDesktopWindow(int processId)
        {
            IntPtr result = IntPtr.Zero;
            var title = new StringBuilder(64);
            EnumWindows((hwnd, _) =>
            {
                uint owner;
                GetWindowThreadProcessId(hwnd, out owner);
                if (owner != (uint)processId) return true;
                GetWindowText(hwnd, title, title.Capacity);
                if (!string.Equals(title.ToString(), "GeeFox Desktop", StringComparison.Ordinal)) return true;
                result = hwnd;
                return false;
            }, IntPtr.Zero);
            return result;
        }

        private static bool ActivateExistingProcess(string procName, int excludePid)
        {
            try
            {
                foreach (var p in Process.GetProcessesByName(procName))
                {
                    using (p)
                    {
                        if (p.Id == excludePid) continue;
                        IntPtr hwnd = p.MainWindowHandle;
                        if (hwnd == IntPtr.Zero && procName == "GeeFoxCore") hwnd = FindHiddenDesktopWindow(p.Id);
                        if (hwnd != IntPtr.Zero)
                        {
                            ShowWindow(hwnd, IsIconic(hwnd) ? SW_RESTORE : SW_SHOW);
                            SetForegroundWindow(hwnd);
                            return true;
                        }
                    }
                }
            }
            catch { }
            return false;
        }

        [STAThread]
        private static void Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }
            try { SetCurrentProcessExplicitAppUserModelID("com.geefox.desktop"); } catch { }

            int selfPid = Process.GetCurrentProcess().Id;
            if (ActivateExistingProcess("GeeFoxCore", selfPid))
            {
                return;
            }

            bool createdNew;
            using (var mutex = new Mutex(true, @"Local\GeeFoxDesktopBootHostMutex", out createdNew))
            {
                if (!createdNew)
                {
                    ActivateExistingProcess("GeeFox Desktop", selfPid);
                    return;
                }

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);

                string exeDir = AppDomain.CurrentDomain.BaseDirectory;
                string resourcesDir = Path.Combine(exeDir, "resources");
                string coreExe = Path.Combine(resourcesDir, "GeeFoxCore.exe");
                if (!File.Exists(coreExe)) coreExe = Path.Combine(exeDir, "GeeFoxCore.exe");
                if (!File.Exists(Path.Combine(resourcesDir, "backend", "server.py")))
                {
                    resourcesDir = Path.Combine(Path.GetDirectoryName(coreExe), "resources");
                }
                string logoPath = Path.Combine(resourcesDir, "icon.png");
                if (!File.Exists(logoPath))
                {
                    string altLogo = Path.Combine(exeDir, "icon.png");
                    if (File.Exists(altLogo)) logoPath = altLogo;
                }

                var passthrough = new StringBuilder();
                string userData = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "geefox-desktop");
                const string userDataSwitch = "--user-data-dir=";
                for (int i = 0; i < args.Length; i++)
                {
                    if (passthrough.Length > 0) passthrough.Append(' ');
                    string a = args[i];
                    if (a.StartsWith(userDataSwitch, StringComparison.OrdinalIgnoreCase))
                    {
                        string requested = a.Substring(userDataSwitch.Length);
                        if (Path.IsPathRooted(requested)) userData = Path.GetFullPath(requested);
                    }
                    if (a.IndexOf(' ') >= 0 && !a.StartsWith("\""))
                    {
                        passthrough.Append('"').Append(a.Replace("\"", "\\\"")).Append('"');
                    }
                    else
                    {
                        passthrough.Append(a);
                    }
                }

                using (var form = new BootMainWindow(coreExe, resourcesDir, logoPath, passthrough.ToString(), userData))
                {
                    Application.Run(form);
                }
                GC.KeepAlive(mutex);
            }
        }
    }

    internal sealed class BootMainWindow : Form
    {
        private readonly string _coreExe;
        private readonly string _resourcesDir;
        private readonly string _coreArgs;
        private readonly Image _logo;
        private readonly Font _titleFont;
        private readonly Font _editionFont;
        private readonly Font _statusFont;
        private readonly System.Windows.Forms.Timer _animTimer;
        private readonly Stopwatch _animationClock = new Stopwatch();
        private readonly bool _allowMotion;
        private readonly bool _dark;
        private bool _systemRoundsCorners;

        private Bitmap _brandImage;
        private float _brandScale;
        private TcpListener _tcpListener;
        private Process _coreProc;
        private Process _backendProc;
        private volatile bool _bgStarted;
        private volatile bool _closing;
        private volatile bool _userCancelled;
        private readonly string _bootStatusPath;
        private readonly string _userDataDir;
        private readonly string _backendShutdownToken = Guid.NewGuid().ToString("N");

        private float _targetProgress = 14f;
        private float _displayProgress = 14f;
        private string _statusText = "\u6b63\u5728\u51c6\u5907\u542f\u52a8";

        private Rectangle _minBtnRect;
        private Rectangle _maxBtnRect;
        private Rectangle _closeBtnRect;
        private int _hoverBtn; // 0=none, 1=min, 2=max, 3=close

        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool SystemParametersInfo(uint action, uint param, out int value, uint flags);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hWnd, int attribute, ref int value, int size);

        private const int DwmWindowCornerPreference = 33;
        private const int DwmRoundCorners = 2;
        private const float CornerRadius = 8f;
        private const int WM_NCLBUTTONDOWN = 0xA1;
        private const int HTCAPTION = 0x2;
        private readonly int _backendPort = GetBackendPort();

        public BootMainWindow(string coreExe, string resourcesDir, string logoPath, string coreArgs, string userDataDir)
        {
            _coreExe = coreExe;
            _resourcesDir = resourcesDir;
            _coreArgs = coreArgs;
            _userDataDir = userDataDir;
            _bootStatusPath = Path.Combine(_userDataDir, "boot-stage-" + Guid.NewGuid().ToString("N") + ".txt");
            int animationEnabled;
            _allowMotion = !SystemParametersInfo(0x1042, 0, out animationEnabled, 0) || animationEnabled != 0;
            _dark = UsesDarkTheme();

            if (!string.IsNullOrEmpty(logoPath) && File.Exists(logoPath))
            {
                try { _logo = Image.FromFile(logoPath); } catch { _logo = null; }
            }

            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            _titleFont = new Font("Segoe UI Semibold", 22.5f, FontStyle.Regular, GraphicsUnit.Point);
            _editionFont = new Font("Segoe UI", 22.5f, FontStyle.Regular, GraphicsUnit.Point);
            _statusFont = new Font("Microsoft YaHei UI", 9f, FontStyle.Regular, GraphicsUnit.Point);

            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = true;
            Text = "GeeFox Desktop";
            BackColor = _dark ? Color.FromArgb(25, 30, 41) : Color.FromArgb(246, 248, 252);
            DoubleBuffered = true;
            SetStyle(
                ControlStyles.AllPaintingInWmPaint |
                ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint |
                ControlStyles.ResizeRedraw,
                true);

            float scale = 1f;
            using (var g = CreateGraphics())
            {
                scale = g.DpiX / 96f;
            }

            Rectangle work = Screen.PrimaryScreen.WorkingArea;
            int targetW = Math.Min((int)Math.Round(1440 * scale), Math.Max(800, work.Width - 24));
            int targetH = Math.Min((int)Math.Round(900 * scale), Math.Max(600, work.Height - 24));
            MinimumSize = new Size((int)Math.Round(1024 * scale), (int)Math.Round(680 * scale));
            Bounds = new Rectangle(
                work.Left + (work.Width - targetW) / 2,
                work.Top + (work.Height - targetH) / 2,
                targetW,
                targetH);

            UpdateWindowButtonsLayout(scale);

            _animTimer = new System.Windows.Forms.Timer { Interval = 30 };
            _animTimer.Tick += OnAnimTick;
            if (_allowMotion) _animTimer.Start();
        }

        private bool UsesDarkTheme()
        {
            try
            {
                string preference = File.ReadAllText(Path.Combine(_userDataDir, "window-theme.txt")).Trim();
                if (preference == "dark" || preference == "light") return preference == "dark";
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            try
            {
                object theme = Registry.GetValue(
                    @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                    "AppsUseLightTheme", 1);
                return object.Equals(theme, 0);
            }
            catch { return false; }
        }

        private void UpdateWindowButtonsLayout(float scale)
        {
            int btnSize = (int)Math.Round(31 * scale);
            int gap = (int)Math.Round(2 * scale);
            int top = (int)Math.Round(10 * scale);
            int right = ClientSize.Width - (int)Math.Round(12 * scale);

            _closeBtnRect = new Rectangle(right - btnSize, top, btnSize, btnSize);
            _maxBtnRect = new Rectangle(_closeBtnRect.Left - gap - btnSize, top, btnSize, btnSize);
            _minBtnRect = new Rectangle(_maxBtnRect.Left - gap - btnSize, top, btnSize, btnSize);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int preference = DwmRoundCorners;
            _systemRoundsCorners = DwmSetWindowAttribute(Handle, DwmWindowCornerPreference, ref preference, sizeof(int)) == 0;
            using (var g = CreateGraphics())
            {
                UpdateWindowRegion(g.DpiX / 96f);
            }
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            using (var g = CreateGraphics())
            {
                float scale = g.DpiX / 96f;
                UpdateWindowButtonsLayout(scale);
                UpdateWindowRegion(scale);
            }
        }

        private void UpdateWindowRegion(float scale)
        {
            if (_systemRoundsCorners || WindowState != FormWindowState.Normal)
            {
                if (Region != null) Region = null;
                return;
            }
            if (ClientSize.Width < 1 || ClientSize.Height < 1) return;
            using (var shape = RoundedRect(ClientRectangle, CornerRadius * scale))
            {
                Region = new Region(shape);
            }
        }

        private void EnsureBackgroundWorkersStarted()
        {
            if (_bgStarted) return;
            _bgStarted = true;

            string benchLog = Environment.GetEnvironmentVariable("GEEFOX_BOOT_BENCH_LOG");
            string benchT0 = Environment.GetEnvironmentVariable("GEEFOX_BOOT_T0");
            if (!string.IsNullOrEmpty(benchLog) && !string.IsNullOrEmpty(benchT0))
            {
                long t0;
                if (long.TryParse(benchT0, out t0))
                {
                    long ms = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - t0;
                    try { File.AppendAllText(benchLog, "FIRST_PAINT_MS=" + ms + "\n"); } catch { }
                }
            }

            int controlPort = StartTcpControlServer();

            // Worker 1: Pre-start Python SQLite + Actuator backend immediately in parallel
            var pyThread = new Thread(StartAndMonitorPythonBackend);
            pyThread.IsBackground = true;
            pyThread.Start();

            // Worker 2: Spawn GeeFoxCore.exe strictly OFF the UI thread so the window never freezes!
            // Process.Start holds a process-wide lock for the whole CreateProcess call, and CreateProcess on the
            // 201 MB Electron binary blocks for seconds, so Python must be launched FIRST.
            var coreThread = new Thread(() =>
            {
                try
                {
                    _pythonSpawned.WaitOne();
                    SpawnCoreElectronProcess(controlPort);
                }
                finally { _coreSpawned.Set(); }
            });
            coreThread.IsBackground = true;
            coreThread.Start();
        }

        private readonly ManualResetEvent _pythonSpawned = new ManualResetEvent(false);
        private readonly ManualResetEvent _coreSpawned = new ManualResetEvent(false);

        private static int GetBackendPort()
        {
            int port;
            return int.TryParse(Environment.GetEnvironmentVariable("GEEFOX_DESKTOP_PORT"), out port)
                && port >= 0 && port <= 65535 ? port : 8785;
        }

        private void StartAndMonitorPythonBackend()
        {
            try
            {
                if (_userCancelled) return;
                string serverPy = Path.Combine(_resourcesDir, "backend", "server.py");
                string pythonBin = Path.Combine(_resourcesDir, "python", "python.exe");
                if (!File.Exists(serverPy) || !File.Exists(pythonBin))
                {
                    WriteBackendStage("failed");
                    HostLog("Missing bundled backend or Python in " + _resourcesDir);
                    return;
                }
                string dataDir = ResolveDesktopDataDirectory();
                Directory.CreateDirectory(dataDir);

                var psi = new ProcessStartInfo
                {
                    FileName = pythonBin,
                    Arguments = "-X utf8 -B \"" + serverPy + "\" --port " + _backendPort + " --data-dir \"" + dataDir + "\"",
                    WorkingDirectory = _resourcesDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                psi.EnvironmentVariables["GEEFOX_BACKEND_BOOT_STATUS"] = _bootStatusPath;
                psi.EnvironmentVariables["GEEFOX_DESKTOP_SHUTDOWN_TOKEN"] = _backendShutdownToken;
                psi.EnvironmentVariables["GEEFOX_DESKTOP_OWNER_PID"] = "0";
                psi.EnvironmentVariables["GEEFOX_DESKTOP_OWNER_FILE"] = _bootStatusPath + ".owner";
                psi.EnvironmentVariables["GEEFOX_DESKTOP_HOST_PID"] = Process.GetCurrentProcess().Id.ToString();
                WriteBackendStage("starting");
                SafeUpdateProgress(24f, "\u6b63\u5728\u542f\u52a8\u684c\u9762\u670d\u52a1");
                _backendProc = Process.Start(psi);
                if (_backendProc == null) throw new InvalidOperationException("Python did not start.");
                _pythonSpawned.Set();
                HostLog("python started pid=" + _backendProc.Id);
                _backendProc.WaitForExit();
                if (!_closing) WriteBackendStage("failed");
            }
            catch (Exception ex)
            {
                WriteBackendStage("failed");
                HostLog("python thread error: " + ex);
            }
            finally { _pythonSpawned.Set(); }
        }

        private string ResolveDesktopDataDirectory()
        {
            string marker = Path.Combine(_userDataDir, "data-directory.txt");
            if (!File.Exists(marker)) return Path.Combine(_userDataDir, "data");
            string configured = File.ReadAllText(marker, Encoding.UTF8).Trim();
            if (!Path.IsPathRooted(configured) || !File.Exists(Path.Combine(configured, "desktop.db")))
                throw new IOException("Configured Desktop data directory is unavailable.");
            return Path.GetFullPath(configured);
        }

        private void WriteBackendStage(string stage)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_bootStatusPath));
                File.WriteAllText(_bootStatusPath, stage + "|0", new UTF8Encoding(false));
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private void HostLog(string msg)
        {
            try
            {
                Directory.CreateDirectory(_userDataDir);
                File.AppendAllText(Path.Combine(_userDataDir, "host.log"), DateTime.Now.ToString("HH:mm:ss.fff") + " " + msg + "\r\n");
            }
            catch { }
        }

        private void SpawnCoreElectronProcess(int controlPort)
        {
            if (_closing) return;
            if (string.IsNullOrEmpty(_coreExe) || !File.Exists(_coreExe))
            {
                SafeUpdateProgress(100f, "\u672a\u627e\u5230 GeeFoxCore.exe");
                return;
            }

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = _coreExe,
                    Arguments = _coreArgs ?? "",
                    WorkingDirectory = Path.GetDirectoryName(_coreExe),
                    UseShellExecute = false,
                };
                if (controlPort > 0)
                {
                    psi.EnvironmentVariables["GEEFOX_HOST_PORT"] = controlPort.ToString();
                }
                psi.EnvironmentVariables["GEEFOX_HOST_PID"] = Process.GetCurrentProcess().Id.ToString();
                psi.EnvironmentVariables["GEEFOX_BACKEND_BOOT_STATUS"] = _bootStatusPath;
                psi.EnvironmentVariables["GEEFOX_DESKTOP_SHUTDOWN_TOKEN"] = _backendShutdownToken;

                try
                {
                    var worker = _backendProc;
                    if (worker != null && !worker.HasExited)
                    {
                        psi.EnvironmentVariables["GEEFOX_NATIVE_BACKEND_PID"] = worker.Id.ToString();
                        psi.EnvironmentVariables["GEEFOX_NATIVE_BACKEND_STARTED"] = worker.StartTime.ToFileTimeUtc().ToString();
                    }
                }
                catch (InvalidOperationException) { }
                catch (System.ComponentModel.Win32Exception) { }

                SafeUpdateProgress(34f, "\u6b63\u5728\u542f\u52a8 Core");
                HostLog("spawning core");
                _coreProc = Process.Start(psi);
                if (_coreProc == null) throw new InvalidOperationException("Core did not start.");
                _coreSpawned.Set();
                if (_coreProc != null)
                {
                    if (_userCancelled)
                    {
                        try { _coreProc.Kill(); } catch { }
                        return;
                    }
                    _coreProc.WaitForExit();
                    if (!_closing && _coreProc.ExitCode != 0)
                    {
                        HostLog("core exited during startup, code=" + _coreProc.ExitCode);
                        SafeUpdateProgress(100f, "Core \u542f\u52a8\u5931\u8d25");
                    }
                    else if (!_closing) SafeClose();
                }
            }
            catch (Exception ex)
            {
                HostLog("core startup error: " + ex);
                if (!_closing) SafeUpdateProgress(100f, "Core \u542f\u52a8\u5931\u8d25");
            }
        }

        private int StartTcpControlServer()
        {
            try
            {
                _tcpListener = new TcpListener(IPAddress.Loopback, 0);
                _tcpListener.Start();
                int port = ((IPEndPoint)_tcpListener.LocalEndpoint).Port;
                var acceptThread = new Thread(() =>
                {
                    try
                    {
                        while (!_closing)
                        {
                            TcpClient client = _tcpListener.AcceptTcpClient();
                            var handler = new Thread(() => HandleControlClient(client));
                            handler.IsBackground = true;
                            handler.Start();
                        }
                    }
                    catch { }
                });
                acceptThread.IsBackground = true;
                acceptThread.Start();
                return port;
            }
            catch
            {
                return 0;
            }
        }

        private void HandleControlClient(TcpClient client)
        {
            try
            {
                client.ReceiveTimeout = 1200;
                client.SendTimeout = 1200;
                using (client)
                using (var stream = client.GetStream())
                using (var reader = new StreamReader(stream, Encoding.UTF8))
                using (var writer = new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true })
                {
                    string line;
                    while ((line = reader.ReadLine()) != null)
                    {
                        string prefix = _backendShutdownToken + "|";
                        if (!line.StartsWith(prefix, StringComparison.Ordinal)) return;
                        line = line.Substring(prefix.Length).Trim();

                        if (line.Equals("GET_BOUNDS", StringComparison.OrdinalIgnoreCase))
                        {
                            string resp = GetCurrentBoundsString();
                            writer.WriteLine(resp);
                        }
                        else if (line.StartsWith("PROGRESS:", StringComparison.OrdinalIgnoreCase))
                        {
                            string payload = line.Substring("PROGRESS:".Length);
                            var parts = payload.Split(new[] { '|' }, 2);
                            float pct;
                            if (float.TryParse(parts[0], out pct))
                            {
                                string txt = parts.Length > 1 ? parts[1].Trim() : null;
                                SafeUpdateProgress(pct, txt);
                            }
                            writer.WriteLine("OK");
                        }
                        else if (line.Equals("CLOSE", StringComparison.OrdinalIgnoreCase))
                        {
                            writer.WriteLine("OK");
                            SafeClose();
                            return;
                        }
                    }
                }
            }
            catch { }
        }

        private string GetCurrentBoundsString()
        {
            if (_closing || IsDisposed) return "BOUNDS:100,80,1440,900,0";
            try
            {
                string result = null;
                Invoke((Action)(() =>
                {
                    bool max = WindowState == FormWindowState.Maximized;
                    Rectangle b = max ? RestoreBounds : Bounds;
                    result = string.Format("BOUNDS:{0},{1},{2},{3},{4}", b.Left, b.Top, b.Width, b.Height, max ? 1 : 0);
                }));
                return result ?? "BOUNDS:100,80,1440,900,0";
            }
            catch
            {
                return "BOUNDS:100,80,1440,900,0";
            }
        }

        private void SafeUpdateProgress(float pct, string text)
        {
            if (_closing || IsDisposed) return;
            try
            {
                BeginInvoke((Action)(() =>
                {
                    if (float.IsNaN(pct) || pct < _targetProgress) return;
                    _targetProgress = Math.Min(100f, pct);
                    if (!string.IsNullOrEmpty(text))
                    {
                        _statusText = text;
                    }
                    if (!_allowMotion) _displayProgress = _targetProgress;
                    Invalidate();
                }));
            }
            catch { }
        }

        private void SafeClose()
        {
            if (_closing || IsDisposed) return;
            _closing = true;
            try { if (_tcpListener != null) _tcpListener.Stop(); } catch { }
            try
            {
                BeginInvoke((Action)(() =>
                {
                    _animTimer.Stop();
                    Close();
                }));
            }
            catch { }
        }

        private void CancelAndExitFromUser()
        {
            _userCancelled = true;
            _closing = true;
            Hide();
            var cleanup = new Thread(() =>
            {
                try { if (_tcpListener != null) _tcpListener.Stop(); } catch { }
                if (_bgStarted)
                {
                    _pythonSpawned.WaitOne();
                    _coreSpawned.WaitOne();
                }
                try { if (_coreProc != null && !_coreProc.HasExited) _coreProc.Kill(); } catch { }
                try { if (_backendProc != null && !_backendProc.HasExited) _backendProc.Kill(); } catch { }
                Environment.Exit(0);
            });
            cleanup.IsBackground = true;
            cleanup.Start();
        }

        private void OnAnimTick(object sender, EventArgs e)
        {
            float remaining = _targetProgress - _displayProgress;
            if (remaining > 0)
                _displayProgress += Math.Min(remaining, Math.Max(.42f, remaining * .14f));
            Invalidate();
            if (_displayProgress >= 100f && _animationClock.ElapsedMilliseconds >= 600)
                _animTimer.Stop();
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            int nextHover = 0;
            if (_closeBtnRect.Contains(e.Location)) nextHover = 3;
            else if (_maxBtnRect.Contains(e.Location)) nextHover = 2;
            else if (_minBtnRect.Contains(e.Location)) nextHover = 1;

            if (nextHover != _hoverBtn)
            {
                _hoverBtn = nextHover;
                Cursor = nextHover > 0 ? Cursors.Hand : Cursors.Default;
                Invalidate();
            }
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            if (_hoverBtn != 0)
            {
                _hoverBtn = 0;
                Cursor = Cursors.Default;
                Invalidate();
            }
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button != MouseButtons.Left) return;

            if (_minBtnRect.Contains(e.Location))
            {
                WindowState = FormWindowState.Minimized;
                return;
            }
            if (_maxBtnRect.Contains(e.Location))
            {
                WindowState = WindowState == FormWindowState.Maximized
                    ? FormWindowState.Normal
                    : FormWindowState.Maximized;
                return;
            }
            if (_closeBtnRect.Contains(e.Location))
            {
                CancelAndExitFromUser();
                return;
            }

            if (e.Clicks == 2 && e.Y < 56)
            {
                WindowState = WindowState == FormWindowState.Maximized
                    ? FormWindowState.Normal
                    : FormWindowState.Maximized;
                return;
            }

            ReleaseCapture();
            SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
        }

        private Bitmap GetBrandImage(float scale, Color fg, Color edition)
        {
            if (_brandImage != null && _brandScale == scale) return _brandImage;
            if (_brandImage != null) _brandImage.Dispose();

            int logoSize = (int)Math.Round(92f * scale);
            int width = (int)Math.Ceiling(340f * scale);
            var bmp = new Bitmap(width, logoSize + (int)Math.Ceiling(56f * scale), PixelFormat.Format32bppPArgb);
            bmp.SetResolution(scale * 96f, scale * 96f);
            using (var g = Graphics.FromImage(bmp))
            using (var titleBrush = new SolidBrush(fg))
            using (var editionBrush = new SolidBrush(edition))
            using (var format = StringFormat.GenericTypographic)
            {
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                if (_logo != null)
                {
                    int shadowOffset = Math.Max(1, (int)Math.Round(scale));
                    var logoBounds = new Rectangle((width - logoSize) / 2, shadowOffset, logoSize, logoSize);
                    if (!_dark) DrawLogoShadow(g, new Rectangle(logoBounds.X, 0, logoSize, logoSize));
                    g.DrawImage(_logo, logoBounds);
                }

                SizeF name = g.MeasureString("GeeFox", _titleFont, int.MaxValue, format);
                SizeF suffix = g.MeasureString("Desktop", _editionFont, int.MaxValue, format);
                float gap = 7f * scale;
                float x = (width - name.Width - suffix.Width - gap) / 2f;
                float y = logoSize + 15f * scale + (38f * scale - name.Height) / 2f;
                g.DrawString("GeeFox", _titleFont, titleBrush, x, y, format);
                g.DrawString("Desktop", _editionFont, editionBrush, x + name.Width + gap, y, format);
            }
            _brandScale = scale;
            _brandImage = bmp;
            return _brandImage;
        }

        private void DrawLogoShadow(Graphics g, Rectangle bounds)
        {
            using (var tint = new ImageAttributes())
            {
                tint.SetColorMatrix(new ColorMatrix(new[]
                {
                    new[] { 0f, 0f, 0f, 0f, 0f },
                    new[] { 0f, 0f, 0f, 0f, 0f },
                    new[] { 0f, 0f, 0f, 0f, 0f },
                    new[] { 0f, 0f, 0f, 0.25f, 0f },
                    new[] { 55f / 255f, 72f / 255f, 108f / 255f, 0f, 1f }
                }));
                g.DrawImage(_logo, bounds, 0, 0, _logo.Width, _logo.Height, GraphicsUnit.Pixel, tint);
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            float scale = g.DpiX / 96f;
            int w = ClientSize.Width;
            int h = ClientSize.Height;
            if (w < 1 || h < 1) return;
            g.SmoothingMode = SmoothingMode.AntiAlias;

            if (!_systemRoundsCorners && WindowState == FormWindowState.Normal)
            {
                using (var border = RoundedRect(new RectangleF(.5f, .5f, w - 1f, h - 1f), CornerRadius * scale))
                using (var borderPen = new Pen(_dark ? Color.FromArgb(53, 61, 79) : Color.FromArgb(212, 220, 234)))
                {
                    g.DrawPath(borderPen, border);
                }
            }

            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;

            Color fg = _dark ? Color.FromArgb(238, 243, 253) : Color.FromArgb(24, 34, 53);
            Color edition = _dark ? Color.FromArgb(159, 172, 191) : Color.FromArgb(91, 106, 129);
            Color muted = _dark ? Color.FromArgb(187, 198, 217) : Color.FromArgb(69, 83, 106);
            Color accent = _dark ? Color.FromArgb(140, 171, 255) : Color.FromArgb(36, 89, 232);
            Color track = _dark ? Color.FromArgb(47, 55, 72) : Color.FromArgb(227, 232, 240);

            DrawWinControlButtons(g, scale, fg, muted);

            // Keep the brand and progress layout aligned with the Electron startup page.
            int logoSize = (int)Math.Round(92f * scale);
            float trackH = 5f * scale;
            float stackW = Math.Min(340f * scale, Math.Max(trackH, w - 40f * scale));
            float totalStackH = logoSize + 124f * scale;
            float stackTop = (h - totalStackH) / 2f - 16f * scale;
            float trackY = stackTop + logoSize + 77f * scale;
            var trackRect = new RectangleF((w - stackW) / 2f, trackY, stackW, trackH);

            if (!_animationClock.IsRunning) _animationClock.Start();
            float seconds = (float)_animationClock.Elapsed.TotalSeconds;
            float reveal = _allowMotion ? Math.Min(1f, seconds / .6f) : 1f;
            float remainingReveal = 1f - reveal;
            float offset = remainingReveal * remainingReveal * remainingReveal;

            Bitmap brand = GetBrandImage(scale, fg, edition);
            int brandX = (w - brand.Width) / 2;
            int brandY = (int)Math.Round(stackTop + 7f * scale * offset);
            if (offset == 0f)
            {
                g.DrawImageUnscaled(brand, brandX, brandY);
            }
            else
            {
                using (var opacity = new ImageAttributes())
                {
                    opacity.SetColorMatrix(new ColorMatrix { Matrix33 = 1f - .5f * offset });
                    g.DrawImage(brand, new Rectangle(brandX, brandY, brand.Width, brand.Height),
                        0, 0, brand.Width, brand.Height, GraphicsUnit.Pixel, opacity);
                }
            }

            bool loading = _targetProgress < 100f;
            DrawProgress(g, trackRect, track, accent, loading && _allowMotion, seconds);
            DrawStatus(g, trackRect, scale, muted, accent, loading, seconds);

            // Start background workers ONLY AFTER Frame #1 has finished drawing!
            EnsureBackgroundWorkersStarted();
        }

        private void DrawProgress(Graphics g, RectangleF trackRect, Color track, Color accent, bool shine, float seconds)
        {
            float radius = trackRect.Height / 2f;
            using (var trackPath = RoundedRect(trackRect, radius))
            using (var trackBrush = new SolidBrush(track))
            {
                g.FillPath(trackBrush, trackPath);
            }

            float fillW = Math.Max(trackRect.Height, trackRect.Width * _displayProgress / 100f);
            var fillRect = new RectangleF(trackRect.X, trackRect.Y, fillW, trackRect.Height);
            using (var fillPath = RoundedRect(fillRect, radius))
            using (var fillBrush = new SolidBrush(accent))
            {
                g.FillPath(fillBrush, fillPath);
                if (!shine) return;

                float travel = (seconds % 1.2f) / 1.2f;
                var sheenRect = new RectangleF(fillRect.X + fillW * (2f * travel - 1f),
                    fillRect.Y, fillW, fillRect.Height);
                using (var sheen = new LinearGradientBrush(sheenRect, Color.Transparent, Color.White, LinearGradientMode.Horizontal))
                {
                    sheen.InterpolationColors = new ColorBlend
                    {
                        Positions = new[] { 0f, .5f, 1f },
                        Colors = new[] { Color.Transparent, Color.FromArgb(115, 255, 255, 255), Color.Transparent }
                    };
                    var clip = g.Save();
                    g.SetClip(fillPath);
                    g.FillRectangle(sheen, sheenRect);
                    g.Restore(clip);
                }
            }
        }

        private void DrawStatus(Graphics g, RectangleF trackRect, float scale, Color muted, Color accent, bool loading, float seconds)
        {
            float rowY = trackRect.Bottom + 20f * scale;
            float rowHeight = 22f * scale;
            bool showDots = loading && trackRect.Width >= 40f * scale;
            float dotsWidth = showDots ? 21.5f * scale : 0f;
            float statusWidth = Math.Min(450f * scale, ClientSize.Width - 40f * scale);
            float textWidth = Math.Min(g.MeasureString(_statusText, _statusFont).Width, statusWidth - dotsWidth);
            float left = (ClientSize.Width - textWidth - dotsWidth) / 2f;
            using (var mutedBrush = new SolidBrush(muted))
            using (var format = new StringFormat { LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap })
            {
                g.DrawString(_statusText, _statusFont, mutedBrush, new RectangleF(left, rowY, textWidth, rowHeight), format);
            }

            if (!showDots) return;
            for (int i = 0; i < 3; i++)
            {
                float phase = (Math.Max(0f, seconds - i * .2f) % 1.2f) / 1.2f;
                float pulse = _allowMotion ? Math.Max(0f, 1f - Math.Abs(phase - .4f) / .4f) : 0f;
                float dotSize = 3.5f * scale * (.85f + .3f * pulse);
                float dotX = left + textWidth + (5f + 1.75f + 6.5f * i) * scale;
                float opacity = _allowMotion ? .25f + .7f * pulse : .35f;
                using (var dot = new SolidBrush(Color.FromArgb((int)(255 * opacity), accent)))
                {
                    g.FillEllipse(dot, dotX - dotSize / 2f, rowY + (rowHeight - dotSize) / 2f, dotSize, dotSize);
                }
            }
        }

        private void DrawWinControlButtons(Graphics g, float scale, Color fg, Color muted)
        {
            if (_hoverBtn == 1 || _hoverBtn == 2)
            {
                Rectangle r = _hoverBtn == 1 ? _minBtnRect : _maxBtnRect;
                using (var hb = new SolidBrush(Color.FromArgb(36, 128, 144, 176)))
                using (var hp = RoundedRect(r, 7f * scale))
                {
                    g.FillPath(hb, hp);
                }
            }
            else if (_hoverBtn == 3)
            {
                using (var hb = new SolidBrush(_dark ? Color.FromArgb(65, 45, 42) : Color.FromArgb(250, 238, 235)))
                using (var hp = RoundedRect(_closeBtnRect, 7f * scale))
                {
                    g.FillPath(hb, hp);
                }
            }

            float stroke = Math.Max(1.3f, 1.45f * scale);
            using (var minPen = new Pen(_hoverBtn == 1 ? fg : muted, stroke))
            {
                int w = (int)Math.Round(11 * scale);
                int cx = _minBtnRect.Left + (_minBtnRect.Width - w) / 2;
                int cy = _minBtnRect.Top + _minBtnRect.Height / 2;
                g.DrawLine(minPen, cx, cy, cx + w, cy);
            }

            using (var maxPen = new Pen(_hoverBtn == 2 ? fg : muted, stroke))
            {
                int s = (int)Math.Round(10 * scale);
                var box = new RectangleF(
                    _maxBtnRect.Left + (_maxBtnRect.Width - s) / 2f,
                    _maxBtnRect.Top + (_maxBtnRect.Height - s) / 2f,
                    s,
                    s);
                using (var bp = RoundedRect(box, 1.8f * scale))
                {
                    g.DrawPath(maxPen, bp);
                }
            }

            Color danger = _dark ? Color.FromArgb(246, 170, 162) : Color.FromArgb(167, 58, 50);
            using (var closePen = new Pen(_hoverBtn == 3 ? danger : muted, stroke))
            {
                int s = (int)Math.Round(10 * scale);
                float x1 = _closeBtnRect.Left + (_closeBtnRect.Width - s) / 2f;
                float y1 = _closeBtnRect.Top + (_closeBtnRect.Height - s) / 2f;
                g.DrawLine(closePen, x1, y1, x1 + s, y1 + s);
                g.DrawLine(closePen, x1 + s, y1, x1, y1 + s);
            }
        }

        private static GraphicsPath RoundedRect(RectangleF r, float radius)
        {
            float d = Math.Min(radius * 2f, Math.Min(r.Width, r.Height));
            var path = new GraphicsPath();
            if (d <= 0.1f)
            {
                path.AddRectangle(r);
                return path;
            }
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                try { if (_tcpListener != null) _tcpListener.Stop(); } catch { }
                if (_animTimer != null) _animTimer.Dispose();
                if (_brandImage != null) _brandImage.Dispose();
                if (_titleFont != null) _titleFont.Dispose();
                if (_editionFont != null) _editionFont.Dispose();
                if (_statusFont != null) _statusFont.Dispose();
                if (_logo != null) _logo.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
