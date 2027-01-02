#include "ChernarusLandscapeLibrary.h"

#include "Editor.h"
#include "EditorLevelUtils.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "HAL/FileManager.h"
#include "Landscape.h"
#include "LandscapeEdit.h"
#include "LandscapeInfo.h"
#include "LandscapeProxy.h"
#include "LandscapeStreamingProxy.h"
#include "LandscapeSubsystem.h"
#include "Misc/FileHelper.h"

DEFINE_LOG_CATEGORY_STATIC(LogChernarusLandscape, Log, All);

namespace
{
	// Engine constants for the standard 63-quad, single-subsection layout.
	constexpr int32 SubsectionSizeQuads = 63;
	constexpr int32 NumSubsections = 1;

	// Supported vertex counts per side, N * 63 + 1. Mirrors LANDSCAPE_VALID_SIZES
	// in tools/03_coord_transform/config.py (compared by a test).
	constexpr int32 ValidLandscapeSizes[] = { 127, 253, 505, 1009, 2017, 2080, 4033 };

	bool IsValidLandscapeSize(int32 SizeVerts)
	{
		for (const int32 ValidSize : ValidLandscapeSizes)
		{
			if (SizeVerts == ValidSize)
			{
				return true;
			}
		}
		return false;
	}
}

ALandscape* UChernarusLandscapeLibrary::ImportLandscapeFromR16(
	const FString& R16Path, int32 SizeVerts, FVector Location, FVector Scale, const FString& Label)
{
	if (!IsValidLandscapeSize(SizeVerts))
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("Unsupported Landscape size %d; see LANDSCAPE_VALID_SIZES in config.py."), SizeVerts);
		return nullptr;
	}

	UWorld* World = GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
	if (!World)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("No editor world is available."));
		return nullptr;
	}

	for (TActorIterator<ALandscape> It(World); It; ++It)
	{
		if (It->GetActorLabel() == Label)
		{
			UE_LOG(LogChernarusLandscape, Error, TEXT("A Landscape named %s already exists in this level."), *Label);
			return nullptr;
		}
	}

	TArray<uint8> Bytes;
	if (!FFileHelper::LoadFileToArray(Bytes, *R16Path))
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("Could not read %s."), *R16Path);
		return nullptr;
	}

	const int64 ExpectedBytes = static_cast<int64>(SizeVerts) * SizeVerts * sizeof(uint16);
	if (Bytes.Num() != ExpectedBytes)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("%s is %d bytes, expected %lld for %d x %d."),
			*R16Path, Bytes.Num(), ExpectedBytes, SizeVerts, SizeVerts);
		return nullptr;
	}

	// The file is little-endian uint16; Windows editor builds are little-endian,
	// so a straight copy is exact.
	TArray<uint16> Heights;
	Heights.SetNumUninitialized(SizeVerts * SizeVerts);
	FMemory::Memcpy(Heights.GetData(), Bytes.GetData(), ExpectedBytes);

	const FGuid LandscapeGuid = FGuid::NewGuid();
	ALandscape* Landscape = World->SpawnActor<ALandscape>(Location, FRotator::ZeroRotator);
	if (!Landscape)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("Could not spawn a Landscape actor."));
		return nullptr;
	}

	Landscape->SetActorRelativeScale3D(Scale);
	Landscape->SetLandscapeGuid(LandscapeGuid);

	TMap<FGuid, TArray<uint16>> HeightData;
	HeightData.Add(FGuid(), MoveTemp(Heights));
	TMap<FGuid, TArray<FLandscapeImportLayerInfo>> LayerData;
	LayerData.Add(FGuid(), TArray<FLandscapeImportLayerInfo>());

	Landscape->Import(
		LandscapeGuid, 0, 0, SizeVerts - 1, SizeVerts - 1, NumSubsections, SubsectionSizeQuads,
		HeightData, *R16Path, LayerData, ELandscapeImportAlphamapType::Additive);

	if (ULandscapeInfo* Info = Landscape->GetLandscapeInfo())
	{
		Info->UpdateLayerInfoMap(Landscape);
	}
	Landscape->RegisterAllComponents();
	Landscape->SetActorLabel(Label);

	UE_LOG(LogChernarusLandscape, Display, TEXT("Imported %s as %s (%d x %d vertices)."),
		*R16Path, *Label, SizeVerts, SizeVerts);
	return Landscape;
}

int32 UChernarusLandscapeLibrary::PartitionLandscape(ALandscape* Landscape, int32 GridSizeInComponents)
{
	if (!Landscape || GridSizeInComponents < 1 || GridSizeInComponents > 16)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("PartitionLandscape needs a Landscape and a grid size of 1 to 16 components."));
		return -1;
	}

	UWorld* World = Landscape->GetWorld();
	ULandscapeSubsystem* Subsystem = World ? World->GetSubsystem<ULandscapeSubsystem>() : nullptr;
	ULandscapeInfo* Info = Landscape->GetLandscapeInfo();
	if (!Subsystem || !Info)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("The Landscape has no landscape info or the world has no Landscape subsystem."));
		return -1;
	}
	if (!Subsystem->IsGridBased())
	{
		// ChangeGridSize does nothing in a world without World Partition, so report it.
		UE_LOG(LogChernarusLandscape, Error, TEXT("The world is not a World Partition world; cannot split the Landscape into streaming proxies."));
		return -1;
	}

	Subsystem->ChangeGridSize(Info, static_cast<uint32>(GridSizeInComponents));

	int32 ProxyCount = 0;
	Info->ForEachLandscapeProxy([&ProxyCount](ALandscapeProxy* Proxy)
	{
		if (Cast<ALandscapeStreamingProxy>(Proxy))
		{
			++ProxyCount;
		}
		return true;
	});
	UE_LOG(LogChernarusLandscape, Display, TEXT("Split %s into %d streaming proxies (%d x %d components each)."),
		*Landscape->GetActorLabel(), ProxyCount, GridSizeInComponents, GridSizeInComponents);
	return ProxyCount;
}

bool UChernarusLandscapeLibrary::VerifyLandscapeAgainstR16(
	ALandscapeProxy* Landscape, const FString& R16Path, int32 SizeVerts, int32& OutMismatches, int32& OutMaxDelta)
{
	OutMismatches = 0;
	OutMaxDelta = 0;
	if (!Landscape || !IsValidLandscapeSize(SizeVerts))
	{
		return false;
	}
	ULandscapeInfo* Info = Landscape->GetLandscapeInfo();
	TArray<uint8> Bytes;
	if (!Info || !FFileHelper::LoadFileToArray(Bytes, *R16Path)
		|| Bytes.Num() != static_cast<int64>(SizeVerts) * SizeVerts * sizeof(uint16))
	{
		return false;
	}

	// Without this, a smaller Landscape would be compared with unread memory and
	// a larger one would pass on a partial comparison.
	int32 MinX = 0, MinY = 0, MaxX = 0, MaxY = 0;
	if (!Info->GetLandscapeExtent(MinX, MinY, MaxX, MaxY)
		|| MinX != 0 || MinY != 0 || MaxX != SizeVerts - 1 || MaxY != SizeVerts - 1)
	{
		UE_LOG(LogChernarusLandscape, Error, TEXT("Landscape extent is (%d, %d) to (%d, %d), expected (0, 0) to (%d, %d)."),
			MinX, MinY, MaxX, MaxY, SizeVerts - 1, SizeVerts - 1);
		return false;
	}
	const uint16* Source = reinterpret_cast<const uint16*>(Bytes.GetData());

	// Reads the heightmap texture data the renderer uses; index = X + Y * SizeVerts.
	TArray<uint16> Stored;
	Stored.SetNumUninitialized(SizeVerts * SizeVerts);
	FLandscapeEditDataInterface LandscapeEdit(Info);
	LandscapeEdit.GetHeightDataFast(0, 0, SizeVerts - 1, SizeVerts - 1, Stored.GetData(), 0);

	int32 FirstReports = 0;
	for (int32 Y = 0; Y < SizeVerts; ++Y)
	{
		for (int32 X = 0; X < SizeVerts; ++X)
		{
			const int32 Index = X + Y * SizeVerts;
			const int32 Delta = FMath::Abs(static_cast<int32>(Stored[Index]) - static_cast<int32>(Source[Index]));
			if (Delta != 0)
			{
				++OutMismatches;
				OutMaxDelta = FMath::Max(OutMaxDelta, Delta);
				if (FirstReports++ < 5)
				{
					UE_LOG(LogChernarusLandscape, Warning, TEXT("Vertex x=%d y=%d stored %u, file %u."),
						X, Y, Stored[Index], Source[Index]);
				}
			}
		}
	}
	return true;
}

bool UChernarusLandscapeLibrary::GetLandscapeHeightAtXY(
	ALandscapeProxy* Landscape, FVector2D WorldXY, float& OutZ, int32 HeightfieldSource)
{
	if (!Landscape)
	{
		return false;
	}
	EHeightfieldSource Source = EHeightfieldSource::Complex;
	if (HeightfieldSource == 1)
	{
		Source = EHeightfieldSource::Simple;
	}
	else if (HeightfieldSource == 2)
	{
		Source = EHeightfieldSource::Editor;
	}
	// Z is ignored; the call reads the heightfield at X,Y.
	const TOptional<float> Height = Landscape->GetHeightAtLocation(FVector(WorldXY.X, WorldXY.Y, 0.0), Source);
	if (!Height.IsSet())
	{
		return false;
	}
	OutZ = Height.GetValue();
	return true;
}
