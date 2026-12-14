using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace NeoClassicManager.Core;

/// <summary>What Windows itself says about one existing directory and the volume holding it.</summary>
/// <param name="FinalPath">The path with short names, substituted drives and casing resolved.</param>
internal sealed record FileSystemFacts(
    string FinalPath,
    ulong VolumeSerial,
    string FileId,
    string FileSystem,
    DriveType DriveType,
    long? AvailableBytes,
    int ClusterBytes)
{
    private const uint ShareAll = 0x7;
    private const uint OpenExisting = 3;
    private const uint BackupSemantics = 0x02000000; // needed to open a directory
    private const int FileIdInfoClass = 18;

    /// <summary>
    /// Opens the directory for attributes only. The caller has made sure that no reparse point is on the way,
    /// because opening follows one. Null when Windows cannot tell.
    /// </summary>
    public static FileSystemFacts? Query(string directory)
    {
        if (!OperatingSystem.IsWindows()) return null;
        using var handle = CreateFileW(
            directory, 0, ShareAll, IntPtr.Zero, OpenExisting, BackupSemantics, IntPtr.Zero);
        if (handle.IsInvalid) return null;

        var buffer = new char[32768];
        uint length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Length, 0);
        if (length == 0 || length >= buffer.Length) return null;
        var final = new string(buffer, 0, (int)length);
        final = final.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase) ? @"\\" + final[8..]
            : final.StartsWith(@"\\?\", StringComparison.Ordinal) ? final[4..]
            : final;
        final = Path.TrimEndingDirectorySeparator(final);

        if (!GetFileInformationByHandleEx(handle, FileIdInfoClass, out var id, (uint)Marshal.SizeOf<FileIdInfo>()))
            return null;
        var name = new StringBuilder(64);
        if (!GetVolumeInformationByHandleW(handle, null, 0, out _, out _, out _, name, (uint)name.Capacity))
            return null;

        bool network = final.StartsWith(@"\\", StringComparison.Ordinal);
        var type = network ? DriveType.Network : (DriveType)GetDriveTypeW(Path.GetPathRoot(final) + "\\");
        var slashed = final + "\\";
        long? available = GetDiskFreeSpaceExW(slashed, out var free, out _, out _)
            ? (long)Math.Min(free, long.MaxValue) : null;
        int cluster = GetDiskFreeSpaceW(slashed, out var sectors, out var bytes, out _, out _)
            ? (int)Math.Min((long)sectors * bytes, int.MaxValue) : 64 * 1024; // unknown: assume large clusters

        return new(final, id.VolumeSerialNumber, $"{id.VolumeSerialNumber:x16}-{id.High:x16}{id.Low:x16}",
            name.ToString(), type, available, cluster);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct FileIdInfo
    {
        public ulong VolumeSerialNumber;
        public ulong Low;
        public ulong High;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(
        string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, [Out] char[] path, uint size, uint flags);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandleEx(
        SafeFileHandle handle, int infoClass, out FileIdInfo info, uint size);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool GetVolumeInformationByHandleW(
        SafeFileHandle handle, StringBuilder? volumeName, uint volumeNameSize, out uint serial,
        out uint maxComponent, out uint flags, StringBuilder fileSystemName, uint fileSystemNameSize);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern uint GetDriveTypeW(string root);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool GetDiskFreeSpaceExW(
        string directory, out ulong availableToCaller, out ulong total, out ulong totalFree);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool GetDiskFreeSpaceW(
        string directory, out uint sectorsPerCluster, out uint bytesPerSector, out uint freeClusters,
        out uint totalClusters);
}
