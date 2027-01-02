#include "World/ChernarusShardActor.h"

#include "Components/HierarchicalInstancedStaticMeshComponent.h"
#include "Components/SceneComponent.h"
#include "Engine/StaticMesh.h"

bool FChernarusPlacement::IsProperRotation(const double Tolerance) const
{
	if (PositionCm.ContainsNaN() || AxisX.ContainsNaN() || AxisY.ContainsNaN() || AxisZ.ContainsNaN() || Scale.ContainsNaN())
	{
		return false;
	}
	if (FMath::Abs(AxisX.Size() - 1.0) > Tolerance || FMath::Abs(AxisY.Size() - 1.0) > Tolerance
		|| FMath::Abs(AxisZ.Size() - 1.0) > Tolerance)
	{
		return false;
	}
	if (FMath::Abs(FVector::DotProduct(AxisX, AxisY)) > Tolerance || FMath::Abs(FVector::DotProduct(AxisX, AxisZ)) > Tolerance
		|| FMath::Abs(FVector::DotProduct(AxisY, AxisZ)) > Tolerance)
	{
		return false;
	}
	// Determinant of the rows: +1 for a rotation, -1 for a reflection.
	const double Determinant = FVector::DotProduct(AxisX, FVector::CrossProduct(AxisY, AxisZ));
	return FMath::Abs(Determinant - 1.0) <= Tolerance;
}

FTransform FChernarusPlacement::ToTransform() const
{
	// The rows are the local axes (docs/contracts/mesh_axes.md), which is exactly
	// how FMatrix lays out its X, Y and Z planes.
	const FMatrix Rotation(AxisX.GetSafeNormal(), AxisY.GetSafeNormal(), AxisZ.GetSafeNormal(), FVector::ZeroVector);
	return FTransform(FQuat(Rotation).GetNormalized(), PositionCm, Scale);
}

AChernarusShardActor::AChernarusShardActor()
{
	PrimaryActorTick.bCanEverTick = false;

	USceneComponent* Root = CreateDefaultSubobject<USceneComponent>(TEXT("Root"));
	Root->SetMobility(EComponentMobility::Static);
	SetRootComponent(Root);
}

void AChernarusShardActor::SetShard(const int32 Row, const int32 Col)
{
	ShardRow = Row;
	ShardCol = Col;
}

UHierarchicalInstancedStaticMeshComponent* AChernarusShardActor::FindComponentForMesh(const UStaticMesh* Mesh) const
{
	if (!Mesh)
	{
		return nullptr;
	}
	TInlineComponentArray<UHierarchicalInstancedStaticMeshComponent*> Components(this);
	for (UHierarchicalInstancedStaticMeshComponent* Component : Components)
	{
		if (Component && Component->GetStaticMesh() == Mesh)
		{
			return Component;
		}
	}
	return nullptr;
}

int32 AChernarusShardActor::AddPlacements(UStaticMesh* Mesh, const TArray<FChernarusPlacement>& Placements)
{
	if (!Mesh)
	{
		return 0;
	}

	TArray<FTransform> Transforms;
	Transforms.Reserve(Placements.Num());
	for (const FChernarusPlacement& Placement : Placements)
	{
		if (Placement.IsProperRotation())
		{
			Transforms.Add(Placement.ToTransform());
		}
	}
	if (Transforms.IsEmpty())
	{
		return 0;
	}

	UHierarchicalInstancedStaticMeshComponent* Component = FindComponentForMesh(Mesh);
	if (!Component)
	{
		Component = NewObject<UHierarchicalInstancedStaticMeshComponent>(this, NAME_None, RF_Transactional);
		Component->SetStaticMesh(Mesh);
		Component->SetMobility(EComponentMobility::Static);
		// An instance component is saved with the level; a native or blueprint one is not.
		Component->CreationMethod = EComponentCreationMethod::Instance;
		Component->SetupAttachment(GetRootComponent());
		AddInstanceComponent(Component);
		Component->RegisterComponent();
	}

	// bWorldSpace: the transforms are absolute, whatever the actor's own location.
	Component->AddInstances(Transforms, /*bShouldReturnIndices=*/false, /*bWorldSpace=*/true);
	InstanceCount += Transforms.Num();
	return Transforms.Num();
}

FTransform AChernarusShardActor::GetInstanceWorldTransform(UStaticMesh* Mesh, const int32 InstanceIndex) const
{
	FTransform Result = FTransform::Identity;
	if (const UHierarchicalInstancedStaticMeshComponent* Component = FindComponentForMesh(Mesh))
	{
		if (Component->IsValidInstance(InstanceIndex))
		{
			Component->GetInstanceTransform(InstanceIndex, Result, /*bWorldSpace=*/true);
		}
	}
	return Result;
}

int32 AChernarusShardActor::GetInstanceCountForMesh(UStaticMesh* Mesh) const
{
	const UHierarchicalInstancedStaticMeshComponent* Component = FindComponentForMesh(Mesh);
	return Component ? Component->GetInstanceCount() : 0;
}

int32 AChernarusShardActor::GetMeshCount() const
{
	TInlineComponentArray<UHierarchicalInstancedStaticMeshComponent*> Components(this);
	return Components.Num();
}
