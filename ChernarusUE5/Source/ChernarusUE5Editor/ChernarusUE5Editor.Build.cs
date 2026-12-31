using UnrealBuildTool;

// Editor-only tooling for the offline data pipeline (Landscape import, world
// assembly helpers). Kept out of the runtime module so shipping and dedicated
// server builds never depend on editor code.
public class ChernarusUE5Editor : ModuleRules
{
    public ChernarusUE5Editor(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

        PublicDependencyModuleNames.AddRange(new string[]
        {
            "Core",
            "CoreUObject",
            "Engine",
            "Foliage", // LandscapeEdit.h includes InstancedFoliageActor.h
            "Landscape",
            "UnrealEd"
        });
    }
}
