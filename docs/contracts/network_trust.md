# Contract: who a player is and what the server trusts (networking)

Status: the identity model (guest / per-session) was **decided by the repository owner on 2027-01-02**. The
Server RPC rules are the working rule for new code. Nothing below is implemented: the project has no
networking code yet, so this sets the rule before the first Server RPC is written.
Owner: Claude.
Tracks issues 54 (identity model), 55 (enforce identity) and 56 (Server RPC validation).

## Trust boundary

- The **dedicated server** is the only authority. Clients are untrusted: they send intent (move, pick up,
  drop, use) and the server decides what happens.
- The client is never a source of truth for who it is, where it is, what it holds or how it is doing. Any
  identity, name, account id, position, item id or stat a client puts in a request is a claim to check,
  never a fact.

## Identity model (decided for the first playable multiplayer build)

**Guest / per-session identity.** No project-managed accounts, passwords or tokens.

- When a connection is accepted, the server creates the player's identity itself (a server-generated
  id bound to that connection and its `APlayerController`). Display names are cosmetic.
- What the server trusts: its own connection table (connection to player controller to server-side
  player state). Nothing a client sends can add to or change that table.
- Out of scope for this build: persistent accounts, cross-session progression, bans by account, cross-play
  identity. If they become necessary, the route is to use a platform identity provider (for example the
  platform online subsystem) and have the server verify its ticket; the project will not store
  passwords. Such a change needs its own contract update first.
- Non-goal, stated so it is not mistaken for authentication: a client-supplied player id, name or token
  field **is not** authenticated identity and must never be used for authorization.
- Every accepted connection is a new guest: there is no "same identity twice" case, because a client has no way to
  claim an identity. Reconnecting creates a new guest and resumes nothing. To limit abuse the server caps the
  total number of connections and the connections per network address, and refuses the rest.
- Disconnect destroys the session state; nothing that belongs to an identity survives on the server unless a
  persistence design exists (none yet).

## Server RPC validation (applies to every gameplay Server RPC)

Every Server RPC handler must, in this order and before changing any authoritative state:

1. **Caller:** take the acting player from the server-owned connection (`GetOwningController()` /
   owning connection), never from a parameter. Reject if it is missing or not allowed to do this.
2. **Parameters:** validate types, ranges and enums of everything the client sent; treat NaN, infinities and
   out-of-range numbers as invalid. Nothing below uses a parameter before this step passed.
3. **State:** check the current server state allows the action (alive, not busy, not in a transition that
   forbids it).
4. **Targets and bounds:** every actor, component, item or inventory the request names is a claim. Look it up
   in server-owned state and check it belongs to the caller or is reachable by the caller (ownership, reach,
   line of sight); check the slot is inside the grid, weight and capacity are not exceeded, cooldowns are
   respected.
5. **Apply atomically:** on any failed check, change nothing (no partial updates) and optionally log.

**Duplicates and reliability.** A request may arrive twice (resends, a hostile client). Each handler must be safe
to receive twice: the second copy has to fail a check (for example the item has already left the source slot)
or change nothing. Requests that change authoritative state are `Reliable`; only high-rate input such as aim
or movement input may be `Unreliable`, and the server never trusts that an unreliable message arrived.

**Rate limits.** Each connection gets a request budget per second; above it the server drops requests and
may disconnect the client. The numbers are decided with the first real Server RPC (deferred, not yet specified).

Only then apply the change and replicate the result. Client-side checks are presentation only (greying out
a button); the server repeats every check.

## Movement

The server owns position. The client predicts, the server simulates the same input, and a difference is
corrected on the client. The server rejects or corrects teleports, impossible speed or acceleration, flying,
and stance, stamina and encumbrance violations. The limits are defined with the movement slice (Phase 5); until
then no client-supplied position is ever applied.

## What to test

- A valid request changes state as expected.
- Each of these leaves authoritative state **unchanged**: out-of-bounds slot, overweight transfer,
  unknown or not-owned item, a target actor or inventory that is not the caller's, invalid state transition,
  request from a connection that may not act, malformed parameters (NaN, wrong enum), a forged identity or id
  in a parameter, and the same request sent twice.
- A forged position or impossible movement input is corrected or rejected.
- Run under `Net PktLag=100` with duplicated and reordered requests: no duplication, no rubber-banding.
