using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shell;

namespace ZClashUI;

public partial class MainWindow
{
    private const double BaseW = 980, BaseH = 640;
    private static readonly (string name, double v)[] Sizes = { ("Small", 0.85), ("Normal", 1.0), ("Large", 1.15), ("Larger", 1.3) };

    private sealed record Theme(string Key, string Name, double Hue, double Sat, string Accent);
    private static readonly Theme[] Themes =
    {
        new("graphite", "Graphite", 0, 0, "#4CC38A"),
        new("midnight", "Midnight", 224, 0.26, "#6AA6FF"),
        new("plum", "Plum", 292, 0.20, "#F070B0"),
        new("ember", "Ember", 22, 0.20, "#F5A04A"),
        new("lagoon", "Lagoon", 188, 0.24, "#35D0C0"),
        new("violet", "Violet", 258, 0.24, "#A78BFA"),
    };
    private static readonly string[] Greys = { "BgBrush", "SideBrush", "SurfaceBrush", "Surface2Brush", "InsetBrush", "BorderBrush", "BorderHiBrush",
                                               "TrackBrush", "Track2Brush", "ThumbBrush", "Hover2Brush", "Hover3Brush" };
    private readonly Dictionary<string, Color> _stock = new();
    private string _theme = "graphite";
    private string _ovStyle = "legacy";
    private bool _themeSent;
    private static readonly (string key, string name)[] OvStyles = { ("legacy", "Legacy"), ("glow", "Glow"), ("comet", "Comet"), ("minimal", "Minimal") };
    private double _scale = 1.0;

    private static string LookFile => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "ZClash", "ui.json");

    partial void WindowReady()
    {
        _squareCorners = true;
        foreach (var k in Greys.Concat(new[] { "OkBrush", "OkBgBrush", "OkBdBrush" }))
            if (Application.Current.Resources[k] is SolidColorBrush b) _stock[k] = b.Color;

        bool shot = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ZCLASH_SHOT"));
        if (shot)
        {
            if (Environment.GetEnvironmentVariable("ZCLASH_THEME") is { Length: > 0 } t) _theme = t;
            if (double.TryParse(Environment.GetEnvironmentVariable("ZCLASH_SCALE"), System.Globalization.NumberStyles.Float,
                                System.Globalization.CultureInfo.InvariantCulture, out double s)) _scale = s;
        }
        else
        {
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(LookFile));
                if (doc.RootElement.TryGetProperty("theme", out var t) && t.GetString() is { } ts) _theme = ts;
                if (doc.RootElement.TryGetProperty("scale", out var s) && s.TryGetDouble(out double sv)) _scale = sv;
            }
            catch { }
        }
        if (!Themes.Any(x => x.Key == _theme)) _theme = "graphite";
        _scale = Sizes.OrderBy(x => Math.Abs(x.v - _scale)).First().v;
        ApplyTheme();
        ApplyScale(false);
        BuildLookControls();
        BuildOverlayStyles();
    }

    private void SaveLook()
    {
        if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("ZCLASH_SHOT"))) return;
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LookFile)!);
            File.WriteAllText(LookFile, JsonSerializer.Serialize(new Dictionary<string, object> { ["theme"] = _theme, ["scale"] = _scale }));
        }
        catch { }
    }

    private void ApplyScale(bool keepCentre)
    {
        double s = _scale;
        var wa = SystemParameters.WorkArea;
        while (s > 0.85 && (BaseW * s > wa.Width || BaseH * s > wa.Height)) s -= 0.05;
        ((FrameworkElement)Content).LayoutTransform = Math.Abs(s - 1.0) < 0.001 ? Transform.Identity : new ScaleTransform(s, s);
        double cx = Left + Width / 2, cy = Top + Height / 2;
        Width = BaseW * s;
        Height = BaseH * s;
        if (keepCentre && !double.IsNaN(cx) && !double.IsNaN(cy))
        {
            Left = Math.Max(wa.Left, Math.Min(cx - Width / 2, wa.Right - Width));
            Top = Math.Max(wa.Top, Math.Min(cy - Height / 2, wa.Bottom - Height));
        }
        WindowChrome.SetWindowChrome(this, new WindowChrome { CaptionHeight = 46 * s, CornerRadius = new CornerRadius(0),
                                                               GlassFrameThickness = new Thickness(0), ResizeBorderThickness = new Thickness(0) });
    }

    private static Color Hsl(double h, double s, double l)
    {
        double c = (1 - Math.Abs(2 * l - 1)) * s, x = c * (1 - Math.Abs(h / 60 % 2 - 1)), m = l - c / 2;
        (double r, double g, double b) = h < 60 ? (c, x, 0d) : h < 120 ? (x, c, 0d) : h < 180 ? (0d, c, x) : h < 240 ? (0d, x, c) : h < 300 ? (x, 0d, c) : (c, 0d, x);
        return Color.FromRgb((byte)Math.Round((r + m) * 255), (byte)Math.Round((g + m) * 255), (byte)Math.Round((b + m) * 255));
    }

    private static Color Mix(Color a, Color b, double t) =>
        Color.FromRgb((byte)(a.R + (b.R - a.R) * t), (byte)(a.G + (b.G - a.G) * t), (byte)(a.B + (b.B - a.B) * t));

    private Dictionary<string, Color> Palette(Theme t)
    {
        var p = new Dictionary<string, Color>(_stock);
        if (t.Key == "graphite") return p;
        foreach (var k in Greys)
        {
            if (!_stock.TryGetValue(k, out var c)) continue;
            double l = (Math.Max(c.R, Math.Max(c.G, c.B)) + Math.Min(c.R, Math.Min(c.G, c.B))) / 510.0;
            p[k] = Hsl(t.Hue, t.Sat, l);
        }
        var accent = (Color)ColorConverter.ConvertFromString(t.Accent);
        var dark = p.TryGetValue("InsetBrush", out var d) ? d : Colors.Black;
        p["OkBrush"] = accent;
        p["OkBgBrush"] = Mix(dark, accent, 0.13);
        p["OkBdBrush"] = Mix(dark, accent, 0.36);
        return p;
    }

    private void ApplyTheme()
    {
        var t = Themes.First(x => x.Key == _theme);
        foreach (var (k, c) in Palette(t))
        {
            var b = new SolidColorBrush(c);
            b.Freeze();
            Application.Current.Resources[k] = b;
        }
        _modelsKey = "";
        UpdateArmButton();
        SendTheme();
    }

    private static string Hex(Color c) => $"#{c.R:x2}{c.G:x2}{c.B:x2}";

    private void SendTheme()
    {
        if (Application.Current.Resources["InsetBrush"] is SolidColorBrush panel && Application.Current.Resources["OkBrush"] is SolidColorBrush accent)
            SendSettings(new Dictionary<string, object> { ["theme_panel"] = Hex(panel.Color), ["theme_accent"] = Hex(accent.Color) });
    }

    private void BuildOverlayStyles()
    {
        OvStyleBtns.Children.Clear();
        foreach (var (key, name) in OvStyles)
        {
            var b = new Button { Content = name, Style = (Style)Application.Current.Resources[key == _ovStyle ? "SegBtnActive" : "SegBtn"] };
            b.Click += (_, _) => { _ovStyle = key; SendSettings(new Dictionary<string, object> { ["overlay_style"] = key }); BuildOverlayStyles(); };
            OvStyleBtns.Children.Add(b);
        }
    }

    private void TrimPlayLines(JsonElement msg)
    {
        static Visibility Vis(bool on) => on ? Visibility.Visible : Visibility.Collapsed;
        string auto = TxtAutoState.Text ?? "", sim = (TxtSimNote.Text ?? "").Trim().ToLowerInvariant();
        TxtAutoState.Visibility = Vis(auto.Length > 0 && !auto.Contains(" to arm") && !auto.Contains(" to resume"));
        TxtSimNote.Visibility = Vis(sim.Length > 0 && sim != "model ready" && !sim.StartsWith("model starting"));
        if (msg.TryGetProperty("telemetry", out var tel) && tel.TryGetProperty("has_battle", out var hb))
        {
            string plan = (TxtPlan.Text ?? "").Trim().ToLowerInvariant();
            bool waiting = plan.Length == 0 || plan == "ok" || plan.StartsWith("waiting") || plan.StartsWith("looking for")
                           || plan.StartsWith("starting") || plan.StartsWith("no battle");
            TxtPlan.Visibility = Vis(hb.GetBoolean() || !waiting);
        }
    }

    private bool _limitSync;
    private DateTime _limitTouched = DateTime.MinValue;

    private static string LimitText(double h)
    {
        if (h <= 0) return "no limit";
        int m = (int)Math.Ceiling(h * 60 - 1e-6);
        return m >= 60 ? $"{m / 60} h {m % 60:00} min" : $"{m} min";
    }

    private void OnRematchLimit(object s, RoutedPropertyChangedEventArgs<double> e)
    {
        if (TxtRematchLimit == null) return;
        TxtRematchLimit.Text = LimitText(e.NewValue);
        if (_limitSync) return;
        _limitTouched = DateTime.UtcNow;
        SendSettings(new Dictionary<string, object> { ["rematch_limit_h"] = Math.Round(e.NewValue * 12) / 12 });
    }

    private void SyncRematchLimit(JsonElement st)
    {
        bool on = st.TryGetProperty("auto_rematch", out var ar) && ar.ValueKind == JsonValueKind.True;
        RowRematchLimit.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (!st.TryGetProperty("rematch_limit_h", out var lv) || lv.ValueKind != JsonValueKind.Number) return;
        if (SlRematchLimit.IsMouseCaptureWithin || (DateTime.UtcNow - _limitTouched).TotalSeconds < 1.0) return;
        _limitSync = true;
        SlRematchLimit.Value = Math.Clamp(lv.GetDouble(), 0, 12);
        _limitSync = false;
    }

    partial void StateApplied(JsonElement msg)
    {
        TrimPlayLines(msg);
        PhoneState(msg);
        if (!msg.TryGetProperty("settings", out var st)) return;
        SyncRematchLimit(st);
        if (st.TryGetProperty("overlay_style", out var os) && os.GetString() is { } style && style != _ovStyle && OvStyles.Any(x => x.key == style))
        {
            _ovStyle = style;
            BuildOverlayStyles();
        }
        if (ColourPop.IsOpen == false && st.TryGetProperty("arrow_placed", out var ap) && HexBrush(ap.GetString() ?? "") is Brush pb) ChipPlaced.Background = pb;
        if (st.TryGetProperty("placed_label", out var pl) && pl.ValueKind is JsonValueKind.True or JsonValueKind.False)
            ChkPlacedLabel.IsChecked = pl.GetBoolean();
        if (!_themeSent)
        {
            _themeSent = true;
            SendTheme();
        }
    }

    private void OnTogglePlacedLabel(object sender, RoutedEventArgs e) =>
        SendSettings(new Dictionary<string, object> { ["placed_label"] = ChkPlacedLabel.IsChecked == true });

    private void BuildLookControls()
    {
        SizeBtns.Children.Clear();
        foreach (var (name, v) in Sizes)
        {
            var b = new Button { Content = name, Style = (Style)Application.Current.Resources[Math.Abs(v - _scale) < 0.001 ? "SegBtnActive" : "SegBtn"] };
            b.Click += (_, _) => { _scale = v; ApplyScale(true); SaveLook(); BuildLookControls(); };
            SizeBtns.Children.Add(b);
        }

        ThemeBtns.Children.Clear();
        foreach (var t in Themes)
        {
            var p = Palette(t);
            bool on = t.Key == _theme;
            var chips = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 9) };
            foreach (var k in new[] { "SurfaceBrush", "BorderHiBrush", "OkBrush" })
                chips.Children.Add(new Border { Width = k == "OkBrush" ? 30 : 22, Height = 12, CornerRadius = new CornerRadius(4), Margin = new Thickness(0, 0, 5, 0),
                                                Background = new SolidColorBrush(p[k]) });
            var body = new StackPanel();
            body.Children.Add(chips);
            body.Children.Add(new TextBlock { Text = t.Name, FontSize = 12.5, FontWeight = on ? FontWeights.SemiBold : FontWeights.Normal,
                                              Foreground = (Brush)Application.Current.Resources[on ? "TextBrush" : "MutedBrush"] });
            var tile = new Border
            {
                Width = 140, Padding = new Thickness(12, 12, 12, 10), Margin = new Thickness(0, 0, 10, 10), CornerRadius = new CornerRadius(8),
                Background = new SolidColorBrush(p["BgBrush"]), BorderThickness = new Thickness(on ? 1.5 : 1),
                BorderBrush = new SolidColorBrush(on ? p["OkBrush"] : p["BorderBrush"]), Cursor = Cursors.Hand, Child = body,
            };
            tile.MouseLeftButtonUp += (_, _) => { _theme = t.Key; ApplyTheme(); SaveLook(); BuildLookControls(); };
            ThemeBtns.Children.Add(tile);
        }
    }

    partial void NavExtra()
    {
        bool on = NavSettings.IsChecked == true;
        PageSettings.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (on) PageShown(PageSettings);
        bool phone = NavPhone.IsChecked == true;
        PagePhone.Visibility = phone ? Visibility.Visible : Visibility.Collapsed;
        if (phone) PageShown(PagePhone);
    }

    partial void ShotNavs(List<RadioButton> navs) { navs.Add(NavPhone); navs.Add(NavSettings); }
}
