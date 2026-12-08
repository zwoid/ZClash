using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ZClash.Updating;

public sealed class AssetInfo
{
    [JsonPropertyName("version")] public string Version { get; set; } = "";
    [JsonPropertyName("url")] public string Url { get; set; } = "";
    [JsonPropertyName("sha256")] public string Sha256 { get; set; } = "";
    [JsonPropertyName("size")] public long Size { get; set; }
}

public sealed class ModelAssetInfo
{
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("file")] public string File { get; set; } = "";
    [JsonPropertyName("required")] public bool Required { get; set; }
    [JsonPropertyName("url")] public string Url { get; set; } = "";
    [JsonPropertyName("sha256")] public string Sha256 { get; set; } = "";
    [JsonPropertyName("size")] public long Size { get; set; }
}

public sealed class ReleaseManifest
{
    [JsonPropertyName("schema")] public int Schema { get; set; } = 1;
    [JsonPropertyName("version")] public string Version { get; set; } = "";
    [JsonPropertyName("repo")] public string Repo { get; set; } = "";
    [JsonPropertyName("published_at")] public string PublishedAt { get; set; } = "";
    [JsonPropertyName("runtime")] public AssetInfo? Runtime { get; set; }
    [JsonPropertyName("ui")] public AssetInfo? Ui { get; set; }
    [JsonPropertyName("app")] public AssetInfo? App { get; set; }
    [JsonPropertyName("models")] public Dictionary<string, ModelAssetInfo> Models { get; set; } = new();
}

public sealed class InstalledState
{
    [JsonPropertyName("manifest_url")] public string ManifestUrl { get; set; } = "";
    [JsonPropertyName("runtime_version")] public string RuntimeVersion { get; set; } = "";
    [JsonPropertyName("runtime_sha256")] public string RuntimeSha256 { get; set; } = "";
    [JsonPropertyName("ui_version")] public string UiVersion { get; set; } = "";
    [JsonPropertyName("ui_sha256")] public string UiSha256 { get; set; } = "";
    [JsonPropertyName("app_version")] public string AppVersion { get; set; } = "";
    [JsonPropertyName("app_sha256")] public string AppSha256 { get; set; } = "";
}

public readonly record struct UpdateProgress(string Stage, double Fraction, string Detail);

public sealed class UpdateOutcome
{
    public bool UpdatedAnything { get; init; }
    public bool UiRestartRequired { get; init; }
    public string Summary { get; init; } = "";
    public ReleaseManifest? Manifest { get; init; }
}

public sealed class UpdateCheckResult
{
    public ReleaseManifest Manifest { get; init; } = new();
    public bool HasUpdate { get; init; }
    public long DownloadBytes { get; init; }
    public List<string> Parts { get; init; } = new();
}

public static class UpdateCore
{
    public static string DefaultRepo =>
        typeof(UpdateCore).Assembly
            .GetCustomAttributes(typeof(System.Reflection.AssemblyMetadataAttribute), false)
            .OfType<System.Reflection.AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == "ZClashRepo")?.Value
        is { Length: > 0 } meta ? meta : "zwoid/ZClash";

    public static string DefaultManifestUrl =>
        Environment.GetEnvironmentVariable("ZCLASH_MANIFEST_URL") is { Length: > 0 } env
            ? env
            : $"https://github.com/{DefaultRepo}/releases/latest/download/manifest.json";

    public static string DefaultDataDir =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ZClash");

    public static string AppDirOf(string dataDir) => Path.Combine(dataDir, "app");
    public static string ModelsDirOf(string dataDir) => Path.Combine(dataDir, "models");
    public static string StatePathOf(string appDir) => Path.Combine(appDir, "installed.json");

    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        WriteIndented = true,
        PropertyNameCaseInsensitive = true,
    };

    private static readonly HttpClient Http = CreateHttp();

    private static HttpClient CreateHttp()
    {
        var handler = new HttpClientHandler { AllowAutoRedirect = true };
        var client = new HttpClient(handler) { Timeout = TimeSpan.FromMinutes(20) };
        client.DefaultRequestHeaders.UserAgent.ParseAdd("ZClash-Updater/1.0");
        return client;
    }

    public static bool IsInstalledRelease(string appDir) =>
        File.Exists(Path.Combine(appDir, "release.flag"));

    public static InstalledState LoadState(string appDir)
    {
        string path = StatePathOf(appDir);
        if (!File.Exists(path)) return new InstalledState();
        try
        {
            return JsonSerializer.Deserialize<InstalledState>(File.ReadAllText(path), JsonOpts) ?? new InstalledState();
        }
        catch
        {
            return new InstalledState();
        }
    }

    public static void SaveState(string appDir, InstalledState state)
    {
        Directory.CreateDirectory(appDir);
        string path = StatePathOf(appDir);
        string tmp = path + ".tmp";
        File.WriteAllText(tmp, JsonSerializer.Serialize(state, JsonOpts));
        File.Move(tmp, path, overwrite: true);
    }

    public static async Task<ReleaseManifest> FetchManifestAsync(string url, CancellationToken ct = default)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(12));
        using var resp = await Http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, cts.Token);
        resp.EnsureSuccessStatusCode();
        await using var stream = await resp.Content.ReadAsStreamAsync(cts.Token);
        var manifest = await JsonSerializer.DeserializeAsync<ReleaseManifest>(stream, JsonOpts, cts.Token);
        if (manifest == null || manifest.App == null)
            throw new InvalidDataException("manifest.json is missing required fields.");
        return manifest;
    }

    public static async Task<string> DownloadAndVerifyAsync(
        string url, string expectedSha256, long expectedSize, string destFile,
        string stageLabel, Action<UpdateProgress>? onProgress, CancellationToken ct)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(destFile)!);
        string tmp = destFile + ".download";
        if (File.Exists(tmp)) File.Delete(tmp);

        using var resp = await Http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, ct);
        resp.EnsureSuccessStatusCode();
        long total = resp.Content.Headers.ContentLength ?? expectedSize;

        using var hasher = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        await using (var src = await resp.Content.ReadAsStreamAsync(ct))
        await using (var dst = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 16, true))
        {
            var buf = new byte[1 << 16];
            long done = 0;
            int n;
            var lastReport = DateTime.UtcNow;
            while ((n = await src.ReadAsync(buf, ct)) > 0)
            {
                await dst.WriteAsync(buf.AsMemory(0, n), ct);
                hasher.AppendData(buf, 0, n);
                done += n;
                var now = DateTime.UtcNow;
                if ((now - lastReport).TotalMilliseconds >= 80 || (total > 0 && done >= total))
                {
                    lastReport = now;
                    double frac = total > 0 ? Math.Clamp((double)done / total, 0.0, 1.0) : 0.0;
                    string detail = total > 0
                        ? $"{FormatBytes(done)} / {FormatBytes(total)}"
                        : FormatBytes(done);
                    onProgress?.Invoke(new UpdateProgress(stageLabel, frac, detail));
                }
            }
        }

        string actual = Convert.ToHexString(hasher.GetHashAndReset()).ToLowerInvariant();
        if (!string.IsNullOrWhiteSpace(expectedSha256) &&
            !string.Equals(actual, expectedSha256.Trim(), StringComparison.OrdinalIgnoreCase))
        {
            TryDelete(tmp);
            throw new InvalidDataException($"SHA-256 mismatch for {stageLabel} (expected {expectedSha256[..Math.Min(12, expectedSha256.Length)]}, got {actual[..12]}).");
        }

        File.Move(tmp, destFile, overwrite: true);
        return actual;
    }

    public static void ExtractZipSafe(string zipPath, string destDir, Action<UpdateProgress>? onProgress, string stageLabel)
    {
        Directory.CreateDirectory(destDir);
        string rootFull = Path.GetFullPath(destDir);
        if (!rootFull.EndsWith(Path.DirectorySeparatorChar)) rootFull += Path.DirectorySeparatorChar;

        using var zip = ZipFile.OpenRead(zipPath);
        long total = zip.Entries.Sum(e => e.Length);
        long done = 0;
        int count = 0;
        foreach (var entry in zip.Entries)
        {
            string target = Path.GetFullPath(Path.Combine(destDir, entry.FullName));
            if (!target.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase))
                continue;
            if (entry.FullName.EndsWith('/') || entry.FullName.EndsWith('\\'))
            {
                Directory.CreateDirectory(target);
                continue;
            }
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            entry.ExtractToFile(target, overwrite: true);
            done += entry.Length;
            count++;
            if (count % 25 == 0 || done >= total)
            {
                double frac = total > 0 ? Math.Clamp((double)done / total, 0.0, 1.0) : 1.0;
                onProgress?.Invoke(new UpdateProgress(stageLabel, frac, $"{(int)(frac * 100)}%"));
            }
        }
    }

    public static void ReplaceDirectory(string sourceDir, string targetDir)
    {
        if (Directory.Exists(targetDir))
        {
            string oldDir = targetDir + ".old";
            if (Directory.Exists(oldDir)) Directory.Delete(oldDir, true);
            Directory.Move(targetDir, oldDir);
            try
            {
                Directory.Move(sourceDir, targetDir);
                try { Directory.Delete(oldDir, true); } catch { }
            }
            catch
            {
                if (!Directory.Exists(targetDir) && Directory.Exists(oldDir))
                    Directory.Move(oldDir, targetDir);
                throw;
            }
        }
        else
        {
            Directory.Move(sourceDir, targetDir);
        }
    }

    public static async Task<UpdateCheckResult> CheckUpdateAsync(
        string dataDir, string manifestUrl, CancellationToken ct = default)
    {
        string appDir = AppDirOf(dataDir);
        string modelsDir = ModelsDirOf(dataDir);
        var manifest = await FetchManifestAsync(manifestUrl, ct);
        var state = LoadState(appDir);
        var parts = new List<string>();
        long bytes = 0;

        if (manifest.Runtime is { Url.Length: > 0 } rt)
        {
            if (!File.Exists(Path.Combine(appDir, "python", "python.exe")) || !SameHash(state.RuntimeSha256, rt.Sha256))
            {
                parts.Add($"runtime {rt.Version}");
                bytes += Math.Max(0, rt.Size);
            }
        }
        if (manifest.App is { Url.Length: > 0 } app)
        {
            if (!File.Exists(Path.Combine(appDir, "tools", "backend.py")) || !SameHash(state.AppSha256, app.Sha256))
            {
                parts.Add($"app v{app.Version}");
                bytes += Math.Max(0, app.Size);
            }
        }
        if (manifest.Ui is { Url.Length: > 0 } ui)
        {
            if (!File.Exists(Path.Combine(appDir, "ZClashUI.exe")) || !SameHash(state.UiSha256, ui.Sha256))
            {
                parts.Add($"UI v{ui.Version}");
                bytes += Math.Max(0, ui.Size);
            }
        }
        foreach (var (k, m) in manifest.Models)
        {
            if (!m.Required || string.IsNullOrWhiteSpace(m.Url) || string.IsNullOrWhiteSpace(m.File)) continue;
            string dest = Path.Combine(modelsDir, m.File);
            if (!ModelIsCurrent(dest, m))
            {
                parts.Add($"model {m.Name}");
                bytes += Math.Max(0, m.Size);
            }
        }

        return new UpdateCheckResult
        {
            Manifest = manifest,
            HasUpdate = parts.Count > 0,
            DownloadBytes = bytes,
            Parts = parts,
        };
    }

    public static async Task<UpdateOutcome> SyncAsync(
        string dataDir,
        string manifestUrl,
        IEnumerable<string>? wantedModels,
        bool runningFromUiExe,
        Action<UpdateProgress>? onProgress,
        CancellationToken ct = default)
    {
        string appDir = AppDirOf(dataDir);
        string modelsDir = ModelsDirOf(dataDir);
        string tempDir = Path.Combine(dataDir, "_tmp");
        Directory.CreateDirectory(appDir);
        Directory.CreateDirectory(modelsDir);
        Directory.CreateDirectory(tempDir);

        onProgress?.Invoke(new UpdateProgress("Checking for updates...", 0.0, manifestUrl));
        var manifest = await FetchManifestAsync(manifestUrl, ct);
        var state = LoadState(appDir);
        state.ManifestUrl = manifestUrl;

        bool updated = false;
        bool uiUpdated = false;
        var notes = new List<string>();

        if (manifest.Runtime is { Url.Length: > 0 } rt)
        {
            string pyExe = Path.Combine(appDir, "python", "python.exe");
            bool needRt = !File.Exists(pyExe) || !SameHash(state.RuntimeSha256, rt.Sha256);
            if (needRt)
            {
                string zip = Path.Combine(tempDir, "runtime.zip");
                await DownloadAndVerifyAsync(rt.Url, rt.Sha256, rt.Size, zip, $"Downloading Python runtime ({rt.Version})...", onProgress, ct);
                string stage = Path.Combine(tempDir, "runtime_stage");
                if (Directory.Exists(stage)) Directory.Delete(stage, true);
                ExtractZipSafe(zip, stage, onProgress, "Unpacking Python runtime...");
                string extractedPy = Directory.Exists(Path.Combine(stage, "python")) ? Path.Combine(stage, "python") : stage;
                ReplaceDirectory(extractedPy, Path.Combine(appDir, "python"));
                TryDelete(zip);
                TryDeleteDir(stage);
                state.RuntimeVersion = rt.Version;
                state.RuntimeSha256 = rt.Sha256;
                SaveState(appDir, state);
                updated = true;
                notes.Add($"runtime {rt.Version}");
            }
        }

        if (manifest.App is { Url.Length: > 0 } app)
        {
            bool needApp = !File.Exists(Path.Combine(appDir, "tools", "backend.py"))
                           || !SameHash(state.AppSha256, app.Sha256);
            if (needApp)
            {
                string zip = Path.Combine(tempDir, "app.zip");
                await DownloadAndVerifyAsync(app.Url, app.Sha256, app.Size, zip, $"Downloading app v{app.Version}...", onProgress, ct);
                string stage = Path.Combine(tempDir, "app_stage");
                if (Directory.Exists(stage)) Directory.Delete(stage, true);
                ExtractZipSafe(zip, stage, onProgress, $"Installing app v{app.Version}...");

                foreach (string sub in new[] { "tools", "crmem", "gamedata" })
                {
                    string srcSub = Path.Combine(stage, sub);
                    if (Directory.Exists(srcSub))
                        ReplaceDirectory(srcSub, Path.Combine(appDir, sub));
                }
                string srcRf = Path.Combine(stage, "royale", "rf");
                if (Directory.Exists(srcRf))
                {
                    Directory.CreateDirectory(Path.Combine(appDir, "royale"));
                    ReplaceDirectory(srcRf, Path.Combine(appDir, "royale", "rf"));
                }
                string about = Path.Combine(stage, "ABOUT.txt");
                if (File.Exists(about))
                    File.Copy(about, Path.Combine(appDir, "ABOUT.txt"), overwrite: true);

                File.WriteAllText(Path.Combine(appDir, "release.flag"), "release\n");
                TryDelete(zip);
                TryDeleteDir(stage);
                state.AppVersion = app.Version;
                state.AppSha256 = app.Sha256;
                SaveState(appDir, state);
                updated = true;
                notes.Add($"app v{app.Version}");
            }
        }

        if (manifest.Ui is { Url.Length: > 0 } ui)
        {
            string exePath = Path.Combine(appDir, "ZClashUI.exe");
            bool needUi = !File.Exists(exePath) || !SameHash(state.UiSha256, ui.Sha256);
            if (needUi)
            {
                string zip = Path.Combine(tempDir, "ui.zip");
                await DownloadAndVerifyAsync(ui.Url, ui.Sha256, ui.Size, zip, $"Downloading UI v{ui.Version}...", onProgress, ct);
                string stage = Path.Combine(tempDir, "ui_stage");
                if (Directory.Exists(stage)) Directory.Delete(stage, true);
                ExtractZipSafe(zip, stage, onProgress, $"Installing UI v{ui.Version}...");

                string newExe = Path.Combine(stage, "ZClashUI.exe");
                if (!File.Exists(newExe))
                    throw new FileNotFoundException("ui zip did not contain ZClashUI.exe");

                if (runningFromUiExe && File.Exists(exePath))
                {
                    string oldExe = exePath + ".old";
                    TryDelete(oldExe);
                    File.Move(exePath, oldExe);
                }
                foreach (var file in Directory.GetFiles(stage))
                {
                    string name = Path.GetFileName(file);
                    File.Copy(file, Path.Combine(appDir, name), overwrite: true);
                }

                TryDelete(zip);
                TryDeleteDir(stage);
                state.UiVersion = ui.Version;
                state.UiSha256 = ui.Sha256;
                SaveState(appDir, state);
                updated = true;
                uiUpdated = true;
                notes.Add($"ui v{ui.Version}");
            }
        }

        var modelKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var (k, m) in manifest.Models)
            if (m.Required) modelKeys.Add(k);
        if (wantedModels != null)
            foreach (var k in wantedModels)
                if (manifest.Models.ContainsKey(k)) modelKeys.Add(k);

        foreach (string key in modelKeys)
        {
            var m = manifest.Models[key];
            if (string.IsNullOrWhiteSpace(m.Url) || string.IsNullOrWhiteSpace(m.File)) continue;
            string dest = Path.Combine(modelsDir, m.File);
            if (!ModelIsCurrent(dest, m))
            {
                string got = await DownloadAndVerifyAsync(m.Url, m.Sha256, m.Size, dest, $"Downloading model: {m.Name}...", onProgress, ct);
                WriteModelHash(dest, got);
                updated = true;
                notes.Add($"model {key}");
            }
        }

        File.WriteAllText(Path.Combine(appDir, "release.flag"), "release\n");
        SaveState(appDir, state);
        TryDeleteDir(tempDir);

        return new UpdateOutcome
        {
            UpdatedAnything = updated,
            UiRestartRequired = uiUpdated && runningFromUiExe,
            Summary = updated ? "Updated: " + string.Join(", ", notes) : $"Up to date (v{manifest.Version})",
            Manifest = manifest,
        };
    }

    public static async Task<string> DownloadModelAsync(
        string dataDir, ReleaseManifest manifest, string modelKey,
        Action<UpdateProgress>? onProgress, CancellationToken ct = default)
    {
        if (!manifest.Models.TryGetValue(modelKey, out var m))
            throw new KeyNotFoundException($"Model '{modelKey}' not found in release manifest.");
        string dest = Path.Combine(ModelsDirOf(dataDir), m.File);
        string got = await DownloadAndVerifyAsync(m.Url, m.Sha256, m.Size, dest, $"Downloading {m.Name}...", onProgress, ct);
        WriteModelHash(dest, got);
        return dest;
    }

    public static void CleanupOldExe(string appDir)
    {
        try { TryDelete(Path.Combine(appDir, "ZClashUI.exe.old")); } catch { }
    }

    public static bool ModelIsCurrent(string dest, ModelAssetInfo m)
    {
        if (!File.Exists(dest)) return false;
        if (string.IsNullOrWhiteSpace(m.Sha256))
            return m.Size <= 0 || new FileInfo(dest).Length == m.Size;
        string side = dest + ".sha256";
        string have = "";
        try
        {
            if (File.Exists(side) && File.GetLastWriteTimeUtc(side) >= File.GetLastWriteTimeUtc(dest))
                have = File.ReadAllText(side).Trim();
        }
        catch { }
        if (have.Length == 0)
        {
            try
            {
                using var fs = File.OpenRead(dest);
                have = Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
                WriteModelHash(dest, have);
            }
            catch { return false; }
        }
        return SameHash(have, m.Sha256);
    }

    private static void WriteModelHash(string dest, string sha)
    {
        try { File.WriteAllText(dest + ".sha256", sha); } catch { }
    }

    private static bool SameHash(string a, string b) =>
        !string.IsNullOrWhiteSpace(a) && !string.IsNullOrWhiteSpace(b) &&
        string.Equals(a.Trim(), b.Trim(), StringComparison.OrdinalIgnoreCase);

    public static string FormatBytes(long bytes)
    {
        if (bytes >= 1L << 30) return $"{bytes / (double)(1L << 30):0.00} GB";
        if (bytes >= 1L << 20) return $"{bytes / (double)(1L << 20):0.0} MB";
        if (bytes >= 1L << 10) return $"{bytes / (double)(1L << 10):0} KB";
        return $"{bytes} B";
    }

    private static void TryDelete(string path)
    {
        try { if (File.Exists(path)) File.Delete(path); } catch { }
    }

    private static void TryDeleteDir(string path)
    {
        try { if (Directory.Exists(path)) Directory.Delete(path, true); } catch { }
    }
}
