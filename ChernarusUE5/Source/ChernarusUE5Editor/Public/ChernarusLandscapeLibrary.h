#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "ChernarusLandscapeLibrary.generated.h"

class ALandscape;
class ALandscapeProxy;

/**
 * Editor-only helpers for building the Chernarus Landscape from the offline
 * pipeline's `landscape` export (tools/01_extract/landscape.py).
 *
 * The export is a little-endian uint16 `.r16` file where the image row is +Y
 * (east) and the image column is +X (north); that is exactly the layout
 * ALandscape::Import expects (index = X + Y * SizeVerts), so no flip is done.
 * Height decoding (z_cm = (v - 32768) / 128 * ZScale) is performed by the
 * engine from the actor scale supplied by the caller.
 */
UCLASS()
class CHERNARUSUE5EDITOR_API UChernarusLandscapeLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Create a Landscape actor in the current editor world from an .r16 file.
	 *
	 * @param R16Path     Absolute path to landscape_heightmap.r16.
	 * @param SizeVerts   Vertices per side; one of LANDSCAPE_VALID_SIZES in config.py.
	 * @param Location    Actor location in cm (vertex 0,0), taken from the manifest.
	 * @param Scale       Actor scale: XY = cell size in cm, Z = height scale.
	 * @param Label       Actor label shown in the outliner.
	 * @return The new Landscape, or null if the file, size or world was invalid or the label is taken.
	 */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|Landscape")
	static ALandscape* ImportLandscapeFromR16(
		const FString& R16Path, int32 SizeVerts, FVector Location, FVector Scale, const FString& Label);

	/**
	 * Split an imported Landscape into World Partition streaming proxies, one per
	 * GridSizeInComponents x GridSizeInComponents block of components. The world
	 * must already be a World Partition world (for example made from the OpenWorld
	 * template); otherwise this logs an error and changes nothing.
	 *
	 * @param GridSizeInComponents  Components per proxy per axis, 1 to 16.
	 * @return The number of streaming proxies, or -1 on failure.
	 */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|Landscape")
	static int32 PartitionLandscape(ALandscape* Landscape, int32 GridSizeInComponents);

	/**
	 * Read every vertex height back out of the Landscape's heightmap texture and
	 * compare it with the source .r16 as exact uint16 values (no interpolation, no
	 * collision). This is the ground truth for "did the import preserve the data".
	 *
	 * @param OutMismatches  Number of vertices whose stored value differs from the file.
	 * @param OutMaxDelta    Largest |stored - file| in raw uint16 steps.
	 * @return false when the file or Landscape could not be read, or their sizes differ.
	 */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|Landscape")
	static bool VerifyLandscapeAgainstR16(
		ALandscapeProxy* Landscape, const FString& R16Path, int32 SizeVerts, int32& OutMismatches, int32& OutMaxDelta);

	/**
	 * Sample the Landscape's collision height at a world XY position.
	 *
	 * @param WorldXY   World X and Y in cm.
	 * @param OutZ      World-space Z in cm when the call succeeds.
	 * @param HeightfieldSource  0 = Complex collision (default), 1 = Simple collision, 2 = Editor heightfield.
	 * @return false when the position is outside the Landscape or has no collision data.
	 *
	 * Python: the binding returns the height as a float on success and None on
	 * failure (not a tuple).
	 */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|Landscape")
	static bool GetLandscapeHeightAtXY(ALandscapeProxy* Landscape, FVector2D WorldXY, float& OutZ, int32 HeightfieldSource = 0);
};
