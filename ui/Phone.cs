using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;

namespace ZClashUI;

public partial class MainWindow
{
    private bool _phoneSync;
    private int _phoneWin;
    private DateTime _phoneTouched = DateTime.MinValue;
    private DispatcherTimer? _phoneTimer;
    private readonly Dictionary<string, int> _phonePending = new();

    private void SendPhone(string key, object value) => SendJson(new { cmd = "action", action = "remote_set", key, value });

    private void OnPhoneToggle(object s, RoutedEventArgs e) => SendAction("toggle_remote");

    private void OnPhoneCopyUrl(object s, RoutedEventArgs e)
    {
        string first = TbPhoneUrl.Text.Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault(x => x.StartsWith("http")) ?? "";
        if (first.Length > 0) Clipboard.SetText(first);
    }

    private void OnPhoneSlider(object s, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!IsLoaded || s is not Slider sl || sl.Tag is not string key) return;
        PhoneValueText(key, (int)Math.Round(sl.Value));
        if (_phoneSync) return;
        _phoneTouched = DateTime.UtcNow;
        _phonePending[key] = key == "size" && _phoneWin > 0 && sl.Value >= sl.Maximum - 0.5 ? 4096 : (int)Math.Round(sl.Value);
        _phoneTimer ??= new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(350) };
        _phoneTimer.Tick -= PhoneFlush;
        _phoneTimer.Tick += PhoneFlush;
        _phoneTimer.Stop();
        _phoneTimer.Start();
    }

    private void PhoneFlush(object? s, EventArgs e)
    {
        _phoneTimer?.Stop();
        foreach (var (k, v) in _phonePending) SendPhone(k, v);
        _phonePending.Clear();
    }

    private void PhoneValueText(string key, int v)
    {
        var label = key switch { "size" => TxtPhoneSize, "quality" => TxtPhoneQuality, _ => TxtPhoneFps };
        if (label != null) label.Text = key switch
        {
            "size" => _phoneWin > 0 && v >= _phoneWin ? $"full ({_phoneWin} px)" : $"{v} px",
            "fps" => $"{v} / s",
            _ => v.ToString(),
        };
    }

    private void PhoneState(JsonElement msg)
    {
        if (!msg.TryGetProperty("remote", out var r) || r.ValueKind != JsonValueKind.Object) return;
        bool B(string k, bool d) => r.TryGetProperty(k, out var v) && v.ValueKind is JsonValueKind.True or JsonValueKind.False ? v.GetBoolean() : d;
        bool on = B("on", false);
        _phoneSync = true;
        if (ChkPhone.IsChecked != on) ChkPhone.IsChecked = on;
        var urls = r.TryGetProperty("urls", out var u) && u.ValueKind == JsonValueKind.Array
            ? u.EnumerateArray().Select(x => x.GetString() ?? "").Where(x => x.Length > 0).ToList() : new List<string>();
        string url = !on ? "Switch the phone page on first."
                   : urls.Count > 0 ? string.Join("   ", urls)
                   : "No Tailscale address on this PC yet. Start Tailscale and sign in; it is picked up within 20 seconds.";
        if (TbPhoneUrl.Text != url) TbPhoneUrl.Text = url;
        bool busy = (DateTime.UtcNow - _phoneTouched).TotalSeconds < 1.5 || _phonePending.Count > 0;
        int win = r.TryGetProperty("window", out var wv) && wv.ValueKind == JsonValueKind.Number ? wv.GetInt32() : 0;
        if (win > 0 && win != _phoneWin && !SlPhoneSize.IsMouseCaptureWithin)
        {
            _phoneWin = win;
            SlPhoneSize.Minimum = Math.Min(480, win);
            SlPhoneSize.Maximum = Math.Max(win, SlPhoneSize.Minimum);
            PhoneValueText("size", (int)Math.Round(SlPhoneSize.Value));
        }
        foreach (var (sl, key) in new[] { (SlPhoneSize, "size"), (SlPhoneQuality, "quality"), (SlPhoneFps, "fps") })
            if (!busy && !sl.IsMouseCaptureWithin && r.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Number
                && Math.Abs(sl.Value - Math.Clamp(v.GetDouble(), sl.Minimum, sl.Maximum)) > 0.5)
                sl.Value = Math.Clamp(v.GetDouble(), sl.Minimum, sl.Maximum);
        _phoneSync = false;
    }
}
