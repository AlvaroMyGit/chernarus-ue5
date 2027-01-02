using UnrealBuildTool;

public class ChernarusUE5 : ModuleRules
{
    public ChernarusUE5(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

        // Feature folders (World/, Inventory/, ...) sit next to Public/ and Private/,
        // so include their headers as "World/Foo.h".
        PublicIncludePaths.Add(ModuleDirectory);

        PublicDependencyModuleNames.AddRange(new string[]
        {
            "Core",
            "CoreUObject",
            "Engine",
            "InputCore",
            "Landscape",
            "EnhancedInput",
            "GameplayAbilities",
            "GameplayTags",
            "GameplayTasks",
            "NetCore",
            "Networking",
            "StructUtils"
        });
    }
}
