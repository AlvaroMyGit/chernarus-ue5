#include "Character/ChernarusTestGameMode.h"

#include "Character/ChernarusTestCharacter.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerStart.h"

DEFINE_LOG_CATEGORY_STATIC(LogChernarusGameMode, Log, All);

AChernarusTestGameMode::AChernarusTestGameMode()
{
	DefaultPawnClass = AChernarusTestCharacter::StaticClass();
}

FVector AChernarusTestGameMode::ComputeSpawnLocation() const
{
	// DayZ X (east) -> UE Y, DayZ Z (north) -> UE X, both in metres -> centimetres.
	const double X = SpawnDayzEastNorthMetres.Y * 100.0;
	const double Y = SpawnDayzEastNorthMetres.X * 100.0;

	FVector Location(X, Y, SpawnHeightIfNoGroundCm);
	if (const UWorld* World = GetWorld())
	{
		FHitResult Hit;
		const FVector Top(X, Y, 500000.0);
		const FVector Bottom(X, Y, -200000.0);
		if (World->LineTraceSingleByChannel(Hit, Top, Bottom, ECC_Visibility))
		{
			Location.Z = Hit.ImpactPoint.Z + SpawnHeightAboveGroundCm;
		}
		else
		{
			UE_LOG(LogChernarusGameMode, Warning,
				TEXT("No ground found under the spawn point (%.0f, %.0f); starting at %.0f cm and falling."),
				X, Y, Location.Z);
		}
	}
	return Location;
}

void AChernarusTestGameMode::RestartPlayer(AController* NewPlayer)
{
	if (!NewPlayer || NewPlayer->IsPendingKillPending())
	{
		return;
	}

	// A player start in the level (including "Play from here") wins over the fallback point.
	const UWorld* World = GetWorld();
	if (World && TActorIterator<APlayerStart>(World))
	{
		Super::RestartPlayer(NewPlayer);
		return;
	}

	const FTransform Spawn(FRotator::ZeroRotator, ComputeSpawnLocation());
	RestartPlayerAtTransform(NewPlayer, Spawn);
}
