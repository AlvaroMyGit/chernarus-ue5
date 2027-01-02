#include "Character/ChernarusTestCharacter.h"

#include "Camera/CameraComponent.h"
#include "Components/CapsuleComponent.h"
#include "Components/StaticMeshComponent.h"
#include "EnhancedInputComponent.h"
#include "EnhancedInputSubsystems.h"
#include "Engine/LocalPlayer.h"
#include "Engine/StaticMesh.h"
#include "GameFramework/CharacterMovementComponent.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/SpringArmComponent.h"
#include "InputAction.h"
#include "InputActionValue.h"
#include "InputMappingContext.h"
#include "InputModifiers.h"
#include "LandscapeProxy.h"
#include "Engine/Engine.h"
#include "Engine/World.h"
#include "UObject/ConstructorHelpers.h"

DEFINE_LOG_CATEGORY_STATIC(LogChernarusCharacter, Log, All);

namespace
{
	// A player is about 1.8 m tall and 0.7 m wide. The capsule centre is half its height above the feet.
	constexpr float CapsuleRadiusCm = 34.f;
	constexpr float CapsuleHalfHeightCm = 88.f;
	// The eyes sit about 1.65 m above the feet, so 77 cm above the capsule centre.
	constexpr float EyeHeightAboveCentreCm = 77.f;

	UInputAction* MakeAction(UObject* Outer, const TCHAR* Name, EInputActionValueType ValueType)
	{
		UInputAction* Action = NewObject<UInputAction>(Outer, Name);
		Action->ValueType = ValueType;
		return Action;
	}

	template <typename T>
	T* MakeModifier(UObject* Outer)
	{
		return NewObject<T>(Outer);
	}

	UInputModifierSwizzleAxis* MakeSwizzleYXZ(UObject* Outer)
	{
		UInputModifierSwizzleAxis* Swizzle = MakeModifier<UInputModifierSwizzleAxis>(Outer);
		Swizzle->Order = EInputAxisSwizzle::YXZ;
		return Swizzle;
	}

	UInputModifierNegate* MakeNegate(UObject* Outer, bool bX, bool bY, bool bZ)
	{
		UInputModifierNegate* Negate = MakeModifier<UInputModifierNegate>(Outer);
		Negate->bX = bX;
		Negate->bY = bY;
		Negate->bZ = bZ;
		return Negate;
	}
}

AChernarusTestCharacter::AChernarusTestCharacter()
{
	PrimaryActorTick.bCanEverTick = false;

	GetCapsuleComponent()->InitCapsuleSize(CapsuleRadiusCm, CapsuleHalfHeightCm);

	bUseControllerRotationPitch = false;
	bUseControllerRotationYaw = false;
	bUseControllerRotationRoll = false;

	UCharacterMovementComponent* Movement = GetCharacterMovement();
	Movement->bOrientRotationToMovement = true;
	Movement->RotationRate = FRotator(0.f, 540.f, 0.f);
	Movement->MaxWalkSpeed = JogSpeedCm;
	Movement->JumpZVelocity = 420.f;
	Movement->AirControl = 0.25f;
	Movement->MaxStepHeight = 45.f;
	Movement->SetWalkableFloorAngle(50.f);
	Movement->BrakingDecelerationWalking = 2000.f;
	Movement->BrakingDecelerationFlying = 4000.f;
	Movement->MaxFlySpeed = FlySpeedCm;
	// Moving around on the terrain should not need the player to stop at every kerb.
	Movement->bUseFlatBaseForFloorChecks = false;

	SpringArm = CreateDefaultSubobject<USpringArmComponent>(TEXT("SpringArm"));
	SpringArm->SetupAttachment(GetCapsuleComponent());
	SpringArm->SetRelativeLocation(FVector(0.f, 0.f, EyeHeightAboveCentreCm));
	SpringArm->bUsePawnControlRotation = true;
	SpringArm->TargetArmLength = ThirdPersonArmCm;
	SpringArm->SocketOffset = FVector(0.f, 0.f, 30.f);

	Camera = CreateDefaultSubobject<UCameraComponent>(TEXT("Camera"));
	Camera->SetupAttachment(SpringArm, USpringArmComponent::SocketName);
	Camera->bUsePawnControlRotation = false;
	Camera->FieldOfView = 90.f;

	BodyMesh = CreateDefaultSubobject<UStaticMeshComponent>(TEXT("BodyMesh"));
	BodyMesh->SetupAttachment(GetCapsuleComponent());
	BodyMesh->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	BodyMesh->SetGenerateOverlapEvents(false);
	BodyMesh->SetCastShadow(true);
	// The engine cylinder is 100 cm across and 100 cm high, centred on its origin.
	BodyMesh->SetRelativeScale3D(FVector(CapsuleRadiusCm * 2.f / 100.f, CapsuleRadiusCm * 2.f / 100.f, CapsuleHalfHeightCm * 2.f / 100.f));
	static ConstructorHelpers::FObjectFinder<UStaticMesh> Cylinder(TEXT("/Engine/BasicShapes/Cylinder.Cylinder"));
	if (Cylinder.Succeeded())
	{
		BodyMesh->SetStaticMesh(Cylinder.Object);
	}
}

void AChernarusTestCharacter::BuildInput()
{
	if (MappingContext)
	{
		return;
	}

	MappingContext = NewObject<UInputMappingContext>(this, TEXT("IMC_ChernarusTest"));
	MoveAction = MakeAction(this, TEXT("IA_Move"), EInputActionValueType::Axis2D);
	LookAction = MakeAction(this, TEXT("IA_Look"), EInputActionValueType::Axis2D);
	VerticalAction = MakeAction(this, TEXT("IA_Vertical"), EInputActionValueType::Axis1D);
	JumpAction = MakeAction(this, TEXT("IA_Jump"), EInputActionValueType::Boolean);
	SprintAction = MakeAction(this, TEXT("IA_Sprint"), EInputActionValueType::Boolean);
	ToggleViewAction = MakeAction(this, TEXT("IA_ToggleView"), EInputActionValueType::Boolean);
	ToggleFlyAction = MakeAction(this, TEXT("IA_ToggleFly"), EInputActionValueType::Boolean);

	// Move: X is right, Y is forward. W and S go through a swizzle so they land on Y.
	MappingContext->MapKey(MoveAction, EKeys::D);
	MappingContext->MapKey(MoveAction, EKeys::A).Modifiers.Add(MakeNegate(this, true, false, false));
	MappingContext->MapKey(MoveAction, EKeys::W).Modifiers.Add(MakeSwizzleYXZ(this));
	{
		FEnhancedActionKeyMapping& S = MappingContext->MapKey(MoveAction, EKeys::S);
		S.Modifiers.Add(MakeSwizzleYXZ(this));
		S.Modifiers.Add(MakeNegate(this, false, true, false));
	}

	// Look: mouse X turns right, mouse Y up must pitch up, which is a negative pitch input.
	MappingContext->MapKey(LookAction, EKeys::Mouse2D).Modifiers.Add(MakeNegate(this, false, true, false));

	// Free flight up and down.
	MappingContext->MapKey(VerticalAction, EKeys::SpaceBar);
	MappingContext->MapKey(VerticalAction, EKeys::C).Modifiers.Add(MakeNegate(this, true, false, false));

	MappingContext->MapKey(JumpAction, EKeys::SpaceBar);
	MappingContext->MapKey(SprintAction, EKeys::LeftShift);
	MappingContext->MapKey(ToggleViewAction, EKeys::V);
	MappingContext->MapKey(ToggleFlyAction, EKeys::F);
}

void AChernarusTestCharacter::SetupPlayerInputComponent(UInputComponent* PlayerInputComponent)
{
	Super::SetupPlayerInputComponent(PlayerInputComponent);

	UEnhancedInputComponent* Input = Cast<UEnhancedInputComponent>(PlayerInputComponent);
	if (!Input)
	{
		UE_LOG(LogChernarusCharacter, Error,
			TEXT("The input component is %s, not an Enhanced Input component. Set DefaultInputComponentClass to EnhancedInputComponent in the project input settings."),
			PlayerInputComponent ? *PlayerInputComponent->GetClass()->GetName() : TEXT("missing"));
		return;
	}

	BuildInput();
	Input->BindAction(MoveAction, ETriggerEvent::Triggered, this, &AChernarusTestCharacter::OnMove);
	Input->BindAction(LookAction, ETriggerEvent::Triggered, this, &AChernarusTestCharacter::OnLook);
	Input->BindAction(VerticalAction, ETriggerEvent::Triggered, this, &AChernarusTestCharacter::OnVertical);
	Input->BindAction(JumpAction, ETriggerEvent::Started, this, &AChernarusTestCharacter::OnJumpStarted);
	Input->BindAction(JumpAction, ETriggerEvent::Completed, this, &AChernarusTestCharacter::OnJumpCompleted);
	Input->BindAction(SprintAction, ETriggerEvent::Started, this, &AChernarusTestCharacter::OnSprintStarted);
	Input->BindAction(SprintAction, ETriggerEvent::Completed, this, &AChernarusTestCharacter::OnSprintCompleted);
	Input->BindAction(ToggleViewAction, ETriggerEvent::Started, this, &AChernarusTestCharacter::OnToggleView);
	Input->BindAction(ToggleFlyAction, ETriggerEvent::Started, this, &AChernarusTestCharacter::OnToggleFly);
}

void AChernarusTestCharacter::PawnClientRestart()
{
	Super::PawnClientRestart();

	BuildInput();
	const APlayerController* PlayerController = Cast<APlayerController>(GetController());
	const ULocalPlayer* LocalPlayer = PlayerController ? PlayerController->GetLocalPlayer() : nullptr;
	if (UEnhancedInputLocalPlayerSubsystem* Subsystem =
			LocalPlayer ? LocalPlayer->GetSubsystem<UEnhancedInputLocalPlayerSubsystem>() : nullptr)
	{
		// Only our own context, so other mappings of the local player stay.
		Subsystem->RemoveMappingContext(MappingContext);
		Subsystem->AddMappingContext(MappingContext, 0);
	}
	ApplyViewMode();
	ApplySpeed();
}

void AChernarusTestCharacter::ApplyViewMode()
{
	UCharacterMovementComponent* Movement = GetCharacterMovement();
	SpringArm->TargetArmLength = bFirstPerson ? 0.f : ThirdPersonArmCm;
	SpringArm->SocketOffset = bFirstPerson ? FVector::ZeroVector : FVector(0.f, 0.f, 30.f);
	SpringArm->bDoCollisionTest = !bFirstPerson;

	// In first person the body follows the camera; in third person it turns toward where it walks.
	bUseControllerRotationYaw = bFirstPerson;
	Movement->bOrientRotationToMovement = !bFirstPerson;

	// The owner never sees its own stand-in body from the eyes.
	BodyMesh->SetOwnerNoSee(bFirstPerson);
}

void AChernarusTestCharacter::ApplySpeed()
{
	UCharacterMovementComponent* Movement = GetCharacterMovement();
	Movement->MaxWalkSpeed = bSprinting ? SprintSpeedCm : JogSpeedCm;
	Movement->MaxFlySpeed = bSprinting ? FastFlySpeedCm : FlySpeedCm;
}

void AChernarusTestCharacter::OnMove(const FInputActionValue& Value)
{
	const FVector2D Axis = Value.Get<FVector2D>();
	const FRotator ControlRotation = GetControlRotation();
	// Walking goes along the ground, so only the yaw counts. Flying follows where the camera looks.
	const bool bFlying = GetCharacterMovement()->MovementMode == MOVE_Flying;
	const FRotator Basis = bFlying ? ControlRotation : FRotator(0.f, ControlRotation.Yaw, 0.f);
	const FRotationMatrix Matrix(Basis);
	AddMovementInput(Matrix.GetUnitAxis(EAxis::X), Axis.Y);
	AddMovementInput(Matrix.GetUnitAxis(EAxis::Y), Axis.X);
}

void AChernarusTestCharacter::OnLook(const FInputActionValue& Value)
{
	const FVector2D Axis = Value.Get<FVector2D>();
	AddControllerYawInput(Axis.X);
	AddControllerPitchInput(Axis.Y);
}

void AChernarusTestCharacter::OnVertical(const FInputActionValue& Value)
{
	if (GetCharacterMovement()->MovementMode == MOVE_Flying)
	{
		AddMovementInput(FVector::UpVector, Value.Get<float>());
	}
}

void AChernarusTestCharacter::OnJumpStarted()
{
	Jump();
}

void AChernarusTestCharacter::OnJumpCompleted()
{
	StopJumping();
}

void AChernarusTestCharacter::OnSprintStarted()
{
	bSprinting = true;
	ApplySpeed();
}

void AChernarusTestCharacter::OnSprintCompleted()
{
	bSprinting = false;
	ApplySpeed();
}

void AChernarusTestCharacter::OnToggleView()
{
	bFirstPerson = !bFirstPerson;
	ApplyViewMode();
}

void AChernarusTestCharacter::OnToggleFly()
{
	UCharacterMovementComponent* Movement = GetCharacterMovement();
	if (Movement->MovementMode == MOVE_Flying)
	{
		Movement->SetMovementMode(MOVE_Falling);
	}
	else
	{
		Movement->SetMovementMode(MOVE_Flying);
	}
}

void AChernarusTestCharacter::BeginWaitForGround()
{
	UCharacterMovementComponent* Movement = GetCharacterMovement();
	Movement->StopMovementImmediately();
	Movement->DisableMovement();
	GroundWaitStartSec = GetWorld()->GetTimeSeconds();
	GetWorldTimerManager().SetTimer(GroundTimer, this, &AChernarusTestCharacter::CheckForGround, 0.1f, true);
}

void AChernarusTestCharacter::CheckForGround()
{
	const FVector Here = GetActorLocation();
	// A multi-trace still stops at the first blocking hit, so a roof, a tree or a placeholder cube above
	// the spot would hide the terrain. Go down from the top and, after each non-terrain hit, trace on from
	// just below it. Only the terrain counts.
	FHitResult GroundHit;
	bool bGround = false;
	FVector Start(Here.X, Here.Y, 500000.0);
	const FVector End(Here.X, Here.Y, -200000.0);
	FCollisionQueryParams Params(SCENE_QUERY_STAT(ChernarusGroundTrace), false, this);
	for (int32 Step = 0; Step < 64; ++Step)
	{
		FHitResult Hit;
		if (!GetWorld()->LineTraceSingleByChannel(Hit, Start, End, ECC_Visibility, Params))
		{
			break;
		}
		if (Cast<ALandscapeProxy>(Hit.GetActor()) != nullptr)
		{
			GroundHit = Hit;
			bGround = true;
			break;
		}
		Start.Z = Hit.ImpactPoint.Z - 1.0;
	}
	const FHitResult* Ground = bGround ? &GroundHit : nullptr;

	const double Waited = GetWorld()->GetTimeSeconds() - GroundWaitStartSec;
	if (!Ground && Waited < GroundWaitTimeoutSec)
	{
		if (GEngine)
		{
			GEngine->AddOnScreenDebugMessage(
				static_cast<uint64>(reinterpret_cast<UPTRINT>(this)), 0.3f, FColor::Yellow,
				FString::Printf(TEXT("Waiting for the terrain to load... %.0f s"), Waited));
		}
		return;
	}

	GetWorldTimerManager().ClearTimer(GroundTimer);
	if (Ground)
	{
		SetActorLocation(FVector(Here.X, Here.Y, Ground->ImpactPoint.Z + GroundClearanceCm), false, nullptr,
			ETeleportType::TeleportPhysics);
	}
	else
	{
		UE_LOG(LogChernarusCharacter, Warning,
			TEXT("No terrain found under (%.0f, %.0f) after %.0f s; letting the character fall from %.0f cm."),
			Here.X, Here.Y, Waited, Here.Z);
	}
	GetCharacterMovement()->SetMovementMode(MOVE_Falling);
}
