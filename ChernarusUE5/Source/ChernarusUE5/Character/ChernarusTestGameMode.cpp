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

	// Level start points are opt-in: the open-world template leaves one somewhere in the map. The editor's own "Play from here"
	// start (made at the viewport camera) only counts when asked for: the camera is often far from Cherno.
	bool bHasStart = false;
	if (const UWorld* World = bUseLevelPlayerStart || bUseEditorPlayStart ? GetWorld() : nullptr)
	{
		for (TActorIterator<APlayerStart> It(World); It; ++It)
		{
			const bool bIsEditorStart = Cast<APlayerStartPIE>(*It) != nullptr;
			if (bIsEditorStart ? bUseEditorPlayStart : bUseLevelPlayerStart)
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
