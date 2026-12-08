using System.Diagnostics;
using System.IO;
using System.Windows;
using ZClash.Updating;

namespace ZClashSetup;

public sealed class SetupOptions
{
    public string ManifestUrl { get; set; } = UpdateCore.DefaultManifestUrl;
    public string InstallDir { get; set; } = UpdateCore.DefaultDataDir;
    public bool Silent { get; set; }
    public bool Uninstall { get; set; }
    public bool NoLaunch { get; set; }
    public bool NoShortcuts { get; set; }
    public bool DesktopShortcut { get; set; } = true;
    public List<string> ExtraModels { get; set; } = new();

    public static SetupOptions Parse(string[] args)
    {
        var o = new SetupOptions();
        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i].ToLowerInvariant())
            {
                case "--manifest-url" when i + 1 < args.Length: o.ManifestUrl = args[++i]; break;
                case "--install-dir" when i + 1 < args.Length: o.InstallDir = Path.GetFullPath(args[++i]); break;
                case "--models" when i + 1 < args.Length:
                    o.ExtraModels.AddRange(args[++i].Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
                    break;
                case "--silent": o.Silent = true; break;
                case "--uninstall": o.Uninstall = true; break;
                case "--no-launch": o.NoLaunch = true; break;
                case "--no-shortcuts": o.NoShortcuts = true; break;
                case "--no-desktop": o.DesktopShortcut = false; break;
            }
        }
        return o;
    }
}

public partial class App : Application
{
    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        var opts = SetupOptions.Parse(e.Args);

        if (opts.Uninstall)
        {
            int code = RunUninstall(opts);
            Shutdown(code);
            return;
        }

        if (opts.Silent)
        {
            int code = await RunSilentInstallAsync(opts);
            Shutdown(code);
            return;
        }

        ShutdownMode = ShutdownMode.OnMainWindowClose;
        var win = new MainWindow(opts);
        MainWindow = win;
        win.Show();
    }

    private static async Task<int> RunSilentInstallAsync(SetupOptions opts)
    {
        try
        {
            var outcome = await UpdateCore.SyncAsync(
                opts.InstallDir, opts.ManifestUrl, opts.ExtraModels,
                runningFromUiExe: false, onProgress: null);

            if (!opts.NoShortcuts)
            {
                string appDir = UpdateCore.AppDirOf(opts.InstallDir);
                string uiExe = Path.Combine(appDir, "ZClashUI.exe");
                CopyUninstaller(opts.InstallDir, outcome.Manifest?.Version ?? "1.0.0");
                WindowsIntegration.CreateShortcut(WindowsIntegration.StartMenuShortcut, uiExe, appDir, "ZClash");
                if (opts.DesktopShortcut)
                    WindowsIntegration.CreateShortcut(WindowsIntegration.DesktopShortcut, uiExe, appDir, "ZClash");
            }
            if (!opts.NoLaunch)
            {
                string appDir = UpdateCore.AppDirOf(opts.InstallDir);
                Process.Start(new ProcessStartInfo(Path.Combine(appDir, "ZClashUI.exe")) { WorkingDirectory = appDir, UseShellExecute = true });
            }
            return 0;
        }
        catch (Exception ex)
        {
            try { File.WriteAllText(Path.Combine(opts.InstallDir, "setup_error.log"), ex.ToString()); } catch { }
            return 1;
        }
    }

    public static void CopyUninstaller(string dataDir, string version)
    {
        try
        {
            string? self = Environment.ProcessPath;
            if (string.IsNullOrEmpty(self) || !File.Exists(self)) return;
            string dest = Path.Combine(dataDir, "ZClash-Setup.exe");
            if (!string.Equals(Path.GetFullPath(self), Path.GetFullPath(dest), StringComparison.OrdinalIgnoreCase))
                File.Copy(self, dest, overwrite: true);
            WindowsIntegration.RegisterUninstall(dataDir, version, dest);
        }
        catch { }
    }

    private static int RunUninstall(SetupOptions opts)
    {
        if (!opts.Silent)
        {
            var res = MessageBox.Show(
                $"Remove ZClash from:\n{opts.InstallDir}\n\nYour settings and calibration files will be kept unless you delete the folder manually.",
                "Uninstall ZClash", MessageBoxButton.YesNo, MessageBoxImage.Question);
            if (res != MessageBoxResult.Yes) return 0;
        }
        try
        {
            foreach (var p in Process.GetProcessesByName("ZClashUI"))
                try { p.Kill(entireProcessTree: true); p.WaitForExit(1500); } catch { }

            string appDir = UpdateCore.AppDirOf(opts.InstallDir);
            string modelsDir = UpdateCore.ModelsDirOf(opts.InstallDir);
            if (Directory.Exists(appDir)) Directory.Delete(appDir, true);
            if (Directory.Exists(modelsDir)) Directory.Delete(modelsDir, true);
            if (!opts.NoShortcuts)
                WindowsIntegration.RemoveShortcutsAndRegistry();

            if (!opts.Silent)
                MessageBox.Show("ZClash has been uninstalled.", "Uninstall ZClash", MessageBoxButton.OK, MessageBoxImage.Information);
            return 0;
        }
        catch (Exception ex)
        {
            if (!opts.Silent)
                MessageBox.Show($"Uninstall failed: {ex.Message}", "Uninstall ZClash", MessageBoxButton.OK, MessageBoxImage.Error);
            return 1;
        }
    }
}
