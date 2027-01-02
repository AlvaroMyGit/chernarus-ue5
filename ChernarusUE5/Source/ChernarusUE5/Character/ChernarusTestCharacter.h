#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Character.h"
#include "TimerManager.h"
#include "ChernarusTestCharacter.generated.h"

class UCameraComponent;
class USpringArmComponent;
class UStaticMeshComponent;
class UInputAction;
class UInputMappingContext;
struct FInputActionValue;

/**
 * A first simple walkable character for feeling the scale of the rebuilt map (slice B11).
 *
 * This is a test character, not the survival character: it uses the stock Character Movement
 * component and has no inventory, stamina or abilities. Those (B6, B7) replace it later.
 *
 * Keys: WASD move, mouse look, Space jump, Shift sprint, V toggle first / third person,
 * F toggle free flight (for fly-over screenshots; Space goes up, C goes down, Shift is faster).
 *
 * The input actions and the mapping context are built in code, so the class works without any
 * Blueprint or input asset.
 *
 * Single-player only for now: sprint, free flight and the view mode are changed locally, with no
 * server call, so a client in a networked game would be corrected by the server. The survival
 * character (B7) replaces this class and is built for multiplayer.
 */
UCLASS()
class CHERNARUSUE5_API AChernarusTestCharacter : public ACharacter
{
	GENERATED_BODY()

public:
	AChernarusTestCharacter();

	virtual void SetupPlayerInputComponent(UInputComponent* PlayerInputComponent) override;
	virtual void PawnClientRestart() override;

	/** Jogging speed in cm/s (about 4.2 m/s). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Movement")
	float JogSpeedCm = 420.f;

	/** Sprint speed in cm/s (7 m/s). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Movement")
	float SprintSpeedCm = 700.f;

	/** Free flight speed in cm/s (30 m/s). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Movement")
	float FlySpeedCm = 3000.f;

	/** Free flight speed with Shift held, in cm/s (200 m/s). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Movement")
	float FastFlySpeedCm = 20000.f;

	/** Distance of the camera behind the character in third person, in cm. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Camera")
	float ThirdPersonArmCm = 280.f;

	/** Height above the terrain at which the character is put down after waiting for the ground, in cm. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	float GroundClearanceCm = 120.f;

	/** How long to wait for the terrain below to load before giving up and letting the character fall, in seconds. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Chernarus|Spawn")
	float GroundWaitTimeoutSec = 60.f;

	/**
	 * Holds the character in place and checks a few times a second for the Landscape below it. When
	 * it is there the character is put on the terrain and released. Only the Landscape counts, so a
	 * roof or a tree at the spot does not lift the player onto it.
	 */
	void BeginWaitForGround();

	/** True while the camera is at the character's eyes. */
	UPROPERTY(VisibleInstanceOnly, BlueprintReadOnly, Category = "Chernarus|Camera")
	bool bFirstPerson = false;

private:
	void BuildInput();
	void ApplyViewMode();
	void ApplySpeed();

	void OnMove(const FInputActionValue& Value);
	void OnLook(const FInputActionValue& Value);
	void OnVertical(const FInputActionValue& Value);
	void OnJumpStarted();
	void OnJumpCompleted();
	void OnSprintStarted();
	void OnSprintCompleted();
	void OnToggleView();
	void OnToggleFly();
	void CheckForGround();

	UPROPERTY(VisibleAnywhere, Category = "Chernarus|Components")
	TObjectPtr<USpringArmComponent> SpringArm;

	UPROPERTY(VisibleAnywhere, Category = "Chernarus|Components")
	TObjectPtr<UCameraComponent> Camera;

	/** Plain stand-in for the body so the character can be seen in third person. */
	UPROPERTY(VisibleAnywhere, Category = "Chernarus|Components")
	TObjectPtr<UStaticMeshComponent> BodyMesh;

	UPROPERTY(Transient)
	TObjectPtr<UInputMappingContext> MappingContext;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> MoveAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> LookAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> VerticalAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> JumpAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> SprintAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> ToggleViewAction;

	UPROPERTY(Transient)
	TObjectPtr<UInputAction> ToggleFlyAction;

	bool bSprinting = false;
	FTimerHandle GroundTimer;
	double GroundWaitStartSec = 0.0;
};
