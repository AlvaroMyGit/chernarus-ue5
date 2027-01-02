# Review of PR 61 (docs: player identity and Server RPC validation contract) by Mistral Vibe

- **Reviewer:** Mistral Vibe, independent (not the author)
- **Reviewed commit:** `eeffc74`
- **Date:** 2027-01-02
- **Mode:** read-only; the patch was embedded in the prompt
- **Posted on GitHub:** not yet (this file is the record in the branch)

## Findings and the author's answers

| Finding | Author's answer |
|---|---|
| 1 High: contradictory duplicate-connection rule | Fixed in e445d15: every connection is a new guest; connection caps replace the rule. |
| 2 High: target-actor authorization is missing | Fixed in e445d15 (step 4: every named target is a claim checked against server-owned state). |
| 3 High: replay handling and RPC reliability unspecified | Fixed in e445d15 (handlers safe to receive twice; state changes Reliable). |
| 4 Medium: parameters validated too late | Fixed in e445d15 (order is caller, parameters, state, targets, apply). |
| 5 Medium: movement cheating not addressed | Addressed in e445d15 with a movement section; limits are defined with the movement slice. |
| 6 Medium: no rate limiting | Marked as deferred in e445d15, numbers to be decided with the first real Server RPC. |

## Full original text of the review

1. **High — `docs/contracts/network_trust.md`, Identity model: contradictory duplicate-connection rule.**  
   The contract says each accepted connection receives a new server-generated identity, then says: “Duplicate connections for one identity: the server keeps the first, rejects the second.” Under per-session identity, two connections cannot be “for one identity” unless some additional trustworthy identifier exists. As written, the rule is undefined or implies hidden trust in client-supplied data. Define a server-verifiable duplicate criterion and reconnect behavior, or remove the rule.

2. **High — `docs/contracts/network_trust.md`, Server RPC validation: target-actor authorization is missing.**  
   Step 1 establishes the caller, while step 3 only says “item exists and is owned as claimed.” Neither establishes that the RPC’s target actor, component, pawn, or inventory belongs to or is authorized for that caller. A client-supplied target id must be treated as a claim and checked against server-owned state. Add explicit target ownership/association validation; item ownership alone is not sufficient.

3. **High — `docs/contracts/network_trust.md`, validation and tests: replay handling and RPC reliability are unspecified.**  
   Step 5 makes one invocation atomic, but does not prevent a repeated request from being applied again. The test bullet “with duplicated and reordered requests” does not itself define duplicate suppression, sequence numbers, idempotency, or replay rejection. The contract also does not say which RPCs must be `Reliable` versus `Unreliable`. Specify replay semantics and reliability requirements, or explicitly defer them.

4. **Medium — `docs/contracts/network_trust.md`, steps 3–4: parameters are validated too late.**  
   Step 3 performs parameter-dependent checks such as item existence, ownership, reach, slot bounds, weight, and cooldowns before step 4 validates types, ranges, enums, and NaN. Malformed parameters could therefore be consumed before validation. Validate parameters before parameter-dependent bounds checks—for example: Caller → Parameters → State → Range/bounds → atomic apply. Add malformed-parameter cases to “What to test.”

5. **Medium — `docs/contracts/network_trust.md`, Trust boundary and tests: movement cheating is not addressed.**  
   The contract explicitly includes “move” as client intent and says the client is not authoritative for position, but provides no server-side movement rules or tests. Define server-authoritative movement, including speed/position-delta limits, teleport or fly rejection, stance/encumbrance/stamina constraints where applicable, and server correction. Add forged-position and impossible-movement tests.

6. **Medium — `docs/contracts/network_trust.md`, Server RPC validation: no rate limiting.**  
   The section applies to every gameplay Server RPC but contains no per-connection request throttling or resource limits. Guest connections can therefore flood the server even when individual requests are valid. Add rate limits and abuse tests, or explicitly mark rate limiting as deferred.

**Verified**

- Read `AGENTS.md`, `COLLABORATION.md`, `docs/WORKPLAN.md`, and the working copy of `docs/contracts/network_trust.md`; the embedded changes match those files.
- The `AGENTS.md` network-authority wording is consistent at a high level with the contract’s server-owned connection identity and no-failure-mutation intent. File ownership matches `WORKPLAN.md`.
- The contract explicitly says nothing is implemented; I found no implementation overclaim. The source tree also marks the test character as single-player only.
- No absolute local paths, personal names, email addresses, keys, or secrets were found in the patch. `Owner: Claude` is project role attribution.
- No files were edited.

**Could not verify**

- Issues 54–56 could not be retrieved: GitHub connector calls were denied and web search returned HTTP 429. I therefore cannot confirm issue-by-issue compliance or independently confirm the owner decision.
- No Unreal Engine build or network runtime test was run. In particular, the exact UE 5.4 sender API (`GetOwningController()`) and engine RPC behavior were not verified.
