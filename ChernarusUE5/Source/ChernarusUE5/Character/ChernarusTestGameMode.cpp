#include "Character/ChernarusTestGameMode.h"

#include "Character/ChernarusTestCharacter.h"
#include "Engine/PlayerStartPIE.h"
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

	// A player start in the level wins over the fallback point. The editor's own "Play from here"
	// start (made at the viewport camera) only counts when asked for: the camera is often far from Cherno.
	bool bHasStart = false;
	if (const UWorld* World = GetWorld())
	{
		for (TActorIterator<APlayerStart> It(World); It; ++It)
		{
			if (bUseEditorPlayStart || !Cast<APlayerStartPIE>(*It))
			{
				bHasStart = true;
				break;
			}
		}
	}
	if (bHasStart)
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
