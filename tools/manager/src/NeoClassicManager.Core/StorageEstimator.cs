namespace NeoClassicManager.Core;

/// <summary>
/// Free space needed by the proposed transaction: the new release is copied into staging on the Forge volume, one
/// permanent copy (full or selective) is written, and the old directory is renamed aside and the staging renamed
/// into place. Renames stay on the volume and cost nothing. A different strategy has to estimate again.
/// </summary>
internal static class StorageEstimator
{
    /// <summary>A directory entry and file record, rounded up generously.</summary>
    private const long PerObject = 1024;

    /// <summary>One line of a preservation manifest or journal.</summary>
    private const long PerJournalEntry = 512;

    private const long FixedMetadata = 1024 * 1024;
    private const long MinimumMargin = 128L * 1024 * 1024;

    /// <param name="newFiles">Sizes of the release files.</param>
    /// <param name="existing">Every object of the current installation, empty for a first installation.</param>
    /// <param name="selected">The objects of a selective copy.</param>
    public static StorageEstimate Estimate(
        IReadOnlyList<ManifestFile> newFiles, long manifestBytes, IReadOnlyList<InventoryEntry> existing,
        IReadOnlyList<PlannedItem> selected, PermanentCopy copy, int clusterBytes, long? available)
    {
        long newBytes = PreservationPlanner.Sum(newFiles.Select(f => f.SizeBytes));
        long existingBytes = PreservationPlanner.Sum(existing.Select(e => e.Size));
        long selectiveBytes = copy == PermanentCopy.SelectiveFiles
            ? PreservationPlanner.Sum(selected.Select(i => i.SizeBytes ?? 0)) : 0;
        long fullBytes = copy == PermanentCopy.FullSnapshot ? existingBytes : 0;
        try
        {
            checked
            {
                long cluster = Math.Max(clusterBytes, 512);
                long Allocation(long size) => (size % cluster == 0 ? 0 : cluster - size % cluster) + PerObject;

                long overhead = FixedMetadata + manifestBytes;
                long releaseObjects = newFiles.Count
                    + PreservationPlanner.Directories(newFiles.Select(f => f.Path)).Count;
                foreach (var file in newFiles) overhead += Allocation(file.SizeBytes);
                overhead += (releaseObjects - newFiles.Count) * (cluster + PerObject);

                if (copy == PermanentCopy.FullSnapshot)
                    foreach (var entry in existing) overhead += Allocation(entry.Size) + PerJournalEntry;
                else if (copy == PermanentCopy.SelectiveFiles)
                {
                    foreach (var item in selected) overhead += Allocation(item.SizeBytes ?? 0) + PerJournalEntry;
                    // Parent directories of a selective copy may be needed for every preserved object.
                    overhead += PreservationPlanner.Directories(selected.Select(i => i.Path)).Count
                        * (cluster + PerObject);
                }
                overhead += existing.Count * PerJournalEntry;

                long written = newBytes + selectiveBytes + fullBytes + overhead;
                long margin = Math.Max(MinimumMargin, written / 10);
                long required = written + margin;
                var status = existingBytes == long.MaxValue ? StorageStatus.Unreliable
                    : available is null ? StorageStatus.FreeSpaceUnknown
                    : available.Value < required ? StorageStatus.Insufficient
                    : StorageStatus.Sufficient;
                return new(status, existingBytes, newBytes, selectiveBytes, fullBytes, overhead, margin, required,
                    available);
            }
        }
        catch (OverflowException)
        {
            return new(StorageStatus.Unreliable, existingBytes, newBytes, selectiveBytes, fullBytes, 0, 0,
                long.MaxValue, available);
        }
    }
}
