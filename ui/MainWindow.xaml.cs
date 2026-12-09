using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using ZClash.Updating;

namespace ZClashUI;

public partial class MainWindow : Window
{
    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

    private Process? _backend;
    private readonly object _writeLock = new();
    private bool _syncing;
    private bool _initialized;
    private bool _binding;
    private string _armKey = "F8";
    private int _rate = 2;
    private string _model = "";
    private string _modelsKey = "";
    private List<(string key, string name, List<string> cards, bool ok)> _models = new();
    private ReleaseManifest? _manifest;
    private string? _downloadingModel;
    private string? _installedDataDir;
    private string? _colourKey;
    private Button? _colourChip;
    private bool _paused = true, _dry;
    private int _placed;
    private string _inputMode = "mouse";
    private string _method = "click";
    private double _lastElixir;

    private readonly Dictionary<string, (Slider sl, TextBox tb, string fmt)> _sliders = new();

    private static Mutex? _oneWindow;

    public MainWindow()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ZCLASH_SHOT")))
        {
            _oneWindow = new Mutex(true, "ZClash.OneWindow", out bool first);
            if (!first)
            {
                MessageBox.Show("ZClash is already open, maybe with its other look. Close that window first.", "ZClash");
                Environment.Exit(0);
            }
        }
        InitializeComponent();
        SourceInitialized += (_, _) => ApplyDwmRounding();
        SizeChanged += (_, _) => UpdateElixirBar();
        Closed += (_, _) => StopBackend();

        RegisterSliders();
        AttachTooltips();
        BuildColourGrid();
        WindowReady();
        if (Environment.GetEnvironmentVariable("ZCLASH_SHOT") is { Length: > 0 } shotDir) Loaded += (_, _) => ShootPages(shotDir);
        if (Payload.Present && !Payload.Ready)
        {
            TxtPlan.Text = "Setting up for the first time...";
            TxtSimNote.Text = "this takes about a minute and happens once";
            Task.Run(() =>
            {
                string? err = null;
                int shown = -1;
                try
                {
                    Payload.Unpack(p =>
                    {
                        int pct = (int)(p * 100);
                        if (pct == shown) return;
                        shown = pct;
                        Dispatcher.BeginInvoke(() => TxtPlan.Text = $"Setting up for the first time... {pct}%");
                    });
                }
                catch (Exception ex) { err = ex.Message; }
                Dispatcher.BeginInvoke(() =>
                {
                    if (err != null) { TxtPlan.Text = "Setup failed"; TxtSimNote.Text = err; AppendLog("[ui] unpacking failed: " + err); return; }
                    TxtPlan.Text = "Waiting for battle...";
                    TxtSimNote.Text = "model starting...";
                    StartBackend();
                });
            });
        }
        else if (UpdateCore.IsInstalledRelease(AppContext.BaseDirectory))
        {
            string appDir = AppContext.BaseDirectory.TrimEnd('\\', '/');
            _installedDataDir = Path.GetDirectoryName(appDir) ?? UpdateCore.DefaultDataDir;
            UpdateCore.CleanupOldExe(appDir);
            StartWithUpdateCheck(appDir, _installedDataDir);
        }
        else
        {
            StartBackend();
        }
    }

    private void StartWithUpdateCheck(string appDir, string dataDir)
    {
        if (Environment.GetEnvironmentVariable("ZCLASH_NO_UPDATE") == "1")
        {
            StartBackend();
            return;
        }
        TxtPlan.Text = "Checking for updates...";
        TxtSimNote.Text = "";
        Task.Run(async () =>
        {
            var state = UpdateCore.LoadState(appDir);
            string url = Environment.GetEnvironmentVariable("ZCLASH_MANIFEST_URL") is { Length: > 0 } envUrl
                ? envUrl
                : (!string.IsNullOrWhiteSpace(state.ManifestUrl) ? state.ManifestUrl : UpdateCore.DefaultManifestUrl);
            try
            {
                var check = await UpdateCore.CheckUpdateAsync(dataDir, url);
                _manifest = check.Manifest;
                if (!check.HasUpdate)
                {
                    _ = Dispatcher.BeginInvoke(() =>
                    {
                        AppendLog($"[update] Up to date (v{check.Manifest.Version})");
                        TxtPlan.Text = "Waiting for battle...";
                        TxtSimNote.Text = "model starting...";
                        _modelsKey = "";
                        BuildModelList();
                        StartBackend();
                    });
                    return;
                }

                string sizeText = check.DownloadBytes > 0 ? $" ({UpdateCore.FormatBytes(check.DownloadBytes)})" : "";
                string detail = string.Join(", ", check.Parts);
                bool accept = await Dispatcher.InvokeAsync(() =>
                {
                    TxtPlan.Text = $"Update v{check.Manifest.Version} available";
                    TxtSimNote.Text = detail + sizeText;
                    var res = MessageBox.Show(
                        this,
                        $"ZClash v{check.Manifest.Version} is available.\n\nUpdates: {detail}{sizeText}\n\nDownload and install now? Click No to skip.",
                        "ZClash Update Available",
                        MessageBoxButton.YesNo,
                        MessageBoxImage.Information);
                    return res == MessageBoxResult.Yes;
                });

                if (!accept)
                {
                    _ = Dispatcher.BeginInvoke(() =>
                    {
                        AppendLog($"[update] skipped v{check.Manifest.Version}");
                        TxtPlan.Text = "Waiting for battle...";
                        TxtSimNote.Text = "model starting...";
                        _modelsKey = "";
                        BuildModelList();
                        StartBackend();
                    });
                    return;
                }

                var outcome = await UpdateCore.SyncAsync(
                    dataDir, url, wantedModels: null, runningFromUiExe: true,
                    p => _ = Dispatcher.BeginInvoke(() =>
                    {
                        TxtPlan.Text = p.Stage;
                        TxtSimNote.Text = p.Detail;
                    }));
                _manifest = outcome.Manifest;
                if (outcome.UiRestartRequired)
                {
                    _ = Dispatcher.BeginInvoke(() =>
                    {
                        AppendLog($"[update] {outcome.Summary} — restarting...");
                        try { _oneWindow?.ReleaseMutex(); _oneWindow?.Dispose(); _oneWindow = null; } catch { }
                        Process.Start(new ProcessStartInfo
                        {
                            FileName = Path.Combine(appDir, "ZClashUI.exe"),
                            WorkingDirectory = appDir,
                            UseShellExecute = true,
                        });
                        Application.Current.Shutdown();
                    });
                    return;
                }
                _ = Dispatcher.BeginInvoke(() =>
                {
                    AppendLog($"[update] {outcome.Summary}");
                    TxtPlan.Text = "Waiting for battle...";
                    TxtSimNote.Text = "model starting...";
                    _modelsKey = "";
                    BuildModelList();
                    StartBackend();
                });
            }
            catch (Exception ex)
            {
                _ = Dispatcher.BeginInvoke(() =>
                {
                    AppendLog($"[update] skipped ({ex.Message})");
                    TxtPlan.Text = "Waiting for battle...";
                    TxtSimNote.Text = "model starting...";
                    StartBackend();
                });
            }
        });
    }

    private bool _squareCorners;

    private void ApplyDwmRounding()
    {
        try
        {
            var hwnd = new WindowInteropHelper(this).Handle;
            int dark = 1;
            DwmSetWindowAttribute(hwnd, 20, ref dark, sizeof(int));
            int round = _squareCorners ? 1 : 2;
            DwmSetWindowAttribute(hwnd, 33, ref round, sizeof(int));
        }
        catch { }
    }

    private static ToolTip MakeTip(string title, string desc, string? def = null)
    {
        var sp = new StackPanel();
        sp.Children.Add(new TextBlock { Text = title, FontWeight = FontWeights.SemiBold, FontSize = 12, Foreground = Brushes.White, Margin = new Thickness(0, 0, 0, 2) });
        sp.Children.Add(new TextBlock { Text = desc, FontSize = 11.5, Foreground = new SolidColorBrush(Color.FromRgb(200, 200, 206)), TextWrapping = TextWrapping.Wrap });
        if (!string.IsNullOrEmpty(def))
            sp.Children.Add(new TextBlock { Text = def, FontSize = 11, Foreground = new SolidColorBrush(Color.FromRgb(140, 140, 148)), Margin = new Thickness(0, 5, 0, 0) });
        return new ToolTip { Content = sp };
    }

    private void SetTip(FrameworkElement el, string title, string desc, string? def = null)
    {
        el.ToolTip = MakeTip(title, desc, def);
        ToolTipService.SetInitialShowDelay(el, 350);
        ToolTipService.SetShowDuration(el, 15000);
    }

    private void AttachTooltips()
    {
        SetTip(PillCrmem, "Game", "The read-only memory helper (crmem) is running on LDPlayer and attached to the game.", "If it stays off, press Connect.");
        SetTip(PillBattle, "Battle", "A battle is running.");
        SetTip(PillSim, "Model", "The model that chooses the plays is loaded and answering.");
        SetTip(PillHud, "Hand", "Your four hand cards are being read, left to right. Needed before anything is placed.");
        SetTip(BtnCrmem, "Connect to the game", "Starts the memory helper and points it at Clash Royale on LDPlayer.");
        SetTip(BtnArm, "Arm / pause", "Starts paused. The key works anywhere, also while LDPlayer has focus. Change it under Auto place.");
        SetTip(RowDry, "Dry run", "Logs the plays and flashes them on the overlay without clicking anything.");
        SetTip(RowRematch, "Auto rematch", "5 seconds after a battle ends, it takes a screenshot. If the rematch button is on screen it clicks it, and again every 8 seconds (up to 8 times) while no new battle starts. If only the first recorded step (OK) is on screen, it plays the recorded steps, waiting for each to show, and again every 30 seconds (up to 3 times). It clicks nothing it cannot see; a rematch button marked without a picture is clicked as before. Only while armed and not in dry run. The slider below is the time left: it counts down while this is on and switches it off at zero. All the way left means no limit.");
        SetTip(ChkLogs, "Save logs", "Writes what the app does to files: every play, the board at each play, timings, anything it had to skip. Nothing is sent anywhere.");
        SetTip(BtnOpenLogs, "Open logs folder", "Opens the folder with the log files.");

        SetTip(RowRate, "Decisions per second", "How often the model is asked for a play: 2 (as it was trained) or 4. Switching restarts the model.");
        SetTip(RowAheadT, "Look-ahead: troops and buildings", "Seconds the board is run forward before the model picks a troop or building, so the play fits the board when the card lands. About 1.3 matches the measured delay.", "Default: 0 (off)");
        SetTip(RowAheadS, "Look-ahead: spells", "The same for spells. 0 = aim at the board as it is.", "Default: 0 (off)");
        SetTip(RowDig, "Miner / Goblin Drill landing spot", "Off: the model is told the tower on the side the tunnel turns to, as a player would read it, and the real spot once it comes up. On: the real landing spot is read from the game the moment the card is played. Only switch this on when the other player knows.");

        SetTip(RowInput, "Input", "Mouse uses instant Windows clicks (about 15 ms). ADB sends Android touches without moving your pointer (about 300 ms).");
        SetTip(RowMethod, "Gesture", "Click + click presses the card, then the tile. Drag presses on the card and drags it to the tile.");
        SetTip(RowTapGap, "Click gap", "Pause between the click on the card and the click on the tile. Below about 30 ms the game can miss the card click.", "Default: 110 ms");
        SetTip(RowTapJitter, "Random extra", "A random pause from 0 up to this is added to the click gap on every placement, so the gap is never the same twice.", "Default: 0 (off)");
        SetTip(RowDragMs, "Drag time", "How long the drag from the card to the tile takes.", "Default: 180 ms");
        SetTip(RowCooldown, "Deploy lock", "How long to wait for the game to confirm a card before clicking it again. Ends early once the game confirms. Cannot go below 1.8 s: the game takes about 1.4 s to show a play.", "Default: 2.5 s");
        SetTip(RowSettle, "Settle", "Short pause after a play is confirmed before the next card.", "Default: 0.35 s");
        SetTip(RowBind, "Arm / pause key", "Any key except F9 (which marks an ability button). Esc cancels. A letter or number key will also arm and pause while you type elsewhere.", "Default: F8");
        SetTip(BtnReset, "Reset settings", "Puts every slider and switch back to its default. The model, the calibration and the key stay as they are.");

        SetTip(RowEmoteGl, "Good luck", "Sends the emote at the Good luck point once at the start of every battle.");
        SetTip(RowEmoteGg, "Good game", "Sends the emote at the Good game point once when a battle ends, won or lost.");
        SetTip(RowEmotes, "Random emotes", "Sends one of the placed emotes at random moments while there is nothing to play, about this many per minute.", "Default: 0 (off)");
        SetTip(RowEmoteQuiet, "Quiet when losing", "No random emotes while behind: fewer crown towers standing, or as many with clearly less health. Good luck and Good game are still sent.");

        SetTip(RowIdleTaps, "How often", "About this many bursts of taps per minute, at random moments.", "Default: 0 (off)");
        SetTip(RowTapBurst, "Most taps in a row", "Each burst is 1 up to this many taps, each on a different card. Short bursts are likelier.", "Default: 3");
        SetTip(RowTapGapMin, "Shortest gap", "The pause between two taps of a burst is drawn between the shortest and the longest gap.", "Default: 70 ms");
        SetTip(RowTapGapMax, "Longest gap", "The pause between two taps of a burst is drawn between the shortest and the longest gap.", "Default: 160 ms");

        SetTip(RowOverlay, "Overlay", "A see-through layer over LDPlayer that draws the planned plays. Clicks pass through it.");
        SetTip(RowColours, "Arrow colour", "Click the colour to change it. The model shows one play at a time, so there is one arrow.");
        SetTip(RowArrowWidth, "Arrow width", "Thickness of the arrows and tile outlines, times this.", "Default: 1.0");
        SetTip(RowOpacity, "Opacity", "How solid the whole overlay is.", "Default: 100%");
        SetTip(RowLabels, "Card names", "The name tag above each planned tile.");
        SetTip(RowDigMark, "Miner / Drill mark", "Also marks where a Goblin Barrel in the air comes down. Marks where a travelling Miner or Goblin Drill is expected to come up: the same spot the model is told. Faint with a question mark while it is only the trail guess.");

        SetTip(BtnCalibrate, "Open calibrator", "Towers and hand cards are always there. Ability buttons, the emote button, the emotes and the rematch button wait on the left until you drag them out.");
        SetTip(BtnMarkAbility, "Mark ability button", "With the hero or champion on the board: click this, then hold the pointer over its ability button for 3 seconds. F9 does the same at the pointer.");
        SetTip(BtnMarkRematch, "Mark rematch button", "Click this, then hold the pointer over the game's rematch button for 3 seconds. A picture of the button is saved with it.");
        if (FindName("BtnRecordRematch") is FrameworkElement recBtn)
            SetTip(recBtn, "Record rematch steps", "On the end screen, press this, then click OK and everything up to sending the battle, about a second apart, and press Stop recording. Each click is saved with a picture of what was under it, and played back only when that picture is on screen. A new battle also stops the recording.");
    }

    private void RegisterSliders()
    {
        BindSlider("tap_gap_ms", SlTapGap, TbTapGap, "0");
        BindSlider("tap_gap_jitter_ms", SlTapJitter, TbTapJitter, "0");
        BindSlider("drag_ms", SlDragMs, TbDragMs, "0");
        BindSlider("cooldown_s", SlCooldown, TbCooldown, "0.0");
        BindSlider("settle_s", SlSettle, TbSettle, "0.00");
        BindSlider("idle_taps_per_min", SlIdleTaps, TbIdleTaps, "0");
        BindSlider("tap_burst_max", SlTapBurst, TbTapBurst, "0");
        BindSlider("tap_gap_min_ms", SlTapGapMin, TbTapGapMin, "0");
        BindSlider("tap_gap_max_ms", SlTapGapMax, TbTapGapMax, "0");
        BindSlider("emotes_per_min", SlEmotes, TbEmotes, "0.0");
        BindSlider("ahead_troops_s", SlAheadT, TbAheadT, "0.0");
        BindSlider("ahead_spells_s", SlAheadS, TbAheadS, "0.0");
        BindSlider("arrow_width", SlArrowWidth, TbArrowWidth, "0.0");
        BindSlider("overlay_opacity", SlOpacity, TbOpacity, "0");
    }

    private void BindSlider(string key, Slider sl, TextBox tb, string fmt)
    {
        _sliders[key] = (sl, tb, fmt);
        sl.ValueChanged += (_, e) =>
        {
            if (_syncing) return;
            double v = Math.Round(e.NewValue, 4);
            tb.Text = v.ToString(fmt, CultureInfo.InvariantCulture);
            SendSettings(new Dictionary<string, object> { [key] = v });
        };
        void CommitText()
        {
            if (_syncing) return;
            if (double.TryParse(tb.Text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double v))
            {
                v = Math.Clamp(v, sl.Minimum, sl.Maximum);
                _syncing = true;
                sl.Value = v;
                tb.Text = v.ToString(fmt, CultureInfo.InvariantCulture);
                _syncing = false;
                SendSettings(new Dictionary<string, object> { [key] = v });
            }
            else
            {
                tb.Text = sl.Value.ToString(fmt, CultureInfo.InvariantCulture);
            }
        }
        tb.LostFocus += (_, _) => CommitText();
        tb.KeyDown += (_, e) => { if (e.Key == Key.Enter) { CommitText(); Keyboard.ClearFocus(); } };
    }

    partial void WindowReady();
    partial void NavExtra();
    partial void ShotNavs(List<RadioButton> navs);
    partial void PageShown(FrameworkElement page);
    partial void StateApplied(JsonElement msg);

    private async void ShootPages(string dir)
    {
        await Task.Delay(3500);
        Directory.CreateDirectory(dir);
        var navs = new List<RadioButton> { NavPlay, NavModel, NavPlace, NavEmote, NavTaps, NavOverlay, NavCalib };
        ShotNavs(navs);
        foreach (var nav in navs)
        {
            nav.IsChecked = true;
            await Task.Delay(900);
            var root = (FrameworkElement)Content;
            var dpi = VisualTreeHelper.GetDpi(this);
            var bmp = new RenderTargetBitmap((int)(root.ActualWidth * dpi.DpiScaleX), (int)(root.ActualHeight * dpi.DpiScaleY),
                                             dpi.PixelsPerInchX, dpi.PixelsPerInchY, PixelFormats.Pbgra32);
            bmp.Render(root);
            var enc = new PngBitmapEncoder();
            enc.Frames.Add(BitmapFrame.Create(bmp));
            using var f = File.Create(Path.Combine(dir, nav.Name + ".png"));
            enc.Save(f);
        }
        Close();
    }

    private void OnNav(object sender, RoutedEventArgs e)
    {
        if (PagePlay == null || PageCalib == null) return;
        var pages = new (RadioButton nav, FrameworkElement page)[]
        {
            (NavPlay, PagePlay), (NavModel, PageModel), (NavPlace, PagePlace), (NavEmote, PageEmote),
            (NavTaps, PageTaps), (NavOverlay, PageOverlay), (NavCalib, PageCalib),
        };
        foreach (var (nav, page) in pages)
            page.Visibility = nav.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
        foreach (var (nav, page) in pages)
            if (nav.IsChecked == true) PageShown(page);
        NavExtra();
        if (_binding) { _binding = false; BtnBind.Content = _armKey; }
    }

    private static readonly Dictionary<string, string> Pretty = new()
    {
        ["IceGolemite"] = "Ice Golem", ["BarbLog"] = "Barbarian Barrel", ["MiniSparkys"] = "Zappies", ["Snowball"] = "Giant Snowball",
        ["Log"] = "The Log", ["IceSpirits"] = "Ice Spirit", ["SkeletonWarriors"] = "Guards", ["FirespiritHut"] = "Furnace",
        ["DarkWitch"] = "Night Witch", ["WitchMother"] = "Mother Witch", ["RageBarbarian"] = "Lumberjack", ["Firespirits"] = "Fire Spirit",
        ["AngryBarbarians"] = "Elite Barbarians", ["Archer"] = "Archers", ["Pekka"] = "P.E.K.K.A", ["BlowdartGoblin"] = "Dart Goblin",
        ["ZapMachine"] = "Sparky", ["Assassin"] = "Bandit", ["MovingCannon"] = "Cannon Cart", ["Ghost"] = "Royal Ghost",
        ["EliteArcher"] = "Magic Archer", ["AxeMan"] = "Executioner", ["SkeletonBalloon"] = "Skeleton Barrel", ["Wallbreakers"] = "Wall Breakers",
    };

    private static string PrettyName(string card)
    {
        if (Pretty.TryGetValue(card, out var p)) return p;
        var sb = new System.Text.StringBuilder();
        for (int i = 0; i < card.Length; i++)
        {
            if (i > 0 && char.IsUpper(card[i]) && !char.IsUpper(card[i - 1]) && card[i - 1] != ' ') sb.Append(' ');
            sb.Append(card[i]);
        }
        return sb.ToString();
    }

    private void BuildModelList()
    {
        string key = _model + "|" + (_downloadingModel ?? "") + "|" + (_manifest != null ? "M" : "") + "|" +
                     string.Join(";", _models.Select(m => m.key + (m.ok ? "1" : "0") + string.Join(",", m.cards)));
        if (key == _modelsKey) return;
        _modelsKey = key;
        ModelList.Children.Clear();
        foreach (var m in _models)
        {
            bool active = m.key == _model;
            bool canDownload = !m.ok && _manifest != null && _manifest.Models.ContainsKey(m.key) && _installedDataDir != null;
            bool downloading = _downloadingModel == m.key;
            const string tag = " (delay-trained)";
            bool delay = m.name.EndsWith(tag);
            string title = delay ? m.name[..^tag.Length] : m.name;
            string sub = downloading
                ? "Downloading model from GitHub Releases..."
                : !m.ok
                    ? (canDownload ? $"Click to download ({UpdateCore.FormatBytes(_manifest!.Models[m.key].Size)})" : "Model file is missing")
                    : m.cards.Count == 0
                        ? "Plays any deck"
                        : (delay ? "Trained with the real delay · only for this deck" : "Only for this deck");

            var left = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
            var titleRow = new StackPanel { Orientation = Orientation.Horizontal };
            titleRow.Children.Add(new TextBlock { Text = title, FontSize = 13, FontWeight = FontWeights.SemiBold });
            if (active)
                titleRow.Children.Add(new Border
                {
                    Background = (Brush)Application.Current.Resources["OkBgBrush"], CornerRadius = new CornerRadius(4), Padding = new Thickness(6, 1, 6, 1),
                    Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center,
                    Child = new TextBlock { Text = "In use", FontSize = 10.5, FontWeight = FontWeights.SemiBold, Foreground = (Brush)Application.Current.Resources["OkBrush"] },
                });
            else if (canDownload || downloading)
                titleRow.Children.Add(new Border
                {
                    Background = (Brush)Application.Current.Resources["InsetBrush"], BorderBrush = (Brush)Application.Current.Resources["BorderBrush"],
                    BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(4), Padding = new Thickness(6, 1, 6, 1),
                    Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center,
                    Child = new TextBlock { Text = downloading ? "Downloading..." : "Download", FontSize = 10.5, FontWeight = FontWeights.SemiBold, Foreground = (Brush)Application.Current.Resources["MutedBrush"] },
                });
            left.Children.Add(titleRow);
            left.Children.Add(new TextBlock { Text = sub, FontSize = 11.5, Foreground = (Brush)Application.Current.Resources["DimBrush"], Margin = new Thickness(0, 2, 0, 0), TextWrapping = TextWrapping.Wrap });

            if (m.cards.Count > 0)
            {
                var deck = new TextBlock { FontSize = 12, TextWrapping = TextWrapping.Wrap, LineHeight = 18, Margin = new Thickness(0, 5, 0, 0),
                                           Foreground = (Brush)Application.Current.Resources["MutedBrush"] };
                for (int i = 0; i < m.cards.Count; i++)
                {
                    var parts = m.cards[i].Split('+');
                    if (i > 0) deck.Inlines.Add(new System.Windows.Documents.Run("  ·  ") { Foreground = (Brush)Application.Current.Resources["DimBrush"] });
                    if (parts.Length > 1)
                        deck.Inlines.Add(new System.Windows.Documents.Run(parts[1] == "evo" ? "EVO " : "HERO ")
                        {
                            FontWeight = FontWeights.SemiBold,
                            Foreground = new SolidColorBrush(parts[1] == "evo" ? Color.FromRgb(0xC9, 0x9B, 0xFF) : Color.FromRgb(0xF0, 0xC0, 0x55)),
                        });
                    deck.Inlines.Add(new System.Windows.Documents.Run(PrettyName(parts[0])));
                }
                left.Children.Add(deck);
            }
            var grid = left;

            var row = new Border
            {
                Background = (Brush)Application.Current.Resources[active ? "Surface2Brush" : "SurfaceBrush"],
                BorderBrush = (Brush)Application.Current.Resources[active ? "OkBdBrush" : "BorderBrush"],
                BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(8), Padding = new Thickness(12, 9, 12, 10),
                Margin = new Thickness(0, 0, 0, 6), Child = grid, Opacity = m.ok ? 1.0 : (canDownload ? 0.85 : 0.5),
                Cursor = (m.ok && !active) || (canDownload && _downloadingModel == null) ? Cursors.Hand : Cursors.Arrow,
            };
            string k = m.key;
            if (m.ok && !active)
                row.MouseLeftButtonUp += (_, _) => SendAction("set_model", k);
            else if (canDownload && _downloadingModel == null)
                row.MouseLeftButtonUp += (_, _) => DownloadModelOnDemand(k);
            ModelList.Children.Add(row);
        }
    }

    private void DownloadModelOnDemand(string modelKey)
    {
        if (_manifest == null || _installedDataDir == null || _downloadingModel != null) return;
        _downloadingModel = modelKey;
        BuildModelList();
        AppendLog($"[model] downloading '{modelKey}' from GitHub Releases...");
        Task.Run(async () =>
        {
            try
            {
                await UpdateCore.DownloadModelAsync(_installedDataDir, _manifest, modelKey,
                    p => _ = Dispatcher.BeginInvoke(() => TxtSimNote.Text = $"{p.Stage} {p.Detail}"));
                _ = Dispatcher.BeginInvoke(() =>
                {
                    _downloadingModel = null;
                    AppendLog($"[model] downloaded '{modelKey}', switching...");
                    BuildModelList();
                    SendAction("set_model", modelKey);
                });
            }
            catch (Exception ex)
            {
                _ = Dispatcher.BeginInvoke(() =>
                {
                    _downloadingModel = null;
                    AppendLog($"[model] download failed: {ex.Message}");
                    BuildModelList();
                });
            }
        });
    }

    private void SetArmKey(string name)
    {
        _armKey = string.IsNullOrWhiteSpace(name) ? "F8" : name;
        if (!_binding) BtnBind.Content = _armKey;
        TxtKeyHint.Text = _armKey + "  arm / pause";
        UpdateArmButton();
    }

    private void UpdateArmButton()
    {
        if (_paused)
        {
            BtnArm.Style = (Style)Application.Current.Resources["AccentBtn"];
            BtnArm.Content = $"Arm  ·  {_armKey}";
            TxtState.Text = "Paused";
            TxtState.Foreground = (Brush)(Application.Current.Resources["BadBrush"] ?? Application.Current.Resources["WarnBrush"]);
        }
        else
        {
            BtnArm.Style = (Style)Application.Current.Resources["OkBtn"];
            BtnArm.Content = $"Pause  ·  {_armKey}";
            TxtState.Text = _dry ? "Dry run" : "Armed";
            TxtState.Foreground = (Brush)Application.Current.Resources[_dry ? "TextBrush" : "OkBrush"];
        }
        if (FindName("CardState") is Border stateCard && Application.Current.Resources.Contains("BadBgBrush"))
        {
            stateCard.SetResourceReference(Border.BackgroundProperty, _paused ? "BadBgBrush" : "SurfaceBrush");
            stateCard.SetResourceReference(Border.BorderBrushProperty, _paused ? "BadBdBrush" : "BorderBrush");
        }
        TxtPlaced.Text = _placed.ToString(CultureInfo.InvariantCulture);
    }

    private void OnBindKey(object s, RoutedEventArgs e)
    {
        _binding = true;
        BtnBind.Content = "Press a key...";
        TxtBindHint.Text = "Esc cancels.";
    }

    private static string KeyName(Key k)
    {
        string n = k.ToString();
        if (k >= Key.D0 && k <= Key.D9) return n[1..];
        if (k >= Key.NumPad0 && k <= Key.NumPad9) return "Num " + n[6..];
        return k switch
        {
            Key.Oem3 => "`", Key.OemMinus => "-", Key.OemPlus => "=", Key.OemComma => ",", Key.OemPeriod => ".",
            Key.Oem1 => ";", Key.Oem2 => "/", Key.Oem4 => "[", Key.Oem5 => "\\", Key.Oem6 => "]", Key.Oem7 => "'",
            Key.Back => "Backspace", Key.Return => "Enter", Key.Capital => "Caps Lock", Key.Next => "Page Down", Key.Prior => "Page Up",
            Key.Snapshot => "Print Screen", Key.Scroll => "Scroll Lock",
            _ => n,
        };
    }

    private void OnWindowKeyDown(object sender, KeyEventArgs e)
    {
        if (!_binding) return;
        e.Handled = true;
        var key = e.Key == Key.System ? e.SystemKey : e.Key;
        if (key is Key.LeftShift or Key.RightShift or Key.LeftCtrl or Key.RightCtrl or Key.LeftAlt or Key.RightAlt
            or Key.LWin or Key.RWin or Key.ImeProcessed or Key.DeadCharProcessed or Key.None) return;
        _binding = false;
        const string normal = "Click, then press the new key. Works while the game has focus.";
        if (key == Key.Escape) { BtnBind.Content = _armKey; TxtBindHint.Text = normal; return; }
        int vk = KeyInterop.VirtualKeyFromKey(key);
        if (key == Key.F9 || vk < 8 || vk > 0xFE)
        {
            BtnBind.Content = _armKey;
            TxtBindHint.Text = key == Key.F9 ? "F9 marks an ability button. Pick another key." : "That key cannot be used. Pick another.";
            return;
        }
        TxtBindHint.Text = normal;
        SetArmKey(KeyName(key));
        SendSettings(new Dictionary<string, object> { ["arm_vk"] = vk, ["arm_key"] = _armKey });
    }

    private static readonly string[] Swatches =
    {
        "#ffd34d", "#ffa05c", "#ff7a8a", "#ff5c5c", "#f472b6", "#c084fc", "#818cf8",
        "#60a5fa", "#38bdf8", "#2dd4bf", "#4ade80", "#a3e635", "#ffffff", "#9ca3af",
    };

    private static Brush? HexBrush(string hex)
    {
        try { return new SolidColorBrush((Color)ColorConverter.ConvertFromString(hex.StartsWith('#') ? hex : "#" + hex)); }
        catch { return null; }
    }

    private void BuildColourGrid()
    {
        foreach (var hex in Swatches)
        {
            var sw = new Border
            {
                Width = 20, Height = 20, CornerRadius = new CornerRadius(4), Margin = new Thickness(2), Cursor = Cursors.Hand,
                Background = HexBrush(hex), BorderBrush = (Brush)Application.Current.Resources["BorderHiBrush"], BorderThickness = new Thickness(1),
            };
            string h = hex;
            sw.MouseLeftButtonUp += (_, _) => ChooseColour(h);
            ColourGrid.Children.Add(sw);
        }
    }

    private void OnPickColour(object sender, RoutedEventArgs e)
    {
        if (sender is not Button chip || chip.Tag is not string key) return;
        _colourKey = key;
        _colourChip = chip;
        TbColourHex.Text = chip.Background is SolidColorBrush b ? $"#{b.Color.R:x2}{b.Color.G:x2}{b.Color.B:x2}" : "";
        ColourPop.PlacementTarget = chip;
        ColourPop.IsOpen = true;
    }

    private void ChooseColour(string hex)
    {
        hex = hex.Trim();
        if (!hex.StartsWith('#')) hex = "#" + hex;
        if (hex.Length != 7 || HexBrush(hex) is not Brush brush || _colourKey == null || _colourChip == null) return;
        _colourChip.Background = brush;
        ColourPop.IsOpen = false;
        SendSettings(new Dictionary<string, object> { [_colourKey] = hex.ToLowerInvariant() });
    }

    private void OnColourHexKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) ChooseColour(TbColourHex.Text);
    }

    private static string FindRootDir()
    {
        if (Payload.Present && Payload.Root != null)
            return Payload.Root;
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir != null)
        {
            if (File.Exists(Path.Combine(dir.FullName, "tools", "backend.py")))
                return dir.FullName;
            dir = dir.Parent;
        }
        return Directory.GetCurrentDirectory();
    }

    private void StartBackend()
    {
        string root = FindRootDir();
        string script = Path.Combine(root, "tools", "backend.py");
        var extraArgs = Environment.GetCommandLineArgs().Skip(1).Select(a => a.Contains(' ') ? $"\"{a}\"" : a);
        string argLine = $"-W ignore \"{script}\" " + string.Join(" ", extraArgs);

        var psi = new ProcessStartInfo
        {
            FileName = File.Exists(Path.Combine(root, "python", "pythonw.exe")) ? Path.Combine(root, "python", "pythonw.exe") : "python",
            Arguments = argLine,
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        if (psi.FileName != "python")
        {
            psi.Environment["PYTHONNOUSERSITE"] = "1";
            psi.Environment.Remove("PYTHONPATH");
            psi.Environment.Remove("PYTHONHOME");
        }
        if (_installedDataDir != null)
            psi.Environment["ZCLASH_DATA"] = _installedDataDir;
        try
        {
            _backend = Process.Start(psi);
            if (_backend == null) return;
            Task.Run(ReadStdoutLoop);
            Task.Run(ReadStderrLoop);
        }
        catch (Exception ex)
        {
            AppendLog($"[ui] failed to start Python backend: {ex.Message}");
        }
    }

    private void StopBackend()
    {
        var proc = _backend;
        _backend = null;
        if (proc == null) return;
        try
        {
            if (!proc.HasExited)
            {
                SendJson(new { cmd = "quit" }, proc);
                if (!proc.WaitForExit(500))
                    proc.Kill(entireProcessTree: true);
            }
        }
        catch { }
    }

    private void SendJson(object payload, Process? target = null)
    {
        var proc = target ?? _backend;
        if (proc == null || proc.HasExited) return;
        try
        {
            string line = JsonSerializer.Serialize(payload);
            lock (_writeLock)
            {
                proc.StandardInput.WriteLine(line);
                proc.StandardInput.Flush();
            }
        }
        catch { }
    }

    private void SendSettings(Dictionary<string, object> patch) => SendJson(new { cmd = "settings", data = patch });
    private void SendAction(string action, string? name = null) =>
        SendJson(name == null ? new { cmd = "action", action } : new { cmd = "action", action, name });

    private async Task ReadStdoutLoop()
    {
        if (_backend == null) return;
        try
        {
            while (await _backend.StandardOutput.ReadLineAsync() is { } line)
            {
                if (string.IsNullOrWhiteSpace(line)) continue;
                try
                {
                    using var doc = JsonDocument.Parse(line);
                    var root = doc.RootElement.Clone();
                    await Dispatcher.InvokeAsync(() => HandleMessage(root));
                }
                catch { }
            }
        }
        catch { }
    }

    private async Task ReadStderrLoop()
    {
        if (_backend == null) return;
        try
        {
            while (await _backend.StandardError.ReadLineAsync() is { } line)
            {
                if (!string.IsNullOrWhiteSpace(line))
                    await Dispatcher.InvokeAsync(() => AppendLog($"[py] {line}"));
            }
        }
        catch { }
    }

    private void HandleMessage(JsonElement msg)
    {
        string type = msg.TryGetProperty("type", out var t) ? t.GetString() ?? "" : "";
        if (type == "sync" && msg.TryGetProperty("settings", out var sSync))
        {
            SyncControls(sSync);
            return;
        }
        if (type != "state") return;

        if (!_initialized && msg.TryGetProperty("settings", out var sInit))
        {
            _initialized = true;
            SyncControls(sInit);
        }

        if (msg.TryGetProperty("pills", out var pills))
        {
            bool game = pills.GetProperty("crmem").GetBoolean();
            SetPill(DotCrmem, TxtCrmem, game);
            SetPill(DotBattle, TxtBattle, pills.GetProperty("battle").GetBoolean());
            bool simOk = pills.GetProperty("sim").GetBoolean();
            SetPill(DotSim, TxtSim, simOk, warn: !simOk);
            SetPill(DotHud, TxtHud, pills.GetProperty("hud").GetBoolean());
            bool busy = msg.TryGetProperty("crmem_busy", out var cb) && cb.GetBoolean();
            BtnCrmem.Content = busy ? "Connecting..." : "Connect";
            BtnCrmem.Visibility = game && !busy ? Visibility.Collapsed : Visibility.Visible;
        }

        if (msg.TryGetProperty("placer", out var ps))
        {
            _paused = !ps.GetProperty("enabled").GetBoolean();
            _dry = ps.GetProperty("dry_run").GetBoolean();
            _placed = ps.GetProperty("placements").GetInt32();
            string state = ps.GetProperty("state").GetString() ?? "";
            string detail = ps.GetProperty("detail").GetString() ?? "";
            UpdateArmButton();
            TxtAutoState.Text = detail.Length > 0 ? detail : state;
        }

        if (msg.TryGetProperty("overlay_on", out var ovl)) ChkOverlay.IsChecked = ovl.GetBoolean();
        if (msg.TryGetProperty("logs_on", out var lgOn)) ChkLogs.IsChecked = lgOn.GetBoolean();
        if (msg.TryGetProperty("settings", out var st))
        {
            void Sw(CheckBox box, string key)
            {
                if (st.TryGetProperty(key, out var v) && (v.ValueKind == JsonValueKind.True || v.ValueKind == JsonValueKind.False))
                    box.IsChecked = v.GetBoolean();
            }
            Sw(ChkDry, "dry_run");
            Sw(ChkRematch, "auto_rematch");
            Sw(ChkEmoteGl, "emote_gl");
            Sw(ChkEmoteGg, "emote_gg");
            Sw(ChkEmoteQuiet, "emote_quiet_losing");
            Sw(ChkDigMark, "overlay_dig");
            Sw(ChkDig, "dig_from_memory");
            Sw(ChkLabels, "arrow_labels");
            if (st.TryGetProperty("decisions_per_s", out var rVal))
            {
                _rate = rVal.GetDouble() >= 4 ? 4 : 2;
                BtnRate2.Style = (Style)Application.Current.Resources[_rate == 2 ? "SegBtnActive" : "SegBtn"];
                BtnRate4.Style = (Style)Application.Current.Resources[_rate == 4 ? "SegBtnActive" : "SegBtn"];
            }
            if (st.TryGetProperty("arm_key", out var ak) && (ak.GetString() ?? "F8") != _armKey && !_binding) SetArmKey(ak.GetString() ?? "F8");
            if (st.TryGetProperty("model", out var mk)) _model = mk.GetString() ?? "general";
        }

        if (msg.TryGetProperty("model_name", out var mName))
            TxtModelTop.Text = (mName.GetString() ?? "Generalist").Replace(" (delay-trained)", "");
        if (msg.TryGetProperty("models", out var models))
        {
            _models = models.EnumerateArray().Select(m => (
                m.GetProperty("key").GetString() ?? "",
                m.GetProperty("name").GetString() ?? "",
                m.GetProperty("cards").EnumerateArray().Select(c => c.GetString() ?? "").ToList(),
                m.GetProperty("ok").GetBoolean())).ToList();
            BuildModelList();
        }

        if (msg.TryGetProperty("spots", out var sp))
        {
            int emotes = sp.GetProperty("emotes").GetInt32(), abil = sp.GetProperty("abilities").GetInt32();
            bool eb = sp.GetProperty("emote_button").GetBoolean(), gl = sp.GetProperty("good_luck").GetBoolean(),
                 gg = sp.GetProperty("good_game").GetBoolean(), rm = sp.GetProperty("rematch").GetBoolean();
            bool rmPic = sp.TryGetProperty("rematch_picture", out var rp) && rp.GetBoolean();
            bool recording = sp.TryGetProperty("recording", out var rc) && rc.GetBoolean();
            int rmSteps = sp.TryGetProperty("rematch_steps", out var rs) ? rs.GetInt32() : 0;
            static string P(bool on) => on ? "placed" : "not placed";
            TxtSpots.Text = $"Towers {sp.GetProperty("towers").GetInt32()} of 6  ·  Hand cards {sp.GetProperty("cards").GetInt32()} of 4  ·  Ability buttons {abil}\n"
                          + $"Emote button {P(eb)}  ·  Good luck {P(gl)}  ·  Good game {P(gg)}  ·  Emotes {emotes}\n"
                          + $"Rematch button {(rm && !rmPic ? "placed, no picture" : P(rm))}  ·  Rematch steps {(rmSteps > 0 ? rmSteps.ToString() : "none")}";
            var miss = new List<string>();
            if (!eb) miss.Add("the Emote button");
            if (ChkEmoteGl.IsChecked == true && !gl) miss.Add("the Good luck point");
            if (ChkEmoteGg.IsChecked == true && !gg) miss.Add("the Good game point");
            if (SlEmotes.Value > 0 && emotes == 0) miss.Add("at least one Emote point");
            TxtEmoteSpots.Text = miss.Count > 0
                ? "Not placed yet: " + string.Join(", ", miss) + ". Drag them into place in Calibration."
                : $"Emote button and {emotes} emote{(emotes == 1 ? "" : "s")} placed. Change them in Calibration.";
            TxtEmoteSpots.Foreground = (Brush)Application.Current.Resources[miss.Count > 0 ? "WarnBrush" : "DimBrush"];
            BtnMarkRematch.Content = rm ? "Re-mark rematch button" : "Mark rematch button";
            if (FindName("BtnRecordRematch") is Button rec)
                rec.Content = recording ? "Stop recording" : (rmSteps > 0 ? "Re-record rematch steps" : "Record rematch steps");
            BtnMarkAbility.Content = abil > 0 ? "Re-mark ability button" : "Mark ability button";
        }

        if (msg.TryGetProperty("sim_note", out var sn)) TxtSimNote.Text = sn.GetString() ?? "";

        if (msg.TryGetProperty("telemetry", out var tel))
        {
            bool hasBattle = tel.GetProperty("has_battle").GetBoolean();
            var slotBorders = new[] { Slot0, Slot1, Slot2, Slot3 };
            var slotTexts = new[] { SlotTxt0, SlotTxt1, SlotTxt2, SlotTxt3 };
            static void Show(TextBlock txt, string card) => txt.Text = card is "-" or "" ? "-" : PrettyName(card);
            if (hasBattle)
            {
                double ms = tel.GetProperty("ms").GetDouble();
                _lastElixir = tel.GetProperty("elixir").GetDouble();
                TxtClock.Text = $"{(int)(ms / 60000)}:{(int)(ms / 1000) % 60:00}";
                TxtElixir.Text = _lastElixir.ToString("0.0", CultureInfo.InvariantCulture);
                UpdateElixirBar();

                var hand = tel.GetProperty("hand").EnumerateArray().Select(x => x.GetString() ?? "-").ToList();
                string? p1 = tel.TryGetProperty("plan_first", out var pf) && pf.ValueKind == JsonValueKind.String ? pf.GetString() : null;
                var pRest = tel.TryGetProperty("plan_rest", out var pr)
                    ? pr.EnumerateArray().Select(x => x.GetString() ?? "").ToHashSet()
                    : new HashSet<string>();

                for (int i = 0; i < 4; i++)
                {
                    string cname = i < hand.Count ? hand[i] : "-";
                    Show(slotTexts[i], cname);
                    if (cname == p1)
                    {
                        slotBorders[i].BorderBrush = (Brush)Application.Current.Resources["OkBrush"];
                        slotBorders[i].Background = (Brush)Application.Current.Resources["OkBgBrush"];
                    }
                    else if (pRest.Contains(cname))
                    {
                        slotBorders[i].BorderBrush = (Brush)Application.Current.Resources["WarnBdBrush"];
                        slotBorders[i].Background = (Brush)Application.Current.Resources["WarnBgBrush"];
                    }
                    else
                    {
                        slotBorders[i].BorderBrush = (Brush)Application.Current.Resources["BorderBrush"];
                        slotBorders[i].Background = (Brush)Application.Current.Resources["InsetBrush"];
                    }
                }
                Show(SlotNext, tel.TryGetProperty("next", out var nx) ? nx.GetString() ?? "-" : "-");
                TxtPlan.Text = tel.GetProperty("plan_text").GetString() ?? "";
            }
            else
            {
                _lastElixir = 0;
                TxtClock.Text = "–";
                TxtElixir.Text = "–";
                UpdateElixirBar();
                for (int i = 0; i < 4; i++)
                {
                    Show(slotTexts[i], "-");
                    slotBorders[i].BorderBrush = (Brush)Application.Current.Resources["BorderBrush"];
                    slotBorders[i].Background = (Brush)Application.Current.Resources["InsetBrush"];
                }
                Show(SlotNext, "-");
                TxtPlan.Text = tel.TryGetProperty("status", out var stt) ? stt.GetString() ?? "Waiting..." : "Waiting...";
            }
        }

        if (msg.TryGetProperty("logs", out var logs))
        {
            foreach (var item in logs.EnumerateArray())
            {
                string? line = item.GetString();
                if (!string.IsNullOrEmpty(line)) AppendLog(line);
            }
        }
        StateApplied(msg);
    }

    private void SyncControls(JsonElement s)
    {
        _syncing = true;
        try
        {
            foreach (var (key, (sl, tb, fmt)) in _sliders)
            {
                if (s.TryGetProperty(key, out var val) && val.ValueKind == JsonValueKind.Number)
                {
                    double v = val.GetDouble();
                    sl.Value = Math.Clamp(v, sl.Minimum, sl.Maximum);
                    tb.Text = v.ToString(fmt, CultureInfo.InvariantCulture);
                }
            }
            if (s.TryGetProperty("input_mode", out var im)) SetInputModeUI(im.GetString() ?? "mouse");
            if (s.TryGetProperty("method", out var mt)) SetMethodUI(mt.GetString() ?? "click");
            if (s.TryGetProperty("arm_key", out var ak)) SetArmKey(ak.GetString() ?? "F8");
            foreach (var (chip, key) in new[] { (ChipArrow1, "arrow_1"), (ChipArrow2, "arrow_2"), (ChipArrow3, "arrow_3") })
                if (s.TryGetProperty(key, out var c) && HexBrush(c.GetString() ?? "") is Brush b) chip.Background = b;
        }
        finally
        {
            _syncing = false;
        }
    }

    private void SetInputModeUI(string mode)
    {
        _inputMode = mode == "adb" ? "adb" : "mouse";
        BtnInMouse.Style = (Style)Application.Current.Resources[_inputMode == "mouse" ? "SegBtnActive" : "SegBtn"];
        BtnInAdb.Style = (Style)Application.Current.Resources[_inputMode == "adb" ? "SegBtnActive" : "SegBtn"];
    }

    private void SetMethodUI(string method)
    {
        _method = method == "drag" ? "drag" : "click";
        bool isClick = _method == "click";
        BtnMetClick.Style = (Style)Application.Current.Resources[isClick ? "SegBtnActive" : "SegBtn"];
        BtnMetDrag.Style = (Style)Application.Current.Resources[isClick ? "SegBtn" : "SegBtnActive"];
        RowTapGap.Visibility = isClick ? Visibility.Visible : Visibility.Collapsed;
        RowTapJitter.Visibility = isClick ? Visibility.Visible : Visibility.Collapsed;
        RowDragMs.Visibility = isClick ? Visibility.Collapsed : Visibility.Visible;
    }

    private void SetPill(System.Windows.Shapes.Ellipse dot, TextBlock txt, bool ok, bool warn = false)
    {
        dot.Fill = (Brush)Application.Current.Resources[ok ? "OkBrush" : warn ? "WarnBrush" : "DimBrush"];
        txt.Foreground = (Brush)Application.Current.Resources[ok ? "TextBrush" : warn ? "MutedBrush" : "DimBrush"];
    }

    private void UpdateElixirBar()
    {
        if (ElixirFill.Parent is FrameworkElement parent && parent.ActualWidth > 0)
            ElixirFill.Width = Math.Clamp(_lastElixir / 10.0, 0.0, 1.0) * parent.ActualWidth;
    }

    private void AppendLog(string line)
    {
        if (TxtLog.Text.Length > 0) TxtLog.AppendText(Environment.NewLine);
        TxtLog.AppendText(line);
        if (TxtLog.LineCount > 400)
            TxtLog.Text = string.Join(Environment.NewLine, TxtLog.Text.Split(Environment.NewLine).TakeLast(300));
        TxtLog.ScrollToEnd();
    }

    private void OnMinimize(object s, RoutedEventArgs e) => WindowState = WindowState.Minimized;
    private void OnCloseClick(object s, RoutedEventArgs e) => Close();

    private void OnStartCrmem(object s, RoutedEventArgs e) => SendAction("start_crmem");
    private void OnToggleArm(object s, RoutedEventArgs e) => SendAction("toggle_arm");
    private void OnToggleOverlay(object s, RoutedEventArgs e) => SendAction("toggle_overlay");
    private void OnToggleDry(object s, RoutedEventArgs e) => SendAction("toggle_dry");
    private void OnToggleDig(object s, RoutedEventArgs e) => SendAction("toggle_dig");
    private void OnToggleDigMark(object s, RoutedEventArgs e) => SendAction("toggle_overlay_dig");
    private void OnRate2(object s, RoutedEventArgs e) { if (_rate != 2) SendAction("toggle_rate"); }
    private void OnRate4(object s, RoutedEventArgs e) { if (_rate != 4) SendAction("toggle_rate"); }
    private void OnToggleRematch(object s, RoutedEventArgs e) => SendAction("toggle_rematch");
    private void OnMarkRematch(object s, RoutedEventArgs e) => SendAction("mark_rematch");
    private void OnRecordRematch(object s, RoutedEventArgs e) => SendAction("record_rematch");
    private void OnToggleEmoteGl(object s, RoutedEventArgs e) => SendAction("toggle_emote_gl");
    private void OnToggleEmoteGg(object s, RoutedEventArgs e) => SendAction("toggle_emote_gg");
    private void OnToggleEmoteQuiet(object s, RoutedEventArgs e) => SendAction("toggle_emote_quiet_losing");
    private void OnToggleLabels(object s, RoutedEventArgs e) =>
        SendSettings(new Dictionary<string, object> { ["arrow_labels"] = ChkLabels.IsChecked == true });
    private void OnMarkAbility(object s, RoutedEventArgs e) => SendAction("mark_ability");
    private void OnToggleLogs(object s, RoutedEventArgs e) => SendAction("toggle_logs");
    private void OnOpenLogs(object s, RoutedEventArgs e) => SendAction("open_logs");
    private void OnCalibrate(object s, RoutedEventArgs e) => SendAction("calibrate");

    private void OnInputMouse(object s, RoutedEventArgs e)
    {
        SetInputModeUI("mouse");
        SendSettings(new Dictionary<string, object> { ["input_mode"] = "mouse" });
    }

    private void OnInputAdb(object s, RoutedEventArgs e)
    {
        SetInputModeUI("adb");
        SendSettings(new Dictionary<string, object> { ["input_mode"] = "adb" });
    }

    private void OnMethodClick(object s, RoutedEventArgs e)
    {
        SetMethodUI("click");
        SendSettings(new Dictionary<string, object> { ["method"] = "click" });
    }

    private void OnMethodDrag(object s, RoutedEventArgs e)
    {
        SetMethodUI("drag");
        SendSettings(new Dictionary<string, object> { ["method"] = "drag" });
    }

    private void OnClearLog(object s, RoutedEventArgs e)
    {
        TxtLog.Clear();
        SendAction("clear_log");
    }

    private void OnResetDefaults(object s, RoutedEventArgs e) => SendAction("reset_defaults");
}
