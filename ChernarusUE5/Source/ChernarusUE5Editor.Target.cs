using UnrealBuildTool;

public class ChernarusUE5EditorTarget : TargetRules
{
    public ChernarusUE5EditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.V5;
        IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_4;
        ExtraModuleNames.Add("ChernarusUE5");
        ExtraModuleNames.Add("ChernarusUE5Editor");
    }
}
