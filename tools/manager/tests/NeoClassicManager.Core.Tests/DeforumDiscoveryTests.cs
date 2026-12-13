using System.Security.AccessControl;
using static NeoClassicManager.Core.InstallationInspector;

namespace NeoClassicManager.Core.Tests;

public sealed class DeforumDiscoveryTests : IDisposable
{
    private const string Neo = "https://github.com/Bagdasar85/deforum-neo-classic.git";
    private const string Tok = "https://github.com/Tok/sd-forge-deforum";

    private readonly TestTree _tree = new();
    private readonly string _webUi;

    public DeforumDiscoveryTests() => _webUi = _tree.Forge();
    public void Dispose() => _tree.Dispose();

    private InspectionReport Report() => Inspect(_webUi);

    private DeforumCandidate Only() => Assert.Single(Report().Candidates);

    private static bool Has(InspectionReport report, DiagnosticCode code) =>
        report.Diagnostics.Any(d => d.Code == code);

    [Fact]
    public void NoDeforumAndUnrelatedExtensions()
    {
        var other = TestTree.Extension(_webUi, "sd-webui-controlnet");
        TestTree.Write(other, "preload.py", "def preload(parser): parser.add_argument('--controlnet-dir')\n");
        TestTree.Write(other, "scripts/controlnet.py", "#\n");

        var report = Report();

        Assert.Equal(DeforumState.NotDetected, report.Deforum);
        Assert.Empty(report.PartialMatches);
        Assert.True(report.ReadyForPlanning);
    }

    [Fact]
    public void UpstreamLikeWithoutProvenanceIsUnknown()
    {
        var dir = TestTree.Upstream(_webUi);

        var report = Report();

        var candidate = Assert.Single(report.Candidates);
        Assert.Equal(dir, candidate.Path);
        Assert.Equal(DeforumIdentity.UnknownProvenance, candidate.Identity);
        Assert.Equal(ProvenanceConfidence.None, candidate.Confidence);
        Assert.Equal(CandidateStructure.Complete, candidate.Structure);
        Assert.Null(candidate.Version);
        Assert.Equal(IntegrityState.Unverified, candidate.Integrity.State);
        Assert.Equal(CanonicalTargetState.OccupiedByDetected, report.CanonicalTarget!.State);
        Assert.True(report.ReadyForPlanning);
    }

    [Theory]
    [InlineData(Tok, DeforumIdentity.KnownUpstream)]
    [InlineData("git@github.com:tok/SD-Forge-Deforum.git", DeforumIdentity.KnownUpstream)]
    [InlineData(Neo, DeforumIdentity.NeoClassicSource)]
    [InlineData("ssh://git@github.com/Bagdasar85/deforum-neo-classic/", DeforumIdentity.NeoClassicSource)]
    [InlineData("https://github.com/someone/sd-forge-deforum.git", DeforumIdentity.ThirdParty)]
    [InlineData("https://github.com/Bagdasar85/deforum-neo-classic-fork", DeforumIdentity.ThirdParty)]
    [InlineData("https://github.com/Bagdasar85/deforum-neo-classic.evil", DeforumIdentity.ThirdParty)]
    [InlineData("https://github.com.example.org/Bagdasar85/deforum-neo-classic", DeforumIdentity.ThirdParty)]
    [InlineData("https://example.org/github.com/Bagdasar85/deforum-neo-classic", DeforumIdentity.ThirdParty)]
    [InlineData("D:\\work\\Bagdasar85\\deforum-neo-classic", DeforumIdentity.UnknownProvenance)]
    public void GitOriginIsMatchedExactly(string url, DeforumIdentity expected)
    {
        TestTree.GitOrigin(TestTree.Upstream(_webUi), url);

        Assert.Equal(expected, Only().Identity);
    }

    [Fact]
    public void ForkWithUpstreamRemoteIsJudgedByOrigin()
    {
        var dir = TestTree.Upstream(_webUi);
        TestTree.Write(dir, ".git/config",
            $"[remote \"upstream\"]\n url = {Tok}\n[remote \"origin\"]\n url = {Neo}\n");

        Assert.Equal(DeforumIdentity.NeoClassicSource, Only().Identity);
    }

    [Fact]
    public void CredentialsInRemoteUrlAreNotReported()
    {
        TestTree.GitOrigin(TestTree.Upstream(_webUi), "https://user:SECRET@github.com/Tok/sd-forge-deforum?k=SECRET");

        var candidate = Only();

        Assert.Equal(Tok, candidate.GitOrigin);
        Assert.Equal(DeforumIdentity.KnownUpstream, candidate.Identity);
    }

    [Fact]
    public void WorktreePointerIsNotFollowed()
    {
        var dir = TestTree.Upstream(_webUi);
        var outside = _tree.Dir("outside");
        TestTree.GitOrigin(outside, Neo);
        TestTree.Write(dir, ".git", $"gitdir: {Path.Combine(outside, ".git")}\n");

        var report = Report();

        Assert.Equal(DeforumIdentity.UnknownProvenance, Assert.Single(report.Candidates).Identity);
        Assert.True(Has(report, DiagnosticCode.GitPointerNotFollowed));
    }

    [Fact]
    public void NeoClassicDevelopmentDeployment()
    {
        var dir = TestTree.Upstream(_webUi);
        TestTree.Write(dir, "VERSION", "1.039\n");
        TestTree.DeployMetadata(dir, new string('a', 40));

        var candidate = Only();

        Assert.Equal(DeforumIdentity.NeoClassicDevelopment, candidate.Identity);
        Assert.Equal(("1.039", VersionSource.VersionFile), (candidate.Version, candidate.VersionSource));
        Assert.Equal(IntegrityState.Unverified, candidate.Integrity.State);
    }

    [Fact]
    public void VersionAloneIsNotNeoClassic()
    {
        var dir = TestTree.Upstream(_webUi);
        TestTree.Write(dir, "VERSION", "1.039\n");
        Assert.Equal(DeforumIdentity.UnknownProvenance, Only().Identity);

        TestTree.Write(dir, "scripts/deforum_helpers/ui_overview.py", "#\n");
        var candidate = Only();
        Assert.Equal(DeforumIdentity.NeoClassicProbable, candidate.Identity);
        Assert.Equal(ProvenanceConfidence.Heuristic, candidate.Confidence);
    }

    [Fact]
    public void NeoClassicReleaseWithManifest()
    {
        TestTree.Release(_webUi);

        var report = Report();

        var candidate = Assert.Single(report.Candidates);
        Assert.Equal(DeforumIdentity.NeoClassicRelease, candidate.Identity);
        Assert.Equal(ProvenanceConfidence.LocalMetadata, candidate.Confidence);
        Assert.Equal(("1.039", VersionSource.ReleaseManifest), (candidate.Version, candidate.VersionSource));
        Assert.Equal("engine-v1.039", candidate.Release!.ReleaseTag);
        Assert.Equal(IntegrityState.MatchesLocalManifest, candidate.Integrity.State);
        Assert.True(report.ReadyForPlanning);
    }

    [Fact]
    public void RenamedDirectoryIsStillDetected()
    {
        var dir = TestTree.Upstream(_webUi, "my animation tool");

        var report = Report();

        var candidate = Assert.Single(report.Candidates);
        Assert.Equal(dir, candidate.Path);
        Assert.Equal("my animation tool", candidate.DirectoryName);
        Assert.Equal(CanonicalTargetState.Absent, report.CanonicalTarget!.State);
        Assert.EndsWith("extensions\\sd-forge-deforum", report.CanonicalTarget.Path);
        Assert.True(report.ReadyForPlanning);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void NameAloneIsNotEvidence(bool withUnrelatedContent)
    {
        var dir = TestTree.Extension(_webUi, "sd-forge-deforum");
        Directory.CreateDirectory(dir);
        if (withUnrelatedContent) TestTree.Write(dir, "scripts/other.py", "#\n");

        var report = Report();

        Assert.Empty(report.Candidates);
        Assert.Equal(CanonicalTargetState.OccupiedByUnrelated, report.CanonicalTarget!.State);
        Assert.True(Has(report, DiagnosticCode.CanonicalTargetUnrelated));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void FileAtCanonicalTarget()
    {
        TestTree.Write(_webUi, "extensions/sd-forge-deforum", "a file");

        Assert.Equal(CanonicalTargetState.OccupiedByUnrelated, Report().CanonicalTarget!.State);
    }

    [Fact]
    public void DamagedInstallation()
    {
        var dir = TestTree.Upstream(_webUi);
        File.Delete(Path.Combine(dir, "scripts", "deforum_helpers", "render.py"));

        var candidate = Only();

        Assert.Equal(CandidateStructure.Damaged, candidate.Structure);
        Assert.Equal(["scripts/deforum_helpers/render.py"], candidate.MissingMarkers);
    }

    [Theory]
    [InlineData("scripts/deforum_helpers/render.py")]
    [InlineData(".deforum-deploy.json")]
    [InlineData("scripts/deforum.py")]
    public void PartialMatchBlocks(string only)
    {
        TestTree.Write(TestTree.Extension(_webUi, "leftover"), only, "{}");

        var report = Report();

        Assert.Empty(report.Candidates);
        Assert.Equal("leftover", Assert.Single(report.PartialMatches).DirectoryName);
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void MultipleCandidatesIncludingDisabled()
    {
        TestTree.Upstream(_webUi);
        TestTree.Upstream(_webUi, "deforum-old");
        TestTree.Write(_webUi, "config.json", "{\"disabled_extensions\": [\"deforum-old\"]}");

        var report = Report();

        Assert.Equal(DeforumState.Multiple, report.Deforum);
        Assert.Equal(2, report.Candidates.Count);
        Assert.True(report.Candidates.Single(c => c.DirectoryName == "deforum-old").Disabled);
        Assert.False(report.Candidates.Single(c => c.DirectoryName == "sd-forge-deforum").Disabled);
        Assert.Equal(CanonicalTargetState.OccupiedByOtherCandidate, report.CanonicalTarget!.State);
        Assert.True(Has(report, DiagnosticCode.MultipleDeforumCandidates));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void MalformedMetadataIsReportedNotFatal()
    {
        var dir = TestTree.Upstream(_webUi);
        TestTree.Write(dir, ".deforum-deploy.json", "{ not json");
        TestTree.Write(dir, ".deforum-release.json", "[1]");
        TestTree.Write(dir, "VERSION", "latest");
        TestTree.Write(dir, ".git/config", "\0\0[remote \"origin\n url=");
        TestTree.Write(_webUi, "config.json", "[");

        var report = Report();

        var candidate = Assert.Single(report.Candidates);
        Assert.Equal(DeforumIdentity.UnknownProvenance, candidate.Identity);
        Assert.Null(candidate.Version);
        Assert.Null(candidate.Disabled);
        Assert.Equal(IntegrityState.InspectionFailed, candidate.Integrity.State);
        Assert.True(Has(report, DiagnosticCode.InvalidDeployMetadata));
        Assert.True(Has(report, DiagnosticCode.InvalidReleaseManifest));
        Assert.True(Has(report, DiagnosticCode.InvalidVersionFile));
        Assert.True(Has(report, DiagnosticCode.InvalidWebUiConfig));
    }

    [Fact]
    public void ConflictingProvenanceStaysExplicit()
    {
        var dir = TestTree.Upstream(_webUi);
        TestTree.GitOrigin(dir, Tok);
        TestTree.DeployMetadata(dir, new string('a', 40));

        var report = Report();

        var candidate = Assert.Single(report.Candidates);
        Assert.Equal(DeforumIdentity.ConflictingProvenance, candidate.Identity);
        Assert.Equal(ProvenanceConfidence.None, candidate.Confidence);
        Assert.True(Has(report, DiagnosticCode.ProvenanceConflict));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void DeploymentAndReleaseMetadataMustAgree()
    {
        var dir = TestTree.Release(_webUi);
        var commit = Only().Release!.SourceCommit;

        TestTree.DeployMetadata(dir, commit, "engine-v1.039");
        Assert.Equal(DeforumIdentity.NeoClassicRelease, Only().Identity);

        TestTree.DeployMetadata(dir, new string('0', 40), "engine-v1.039");
        Assert.Equal(DeforumIdentity.ConflictingProvenance, Only().Identity);
    }

    [Fact]
    public void JunctionedExtensionIsUncertainty()
    {
        var real = TestTree.Upstream(_tree.Forge("elsewhere", portable: false));
        _tree.Junction(TestTree.Extension(_webUi, "sd-forge-deforum"), real);

        var report = Report();

        Assert.Empty(report.Candidates);
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.Equal(CanonicalTargetState.Uncertain, report.CanonicalTarget!.State);
        Assert.True(Has(report, DiagnosticCode.ExtensionRedirected));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void JunctionInsideExtensionIsNotFollowed()
    {
        var real = TestTree.Upstream(_tree.Forge("elsewhere", portable: false));
        var dir = TestTree.Extension(_webUi, "linked");
        Directory.CreateDirectory(dir);
        _tree.Junction(Path.Combine(dir, "scripts"), Path.Combine(real, "scripts"));

        var report = Report();

        Assert.Empty(report.Candidates);
        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.True(Has(report, DiagnosticCode.ExtensionRedirected));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void UnreadableCandidateBlocks()
    {
        var dir = TestTree.Upstream(_webUi);
        using var denied = TestTree.Deny(Path.Combine(dir, "preload.py"), FileSystemRights.ReadData);

        var report = Report();

        Assert.Single(report.Candidates);
        Assert.True(Has(report, DiagnosticCode.ExtensionUnreadable));
        Assert.False(report.ReadyForPlanning);
    }

    [Fact]
    public void UnexaminedCanonicalTargetIsNotCalledUnrelated()
    {
        foreach (var name in new[] { "aaa", "bbb", "sd-forge-deforum" })
            Directory.CreateDirectory(TestTree.Extension(_webUi, name));

        var report = Inspect(_webUi, new InspectionLimits { MaxExtensions = 2 });

        Assert.Equal(CanonicalTargetState.Uncertain, report.CanonicalTarget!.State);
    }

    [Fact]
    public void ExtensionLimitMakesDiscoveryUncertain()
    {
        for (int i = 0; i < 4; i++) Directory.CreateDirectory(TestTree.Extension(_webUi, $"e{i}"));

        var report = Inspect(_webUi, new InspectionLimits { MaxExtensions = 3 });

        Assert.Equal(DeforumState.Uncertain, report.Deforum);
        Assert.True(Has(report, DiagnosticCode.EnumerationLimitReached));
        Assert.False(report.ReadyForPlanning);
    }
}
