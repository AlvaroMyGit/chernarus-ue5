#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "ChernarusShardActor.generated.h"

class UStaticMesh;
class UHierarchicalInstancedStaticMeshComponent;

/**
 * One placement from the offline pipeline (a record of a placements shard).
 *
 * The axes are the three ROWS of `orientation_ue5`: the world images of the
 * object's local X, Y and Z axes (docs/contracts/mesh_axes.md). Treating the
 * columns as the axes would mirror every yaw. Scale is already in UE local axis
 * order. Position is in centimetres.
 */
USTRUCT(BlueprintType)
struct CHERNARUSUE5_API FChernarusPlacement
{
	GENERATED_BODY()

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus")
	FVector PositionCm = FVector::ZeroVector;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus")
	FVector AxisX = FVector::XAxisVector;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus")
	FVector AxisY = FVector::YAxisVector;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus")
	FVector AxisZ = FVector::ZAxisVector;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus")
	FVector Scale = FVector::OneVector;

	/**
	 * True when the axes form a proper rotation: unit length, perpendicular and
	 * right-handed (determinant +1) within the tolerance. The pipeline expresses
	 * a mirror as a negative scale, never as a reflected matrix, so anything
	 * else is bad data and must not be placed.
	 */
	bool IsProperRotation(double Tolerance = 1.0e-3) const;

	/** Transform for this placement; only meaningful if IsProperRotation(). */
	FTransform ToTransform() const;
};

/**
 * Holds every placement of one World Partition grid cell (one shard file) as
 * hierarchical instanced static meshes: one component per distinct mesh. Built
 * by the editor script Content/Python/assemble_world.py, never by hand, and
 * never spawned at BeginPlay: World Partition streams the actor with its cell.
 */
UCLASS(BlueprintType)
class CHERNARUSUE5_API AChernarusShardActor : public AActor
{
	GENERATED_BODY()

public:
	AChernarusShardActor();

	/** Grid cell of the shard (`shard_RR_CC.json`). */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Chernarus")
	int32 ShardRow = 0;

	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Chernarus")
	int32 ShardCol = 0;

	/** Instances added so far, over all meshes. */
	UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category = "Chernarus")
	int32 InstanceCount = 0;

	/** Editor use: records the cell. */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|World")
	void SetShard(int32 Row, int32 Col);

	/**
	 * Adds the placements as instances of Mesh, reusing the component of that
	 * mesh if there is one. Placements that are not a proper rotation, or have
	 * a non-finite value, are skipped. Returns how many were added.
	 */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|World")
	int32 AddPlacements(UStaticMesh* Mesh, const TArray<FChernarusPlacement>& Placements);

	/** World-space transform of one instance, or the identity if out of range. */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|World")
	FTransform GetInstanceWorldTransform(UStaticMesh* Mesh, int32 InstanceIndex) const;

	/** Number of instances of Mesh. */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|World")
	int32 GetInstanceCountForMesh(UStaticMesh* Mesh) const;

	/** Number of distinct meshes (components). */
	UFUNCTION(BlueprintCallable, Category = "Chernarus|World")
	int32 GetMeshCount() const;

private:
	UHierarchicalInstancedStaticMeshComponent* FindComponentForMesh(const UStaticMesh* Mesh) const;
};
