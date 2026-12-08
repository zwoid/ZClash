using System.IO;
using System.IO.Compression;
using System.Text;

namespace ZClashUI;

public static class Payload
{
    private const string Magic = "ZCLPAYLD";
    private static long _offset, _length;
    private static string? _id;

    public static string? Root { get; private set; }

    public static bool Present => _id != null;
    public static bool Ready => Root != null && File.Exists(Path.Combine(Root, "unpacked.ok"));

    static Payload()
    {
        try
        {
            string? exe = Environment.ProcessPath;
            if (exe == null) return;
            using var f = new FileStream(exe, FileMode.Open, FileAccess.Read, FileShare.Read);
            if (f.Length < 40) return;
            f.Seek(-40, SeekOrigin.End);
            var tail = new byte[40];
            f.ReadExactly(tail);
            if (Encoding.ASCII.GetString(tail, 0, 8) != Magic) return;
            _id = Encoding.ASCII.GetString(tail, 8, 16);
            _offset = BitConverter.ToInt64(tail, 24);
            _length = BitConverter.ToInt64(tail, 32);
            if (_offset <= 0 || _length <= 0 || _offset + _length + 40 != f.Length) { _id = null; return; }
            string home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ZClash", "app");
            Root = Path.Combine(home, _id);
        }
        catch { _id = null; Root = null; }
    }

    public static void Unpack(Action<double> progress)
    {
        if (!Present || Root == null || Ready) return;
        if (Directory.Exists(Root)) Directory.Delete(Root, true);
        Directory.CreateDirectory(Root);
        using (var f = new FileStream(Environment.ProcessPath!, FileMode.Open, FileAccess.Read, FileShare.Read))
        using (var part = new Slice(f, _offset, _length))
        using (var zip = new ZipArchive(part, ZipArchiveMode.Read))
        {
            long total = 0, done = 0;
            foreach (var e in zip.Entries) total += e.Length;
            string rootFull = Path.GetFullPath(Root) + Path.DirectorySeparatorChar;
            foreach (var e in zip.Entries)
            {
                string dest = Path.GetFullPath(Path.Combine(Root, e.FullName));
                if (!dest.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase)) continue;
                if (e.FullName.EndsWith('/')) { Directory.CreateDirectory(dest); continue; }
                Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
                e.ExtractToFile(dest, true);
                done += e.Length;
                progress(total > 0 ? (double)done / total : 1.0);
            }
        }
        File.WriteAllText(Path.Combine(Root, "unpacked.ok"), _id);
        try
        {
            foreach (var d in Directory.GetDirectories(Path.GetDirectoryName(Root)!))
                if (!string.Equals(Path.GetFullPath(d), Path.GetFullPath(Root), StringComparison.OrdinalIgnoreCase))
                    Directory.Delete(d, true);
        }
        catch { }
    }

    private sealed class Slice : Stream
    {
        private readonly Stream _s; private readonly long _start, _len; private long _pos;
        public Slice(Stream s, long start, long len) { _s = s; _start = start; _len = len; }
        public override bool CanRead => true;
        public override bool CanSeek => true;
        public override bool CanWrite => false;
        public override long Length => _len;
        public override long Position { get => _pos; set => _pos = value; }
        public override int Read(byte[] buffer, int offset, int count)
        {
            long left = _len - _pos;
            if (left <= 0) return 0;
            if (count > left) count = (int)left;
            _s.Position = _start + _pos;
            int n = _s.Read(buffer, offset, count);
            _pos += n;
            return n;
        }
        public override long Seek(long offset, SeekOrigin origin)
        {
            _pos = origin switch { SeekOrigin.Begin => offset, SeekOrigin.Current => _pos + offset, _ => _len + offset };
            return _pos;
        }
        public override void Flush() { }
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
    }
}
