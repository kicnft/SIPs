# Cryptographic Agility and Diversity for Symbol

**Proposal overview · Draft** (Created 6 December 2026, updated 31 December 2026)

This document introduces a proposal for using and replacing signature algorithms in Symbol. Four public draft specifications (A–D) describe the consensus rules.

## Abstract

Symbol should be able to add a signature algorithm before it needs to replace one. This proposal lets an account require approvals from different cryptographic families. It also lets a harvester require a second signature on its blocks and a voter require a second signature on its finalization votes. Ed25519 remains in use. The additional block and voting signature in this draft is ML-DSA-65.

An account can change who authorizes it by changing its cosignatories under the existing address. The network can change which algorithms it accepts for a particular purpose through a separate protocol upgrade. A shared key lifecycle defines the rules for those changes.

## Motivation

Symbol already has an on-chain rule for deciding who may move an account’s assets or change its settings. A multisig account can change its cosignatories while keeping its address. Extending that mechanism to different signature families lets an account require a valid signature from a second family even after the first can be forged. The useful preparation is to establish that requirement while the original keys can still identify their owners.

The ledger also needs trustworthy block signatures and finalization votes. Account approvals can remain valid even when forged block signatures or votes threaten whether transactions are included and which history is finalized. The proposal therefore gives harvesters and voters their own way to require an additional signature.

## 1. What changes

| Area | Draft specification | Proposed changes |
|---|---|---|
| A | [Cryptographic Key Lifecycle](sip-cryptographic-key-lifecycle.md) | A shared algorithm registry, key use records, per-purpose algorithm states and rules for assessing recovery. |
| B | [Heterogeneous Multisig](sip-hybrid-pq-multisig.md) | New cosignatory key types and Aggregate Transaction v4. The account continues to set its approval and removal thresholds. |
| C | [Hybrid Block Authorization](sip-hybrid-block-authorization.md) | A main account can register one additional block key. When its policy applies, blocks in its name require Ed25519 and ML-DSA-65 signatures. |
| D | [Hybrid Finalization](sip-hybrid-finalization.md) | A voter can register an additional ML-DSA-65 key paired with its Ed25519 voting key. A protected voter must use both signatures. |

An account, harvester or voter chooses whether to enroll. When enrollment takes effect, nodes enforce the applicable signature requirement. A block key registration applies from the next block. Voting uses the registrations in effect when the voter set is determined for the epoch. The additional-signature requirement continues for an enrolled voter. Expiry, unlinking or a mismatch of the paired keys removes the voter's weight from the total. If the pair remains registered and in range but the additional algorithm is retired, the weight stays in the total and the voter cannot vote.

## 2. Approving a key change and using the key

Consider a harvester replacing its additional block signing key. This involves two separate validations.

1. **Register the replacement.** The harvester's main account authorizes a transaction that links the new public key. If the account uses heterogeneous multisig, the transaction must satisfy that account's approval rules. The same account authority covers asset transactions and changes to voting keys.
2. **Sign a block after the change.** The harvester supplies the existing Ed25519 signature and the ML-DSA-65 signature from the registered block key. A receiving node resolves the applicable policy from the parent state and validates both signatures. It can check the block signatures using that policy directly. Finalization uses its own registered voting pair and the rules for the applicable epoch.

The account's threshold and the signature requirement for a block or vote serve different purposes. A multisig account can require two of three keys to authorize replacement. The protected block or vote has a fixed requirement for the two signatures designated for that purpose. Compromise of the main account's authority can undermine either form of protection, because that authority controls which keys are registered.

## 3. Protection and recovery

A single-family failure does not authorize an action on behalf of a properly protected account, harvester or voter when every relevant approval path still requires a healthy key. This assumes secure key custody, separation of key uses and continued security of the other components the action relies on. Assessment follows the compromise being considered. For example, independently designed signature families can still share a hash design or run on the same compromised host.

A leak of one private key can be addressed by replacing it with a new key of the same algorithm when the algorithm remains sound and the change can still be authorized securely. A break of the algorithm can affect other keys of the same family. A replacement using the broken algorithm still has that weakness. Enroll keys of another family and set the required approval rules before such a break. Evaluate published cryptanalytic results against the algorithms and conditions they affect. Decisions to deprecate or retire an algorithm are based on independently verifiable evidence.

For a simple account with Ed25519 and ML-DSA cosignatories, a 2-of-2 configuration can resist a break of one family when both transaction approval and configuration changes require both keys. If either key becomes unavailable, the account can lose the ability to approve its replacement. With one key each from Ed25519, ML-DSA and, where supported, SLH-DSA, a threshold of two for both approval and removal lets the two remaining keys authorize replacement if one family becomes unavailable. Initiating the transaction still requires Ed25519. If the owner loses their Ed25519 key, another Ed25519 account can act as a relay. If Ed25519 itself is unavailable on the network, the replacement cannot take effect even with sufficient approvals. Whether keys can be replaced depends on the configured approval and removal rules, reachable configuration changes and any shared dependencies.

The proposal retains Ed25519 for transaction initiation, block signatures and voting. An account with no independent authorization already in place cannot use a signature from a broken family alone to prove ownership and migrate. Recovery for such accounts is a separate proposal. Deprecation and retirement are set by role at protocol activation heights. Where a required key is lost or its algorithm becomes unusable, enforcing the configured rule can suspend the affected activity. If the pair remains registered and in range, loss of a private key or retirement of the additional algorithm reduces available voting weight while the voter stays in the total. Once an algorithm is deprecated, new links under it are forbidden. As unmigrated pairs expire, the share held by unprotected or malicious voters can increase even before retirement. For planned retirement, activate the replacement before deprecation and check that migrated weight can sustain finalization. If it falls short, the default is to postpone retirement.

**Shared design principles.** Use independent signing families and role-specific keys. Preserve account identity when rotating its authority. Enforce an active policy across legacy formats and key changes so that it cannot be bypassed. Assess both safety and the ability to keep operating. Give independent implementations exact normative rules and vectors, and measure the cost before adopting the change.

## 4. What protection means for the network

Measure block production and finalization separately. An account count or a count of registered keys does not show how much of either process is protected.

| Measure | What to examine |
|---|---|
| Effectively protected harvesting importance | Importance for which the block policy, the authority to change the policy and key links, and the custody of the additional key all withstand the failure under consideration. |
| Effectively protected voting weight | Weight associated with valid voting pairs whose keys and management authority withstand that failure, accounting for compromised or malicious participants. |
| Available voting weight | Weight able to contribute votes under the conditions being measured. Compare it with the current quorum. |

On-chain registrations provide an upper bound on effective coverage. Custody, compromise and availability also need operational evidence. The finalization analysis gives quorum conditions for one step and a fixed voter set. Its analysis distinguishes the weight needed for an attacker to finalize alone from the weight needed to make conflicting quorums possible. It does not establish a protection threshold for the entire protocol across points and epochs.

Block eligibility continues to use the existing ECVRF, GenerationHash and key activation rules. The extra block signature authenticates the producer. If VRF unpredictability is lost, early knowledge of other producers' outputs may affect publication and branch choice. For a fixed key and parent, knowing the correct output early does not create another eligible output. Rejection of distinct outputs for that input still needs verification in Symbol. Assess producer importance, choices available to producers, timing and adoption together when evaluating accepted block share.

## 5. Key operations

- **Block signing.** Generate the additional key on the selected harvester or its signer. Authenticate the public key offer and reserve the key for the exact registration request and its deadline before collecting approvals. An offer can expire while a reservation remains valid. Keep the reservation until registration is finalized or finalized chain state establishes that the request can no longer take effect and that no authorization of that key survives. An on-chain registration and an operational signer are separate states. If the required key is lost, stop producing blocks and have the main account authorize a replacement. After a rollback, check the current authorization and the safety of the key before resuming. Keep suspected compromised keys out of use even if their registrations return.
- **Voting.** Generate the paired voting keys in a controlled environment and install the required operational interval. Before signing, durably record the exact vote body and its signature-independent vote ID along with its voting step and key pair. On restart, a complete, current journal permits new votes for confirmed unused steps and retries of recorded bodies only. Stop signing a step if its status or recorded body is uncertain. Finalized chain state alone cannot reconstruct an outstanding vote.
- **Existing keys and communication.** Where the additional signing policy and its administration withstand the assumed failure, the proposal does not require all existing Remote and VRF keys to be rotated. Keep the additional key out of the legacy delegated-key transfer. Node transport and message encryption have separate requirements. Previously published ciphertext remains bound to the confidentiality of the key agreement used when it was created.

## 6. History and activation

A node that synchronizes after a signature family breaks needs an independently trusted finalized starting point and a way to authenticate the history from there to an adequately protected voting epoch. A checkpoint signature alone is insufficient if the history itself determines which keys are trusted to sign it. A trusted block hash authenticates the data committed to by that hash. The node still applies the rules for each height or epoch and, where it needs to validate state transitions, replays from a trusted state. The proposal introduces no new consensus checkpoint mechanism.

The shared key lifecycle rules take effect at or before the first change to multisig, block authorization or finalization. These changes can activate at different heights. Catapult implementation, independent conformance results, rollback tests across that boundary and resource measurements are prerequisites to making deployment decisions. Voting signer recovery and the operation of delegated block signers also need to be tested on the supported build.

## 7. Evidence and open decisions

This draft has reference checks for key state changes, extra block signatures and vote acceptance and rejection. Vectors for cosignatures and full v4 aggregates await the final layout. Catapult implementation and node tests for registration, restart, rollback and load remain pending.

The proposal retains the current VRF suite and leaves any replacement to a separate decision supported by independently reviewed security, interoperable implementations and tested transition procedures. Network-wide enrollment requirements, continuity without Ed25519, the choice of a third post-quantum family for resilient account recovery, and distribution of trusted history anchors are also open decisions.

## References

- Background and the Symbol proposal in the [Qiita article](https://qiita.com/kicnft/items/364cbdfa00b5d50d1104).
- [FIPS 204: ML-DSA](https://csrc.nist.gov/pubs/fips/204/final) and [FIPS 205: SLH-DSA](https://csrc.nist.gov/pubs/fips/205/final).
- [RFC 9381: Verifiable Random Functions](https://www.rfc-editor.org/rfc/rfc9381) and [RFC 9794: Post-Quantum and Traditional Hybrid Schemes](https://www.rfc-editor.org/rfc/rfc9794).
