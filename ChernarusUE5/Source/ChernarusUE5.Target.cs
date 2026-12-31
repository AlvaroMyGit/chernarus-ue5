using UnrealBuildTool;

public class ChernarusUE5Target : TargetRules
{
    public ChernarusUE5Target(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Game;
        DefaultBuildSettings = BuildSettingsVersion.V5;
        IncludePlatformDependencies = true;
        ExtraModuleNames.Add("ChernarusUE5");
    }
}
