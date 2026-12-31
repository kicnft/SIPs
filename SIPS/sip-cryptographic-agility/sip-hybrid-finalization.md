| Field              | Description                                                                 |
|--------------------|-----------------------------------------------------------------------------|
| **SIP**            | SIP-XXXX                                                                    |
| **Title**          | Hybrid Finalization for Symbol                                              |
| **Author**         | TBD                                                                         |
| **Discussions-to** | TBD                                                                         |
| **Status**         | Draft                                                                       |
| **Category**       | Core                                                                        |
| **Created**        | 2026-12-07                                                                  |
| **Maintainer**     | TBD                                                                         |

# SIP-XXXX: Hybrid Finalization for Symbol

This draft specifies hybrid finalization (D). See the [overview](sip-cryptographic-agility.md), [key lifecycle rules](sip-cryptographic-key-lifecycle.md) (A), [multisig proposal](sip-hybrid-pq-multisig.md) (B) and [block authorization proposal](sip-hybrid-block-authorization.md) (C).

## Abstract

Symbol finalizes its ledger through weighted votes. This SIP lets a voter register an ML-DSA-65 voting key paired with its Ed25519 voting key. Once the protection applies, nodes count only votes with both signatures. If the pair expires, is unlinked or no longer matches, the voter leaves the set until a matching pair takes effect. Retirement of the additional algorithm leaves the registered pair's weight in the total while preventing the voter from voting.

The SIP adds the registration state and the message and proof formats needed to carry and verify the additional signature. The existing rules continue to calculate the quorum and govern voting rounds. Area A defines the shared key and algorithm rules. Area B can protect the main account that authorizes changes to the voter's keys.

## 1. Scope and guarantee

### 1.1 Goal

A break of a single cryptographic family does not let an attacker take the signing authority of a **properly protected voter**. A properly protected voter:

- is protected (section 5.2) and holds a valid additional key in the epoch;
- has not leaked either voting key;
- has a management authority (its main account) that the same break does not defeat (section 9.5);
- runs its signer under the requirements of section 9.8.

### 1.2 Not guaranteed

The following are outside this SIP's guarantee:

- the simultaneous break of every family a voter uses;
- finalization that continues after an algorithm becomes unusable (section 9.6);
- the retirement of Ed25519 for voting;
- the safety of the network as a whole while unprotected voters hold enough weight (section 9.3).

### 1.3 Not in this SIP

The following changes would require separate proposals.

- excluding unprotected voters from the voter set;
- retiring Ed25519 for voting;
- policies over several additional algorithms, thresholds per family, and SLH-DSA voting keys;
- an explicit release of protection;
- consensus-level checks of management resilience (area A, section 9) and of trust anchors;
- changes to the proof format beyond carrying the additional signature.

## 2. Terms and the current design

The following is based on catapult commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`, read but not run.

- **Epoch, voter set:** the voter set of epoch e is taken from the state at `votingSetHeight`, the last block of epoch e − 1. A voter's weight is its balance of the harvesting mosaic. An account votes in e if it has at least `minVoterBalance` and an Ed25519 voting key valid in e (`FindVotingPublicKeyForEpoch`).
- **Quorum:** `W` is the total weight of the voter set; `Q = floor(W · threshold / size)`. A block is finalized when prevote and precommit weight each reach `Q` (compared with `>=`).
- **Ed25519 voting tree:** a root key signs one sub-key per epoch. A vote is signed by the sub-key of its epoch and carries a `BmTreeSignature` (192 bytes). Sub-keys of earlier epochs are wiped.
- **Existing behaviour this SIP relies on or changes:**
  - Version 1 votes are not bound to the network: the signed bytes contain no `generationHashSeed`.
  - The voter set of epoch e + 1 comes from a block that must be finalized first.
  - Messages are relayed before their signatures are verified.
  - A proof is built from messages capped by `messageSynchronizationMaxResponseSize`.
  - A node that synchronizes checks proofs against voter sets computed from the chain it received.

## 3. Parameters

| Parameter | Where | Meaning |
|---|---|---|
| Fork height | network configuration | The height at which the new state format takes effect. Area A must be active by this height. |
| `linkFrom` | derived from the fork height | First epoch whose `votingSetHeight` is at or after the fork height. Additional links are accepted from this epoch. |
| `v2From` | network configuration | First epoch accepting version 2 messages and proofs and enforcing protection. It must be at least `linkFrom + 1`. A link takes effect from its own `startEpoch`. |
| Algorithms permitted for finalization voting | area A registry | Only ML-DSA-65 (id 2) is permitted as an additional algorithm. Permission means inclusion in the registry for this role. The per-epoch state (`active`, `deprecated` or `retired`) is separate. |
| Context strings | area A | `symbol-finalization-vote/v1`, `symbol-voting-subkey/v1`, `symbol-voting-key-pop/v1` |

All integers are little-endian.

## 4. Additional voting key

### 4.1 Key tree

An additional voting key is a two-level tree, like the Ed25519 tree:

- The **root** key pair is ML-DSA-65.
- For each epoch `e` of the key's range, the root certifies one **sub-key**:

  ```
  certificate(e) = ML-DSA-65.Sign(rootSecret, generationHashSeed ‖ u64 e ‖ subPublicKey(e),
                                  context = "symbol-voting-subkey/v1")
  ```

- A vote of epoch e is signed by the sub-key of e (section 6.2).

The root secret is used only to make the certificates and the proof of possession (section 4.3), and is then erased. The sub-keys of epochs before the last one used are wiped, as in the Ed25519 tree. Section 9.8 gives the operating rules.

### 4.2 Link transaction

A new transaction version carries the link. It is provisionally `VotingKeyLink` version 2; a new transaction type is also possible (section 13). It is signed by the main account.

| Field | Size | Meaning |
|---|---|---|
| `algorithmId` | u8 | Area A registry id; must be permitted for finalization voting (section 3) |
| `linkedPublicKey` | per algorithm (1,952 bytes for ML-DSA-65) | Root public key of the tree |
| `startEpoch`, `endEpoch` | u32, u32 | Range |
| `linkAction` | u8 | link / unlink |
| `proofOfPossession` | per algorithm (3,309 bytes for ML-DSA-65) | Section 4.3; present for link |

An unlink names an existing link exactly, as the current `VotingKeyLink` does.

### 4.3 Proof of possession

```
popMessage = generationHashSeed(32) ‖ mainAddress(24) ‖ u8 algorithmId ‖ u32 startEpoch ‖ u32 endEpoch
             ‖ ed25519VotingRoot(32) ‖ linkedPublicKey
proofOfPossession = Sign(rootSecret, popMessage, context = "symbol-voting-key-pop/v1")
```

`ed25519VotingRoot` is the root public key of the account's Ed25519 voting key whose range contains `[startEpoch, endEpoch]`. The proof binds the additional key to the network, the main account, the range and that Ed25519 key.

The proof is made before the root secret is erased. A new proof cannot be made later for the same additional root. A new pair therefore needs a new additional key.

### 4.4 Validation of a link

A link is valid only if all of the following hold:

1. **Algorithm:** `algorithmId` is permitted for finalization voting, and its state is **active** both in the epoch in which the link executes and at `startEpoch` (L09, L10, L12). The key length matches the algorithm.
2. **Activation:** the link executes in an epoch `currentEpoch ≥ linkFrom` and `startEpoch ≥ v2From` (L11, L15, L16).
3. **Pairing:** the account has an Ed25519 voting key whose range covers `[startEpoch, endEpoch]`, with `startEpoch ≥` its start and `endEpoch` equal to its end (L06). The additional key never outlives the Ed25519 key.
4. **Start epoch:** `startEpoch ≥ currentEpoch + 1` (L07). The link must appear in the state at the start epoch’s `votingSetHeight` to take effect.
5. **One additional key at a time:** no other additional key of the account overlaps `[startEpoch, endEpoch]` (L13).
6. **Role:** the key's fingerprint `SHA3-256("symbol-key-fingerprint/v1" ‖ u8 algorithmId ‖ linkedPublicKey)` is not recorded with another role in area A's key role record (L08). Reject a key already linked to another account, including a link for a future epoch (L14). Check the current holder count before verifying possession (area A, sections 3 and 4).
7. **Possession:** the proof of possession verifies under `linkedPublicKey` (L02–L05).

### 4.5 State

For each linked additional key, the account state stores `algorithmId`, `linkedPublicKey`, `startEpoch`, `endEpoch` and `pairedEd25519Root`, the `ed25519VotingRoot` that the proof named. Unlink removes the entry.

The account state also stores **`protectedFromEpoch`**:

- On every valid link, it becomes `min(protectedFromEpoch, startEpoch)`. If it was unset, it becomes `startEpoch`.
- **No transaction clears it.** It survives:
  - the expiry or unlink of the additional key;
  - the expiry, unlink or re-registration of the Ed25519 voting key;
  - an unlink made before the key's start epoch.

On rollback, undo each operation in reverse order. Restore the previous link entries, holder counts and `protectedFromEpoch`, including its unset state if the first link is undone (R01, R02). Keep the history of removed keys and their pairings in the snapshots used to verify past epochs. A later unlink cannot change an earlier voter set.

These fields change the account state serialization and the state hash (`enableVerifiableState`). The Ed25519 voting key and its `VotingKeyLink` are unchanged.

## 5. Voter set of an epoch

### 5.1 Procedure

For epoch e, taken from the state at `votingSetHeight` as today, each account is processed as follows:

1. **Ed25519 key:** find the account's Ed25519 voting key for e, as today. Without one, the account is not a voter in e.
2. **Protection:** the account is protected in e if `e ≥ v2From` and `protectedFromEpoch ≤ e`.
3. **Additional key:** for a protected account, the additional key of e is the entry with `startEpoch ≤ e ≤ endEpoch` whose algorithm is permitted and whose `pairedEd25519Root` equals the Ed25519 key of step 1. Registry permission is independent of the algorithm state. A retired algorithm still satisfies this selection test.
4. **No key, no weight:** a protected account without such a key is **not in the voter set of e**. Its weight counts neither in `W` nor for any vote (C30, C37, C39, C40).
5. **Requirement:**
   - An unprotected voter's votes need Ed25519.
   - A protected voter's votes need Ed25519 **and** its additional key.
6. **Total:** `W` and `Q` are computed over the voters of e, as today.

From `v2From`, index voters by main account address. An Ed25519 root may be registered by several accounts. Keep all eligible accounts as candidates under that root and count each account once in `W`. Resolve each message to at most one account under section 6.4. If several unprotected accounts share one root, only the one with the greatest weight can contribute a vote, with ties resolved by address as in section 6.4. The remaining weight is unavailable and must be included in the availability assessment.

### 5.2 Consequences

- A protected voter is never counted with Ed25519 alone.
- If its additional key expires or is unlinked, or its Ed25519 key is replaced, the voter has no weight until it links a new additional key paired with its current Ed25519 key. The voter can vote again once the new pair takes effect (C37b).
- To stop voting, a voter lets its keys expire or unlinks them, as today. It stays protected and can come back with a new additional key.
- The algorithm state applies per epoch. A state change at a fork height takes effect from the first epoch whose voter set is taken at or after that height, never inside an epoch (C24b).
- If the additional key's algorithm is **retired** in e, the voter's weight stays in `W` while the pair meets section 5.1, step 3. The signature no longer counts and the requirement is not relaxed, so the voter cannot produce a valid vote (C24).

## 6. Message format (version 2)

### 6.1 Layout

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | `Size` (whole message) |
| 4 | 4 | `Reserved` (0) |
| 8 | 192 | `BmTreeSignature` (Ed25519: root public key, root signature of the sub-key, sub public key, signature) |
| 200 | 4 | `Version` = 2 |
| 204 | 4 | `HashesCount` = n |
| 208 | 8 | `StepIdentifier` (Epoch u32, Point·2 + Stage u32) |
| 216 | 8 | `Height` |
| 224 | 32·n | `Hashes` |
| 224 + 32n | 4 | component count c (u8), 3 zero bytes |
| … | per component | `algorithmId u8, 0 u8, subKeySize u16, certificateSize u16, signatureSize u16`, then `subPublicKey`, `certificate`, `signature` |

- Components are in increasing `algorithmId`, one per algorithm. Sizes are fixed per algorithm and must match.
- Bytes after the last component are invalid.
- The **body** is the bytes from `Version` to the end of `Hashes`, as in version 1.
- In this version, a valid message carries at most one component, the voter's additional key. Reject a count greater than one with `Failure_Size` (C06d). Version 1 messages are unchanged.

### 6.2 Signed bytes

```
CTX_VOTE   = "symbol-finalization-vote/v1"
Ed25519    : signs  u8 len(CTX_VOTE) ‖ CTX_VOTE ‖ generationHashSeed ‖ ed25519VotingRoot ‖ body
component  : signs  generationHashSeed ‖ ed25519VotingRoot ‖ body        (FIPS 204 context = CTX_VOTE)
certificate: section 4.1
```

`ed25519VotingRoot` is the root public key in the `BmTreeSignature`. Every signature covers the same body, the network and the voter's Ed25519 root. Therefore:

- signatures of different votes cannot be combined (C03);
- a component cannot be moved to another voter's message (C26);
- a vote cannot be replayed on another network (C25);
- a signature is valid only for its stage, point and epoch (C04, C05, C05b).

The Ed25519 root's certificate of its sub-key stays as today (`subPublicKey ‖ u64 epoch`), so that existing Ed25519 tree files and the `votingkey` tool keep working.

### 6.3 Vote id

`voteId = SHA3-256(ed25519VotingRoot ‖ body)`. It excludes signatures.

The aggregator keeps one message per (main account address, epoch, point, stage). Resolve the account and verify the message under section 6.4 before checking this slot. The same vote id can occur for different accounts sharing a root. For a second verified message in the same slot:

- the same vote id is **redundant**;
- a different vote id is **conflicting**.

Today the aggregator compares message hashes. ML-DSA signatures may be randomized (hedged), so a vote signed again would otherwise look conflicting (C09, C10). The message hash (SHA3-256 of the whole message) is still used for relaying.

### 6.4 Processing

From `v2From`, use the voter set of epoch e. Look up all accounts registered under the Ed25519 root in `BmTreeSignature`. Resolve the voter as follows, without changing the wire format:

- A version 1 vote or a version 2 vote with no component can count only for an unprotected account. If several qualify, select the candidate with the greatest weight in the epoch’s voter set. Break ties by choosing the lowest main address in lexicographic order of its unsigned 24 bytes (C42, C43, C45). If none qualifies, reject version 1 as `Failure_Downgrade` and version 2 as `Failure_Policy`.
- For a version 2 vote with a component, check the certificate against each candidate’s registered additional root for that algorithm and epoch. Exactly one certificate match is required. Count the vote only for that account after checking both signatures and the policy (C41, C44). Never fall back to an unprotected account if the component fails.

| # | Rule | Result if it fails | Vectors |
|---|---|---|---|
| 1 | The Ed25519 root identifies at least one candidate in e | `Failure_Voter` | C06, C07, C15, C30, C37, C39, C40 |
| 2 | `Version` is 1 or 2; version 2 only from `v2From` | `Failure_Version` | C22 |
| 3 | **No downgrade:** a version 1 message has an unprotected candidate | `Failure_Downgrade` | C11, C16b |
| 4 | The Ed25519 tree signature verifies over the bytes of 6.2 (version 1: the body) | `Failure_Signature` | C02–C05b, C25 |
| 5 | Each component's algorithm matches an additional key of a candidate | `Failure_Unregistered_Component` | C06c |
| 6 | Each component's certificate verifies for e under exactly one candidate’s additional root | `Failure_Certificate` | C06b, C08, C26 |
| 7 | Each component's signature verifies | `Failure_Signature` | C02, C03 |
| 8 | The voter's requirement (5.1, step 5) is met by valid signatures of algorithms not retired in e | `Failure_Policy` | C01, C24 |

Check the round, heights, hashes and message layout. Only a message that passes all checks may reserve a slot, be counted or be relayed.

## 7. Proofs (version 2)

- **Header and groups:** unchanged, with `Version` = 2.
- **Entry:** `u32 entrySize ‖ u8 messageVersion ‖ 3 zero bytes ‖ BmTreeSignature ‖ (messageVersion 2 only) component extension`. A version 2 proof also carries the version 1 votes of unprotected voters.
- **Self-contained:** each entry carries its own sub-key, certificate and signature. A proof can be verified with the voter set alone, as today.
- **Verification:** as today:
  1. Rebuild each message from its group and entry.
  2. Replay the messages through an aggregator with the voter set of the proof's epoch, under section 6.4.
  3. Reject the proof if any entry is not accepted.
  4. Compare the best precommit with the header.
- **Consequences:**
  - A version 1 proof cannot carry the weight of a protected voter (C12, C12b).
  - A voter cannot be counted twice (C13).
  - Exactly Q passes and Q − 1 fails (C14a, C14b).
- **Not unique:** two valid proofs for the same block may contain different signer sets (C28a, C28b). Nodes must not compare proofs byte for byte.
- Version 2 proofs are accepted from `v2From`.

## 8. Activation

Area A must be active at or before the fork height. Use the first voter-set snapshot at or after that height to determine `linkFrom`.

| From | Effect |
|---|---|
| fork height | state serialization changes. A fork inside an epoch leaves that epoch’s voting rules unchanged. |
| epoch `linkFrom` | accept additional key links with `startEpoch ≥ v2From` |
| epoch `v2From` | version 2 messages and proofs are accepted; protection takes effect; the voter set follows section 5 and the attribution rules in section 6.4 apply. Use the legacy rules for earlier epochs, including historical proofs |

For example, if voting sets for epochs 2 and 3 are taken at heights 4 and 8, a fork at height 5 gives `linkFrom = 3` and `v2From ≥ 4`. A fork at height 4 gives `linkFrom = 2` and `v2From ≥ 3` (F01–F03). Mandatory protection or retirement of Ed25519 would require a separate fork.

## 9. Security considerations

### 9.1 What hybrid voting protects

- With Ed25519 broken and no additional key leaked, the attacker can forge only unprotected votes for the current voter set (C16, C16b, C18b).
- With ML-DSA broken alone, it can forge none: Ed25519 is still required (C16c, analysis).
- If Ed25519 alone breaks, honest protected voters can still vote with both signatures while their keys remain available. A forged vote that arrives first for an unprotected voter can cause the genuine vote to be rejected as conflicting. Exclude unprotected weight from the estimate of reliably available weight in this scenario. In C19 the protected voters reach the quorum on their own.
- A leaked sub-key lets its holder sign for that component in its epoch. A protected vote still requires both signatures.

### 9.2 Quorum conditions

The following hold for **one fixed voter set in one step**:

| Condition | Rule | Meaning |
|---|---|---|
| ① | `B_forge ≥ Q` | necessary for the attacker alone to finalize |
| ② | `B_equivocate ≥ max(0, 2Q − W)` | necessary for two conflicting blocks to be finalized; it also needs the honest voters to be split (C17a–d) |
| ③ | `H < Q` | finalization cannot be guaranteed without the attacker's cooperation |

Where:

- `B_forge` is the weight the attacker can sign for: malicious voters, plus voters whose required signatures it can all produce. Each voter counts once. `B_equivocate ≤ B_forge`.
- `H = W − malicious weight − B_lost`. `B_lost` is the honest weight that does not contribute for any cause: offline, prevented from delivering a vote, or unable to sign. Each voter counts once.

Below the bound of ① or ②, that attack is excluded **in this model**. These conditions are not a proof of the safety of catapult's finalization as a whole. They do not cover a prevote in one point and a precommit in another, or consecutive voter sets. For example, at `W = 100` and `Q = 67`, two quorums must overlap by at least 34. An attacker acting alone needs 67.

### 9.3 Unprotected voters and network-wide safety

This SIP does not make protection mandatory. While unprotected voters remain, a break of Ed25519 lets the attacker sign for all of them. Safety after such a break then depends on how much weight is protected. Three figures are defined:

| Figure | Source | Meaning |
|---|---|---|
| `W` | registration state | total weight of the voter set |
| `P_chain` | registration state | weight of voters that are protected and hold a valid, paired additional key. It does not depend on intent, which the chain does not show |
| `P_eff` | operations and threat model | estimate: `P_chain` narrowed to voters whose voting keys have not leaked, whose management authority the break does not defeat (9.5), whose keys did not travel through a classical key agreement and are not exposed together, and that are not assumed malicious |

`W − P_eff` is a **conservative upper estimate** of the weight an attacker might control after the break. It is not weight that the attacker can surely forge. The figures relate to section 9.2 as follows:

- `W − P_eff ≥ max(0, 2Q − W)`: ② may become possible.
- `W − P_eff ≥ Q`: ① may become possible.

For the template threshold of 6700 / 10000, the approximate protection levels for excluding ② and ① are above 66% and 33% respectively. Use the integer bounds for the actual `W` and `Q` because rounding matters. The mainnet setting is unconfirmed. Publish `W` and `P_chain` per epoch and estimates of `P_eff`.

### 9.4 Shrinking denominator and available weight

A protected voter without a valid, paired additional key has no weight (5.1, step 4). This prevents a return to Ed25519 alone, but a missed renewal removes the voter's weight from `W` and `Q`.

- **Example:** of 100, a malicious 25 and 40 whose keys expired. `W` goes from 100 to 60, and `Q` from 67 to 40. The malicious share rises from 25 % to 41.7 %. It now reaches `2Q − W = 20`, and the honest available weight (35) is below `Q`.
- **Renewal:** either key can expire and change the voter set. Both must be renewed on time.
- **Shared Ed25519 roots:** the legacy link requires no proof of possession. An account meeting `minVoterBalance` can register a public root. A lighter account cannot divert a heavier voter’s credit (C45). An account of equal or greater weight can still take precedence, and the non-selected weight stays in `W` without contributing to the quorum. Monitor that unavailable weight. A protected vote is attributed by its additional certificate.
- **Operational requirement:** for every voter, monitor the expiry epochs of both keys and the weight whose keys expire in the next epochs. Also monitor the shares of the largest voters in the resulting `W` and the honest available weight against `Q`, and remind voters to renew in time.

### 9.5 Management authority

The main account signs the links. If the same break that defeats a voting key also defeats the main account's authority, the attacker can link its own additional key, paired with an Ed25519 key it controls, from the next epoch it can reach (4.4, rule 4). For example, an account managed by Ed25519 alone when Ed25519 is broken. The attacker can also unlink a key. If the protected account then lacks a matching pair, it drops out of `W` at the next applicable snapshot. This increases the attacker’s share of the remaining weight as in section 9.4.

The attacker cannot change the voter set of an epoch that has started, and cannot forge the current epoch's votes of a protected voter. **Protection across future epochs therefore assumes a management authority that the break does not defeat:** a main account protected with area B (a multisig that includes a cosigner of another family). Wallets and indexers evaluate this; consensus does not check it in this version.

### 9.6 Halts and recovery

- The voter set of epoch e + 1 is taken from the last block of epoch e, which must be finalized first. A key linked while the current epoch is stalled cannot take effect before the stall ends. **Linking new keys does not recover a stalled epoch.**
- If the current voters can reach `Q` again (nodes return, a fixed library is released), the stall ends without a fork. Otherwise recovery needs a fork decided by the network.
- If the additional algorithm becomes unusable (a defect or a withdrawal), protected voters cannot vote until it is fixed. If their weight exceeds `W − Q`, finalization stops. This is outside the guarantee (1.2).
- Requirements are never relaxed automatically. Block production continues during a stall, and clients must treat unfinalized blocks as unfinalized.

**Emergency retirement.** If only ML-DSA is broken, the default is to keep it in use for voting because the Ed25519 signature is still required (section 9.1). Retirement for aggregate cosignatures can be decided separately. We recommend emergency retirement for voting only when continued verification itself is unsafe, for example because of a verifier vulnerability or inconsistent validation results across nodes.

### 9.7 Trusted starting point of history

A node that synchronizes from scratch verifies each epoch's proof with the voter set computed from the chain it received. After a break of Ed25519, forged proofs for epochs whose voters were unprotected can be accepted by such a node.

**Assumption:** a new node starts from a finalized `(height, hash)` that it trusts, obtained outside consensus. Examples are a hash published with a node release, or the node's own earlier history.

- Any trusted finalized block suffices. It need not lie after the migration, provided the blocks between it and the first well-protected epoch are authenticated, for example by verification while Ed25519 was still secure.
- This SIP adds no consensus mechanism for it, and never re-signs past blocks or proofs.

### 9.8 Operating the signer

The following rules apply to the voting node and the key tool. Area A, section 16 gives the rules common to every role.

1. **Placement and erasure:**
   - Generate the pair in a controlled environment.
   - Make the proof of possession with the live additional root, then erase that root, the Ed25519 root secret and any seed from which the trees can be derived.
   - Verify the roots, the pair, the network, the range and the certificates before enabling the signer.
2. **One signer:** keep a single, fenced signer for a pair.
3. **Durable vote content:** before invoking either signing component, durably record:
   - the network, the voter, the pair, and the epoch, point and stage;
   - the vote id (6.3) and the exact body.

   Wait for the durable acknowledgement, then sign and publish.
4. **Restart:**
   - Check the current, complete vote journal. If it contains an entry for the step, rebroadcast the recorded message or sign only the identical body, whether or not the vote was published. A re-signed copy is redundant (C10).
   - If the current, complete journal confirms that no vote body was recorded for the step, a new vote may be made under rule 3.
   - Stop signing that step if missing, damaged or stale records prevent the signer from determining whether a body was recorded or what it was.
   - A finalized chain cannot reconstruct an unfinalized vote.
5. **Backups:** a restored key file brings wiped sub-keys back and undoes forward security. A lost key file is replaced by linking a new key, not by restoring an old copy.
6. **Renewal:** link the next pair before the current one expires, while the current voters can still finalize. Additional key ranges cannot overlap. To switch within the old key's range, unlink it before linking the new key. Once the old algorithm is deprecated, the old key cannot be linked again. Test the procedure in a separate environment before switching (section 4.4).

Catapult integration of these rules, including the `enableRevoteOnBoot` paths, still needs tests (section 12.2).

## 10. Node load

### 10.1 Sizes (computed, 17 voters, mainnet proof shape)

| | Prevote / precommit | Proof per epoch | Proofs per year |
|---|---|---|---|
| version 1 | 768 / 256 B | 7,208 B | 5.3 MB |
| version 2 with ML-DSA-65 | 9,350 / 8,838 B | 299,268 B | 218.5 MB |

The estimated verification cost is 0.35–0.55 ms per version 2 vote and 12–19 ms for a proof with 34 votes. Each vote requires two Ed25519 and two ML-DSA-65 verifications, one certificate and one signature per family. Single-thread native measurements used pyca/cryptography 50.0.2 with OpenSSL 4.0.3. The median of five runs was 67.6 µs for Ed25519 and 206.1 µs for ML-DSA-65. The block authorization measurements in C gave 111 µs for ML-DSA-65. Using these two ML-DSA-65 times gives `2 × (67.6 + 111)` to `2 × (67.6 + 206.1)` µs per vote. These estimates exclude networking and Catapult processing.

### 10.2 Verification before relay

Version 2 messages are about 12 times larger than version 1. Today they would be relayed before verification. An implementation must bound this load. The following are the proposed rules. Their exact values and their effect are to be confirmed in catapult (section 12.2).

1. **Size first:**
   - Reject a message whose size is not the exact size implied by its version, `HashesCount` and component count. Sizes per algorithm are fixed (6.1).
   - Reject a component of an algorithm not permitted for voting.

   These checks need no signature.
2. **Per-peer limits:** before verification, limit the number of incoming messages, their total bytes and verification work per peer. An unverified message must never consume a voter’s slot or reserve a vote id.
3. **Voter set:** if the voter set is unknown, do not relay. Buffer only up to a fixed limit and process after the set becomes available. If the set is known, discard roots with no candidates.
4. **Mandatory verification:** apply section 6.4 before relaying. Check size, round and voter eligibility first, then Ed25519 before the ML-DSA certificate and signature.
5. **Relay limit:** relay at most one verified message per (main account address, epoch, point, stage). A forged message with a public root must not prevent a later genuine vote from being relayed. Verification adds an estimated 0.35–0.55 ms per hop for a protected vote.

### 10.3 Verification cache (implementer's discretion)

An implementation **may** cache the verification of a sub-key certificate within an epoch. The cache key must distinguish:

- the network;
- the epoch;
- the algorithm;
- the additional root and its `pairedEd25519Root`;
- the sub public key;
- the certificate bytes;
- the rule version.

The cache must be dropped when a rollback changes the voter set. The cache must never change a result. Its saving is small: about 0.3–0.5 s of verification per 12-hour epoch on mainnet (computed).

### 10.4 Proof size limit

A proof is built from the messages that fit `messageSynchronizationMaxResponseSize`. If too few fit, a round that reached `Q` cannot be distributed as a valid proof (C32, C32b). This must be measured in catapult (section 12.2).

## 11. Catapult change list (not implemented)

| # | Where | Change |
|---|---|---|
| 1 | `extensions/finalization/src/model/FinalizationMessage.*` | version 2, component extension, signed bytes with context and network, vote id |
| 2 | `RoundMessageAggregator.cpp` | aggregation by main account, duplicate detection by vote id; no downgrade; requirement check (6.4) |
| 3 | `model/FinalizationContext.*`, `FinalizationContextFactory.cpp` | index accounts by root, resolve shared roots, additional keys at `votingSetHeight`; protection from `protectedFromEpoch`; pair check; no weight without a paired key; algorithm states per epoch |
| 4 | `src/catapult/state/AccountHistory.h`, `model/PinnedVotingKey.h`, account state serialization | additional keys (algorithm, key, range, paired Ed25519 root) and `protectedFromEpoch`; state hash |
| 5 | `plugins/coresystem` | the link transaction; validators of 4.4; observers restoring previous values on rollback and writing the key role record and `protectedFromEpoch` |
| 6 | `src/catapult/crypto_voting/*`, `tools/votingkey` | ML-DSA-65 tree with certificates and wiping; proof of possession before the root is erased |
| 7 | `model/FinalizationProof.*`, `FinalizationProofUtils.cpp`, `FinalizationProofVerifier.cpp` | proof version 2 entries; replay under 6.4 |
| 8 | `FinalizationMessageProcessingService.cpp`, `FinalizationMessageSynchronizer.cpp` | mandatory verification before relay and per-peer limits (10.2) |
| 9 | `FinalizationConfiguration.*`, network configuration | fork height, `linkFrom`, `v2From`; algorithm states for voting (area A) |
| 10 | REST / SDK (outside catapult) | expose additional voting keys, `protectedFromEpoch`, `W` and `P_chain` per epoch |

## 12. Tests

### 12.1 Conformance vectors

[hybrid-finalization-test-vectors.json](supporting/hybrid-finalization-test-vectors.json) checks conformance to this SIP. **The SIP text is normative.** If the vectors disagree with it, the vectors are corrected.

The vectors contain:

- 60 message and proof cases, including the component count limit (C06d) and shared-root cases C41–C45.
- 16 link cases, including cross-account reuse and activation boundaries L14–L16.
- Three activation cases (F01–F03), two rollback sequences (R01–R02), message formats and certificates for one tree.

The original vectors come from an unpublished reference model. The new cases reuse its signed messages and add registration and state-transition scenarios. The verifier checks these cases independently. The analysis data also cover alternative designs outside this proposal.

```
python -I supporting/tools/verify_hybrid_finalization_vectors.py supporting/hybrid-finalization-test-vectors.json supporting/hybrid-finalization-analysis.json
```

### 12.2 Tests that need Catapult (not done)

1. Test the first accepted link and first protected epoch at a fork on a snapshot height and at a fork between snapshots.
2. Proof creation at version 2 sizes against `messageSynchronizationMaxResponseSize` (10.4).
3. Test per-peer limits and verification load under bursts, including an unknown voter set. Send an invalid message before a valid one for the same voter and step. Verify that the valid vote is relayed and counted once.
4. On a test network: a version 1 vote replayed on another network with the same key.
5. A stall across an epoch end, recovered without a fork and with one (9.6).
6. Signer rules on a voting node: durable vote content, crash points, stale restore, `enableRevoteOnBoot` (9.8). After restart, test a new vote for a confirmed unused step, re-signing only the recorded body, and stopping when the record for a step cannot be verified.
7. Unlink and re-registration of either key of a protected voter, and the pair check when the voter set is built (C37, C39, C40).
8. Test duplicate Ed25519 roots with equal and unequal weights, cross-account reuse of an additional key and rollback across link, unlink and relink operations. Verify historical proofs after a key is removed.

## 13. Open items (implementation stage)

1. Transaction form: `VotingKeyLink` version 2 or a new type.
2. Confirm the mapping from block heights to the first eligible epoch on Catapult (sections 4.4 and 8).
3. Values of the relay limits (10.2) and of `messageSynchronizationMaxResponseSize`.
4. Whether mainnet's threshold is the template value 6700 / 10000. This is assumed, not read.
5. Publication of trusted starting points (9.7), shared with area C as an operational matter.

## 14. Relation to other areas

| Area | Relation |
|---|---|
| Overview | area D (section 1), effective protected weight (section 4), trusted starting point of history (section 6) |
| A | id 2 permitted for finalization voting (A §2); voting role and uniqueness (A §§3–4); algorithm states per epoch (A §6); stall row (A §8); context strings (A §11); account state in the state hash (A §13); operational key rules (A §16) |
| B | the main account's protection (9.5); a multisig main account authorizes links through area B |
| C | the block hash and block signatures are unchanged |

## 15. Conformance material

| File | Content |
|---|---|
| [Test vectors](supporting/hybrid-finalization-test-vectors.json) | conformance cases |
| [Analysis data](supporting/hybrid-finalization-analysis.json) | illustrative calculations including alternative designs |
| [Independent verifier](supporting/tools/verify_hybrid_finalization_vectors.py) | checks the vectors and analysis data |

## References

- Catapult client, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`.
- FIPS 204 (ML-DSA).
- Related proposals cover cryptographic agility, key lifecycle (A), multisig (B) and block authorization (C).
