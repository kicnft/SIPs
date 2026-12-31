| Field              | Description                                                                 |
|--------------------|-----------------------------------------------------------------------------|
| **SIP**            | SIP-XXXX                                                                    |
| **Title**          | Hybrid Block Authorization for Symbol                                       |
| **Author**         | TBD                                                                         |
| **Discussions-to** | TBD                                                                         |
| **Status**         | Draft                                                                       |
| **Category**       | Core                                                                        |
| **Created**        | 2026-12-06                                                                  |
| **Maintainer**     | TBD                                                                         |

# SIP-XXXX: Hybrid Block Authorization for Symbol

This draft specifies hybrid block authorization (C). See the [overview](sip-cryptographic-agility.md), the [key lifecycle rules](sip-cryptographic-key-lifecycle.md) (A) and the [multisig proposal](sip-hybrid-pq-multisig.md) (B). The [finalization draft](sip-hybrid-finalization.md) (D) covers voting.

## Abstract

A harvester can register one additional ML-DSA-65 block signing key in a policy on its main account. While that policy is in force, nodes require both the existing Ed25519 signature and the additional signature. They select the policy from the parent state, whether the Ed25519 signature is made with the main key or a linked remote key.

This SIP specifies the block version and authorization extension, the signing message, the registration transaction with proof of possession, and a local de-duplication key over the serialized block. The block hash formula continues to apply. The main account authorizes registration, replacement or removal of the policy. A main account using area B can protect these changes with cosignatures from several families.

## Motivation

The VRF and the hit rule determine when a harvester is eligible to produce a block. A block signature authenticates the producer. Requiring a second signature makes it possible to preserve the signing authority of a properly protected harvester if either signature family alone breaks. That requires the policy to apply to all blocks in the harvester's name, including blocks signed with a linked remote key. Nodes check signatures directly against the active policy. The main account's multisig rules apply when it authorizes changes to that policy.

Each protected block adds one ML-DSA-65 signature verification. For a block without a policy, the format overhead is eight bytes. VRF eligibility remains governed by the existing rules. Delegated custody and finalization are addressed in section 11 and area D, respectively.

## Current Situation

Established by reading catapult (`symbol/symbol`, `client/catapult`, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`). Configuration values are template values. Nothing was run on a node.

- **Header.** `GetBlockHeaderSize` is 376 bytes for normal blocks and 424 for importance and nemesis blocks. `Version` is at offset 108 (`Block::Current_Version = 1`); the 52-byte importance footer is signed, the 4-byte padding of normal blocks is not.
- **Signature.** `SignBlockHeader` signs `GetBlockHeaderDataBuffer`, bytes [108, 372) of a normal block or [108, 424) of an importance block, with Ed25519. Block signatures do not include `generationHashSeed`. The signer key is not in the signed bytes.
- **Hash.** `CalculateHash(Block)` is `SHA3-256(Signature ‖ SignerPublicKey ‖ headerData)`. Transactions enter through `TransactionsHash`, whose leaves are transaction hashes with the cosigners' public keys, not their signatures. The hash is the next block's `PreviousBlockHash`, and finalization votes refer to it.
- **De-duplication.** For pushed blocks, the dispatcher records `EntityHash` in a recency cache (`HashCheckConsumer`, 100 minutes) before any signature is verified. A copy with corrupted bytes that the hash does not cover could therefore occupy the cache before the valid block (read, not tested).
- **Validation timing.** `BlockchainProcessor` first runs `CheckGenerationHash` on the state **before** the block: it finds the signer's account, resolves a remote account to its main account for the VRF key and importance, verifies the VRF proof and the hit. Block-level validators in the next step (`EligibleHarvesterValidator`, `HarvestFeeObserver`) see the state **after** the block's own transactions.
- **Accounts.** `AccountKeyLink` makes an account `Main` and its remote key `Remote`. A remote key unlinked from one main account can be linked to another. Links take effect when they execute. All four link transactions can be embedded in aggregates.
- **Multisig harvesting.** A main account converted to multisig keeps its importance and eligibility, can relink its remote, VRF, voting and node keys through aggregates, and receives rewards as before (code reading; relinking voting keys of a multisig account through an aggregate is also the procedure of the official `symbol_multisig_relink.py`). **Its own old key keeps the power to produce blocks**: nothing in block processing consults multisig. Existing multisig therefore protects who may change harvesting keys, but not who may sign blocks.
- **Delegation.** A `HarvestRequest` carries the remote signing and VRF keys (2 × 32 bytes), encrypted with ephemeral edwards25519 key agreement. It has no room for an additional key.
- **Limits.** `maxBlocksPerSyncAttempt` 42, `maxChainBytesPerSyncAttempt` 100 MB, `maxRollbackBlocks` 40; failing nodes are banned.

## Proposed Changes

### 1. Overview

```mermaid
flowchart LR
  subgraph Offline management
    C1[cosigners: Ed25519, ML-DSA, SLH-DSA ...] -->|hybrid MLMS approval| M[main account]
    M -->|BlockKeyLink + proof of possession| P[(block authorization policy<br/>keyed by main address)]
    M -->|AccountKeyLink / VrfKeyLink| R[remote key, VRF key]
  end
  subgraph Online harvesting node
    N[remote key, VRF key, block key] -->|Ed25519 + ML-DSA| B[block H]
    B -->|checked against state before H| P
  end
```

- **Keyed by main address:** the policy is consensus state keyed by the main account's address. Any block whose signer resolves to that main account is checked against it.
- **Protection follows the main account:** the policy is changed only by a transaction of the main account. A main account protected only by Ed25519 can register a policy, but after a break the adversary can replace it. Such a harvester is not effectively protected (section 12).
- **Keys on the node:** in the recommended configuration, the node holds the remote key, the VRF key and the block key, and none of them has authority over assets or over the policy (section 11).

### 2. Why a policy on the main account

An additional key could be held as a supplemental key of the main account, on the remote account, or in a separate policy of the main account. The policy (proposed) keeps `AccountState` unchanged (supplemental keys are fixed at 32 bytes), keeps protection when the remote key is replaced (a key on the remote account would be lost by an ordinary relink), and covers blocks signed by the main key as well. Its format carries `algId` and a count, so later algorithms need no new account layout.

**Proof of possession and authorization are separate.** The proof of possession (section 5) shows that whoever made it held the private key; it prevents registering someone else's public key. It contains no nonce, so the main account can submit the same proof again later; since only the main account can submit it, this is acceptable. Authorization is the main account's signature, and through it the multisig.

### 3. Algorithms

Algorithm ids, families and states are area A's (sections 2 and 6 there). The role is **block authorization**. Ids 1 to 5 are permitted in this role by area A. **The initial proposal is to enable only id 2 (ML-DSA-65).** The network selects the enabled algorithms by fork in the lifecycle configuration. Every node must implement all enabled algorithms.

```
[fork_heights]
hybridBlockAuthorization = <height F>

[chain]
maxBlockAuthorizationKeys = 1

[key_lifecycle]                      # area A's configuration, the only source of algorithm states
2/block-authorization = active@F
```

- **deprecated:** no new link, including a link of a key that was linked before; existing policies keep signing; unlink stays permitted.
- **retired:** a policy whose key's algorithm is retired cannot be satisfied: its blocks are invalid, not unprotected. The main account can authorize a replacement or unlink the policy (section 12).
- **reactivated:** after an implementation failure only, by fork height. A suspended or unlinked key is not reactivated.
- **Signatures:** pure ML-DSA (FIPS 204), without pre-hash, with a context string. Hedged and deterministic signing are both valid.
- **Ed25519 (id 0)** is never an additional key: it is the existing block signature.

### 4. Policy state

- **Cache:** `BlockAuthorizationPolicyCache`, keyed by the main account's address. Each entry holds a list of `(algId, publicKey)` with at most `maxBlockAuthorizationKeys` entries (1 in this SIP set), plus undo data. It is separate from area B's registration cache and from area A's role record.
- **No uniqueness rule:** the same block key may appear in several policies (one operator, several accounts). The signed message binds the signer key, and so the account the block is attributed to (section 7).
- **State hash** (area A, section 13): the cache is a Patricia tree sub-cache with `CacheId` 12, a new id after catapult's existing 0 to 10 (provisional). Its root enters the state hash from `F`, in ascending `CacheId` order with every cache active at that height. Below `F` it contributes nothing; from `F` an empty cache contributes the zero root; rollback across `F` removes it again. `setSubCacheMerkleRoots` follows the same rule. Tests before activation: order, persistence, the empty cache at `F`, recomputing state hashes below `F` from genesis, and rollback across `F`.

### 5. Registration transaction

`BlockKeyLinkTransaction` (name and type value to be assigned) is a transaction of the main account, top-level or embedded. Body (little-endian):

| Size | Field |
|---:|---|
| 1 | `algId` |
| 1 | `linkAction`: 1 link, 0 unlink |
| 2 | `publicKeySize` |
| 4 | `proofSize` (0 for unlink) |
| var | `publicKey` |
| var | `proof` |

**Validation:**

1. The fork height `F` has been reached.
2. The signer's account type is `Main` or `Unlinked`.
3. **Sizes.** Link: `publicKeySize` and `proofSize` equal the public key and signature sizes of `algId`. Unlink: `publicKeySize` equals the public key size, `proofSize = 0`.
4. **Algorithm state.** Link: `algId` is `active` for block authorization. Unlink: any state, so that a key of a deprecated or retired algorithm can still be removed.
5. **Link:** the policy has fewer than `maxBlockAuthorizationKeys` entries, and the proof verifies:

   ```
   Verify(publicKey, generationHashSeed ‖ mainAddress ‖ algId ‖ publicKey, proof, ctx = "symbol-block-key-pop/v1")
   ```

   `mainAddress` is the 24-byte address of the transaction's signer.
6. **Unlink:** `(algId, publicKey)` equals an entry of the policy. No proof is needed.
7. **Key role (area A, section 4):** on link, the fingerprint `SHA3-256("symbol-key-fingerprint/v1" ‖ algId ‖ publicKey)` is reported to the key role record in role **block authorization**. The link is rejected if the record holds an incompatible role of the key, now or in the past. On unlink the holder count decreases and the role stays recorded, so an unlinked block key can never become a cosignatory or voting key. Undo each operation in reverse order, recording which operation created the role (area A, section 4).
8. Replacing a key is an unlink followed by a link, in one block or one aggregate, executed in order.

The observer adds or removes the entry when the transaction executes, and does the reverse in rollback.

**Separation of keys.** A block key is generated for block authorization only. Context strings stop a signature from serving another role; they do not limit what a leaked private key can do, and a block key sits on an online node. Rule 7 enforces separation in both directions and over time for keys that reached the chain. Area A must be active at `F` or earlier, so that every block key ever linked is in the record. Keys that never reached the chain, and keys whose link was rolled back, are operational matters (area A, section 16).

**Management layer.** When the main account is multisig, the transaction is embedded in an aggregate and needs the cosignatures the multisig rules require, which under area B can include keys of other families. Consensus does not record how the main account is protected (section 12).

### 6. Hybrid block signature

**Rule:** Ed25519 and the registered key, both required (2-of-2). Per block, the verifier needs exactly the keys of the policy: no threshold, no choice, no multisig tree.

Not part of this SIP set:
- **Several keys per policy, or thresholds such as 2-of-3.** The format carries a count, so a later SIP can raise `maxBlockAuthorizationKeys`. Thresholds would let the adversary choose which keys to satisfy, and a lost block key loses no assets: the management layer replaces it.
- **Other parameter sets or families** (ML-DSA-44/87, SLH-DSA): permitted by area A, outside the initial proposal. SLH-DSA would add 7.9 KB (128s) or 17.1 KB (128f) per block, and its native signing time has not been measured.
- **Retiring Ed25519 from block authorization:** it would need a later block version that identifies the signer differently. Retiring the elliptic-curve VRF is outside this SIP set, and either may happen first.

### 7. Binary format and hashes

**Versioning.** From height `F`, every block (normal and importance) has `Version = 2`; below `F` only version 1 is valid. The nemesis block stays version 1. The version is a function of the height, known before parsing.

**Placement.** The authorization extension follows the header and precedes the transactions:

| Offset (from the end of the header: 376 or 424) | Size | Field |
|---:|---:|---|
| +0 | 4 | `extensionSize` (multiple of 8, including these 8 bytes) |
| +4 | 1 | `count` |
| +5 | 3 | reserved, zero |
| +8 | per entry | entries, `count` times |

Each entry:

| Offset | Size | Field |
|---:|---:|---|
| +0 | 1 | `algId` |
| +1 | 3 | reserved, zero |
| +4 | 4 | `signatureSize`, equal to the size fixed for `algId` |
| +8 | `signatureSize` | signature |
| … | 0 to 7 | zero padding to a multiple of 8 |

With ML-DSA-65 the extension is 3,328 bytes; without a policy it is 8 bytes (`count = 0`). Transactions start at `headerSize + extensionSize`. The extension carries no public key: the key, the `algId` and the order come from the policy.

**Parsing procedure for version 2.** Every read is bounds-checked first.

1. `Size` equals the length of the received entity and is at least `headerSize + 8`.
2. `extensionSize` is a multiple of 8, at least 8, at most `Size − headerSize`. `count ≤ maxBlockAuthorizationKeys`. Reserved bytes are zero.
3. For each entry: 8 bytes remain within the extension; `algId` is a known id other than 0; `signatureSize` equals its fixed size; signature and padding fit; reserved bytes and padding are zero.
4. The entries end exactly at `headerSize + extensionSize`.
5. Then the transactions are parsed as today.

No step depends on state. Whether `count` and the `algId`s match the policy is checked in step 1b (section 9).

**Signed bytes.**

```
headerData = bytes [108, 372) of a normal block, or [108, 424) of an importance block   (unchanged)
Signature  = Ed25519.Sign(signingKey, headerData)                                         (unchanged)
message    = generationHashSeed ‖ Signature ‖ SignerPublicKey ‖ headerData
auth_i     = Sign(blockKey_i, message, ctx = "symbol-block-auth/v1")
```

**Block hash** (unchanged for every version):

```
hash = SHA3-256(Signature ‖ SignerPublicKey ‖ headerData)
```

The extension is not hashed. `PreviousBlockHash`, finalization votes and storage keep using this hash.

**Recency key** (local, not consensus). A node that de-duplicates pushed blocks before validating them must key its recency cache on `SHA3-256(serialized block)`, for all versions, after the stateless checks, or on another value that changes whenever any byte changes. Otherwise a copy of a valid block with a corrupted extension, or with a corrupted cosignature inside an aggregate, could make the node drop the valid block. A second stage keyed on the block hash after acceptance is an implementation choice.

**Why the hash excludes the extension.** If the hash covered the extension, an ML-DSA break alone would let anyone re-sign an existing block: same content, new hash, equally valid. Nodes could then disagree on which block they hold, and finalization votes could split. With the extension excluded:
- changing the hash needs a new Ed25519 signature or new header data;
- a new Ed25519 signature needs a new additional signature, because the message contains the Ed25519 signature and the signer key;
- for a block subject to a policy, a third party without the signing keys would need to break both signature families to give the same content a new valid block identifier. The holder of both keys can sign again. Without a policy, an Ed25519 break alone suffices.

The cost is that two nodes may store different, equally valid extension bytes for one hash if someone re-signed the block. Consensus does not depend on those bytes once the block is accepted.

**Requirements.** “Tested” refers to the public single-block vectors and verifier in section 14. The unpublished reference model covers state transitions. Catapult node tests remain pending.

1. **No circularity:** Ed25519 signature, then additional signatures, then the hash.
2. **Stripping is invalid:** version 2 requires the extension, and `count` must equal the size of the signer's policy before the block. Tested.
3. **No reuse across blocks:** `headerData` contains the height, the parent hash and the transactions root. Tested.
4. **Networks and purposes:** `generationHashSeed` separates networks (the Ed25519 block signature does not); the context strings separate purposes. Tested.
5. **Randomized signing:** two hedged signatures over one header give two valid encodings with one hash. A third party without a break cannot make a second encoding: ML-DSA is designed to be strongly unforgeable, and sizes, reserved bytes, padding and `count` are fixed. A third party who breaks Ed25519 can make other Ed25519 signatures, but each changes `message`, so the additional signature fails. Tested for two encodings with the same hash. The first signature uses deterministic signing and the second uses a fixed test value for the randomness input.
6. **Hash commitments:** the header refers to the parent and the transactions through 32-byte SHA3-256 values, so the chain is only as strong as SHA3-256 collision resistance (about 2^128 classically). ML-DSA-65 and -87 do not raise this bound.
7. **Unambiguous parsing:** the verifier parses the supplied blocks independently of the reference model.
8. **The signer key and the Ed25519 signature are in the message.** Without the signer key, an adversary who breaks Ed25519 could re-sign a remote-signed block with the main key and keep the additional signature. Including the Ed25519 signature ties the pair together. Confirmed in the unpublished reference model.

Both signatures cover the header only, as today: transactions are covered through `TransactionsHash`, and cosignature signatures are not. This does not affect who may produce blocks; cosignatures are validated separately (area B).

### 8. No downgrade

The policy is read from consensus state, never from the block.

| Path | Result | Evidence |
|---|---|---|
| Version 1 at or after `F` | invalid by height | tested |
| Version 2 before `F` | invalid by height | unpublished reference model |
| Sign with the main key instead of the remote key | the same policy applies | tested with the same supplied policy |
| Replace the remote key (`AccountKeyLink`) | the policy stays with the main account | unpublished reference model |
| Move the signer to another main account within the block | invalid (section 9, rule 2) | unpublished reference model |
| Remove the policy (unlink) | needs the main account's authority, effective only after the block that executes it | unpublished reference model |
| Strip the extension or set `count = 0` | invalid under a policy requiring one signature | tested for a missing authorization |
| Use another `algId` or an unregistered key | invalid | tested |
| Use a revoked key | invalid | unpublished reference model |
| Register a key inside the block it signs | invalid because the block is checked against the state before it | unpublished reference model |

Whether the policy itself can be removed or replaced depends on the main account's authorization: the management layer (section 12).

### 9. State used for validation, activation and rollback

**Rule 1: the state before the block.** Block `H` is validated against the policy in the state after block `H − 1`, the state `CheckGenerationHash` uses. The check is a new step 1b in `BlockchainProcessor`, after `CheckGenerationHash`: resolve the signer to the main account, read the policy, compare `count` and the `algId`s, then verify. It must not be a block-notification validator, because those run after the block's own transactions.

**Rule 2: the same main account after the transactions.** From `F`, a block is valid only if its signer resolves to the same main account after the block's transactions as before them, checked by a block-level validator in step 2. Without it, a block signed by remote key `R` could unlink `R` from `M` and link it to `M'` in its own transactions: authorized by `M`'s policy, winning with `M`'s importance and VRF key, credited to `M'`. A block signed by the main key may still change its remote key.

| Case | Result |
|---|---|
| Registration in block `H` | blocks of that harvester from `H + 1` need the key; block `H` is checked against its producer's policy before `H` |
| Replacement (unlink A, link B) in block `H` | block `H` with A, blocks from `H + 1` with B. Confirmed in the unpublished reference model |
| Removal in block `H` | block `H` still needs the signature |
| A block that registers a key and is signed with it | invalid. Confirmed in the unpublished reference model |
| A remote-signed block that unlinks or moves its own remote key | invalid by rule 2. Confirmed in the unpublished reference model |
| Rollback | `NotifyMode::Rollback` restores the previous policy. Confirmed in the unpublished reference model |
| Different keys on different forks | each fork is validated against its own state. Confirmed in the unpublished reference model |
| Hard fork at `F` | the registration is valid only at height ≥ `F`, so the first block that can require an additional signature is `F + 1` |
| Importance | a policy neither grants nor removes eligibility |

### 10. What this protects if the VRF breaks

Assume discrete logarithms on Curve25519 break while ML-DSA holds. The adversary can compute every Ed25519 and VRF private key, but cannot make ML-DSA signatures for keys it did not generate.

| Property | Today | With this SIP (ECVRF unchanged) |
|---|---|---|
| Using another harvester's eligibility | possible for every harvester | **not possible for effectively protected harvesters** |
| Predicting eligibility | anyone's outputs computable | unchanged |
| Fairness relative to importance | lost | not restored: the adversary uses only accounts it controls or unprotected ones, but with prediction it can time, withhold or choose its blocks |
| Finalization | forgeable | unchanged; needs area D |

A legitimate harvester with its own importance can still exploit knowledge of outputs while a consequential choice is open. Learning correct outputs earlier does not multiply a fixed key's chances on a fixed parent; a different accepted output for the same key and input would need a separate failure of the VRF's soundness.

### 11. Key placement and delegated harvesting

| Configuration | Keys on the node | What a compromised node exposes |
|---|---|---|
| Remote harvesting, main account under hybrid multisig (**recommended**) | remote, VRF and block keys | block production for the account until the management layer replaces the keys; no assets, no policy changes |
| Local harvesting with the main key, main account under multisig | main, VRF and block keys | the same: the main key cannot authorize transactions, but keeping it offline is simpler to reason about |
| Local harvesting with the main key, main account not multisig | main, VRF and block keys | **assets and the policy** |
| Block key shared with a cosignatory key | — | rejected by the key role record (section 5, rule 7) |

**Delivery.** Delivering an additional private key over the existing edwards25519 key agreement would expose it on chain when that agreement breaks; the existing request cannot carry it anyway. Node software must not accept additional keys through the existing request format.

| Option | Assessment |
|---|---|
| Generate the block key on the harvesting node; the owner receives the public key and a fresh proof over an authenticated channel, and registers it through the management layer | preferred: the private key never travels |
| Deliver with a post-quantum or hybrid KEM | not specified by this SIP |
| External signer or HSM | operational option; signing must fit the block time (about 0.6 ms natively for ML-DSA-65) |

**Scope.** Local and remote harvesting can use this SIP without any key delivery, when the owner operates the node. A delegated harvester counts as protected only if its block key reaches the node by a method not broken by the same failure, such as generation on the node. The consensus rules are the same in every mode; only the counting differs (section 12).

**Operating requirements** (consensus cannot check them):
1. **Generation and offer.** Generate the block key on the selected harvester or its signer. The owner authenticates the offer and verifies a fresh proof with a nonce it chose (area A, section 16), separately from the on-chain proof. Before collecting approvals, the operator durably reserves the key for the exact registration intent and its deadline, and keeps it until the registration is finalized, or until the finalized chain shows that the registration can no longer take effect and that no authorization of the key remains. Passing the deadline alone is not a reason to erase it. Expiry of the offer ends new reservations, not existing ones. If a reserved key is lost or quarantined, the node reports it unavailable and the wallet stops collecting approvals; an aggregate that can already be approved or submitted is not cancelled by this, so a registration of an unavailable key may still execute and must then be replaced or unlinked through the management layer.
2. **Owner approval.** Wallets decode the exact link and unlink before collecting approvals and show the operator, account, network, role and old and new fingerprints, and match them against the reservation.
3. **Activation and movement.** Operate only when the parent state's policy and links match a key that is locally available. Keep a healthy old key in protected, inactive custody while a normal replacement can still roll back; erase it after finalization removes its authorization. On rollback, reactivate only by an explicit decision under the current authorization.
4. **Exposure.** Quarantine a known or suspected exposed key at once, persistently across restart and rollback. Pause harvesting if no healthy key satisfies the policy. Never fall back to a weaker policy automatically.

Generating the key on the node ties a policy to a node: moving to another node means registering a new key.

### 12. Protection and measurement

**Protection is voluntary in this SIP set.** A policy is enforced from the block after it executes; registered and enforced policies are the same stage. No rule requires a policy of every harvester, and none excludes unprotected harvesters from block production.

**Three kinds of harvesters.**

| Harvester | Management (main account) | Blocks | After an Ed25519 break |
|---|---|---|---|
| A | hybrid multisig that resists the break (area A, section 7) | Ed25519 + ML-DSA | protected |
| B | Ed25519 only | Ed25519 + ML-DSA | **not protected**: the adversary replaces the policy, then produces blocks |
| C | Ed25519 only | Ed25519 only | not protected |

**Effective protected importance** is the share of importance for which all of the following hold at once against the assumed failure:

- on chain, verifiable from state: **(a)** the main account has a policy of an algorithm that is not retired; **(b)** the authority over the policy, `AccountKeyLink` and `VrfKeyLink` does not rest on the failed family alone, evaluated with area A's dynamic resilience;
- operational estimates: **(c)** the block key did not travel through a classical key agreement; **(d)** it is stored safely, separately from management keys, and actually available to the harvester.

(a ∧ b) is an upper bound; (c) and (d) can only lower it. Consensus does not compute (b) in this SIP set; wallets and indexers do. Node count is not a measure. Report protected importance per algorithm and family, separately from area D's voting weight.

**Network-wide safety.** While kinds B and C hold importance, an adversary who breaks Ed25519 can sign their blocks. Together with VRF prediction, this is the main residual risk, and this SIP does not remove it. A rule that requires protection of every harvester would be a separate SIP. It would need, at least: protection of the management layer, not only a policy (a rule that only invalidates blocks without a policy excludes C and leaves B); a protected set fixed before the break; an evaluation that stays true between checks (area A, section 9); the distribution of protected importance across algorithms, so that the failure of one algorithm cannot stop block production; and an analysis of block times and difficulty when unprotected importance is excluded.

**Recovery after an algorithm failure.**

| Failure | Recovery |
|---|---|
| One harvester loses its block key | others produce blocks that carry its replacement |
| ML-DSA becomes unusable or is retired for block authorization | The main account can replace the key with one using an active algorithm or unlink the policy to resume production with the base signature alone. |
| ML-DSA is broken | blocks stay protected while Ed25519 holds; harvesters replace their key through the management layer, once another family is active for block authorization |

The initial proposal has no other active additional algorithm. To preserve protection, activate a replacement and migrate before retirement. Both replacement and unlinking require inclusion in a block. If no eligible harvester can produce a block, the chain stops and neither action can take effect through ordinary transactions.

A policy naming a retired algorithm still requires its additional signature, so a block under that policy is invalid. A suspended policy (area A, section 5), if adopted, retains its requirement until management registers a new key or unlinks.

### 13. Load and cost

**Measured, native** (single thread, Intel x86-64, pyca/cryptography 50.0.2 on OpenSSL 4.0.3; not catapult figures):

| | Sign | Verify |
|---|---:|---:|
| Ed25519 | 25 µs | 66 µs |
| ML-DSA-65 | 597 µs | 111 µs |

**Estimated from sizes** (every block protected, 2,880 blocks a day; upper bounds):

| | Extension per block | Per year |
|---|---:|---:|
| no policy | 8 B | 8.4 MB |
| ML-DSA-65 | 3,328 B | 3.5 GB |

- **Policy cache:** about 2 KB per policy with ML-DSA-65. Any main or unlinked account can register, so the cache is bounded by fees, not by eligibility (Open Issue 8).
- **Propagation:** a pull of 42 blocks grows by about 140 KB against a 100 MB limit. Signing adds about 0.6 ms before a block can be sent.
- **Initial synchronization:** about 111 µs of CPU and 3.3 KB per protected block. The verifying key depends on the parent state, so blocks cannot simply be verified in parallel; keys of a batch could be resolved first.
- **Recency key:** one SHA3-256 over the whole block, about 6.5 µs for 4 KB (Python hashlib).

**Order of checks:**
1. stateless: the parsing procedure and the version for the height;
2. recency key;
3. Ed25519 batch verification;
4. step 1: signer lookup and VRF proof;
5. step 1b: policy lookup, `count` and `algId` against the policy, then the additional signature;
6. step 2, including rule 2.

Before a break, a block reaches the ML-DSA check only with a valid Ed25519 signature and VRF proof of an eligible account. A corrupted copy of someone else's valid block costs one ML-DSA verification per distinct copy; that is the price of not letting a copy displace the valid block, and the sending node is subject to the existing banning. After a break, an adversary can make nodes verify ML-DSA for any account, at a cost comparable to the checks before it. A block is valid only if all checks pass. Checks before step 2 leave state unchanged, so their order affects cost and the reported failure but leaves the validity result unchanged. Step 2 executes transactions and checks the resulting state.

### 14. Conformance material

- [Test vectors](supporting/hybrid-block-test-vectors.json) (provisional): keys from fixed seeds; eight blocks (version 1, version 2 without a policy, remote- and main-signed ML-DSA-65, an importance block, ML-DSA-44, ML-DSA-87, and a second valid encoding with the same hash); header data, signatures, extension, hash, recency key and full bytes; a proof of possession, registration and unlink bodies and negative cases. ML-DSA-44 and -87 blocks check the format; those ids are outside the initial proposal.
- [Independent verifier](supporting/tools/verify_hybrid_block_vectors.py) using pyca/cryptography for Ed25519 and ML-DSA. It checks the unlink body and rejects excess entries, invalid extension lengths and entries that overrun the extension.

**The text is normative;** if the vectors disagree, they are corrected. Before catapult work, the vectors must be fixed against a catbuffer schema and checked with the C++ implementation catapult will use.

## Rationale

- **Per block 2-of-2, not the multisig tree.** A block must be checked by every node at every height, cheaply and with no choices. The multisig tree belongs to the management layer.
- **The main account.** Eligibility, importance, VRF key and rewards are all the main account's.
- **The state before the block, and the same main account after it.** The state before the block is the only state a block cannot influence. Rule 2 makes the account that authorized the block the account that is credited.
- **The hash excludes the extension** so that a third party who breaks only one signature family cannot give a block subject to a policy a new valid identifier for the same content.
- **Version by height** keeps parsing stateless and unambiguous.
- **The extension after the header** keeps `GetBlockHeaderDataBuffer`, and so the Ed25519 signature, unchanged.
- **8 bytes for blocks without a policy** keeps one format for all blocks from `F`.
- **ML-DSA-65 only, one key.** This matches the proposal for D and uses one of the initial algorithms proposed for B. ML-DSA-44 would save 888 B per block and may be enough given the 128-bit bound of the hash commitments (Open Issue 2).

## Backwards Compatibility

- **Hard fork at `F`.** Blocks below `F`, their hashes and state hashes are unchanged. Nodes that do not implement this SIP reject blocks from `F`.
- **Block hash:** the same formula for both versions.
- **Transactions:** formats, hashes and signatures are unchanged.
- **Software:** SDKs, REST and storage mappings must parse version 2 blocks and expose the extension.

## Forward Compatibility

- **New algorithms:** activation of a permitted id by area A's lifecycle configuration.
- **Several keys per policy:** `maxBlockAuthorizationKeys > 1`, by a later SIP; the format already carries a count.
- **A network-wide requirement:** a later SIP (section 12).
- **Removing Ed25519 from block authorization:** a later block version.

## Implementation

Proposed changes only; nothing is implemented in catapult.

| File or component (at `bd97376`) | Change |
|---|---|
| `model/Block.h`, `Block.cpp` | `Block::Current_Version = 2`; the extension; `Transactions` and `IsSizeValid` after it; helpers `GetBlockAuthorizationExtension`, `GetBlockPrefixSize` |
| `model/NotificationPublisher.cpp` or `BlockchainProcessor` | allowed version by height |
| `model/EntityHasher.cpp` | **unchanged** |
| `consumers/HashCheckConsumer.cpp` | Move the recency check after stateless parsing and version checks. Use the whole serialized block as the input to the recency key. |
| `model/BlockUtils.cpp` | `SignBlockHeader` unchanged; new `SignBlockAuthorizations`, `VerifyBlockAuthorizations`; `CreateBlock` and `StitchBlock` reserve the extension |
| `consumers/` (stateless stage) | the parsing procedure |
| `consumers/BlockchainProcessor.cpp` | step 1b after `CheckGenerationHash` |
| new block-level validator | rule 2 |
| new `plugins/txes/block_authorization` | `BlockKeyLinkTransaction`, validators, observer with rollback, `BlockAuthorizationPolicyCache` |
| area A's `key_lifecycle` plugin | report links and unlinks to `KeyRoleRecord` |
| `cache/CatapultCache.cpp` | the policy cache's root from `F` |
| `crypto/` | ML-DSA verify and sign, from a vetted implementation that passes the NIST ACVP vectors (shared with areas B and D) |
| `extensions/harvesting` | Configure an additional block key per descriptor (file or external signer). Skip accounts whose policy requires an unavailable key. Reserve space for the extension and sign it after `SignBlockHeader`. For a remote signer, exclude transactions that would unlink or move that signer during block execution (section 9, rule 2). |
| `UnlockedAccountsUpdater.cpp`, `HarvestRequest` | no additional keys through the existing request |
| `config-network.properties` | `forkHeights.hybridBlockAuthorization`, `maxBlockAuthorizationKeys`; algorithm states only from area A |
| storage, MongoDB mapper, REST, catbuffer, SDKs | block version 2, extension, policies, `BlockKeyLinkTransaction` |
| unchanged | `BlockScorer`, `ImportanceView`, `HarvestFeeObserver`, VRF, finalization, `NemesisBlockLoader` |

## Impact

- **Nodes:** about 3.3 KB and 0.11 ms per protected block, 8 bytes per unprotected block, about 2 KB per policy.
- **Harvesters:** an additional key to generate, store and register; about 0.6 ms of signing per produced block. Kind B gains no lasting protection.
- **Delegated harvesters:** not counted as protected until their block keys are generated on the node or delivered by a method not broken by the same failure.
- **Explorers and SDKs:** a new block version; a re-signed block may appear with different extension bytes under the same hash.

## Security Considerations

- **Protected:** effectively protected harvesters (kind A) retain block signing authority if an adversary breaks Ed25519 or Curve25519 discrete logarithms while ML-DSA remains secure. For a block subject to a policy, a third party who breaks only one signature family cannot give the same content a new valid identifier. A holder of both keys can sign again. Without a policy, an Ed25519 break alone suffices to change the identifier.
- **Not protected:** eligibility prediction and VRF manipulation; finalization; delivery of keys to delegated nodes; history before `F`; kinds B and C.
- **What the hash does not preserve.** The block hash does not commit to the additional signatures. After an ML-DSA break, an adversary can offer other valid extension bytes under the same hash. Evidence that a harvester authorized a past block rests on bytes stored at acceptance, or on checkpoints taken while the family held.
- **Node compromise.** A compromised node can produce blocks for the account, as today; in the recommended configuration it cannot move assets or change the policy.
- **Side channels.** Prefer hedged ML-DSA signing on shared hardware.
- **Strong unforgeability.** Section 7, item 5 relies on ML-DSA's strong unforgeability and on canonical encoding of the extension.
- **Recency caches.** De-duplication on the block hash alone can be made to drop valid blocks; the whole-block key prevents it.
- **Key reuse across roles.** Rejected by the key role record for keys that reached the chain; otherwise operational (area A, section 16).

## Open Issues

1. **Tests on a network:** a multisig main account relinking `AccountKeyLink` and `VrfKeyLink` through aggregates; block production by its remote key and by its main key; the in-block unlink and relink cases of section 9.
2. **Parameter set:** ML-DSA-44 versus ML-DSA-65.
3. **Measurement:** whether the on-chain part of effective protected importance is computed by consensus and recorded, or only by tools.
4. **Node-generated keys:** a non-consensus API for a node to offer a block public key and fresh proof to the owner.
5. **State hash across `F`:** implement and test section 4, including restore from storage.
6. **Recency caches:** measure the whole-block key and the cost of distinct corrupted copies; decide on a second stage; check which outcomes may stay in the recency cache (state-dependent refusals must not).
7. **Block size limits:** the extension and transaction selection in the harvester.
8. **Registration bound:** how to bound the policy cache lastingly; whether to use suspension (area A, section 5).
9. **REST and SDK representation** of version 2 blocks and differing extension bytes under one hash.
10. **Catbuffer layout and vectors** against the C++ implementation.
11. **Unlink delay:** whether removing a policy should take effect only after a delay, so that it can be noticed.

## References

- SIP-XXXX, Cryptographic Agility and Diversity for Symbol.
- SIP-XXXX, Cryptographic Key Lifecycle and Migration for Symbol.
- SIP-XXXX, Cryptographic Agility through Heterogeneous Multi-Level Multisig.
- `symbol/symbol`, `client/catapult`, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`.
- [`symbol/miscellaneous`, `account/symbol_multisig_relink.py`](https://github.com/symbol/miscellaneous/blob/main/account/symbol_multisig_relink.py), commit `ad86a97234b9dfcc32627361a36f5c3a328f8fc4`.
- NIST FIPS 204 (ML-DSA), 2024. RFC 9381 (VRFs), 2023. RFC 9794 (hybrid terminology), 2025.
- [Symbol SIP-1](https://github.com/symbol/symbol/blob/dev/SIPs/sip-1.md); [NIST ACVP test vectors](https://github.com/usnistgov/ACVP-Server)
