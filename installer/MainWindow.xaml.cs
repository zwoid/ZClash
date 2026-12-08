using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using ZClash.Updating;

namespace ZClashSetup;

public partial class MainWindow : Window
{
    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int val, int size);

    private readonly SetupOptions _opts;
    private ReleaseManifest? _manifest;
    private readonly Dictionary<string, CheckBox> _checks = new();
    private CancellationTokenSource? _cts;
    private bool _busy;

    public MainWindow(SetupOptions opts)
    {
        _opts = opts;
        InitializeComponent();
        SourceInitialized += (_, _) =>
        {
            try { int dark = 1; DwmSetWindowAttribute(new WindowInteropHelper(this).Handle, 20, ref dark, sizeof(int)); } catch { }
        };
        TxtPath.Text = _opts.InstallDir;
        ChkDesktop.IsChecked = _opts.DesktopShortcut;
        ChkLaunch.IsChecked = !_opts.NoLaunch;

        if (UpdateCore.IsInstalledRelease(UpdateCore.AppDirOf(_opts.InstallDir)))
        {
            BtnUninstall.Visibility = Visibility.Visible;
            BtnInstall.Content = "Update / Repair";
        }
        Loaded += async (_, _) => await LoadManifestAsync();
    }

    private async Task LoadManifestAsync()
    {
        try
        {
            _manifest = await UpdateCore.FetchManifestAsync(_opts.ManifestUrl);
            TxtVersion.Text = $"v{_manifest.Version}";
            ModelChecks.Children.Clear();
            _checks.Clear();

            string modelsDir = UpdateCore.ModelsDirOf(_opts.InstallDir);
            foreach (var (key, m) in _manifest.Models)
            {
                bool already = File.Exists(Path.Combine(modelsDir, m.File));
                string suffix = m.Required ? " (required)" : (already ? " (installed)" : "");
                var cb = new CheckBox
                {
                    Content = $"{m.Name}  ·  {UpdateCore.FormatBytes(m.Size)}{suffix}",
                    IsChecked = m.Required || already || _opts.ExtraModels.Contains(key),
                    IsEnabled = !m.Required,
                };
                _checks[key] = cb;
                ModelChecks.Children.Add(cb);
            }

            long baseBytes = (_manifest.Runtime?.Size ?? 0) + (_manifest.Ui?.Size ?? 0) + (_manifest.App?.Size ?? 0);
            TxtStage.Text = "Ready to install.";
            TxtDetail.Text = $"Base layers: {UpdateCore.FormatBytes(baseBytes)} (runtime is downloaded only once).";
            BtnInstall.IsEnabled = true;
        }
        catch (Exception ex)
        {
            TxtVersion.Text = "offline";
            TxtStage.Text = "Could not fetch release manifest from GitHub.";
            TxtDetail.Text = ex.Message;
        }
    }

    private async void OnInstall(object sender, RoutedEventArgs e)
    {
        if (_busy || _manifest == null) return;
        _busy = true;
        _cts = new CancellationTokenSource();
        BtnInstall.IsEnabled = false;
        BtnUninstall.IsEnabled = false;
        BtnCancel.Content = "Cancel";
        foreach (var cb in _checks.Values) cb.IsEnabled = false;

        var wanted = _checks.Where(kv => kv.Value.IsChecked == true).Select(kv => kv.Key).ToList();
        try
        {
            var outcome = await UpdateCore.SyncAsync(
                _opts.InstallDir, _opts.ManifestUrl, wanted,
                runningFromUiExe: false,
                p => Dispatcher.Invoke(() =>
                {
                    TxtStage.Text = p.Stage;
                    Progress.Value = p.Fraction * 100.0;
                    TxtDetail.Text = p.Detail;
                }),
                _cts.Token);

            if (!_opts.NoShortcuts)
            {
                string appDir = UpdateCore.AppDirOf(_opts.InstallDir);
                string uiExe = Path.Combine(appDir, "ZClashUI.exe");
                App.CopyUninstaller(_opts.InstallDir, _manifest.Version);
                WindowsIntegration.CreateShortcut(WindowsIntegration.StartMenuShortcut, uiExe, appDir, "ZClash");
                if (ChkDesktop.IsChecked == true)
                    WindowsIntegration.CreateShortcut(WindowsIntegration.DesktopShortcut, uiExe, appDir, "ZClash");
            }

            Progress.Value = 100;
            TxtStage.Text = "Installation complete!";
            TxtDetail.Text = outcome.Summary;
            BtnCancel.Content = "Close";

            if (ChkLaunch.IsChecked == true)
            {
                string appDir = UpdateCore.AppDirOf(_opts.InstallDir);
                Process.Start(new ProcessStartInfo(Path.Combine(appDir, "ZClashUI.exe")) { WorkingDirectory = appDir, UseShellExecute = true });
                Close();
            }
        }
        catch (OperationCanceledException)
        {
            TxtStage.Text = "Installation cancelled.";
            TxtDetail.Text = "";
        }
        catch (Exception ex)
        {
            TxtStage.Text = "Installation failed.";
            TxtDetail.Text = ex.Message;
        }
        finally
        {
            _busy = false;
            BtnInstall.IsEnabled = true;
            BtnUninstall.IsEnabled = true;
            BtnCancel.Content = "Close";
            foreach (var (key, cb) in _checks)
                if (_manifest?.Models.TryGetValue(key, out var m) == true)
                    cb.IsEnabled = !m.Required;
        }
    }

    private void OnUninstall(object sender, RoutedEventArgs e)
    {
        if (_busy) return;
        string? self = Environment.ProcessPath;
        if (string.IsNullOrEmpty(self)) return;
        Process.Start(new ProcessStartInfo(self, $"--uninstall --install-dir \"{_opts.InstallDir}\"") { UseShellExecute = true });
        Close();
    }

    private void OnClose(object sender, RoutedEventArgs e)
    {
        if (_busy) _cts?.Cancel();
        else Close();
    }
}
