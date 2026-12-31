using UnrealBuildTool;

public class ChernarusUE5Target : TargetRules
{
    public ChernarusUE5Target(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Game;
        DefaultBuildSettings = BuildSettingsVersion.V5;
        IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_4;
        ExtraModuleNames.Add("ChernarusUE5");
    }
}
