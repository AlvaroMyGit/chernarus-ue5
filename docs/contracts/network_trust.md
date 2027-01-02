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
- Duplicate connections for one identity: the server keeps the first, rejects the second. Disconnect
  destroys the session state; nothing that belongs to an identity survives on the server unless a
  persistence design exists (none yet).

## Server RPC validation (applies to every gameplay Server RPC)

Every Server RPC handler must, in this order and before changing any authoritative state:

1. **Caller:** take the acting player from the server-owned connection (`GetOwningController()` /
   owning connection), never from a parameter. Reject if it is missing or not allowed to do this.
2. **State:** check the current server state allows the action (alive, not busy, not in a transition that
   forbids it).
3. **Range and bounds:** item exists and is owned as claimed, within reach and line of sight, slot inside the
   grid, weight and capacity not exceeded, cooldowns respected.
4. **Parameters:** validate types, ranges and enums; treat NaN and out-of-range numbers as invalid.
5. **Apply atomically:** on any failed check, change nothing (no partial updates) and optionally log.

Only then apply the change and replicate the result. Client-side checks are presentation only (greying out
a button); the server repeats every check.

## What to test

- A valid request changes state as expected.
- Each of these leaves authoritative state **unchanged**: out-of-bounds slot, overweight transfer,
  unknown or not-owned item, invalid state transition, request from a connection that may not act, and a
  forged identity or id in a parameter.
- Run under `Net PktLag=100` with duplicated and reordered requests: no duplication, no rubber-banding.
