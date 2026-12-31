using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;

namespace FluentControl.Services;

// Deliberately separate from the device key directory, user settings, logs and exports.
internal sealed class DesktopCredentialStore(string path)
{
    internal static DesktopCredentialStore ForCurrentUser() => new(Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "FluentControl", "Account", "desktop-session.bin"));

    internal bool Exists => File.Exists(path);
    internal void Delete()
    {
        try { File.Delete(path); }
        catch (DirectoryNotFoundException) { }
    }

    // Only the version, expiry and rotating refresh credential are inside the DPAPI blob.
    private static ReadOnlySpan<byte> Magic => "FCR1"u8;
    private const int Size = 4 + sizeof(long) + 43;

    internal (string Secret, DateTimeOffset Expires)? Read()
    {
        if (!Exists) return null;
        try
        {
            using var file = File.OpenRead(path);
            if (file.Length is < 1 or > 4096) throw new InvalidDataException();
            var encrypted = new byte[file.Length];
            file.ReadExactly(encrypted);
            var plain = CurrentUserProtection.Transform(encrypted, false);
            try
            {
                if (plain.Length != Size || !plain.AsSpan().StartsWith(Magic)) throw new InvalidDataException();
                var expires = DateTimeOffset.FromUnixTimeSeconds(BinaryPrimitives.ReadInt64LittleEndian(plain.AsSpan(4)));
                var secret = Encoding.ASCII.GetString(plain, 12, 43);
                if (!DesktopSession.IsSecret(secret)) throw new InvalidDataException();
                return (secret, expires);
            }
            finally { CryptographicOperations.ZeroMemory(plain); }
        }
        catch (Exception ex) when (ex is CryptographicException or InvalidDataException or ArgumentOutOfRangeException)
        {
            Delete();
            return null;
        }
    }

    internal void Save(string secret, DateTimeOffset expires)
    {
        if (!DesktopSession.IsSecret(secret)) throw new InvalidDataException();
        var plain = new byte[Size];
        var temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            Magic.CopyTo(plain);
            BinaryPrimitives.WriteInt64LittleEndian(plain.AsSpan(4), expires.ToUnixTimeSeconds());
            Encoding.ASCII.GetBytes(secret, plain.AsSpan(12));
            var encrypted = CurrentUserProtection.Transform(plain, true);
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            // The old file stays intact until a complete, encrypted replacement is available.
            using (var file = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                file.Write(encrypted);
                file.Flush(flushToDisk: true);
            }
            File.Move(temp, path, true);
        }
        finally
        {
            CryptographicOperations.ZeroMemory(plain);
            if (File.Exists(temp)) File.Delete(temp);
        }
    }
}
