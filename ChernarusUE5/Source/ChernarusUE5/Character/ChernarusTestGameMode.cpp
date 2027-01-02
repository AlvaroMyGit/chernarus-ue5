#include "Character/ChernarusTestGameMode.h"

#include "Character/ChernarusTestCharacter.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerStart.h"

AChernarusTestGameMode::AChernarusTestGameMode()
{
	DefaultPawnClass = AChernarusTestCharacter::StaticClass();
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

	const FTransform Spawn(FRotator::ZeroRotator, FVector(SpawnXYCm.X, SpawnXYCm.Y, SpawnWaitHeightCm));
	RestartPlayerAtTransform(NewPlayer, Spawn);
	if (AChernarusTestCharacter* Character = Cast<AChernarusTestCharacter>(NewPlayer->GetPawn()))
	{
		Character->BeginWaitForGround();
	}
}
