using UnrealBuildTool;

public class ChernarusUE5EditorTarget : TargetRules
{
    public ChernarusUE5EditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.V5;
        IncludePlatformDependencies = true;
        ExtraModuleNames.Add("ChernarusUE5");
    }
}
