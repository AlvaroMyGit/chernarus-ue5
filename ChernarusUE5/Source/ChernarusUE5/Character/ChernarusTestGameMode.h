#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "ChernarusTestGameMode.generated.h"

/**
 * Game mode for walking the rebuilt map (slice B11): spawns the test character.
 *
 * A PlayerStart in the level is used only if bUseLevelPlayerStart is set (the open-world template
 * puts one somewhere in the map), and the editor's "Play from here" start only if bUseEditorPlayStart
 * is set. By default Play always starts at Cherno, wherever the viewport camera is.
 * The player appears high above the UE position below (the Cherno fire station by
 * default), held in place, and the character drops onto the terrain as soon as the Landscape
 * there has loaded (see AChernarusTestCharacter::BeginWaitForGround). With World Partition the
 * terrain around the player streams in after the game starts, so it cannot be traced at spawn.
 */
UCLASS()
class CHERNARUSUE5_API AChernarusTestGameMode : public AGameModeBase
{
	GENERATED_BODY()

public:
	AChernarusTestGameMode();

	virtual void RestartPlayer(AController* NewPlayer) override;

	/**
	 * Horizontal position of the fallback spawn in UE world space, centimetres (X is north, Y is
	 * east). The default is the Cherno fire station, DayZ X 6260.63 E and Z 2719.69 N, converted
	 * with the project's coordinate contract (tools/03_coord_transform); the axis rule is not
	 * repeated in this class.
	 */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	FVector2D SpawnXYCm = FVector2D(271969.0, 626063.0);

	/** Use a PlayerStart placed in the level (if any) instead of the fallback spawn. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	bool bUseLevelPlayerStart = false;

	/** Start where the editor viewport camera is ("Play from here") instead of at the fallback spawn. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	bool bUseEditorPlayStart = false;

	/** Height in UE world space, in cm, at which the player waits for the terrain to load (400 m). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	float SpawnWaitHeightCm = 40000.f;
};
