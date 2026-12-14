namespace NeoClassicManager.Core;

/// <summary>Decides what becomes of each object of the existing installation. Pure: it reads and writes nothing.</summary>
internal static class PreservationPlanner
{
    public const string DefaultSettings = "scripts/default_settings.txt";

    /// <param name="previous">The usable previous manifest, or null to preserve everything.</param>
    public static List<PlannedItem> Classify(Inventory inventory, ReleaseManifest? previous, ReleaseManifest next)
    {
        var newFiles = next.Files.ToDictionary(f => f.Path, StringComparer.OrdinalIgnoreCase);
        var items = new List<PlannedItem>(inventory.Entries.Count);
        if (previous is null)
        {
            foreach (var entry in inventory.Entries)
                items.Add(Item(entry,
                    entry.Problem != InventoryProblem.None ? ItemClass.Unsafe
                        : IsMetadata(entry) ? ItemClass.InstallationMetadata
                        : entry.IsOrdinaryCache ? ItemClass.PythonCache
                        : ItemClass.Unclassified,
                    entry.Problem != InventoryProblem.None ? ItemDisposition.Block : ItemDisposition.PreserveInSnapshot,
                    newFiles.ContainsKey(entry.Path)));
            return items;
        }

        var oldFiles = previous.Files.ToDictionary(f => f.Path, StringComparer.OrdinalIgnoreCase);
        var oldDirectories = Directories(previous.Files.Select(f => f.Path));
        var cacheDirectories = CacheDirectories(inventory);
        var present = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (var entry in inventory.Entries)
        {
            bool shipped = newFiles.ContainsKey(entry.Path);
            if (entry.Problem != InventoryProblem.None)
            {
                present.Add(entry.Path); // whatever it is, it is not "missing"
                items.Add(Item(entry, ItemClass.Unsafe, ItemDisposition.Block, shipped));
            }
            else if (entry.Kind == ItemKind.Directory)
            {
                items.Add(oldDirectories.Contains(entry.Path)
                    ? Item(entry, ItemClass.ManagedDirectory, ItemDisposition.NoAction, false)
                    : cacheDirectories.Contains(entry.Path)
                        ? Item(entry, ItemClass.PythonCache, ItemDisposition.OmitFromPreservation, false)
                        : Item(entry, ItemClass.UnmanagedDirectory, ItemDisposition.PreserveSeparately, shipped));
            }
            else if (oldFiles.TryGetValue(entry.Path, out var old))
            {
                present.Add(entry.Path);
                items.Add(entry.Size != old.SizeBytes || entry.Sha256 != old.Sha256
                    ? Item(entry, ItemClass.ManagedModified, ItemDisposition.PreserveSeparately, shipped)
                    : shipped
                        ? Item(entry, ItemClass.ManagedUnchanged, ItemDisposition.ReplaceWithRelease, true)
                        : Item(entry, ItemClass.ManagedObsolete, ItemDisposition.RetireFromActive, false));
            }
            else if (IsMetadata(entry))
            {
                items.Add(Item(entry, ItemClass.InstallationMetadata, ItemDisposition.ReplaceMetadata, false));
            }
            else if (entry.IsOrdinaryCache)
            {
                items.Add(Item(entry, ItemClass.PythonCache, ItemDisposition.OmitFromPreservation, false));
            }
            else
            {
                items.Add(Item(entry, ItemClass.Unmanaged, ItemDisposition.PreserveSeparately, shipped));
            }
        }

        foreach (var old in previous.Files.Where(f => !present.Contains(f.Path)))
        {
            bool shipped = newFiles.ContainsKey(old.Path);
            items.Add(new(old.Path, ItemKind.File, ItemClass.ManagedMissing,
                shipped ? ItemDisposition.RestoreFromRelease : ItemDisposition.NoAction, shipped,
                old.SizeBytes, old.Sha256));
        }
        foreach (var file in next.Files.Where(f => !oldFiles.ContainsKey(f.Path)))
            items.Add(new(file.Path, ItemKind.File, ItemClass.ManagedNew, ItemDisposition.AddFromRelease, true,
                file.SizeBytes, file.Sha256));
        return items;
    }

    /// <summary>What the policy stores permanently, given the items and the user's preference.</summary>
    public static PreservationPlan Policy(
        IReadOnlyList<PlannedItem> items, Inventory inventory, MandatoryReason reason, bool fullBackup)
    {
        bool complete = reason != MandatoryReason.None;
        var selected = complete ? [] : items.Where(i => i.Disposition == ItemDisposition.PreserveSeparately).ToList();
        long selective = Sum(selected.Where(i => i.Kind == ItemKind.File).Select(i => i.SizeBytes ?? 0));
        long full = Sum(inventory.Entries.Select(e => e.Size));
        // One verified snapshot satisfies the selective requirement too: there is never a second copy.
        var copy = complete || fullBackup ? PermanentCopy.FullSnapshot : PermanentCopy.SelectiveFiles;
        return new(
            TemporaryRollbackRequired: true,
            FullBackupRequested: fullBackup,
            CompletePreservationMandatory: complete,
            reason,
            copy,
            selected.Count(i => i.Kind == ItemKind.File),
            selected.Count(i => i.Kind == ItemKind.Directory),
            selective,
            copy == PermanentCopy.FullSnapshot ? full : selective,
            FullRestoreAvailable: copy == PermanentCopy.FullSnapshot);
    }

    /// <summary>Saturates, so that an absurd size can never wrap into a small one.</summary>
    internal static long Sum(IEnumerable<long> values)
    {
        long total = 0;
        foreach (var value in values)
            total = long.MaxValue - total < value ? long.MaxValue : total + value;
        return total;
    }

    internal static HashSet<string> Directories(IEnumerable<string> files)
    {
        var result = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var file in files)
            for (int i = file.IndexOf('/'); i >= 0; i = file.IndexOf('/', i + 1))
                result.Add(file[..i]);
        return result;
    }

    /// <summary>__pycache__ folders that hold something, all of it ordinary cache.</summary>
    private static HashSet<string> CacheDirectories(Inventory inventory)
    {
        static string Parent(string path) => path.LastIndexOf('/') is var at and >= 0 ? path[..at] : "";
        return inventory.Entries
            .Where(e => e.Path.Contains('/'))
            .GroupBy(e => Parent(e.Path), StringComparer.OrdinalIgnoreCase)
            .Where(g => string.Equals(Path.GetFileName(g.Key), "__pycache__", StringComparison.OrdinalIgnoreCase)
                && g.All(e => e.IsOrdinaryCache && e.Problem == InventoryProblem.None))
            .Select(g => g.Key)
            .ToHashSet(StringComparer.OrdinalIgnoreCase);
    }

    private static bool IsMetadata(InventoryEntry entry) =>
        entry.Kind == ItemKind.File
        && IntegrityInspector.MetadataNames.Contains(entry.Path, StringComparer.OrdinalIgnoreCase);

    private static PlannedItem Item(
        InventoryEntry entry, ItemClass @class, ItemDisposition disposition, bool inNewRelease) =>
        new(entry.Path, entry.Kind, @class, disposition, inNewRelease,
            entry.Kind == ItemKind.File ? entry.Size : null, entry.Sha256, entry.Attributes);
}
