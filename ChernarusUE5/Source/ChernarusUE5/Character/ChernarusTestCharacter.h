#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Character.h"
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
};
