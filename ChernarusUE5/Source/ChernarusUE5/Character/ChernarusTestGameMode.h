#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "ChernarusTestGameMode.generated.h"

/**
 * Game mode for walking the rebuilt map (slice B11): spawns the test character.
 *
 * When the level has a PlayerStart (or the editor's "Play from here" start), that is used.
 * Otherwise the player appears on the ground at the DayZ coordinates below, which are the
 * Cherno fire station by default. The position is converted with the project's coordinate
 * rule (UE X = DayZ north, UE Y = DayZ east, centimetres) and the height comes from a trace
 * down onto the terrain.
 */
UCLASS()
class CHERNARUSUE5_API AChernarusTestGameMode : public AGameModeBase
{
	GENERATED_BODY()

public:
	AChernarusTestGameMode();

	virtual void RestartPlayer(AController* NewPlayer) override;

	/** DayZ X (east) and Z (north) of the fallback spawn, in metres. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	FVector2D SpawnDayzEastNorthMetres = FVector2D(6260.63, 2719.69);

	/** Height above the ground at which the player appears, in cm. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	float SpawnHeightAboveGroundCm = 120.f;

	/** Where the fallback spawn goes when the ground is not found under it, in cm. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	float SpawnHeightIfNoGroundCm = 30000.f;

	/** The fallback spawn point in UE world space (centimetres), with the ground height traced. */
	FVector ComputeSpawnLocation() const;
};
