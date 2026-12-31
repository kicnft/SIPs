| Field              | Description                                                                 |
|--------------------|-----------------------------------------------------------------------------|
| **SIP**            | SIP-XXXX                                                                    |
| **Title**          | Cryptographic Agility through Heterogeneous Multi-Level Multisig            |
| **Author**         | TBD                                                                         |
| **Discussions-to** | TBD                                                                         |
| **Status**         | Draft                                                                       |
| **Category**       | Core                                                                        |
| **Created**        | 2026-12-06                                                                  |
| **Maintainer**     | TBD                                                                         |

# SIP-XXXX: Cryptographic Agility through Heterogeneous Multi-Level Multisig

This draft specifies multisig cosignatures (B). See the [overview](sip-cryptographic-agility.md) and the [key lifecycle rules](sip-cryptographic-key-lifecycle.md) (A).

## Abstract

This SIP lets an existing Symbol account accept cosignatures from different signature families. A multisig account can combine Ed25519 with ML-DSA and, where enabled, SLH-DSA. The account retains its address and assets. Its existing approval and removal rules determine which changes the account authorizes.

The protocol adds cosignatory key accounts for non-Ed25519 keys and Aggregate Transaction v4. Version 4 supports variable-length cosignatures with algorithm IDs. Their signing message binds both the aggregate contents and the initiator's signature. This SIP specifies how nodes register those keys and commit the new cosignatures in blocks. Transaction initiation remains an Ed25519 operation. Replay protection, hash locks and existing multisig threshold rules continue to apply.

## Motivation

If an account requires two Ed25519 cosignatures, both depend on the security of the same family. Giving a cosignatory a key from a different family allows the account to require an approval that still holds up if Ed25519 signatures can be forged. Multisig already defines how to change the account's approval policy. This SIP extends which keys it can use.

A 2-of-2 account can require one approval from each of two families. To permit replacement after one key becomes unavailable, an account may use three distinct families with two approvals. The approval threshold and the rules for removing cosignatories must both be evaluated. Area A specifies how to assess whether the account can recover using healthy keys alone.

## Current Situation

- Every signature that consensus verifies is Ed25519. A cryptographically relevant quantum computer, or an unexpected classical advance, could recover the private key of every account whose public key is on chain. Multisig does not help, because all cosignatories are Ed25519 and fail together.
- The aggregate hash is `SHA3-256(signature ‖ signerPublicKey ‖ generationHashSeed ‖ dataBuffer)`, with the full 64-byte initiator signature (`EntityHasher.cpp`). For aggregate version 3, `dataBuffer` is the header from `version` to `transactionsHash` and `payloadSize`; embedded transactions are bound only through `transactionsHash`. Ed25519 cosigners sign this hash. If a stronger algorithm signed it, the authentication of the content would be capped at the collision resistance of SHA3-256 (about 128 bits classically), because the initiator chooses the bytes.
- Each cosignature is a fixed 104-byte `Cosignature` with `Version` 0; the count is the remaining bytes divided by 104. The block's Merkle tree commits to each cosigner through `merkleSupplementaryBuffers` (its public key), hashed without lengths or separators.
- `AccountState` holds a fixed 32-byte public key, with an index from public key to address.

## Proposed Changes

### Overview

```
Account P (multisig; P's own key has no authority)
├── P-Ed25519      (Ed25519 key account)
├── P-ML-DSA-65    (lattice-based key account)       e.g. 2-of-2 with the key above,
└── P-SLH-DSA      (hash-based key account, if enabled) or 2-of-3 with all three
```

Converting an account keeps its address, balances, mosaics, namespaces and metadata. Its old key loses authority over transactions, as with any multisig account today.

### 1. Signature algorithms

Algorithm ids, families, shared components and permitted roles are area A's (section 2 there). The role used here is **aggregate cosignature**; ids 1 to 5 are permitted in it.

| Id | Algorithm | Family | Public key | Signature | Notes |
|----|---|---|---:|---:|---|
| 0 | Ed25519 | elliptic curve | 32 B | 64 B | existing |
| 1 | ML-DSA-44 | module lattice | 1,312 B | 2,420 B | FIPS 204, category 2 |
| 2 | ML-DSA-65 | module lattice | 1,952 B | 3,309 B | FIPS 204, category 3 (recommended) |
| 3 | ML-DSA-87 | module lattice | 2,592 B | 4,627 B | FIPS 204, category 5 |
| 4 | SLH-DSA-SHA2-128f | hash-based | 32 B | 17,088 B | FIPS 205, outside the initial rollout |
| 5 | SLH-DSA-SHA2-128s | hash-based | 32 B | 7,856 B | FIPS 205, proposed at launch |

- **Families:** resilience is judged per family, not per id. A 2-of-2 of ML-DSA-44 and ML-DSA-87 has one family and gives no diversity. Ed25519 and SLH-DSA-SHA2 share the SHA-2 design (area A, section 2).

The proposed initial additions for cosignatures are ML-DSA-65 and SLH-DSA-SHA2-128s. The network selects algorithms by fork. Each node must implement every enabled algorithm. Wallets choose which enabled keys to use.

- **States:** each id has a state per role (active, deprecated, retired), set only by area A's lifecycle configuration. **deprecated:** no new registrations and no new grants of authority (rule 11), but registered keys keep approving. **retired:** the id's signatures no longer count toward any threshold; a threshold that needs them is not relaxed. Removing such a key stays permitted (rule 13).
- Signatures use the pure variants with context string `ctx = "symbol-hybrid/v1"`.

### 2. Key accounts for non-Ed25519 keys

- **Address:** `networkByte ‖ RIPEMD160(SHA3-256(algId ‖ publicKey)) ‖ checksum[3]`, 24 bytes, with the existing checksum and Base32 encoding. `algId` separates the hash inputs of different algorithms; the output is still 160 bits, so this is not a guarantee against collisions.
- **Algorithm binding:** every signature attributed to an address must use the account's registered algorithm and key: Ed25519 top-level and embedded signers, Ed25519 cosignatures and non-Ed25519 cosignatures. Accounts created implicitly with an Ed25519 public key count as registered with algorithm 0.

  **Invariant:** no address has both an Ed25519 public key in `AccountState` and an entry in the key registration cache. From activation it is enforced on every path:

  | Path | Check |
  |---|---|
  | Top-level Ed25519 transactions, all types | the signer's address has no registration entry |
  | Aggregates version 1 to 3 (initiator, embedded signers, cosignatures) | the same; their format and hashes do not change |
  | Aggregate version 4 | both of the above, plus rule 2 for non-Ed25519 cosignatures |
  | Recording an Ed25519 public key in `AccountState` | no registration entry for the address |
  | Creating a registration entry | the address's `AccountState`, if any, holds no public key |
  | Rollback | both caches are restored together |
- **Role:** a key account acts only as a cosignatory. It cannot sign a top-level or embedded transaction, harvest, vote or be a node key. Mosaics sent to it cannot be moved. Its address is a place to register signing authority, not a payment address.

#### Key registration state

- **Storage:** a new cache keyed by address, holding `(algId, publicKey)`. `AccountState` and its public-key index stay unchanged.
- **Creation:** the observer of a version 4 aggregate registers each key carried with `PK_FLAG` when the aggregate executes. A registration is immutable.
  - **Where:** on the aggregate's cosignature notification, **before** the embedded transactions. A cosignature whose verification fails registers nothing.
  - **All or nothing:** if any part of the aggregate fails, the registration and its role-record entry are undone with it. When a block is built, `HarvestingUtFacadeFactory` undoes a failed transaction with `ProcessingNotificationSubscriber::undo`; the registration and role-record observers must undo exactly what a partially executed aggregate did. Both paths need tests.
- **Key role record (area A, section 4):** each new registration adds the key's fingerprint `SHA3-256("symbol-key-fingerprint/v1" ‖ algId ‖ publicKey)` in role **aggregate cosignature**. A registration is rejected if the record holds an incompatible role of the key (block authorization or finalization voting), now or in the past. Carrying a registered key again changes nothing in the record.
- **Registering and granting are separate.** A registration binds an address to a key forever. Granting authority means adding the key account, or an account through which it approves, as a cosignatory. Grants follow the key's algorithm state (rule 11).
- **Order:** an aggregate later in the same block may omit a key that an earlier one registered. Within one aggregate an address appears only once, so "use" in the same aggregate means a carried key.
- **Cache id and state hash:** `CacheId` 11, a new id after catapult's existing 0 to 10 (provisional), entering the state hash from its activation height by area A, section 13.
- **Rollback:** undoing a transaction removes an entry only if that transaction created it, identified by height and index in the block (or by per-transaction undo data). Undoing a transaction that only carried an already registered key changes nothing.
- **Growth:** entries are never removed, because removing one would release the binding of its address. Each entry costs the fee for a cosignature that carries the key (5,299 B for ML-DSA-65).
- **Carrying a registered key again:** valid if the key is identical, and changes nothing; a different key is rejected.
- **Partial transactions:** detached cosignatures are checked against state when they arrive, and the complete aggregate again when it enters a block. Wallets should carry the key until the registering block is finalized.

### 3. Aggregate version 4 and the cosignature layout

Aggregate version 3 is unchanged. Version 4 has the same header and `dataBuffer`, but its cosignatures are self-delimiting:

- `version == 0`: the existing Ed25519 `Cosignature` (104 bytes).
- `version != 0`:

| Field | Size | Description |
|---|---|---|
| `version` | 8 | bits 0–7: `algId` (≠ 0); bit 8: `PK_FLAG`; other bits must be 0 |
| `signerAddress` | 24 | address of the key account |
| `publicKeySize` | 2 | only if `PK_FLAG`; must equal the size fixed for `algId` |
| `publicKey` | variable | only if `PK_FLAG` |
| `signatureSize` | 4 | must equal the size fixed for `algId` |
| `signature` | variable | |

The size of each cosignature depends only on `version`. `DetachedCosignature` for version 4 appends `parentHash` as today. A version 4 aggregate may contain only Ed25519 cosignatures.

### 4. Signing message

Ed25519 cosignatures are unchanged: they sign the aggregate hash. A non-Ed25519 cosignature signs:

```
M   = signature ‖ signerPublicKey ‖ generationHashSeed ‖ dataBuffer ‖ payload
sig = Sign(sk, M, ctx = "symbol-hybrid/v1")
```

- The first four fields are exactly the input of the aggregate hash. `payload` is the exact byte string of the embedded transactions, padding included; its length `payloadSize` is in `dataBuffer`.
- Signing the content, not the 256-bit aggregate hash, keeps the strength of the signature at that of the chosen algorithm. The aggregate hash, Merkle root, addresses and block commitments are unchanged, so ML-DSA-87 does not make the account mechanism as a whole category 5.
- Including the initiator's signature and public key binds the cosignature to one aggregate. An attacker who can forge Ed25519 can make a new initiator signature, but not matching ML-DSA signatures for it.
- Hardware wallets may compute the FIPS 204 message representative μ from a stream of `M`.

### 5. Block commitment

For version 4, `merkleSupplementaryBuffers` returns, for every cosignature, its bytes before the signature:

- Ed25519 cosignature: `version ‖ signerPublicKey` (40 bytes, `version` = 0).
- Other cosignature: `version ‖ signerAddress ‖ [publicKeySize ‖ publicKey]`.

Every buffer starts with `version`, which alone determines its length, so the concatenation splits in only one way. Version 3 is unchanged. The block commits to which keys cosigned with which algorithm, whether each key was carried, and the exact size (and so the fee), but not to signatures, as today.

### 6. Validation rules

| Rule | Applies to |
|---|---|
| 1 Parse of variable-length cosignatures | version 4 aggregates |
| 2 Key resolution (`PK_FLAG`, registered keys) | version 4 aggregates |
| 2 Algorithm binding of addresses (section 2) | every supported transaction version |
| 3 Signature over `M` with `ctx` | version 4 aggregates |
| 4 to 9 (duplicates, eligibility, sufficiency, opt-in, bonded aggregates, replay) | as today for every version; listed for version 4 |
| 10 Algorithm state per role | every transaction version and authorization path |
| 11 Grants of authority | every path that changes a multisig configuration |
| 12 Authority paths | every path that changes a multisig configuration |
| 13 Removal | every path that changes a multisig configuration |

Rules 10 to 13 apply to every version, or a version 3 aggregate could count an Ed25519 cosignature after Ed25519 is retired for cosignatures. In catapult they belong in the multisig validators, not in the version 4 parser.

1. **Parse:** cosignatures are read one by one, by the size implied by `version`, to the end of the transaction. Reject if an `algId` is unknown, or not active for aggregate cosignature where a new registration is carried; if a reserved bit is set; if a size does not match; or if bytes are left over.
2. **Key resolution and binding:** with `PK_FLAG`, the address derived from `(algId, publicKey)` must equal `signerAddress`. If the account is registered, `algId` and any carried key must match the registration. Without `PK_FLAG`, the account must be registered. Section 2 applies to Ed25519 signatures in the same way.
3. **Signature:** `sig` verifies over `M` with `ctx`. A cosignature with a carried key can be verified in catapult's stateless batch; one without needs the registered key from state, so it is verified by a stateful validator or after a key-resolving pre-pass. An implementation states which.
4. **Duplicates:** each address appears at most once among the initiator and all cosignatures.
5. **Eligibility:** unchanged (`MultisigAggregateEligibleCosignatoriesValidator`), with cosignatories identified by address. The initiator must be eligible; a multisig account's own key never is.
6. **Sufficiency:** The initiator’s signature counts toward a multisig threshold only when eligible in the cosignature role (rule 10). The operation type selects the threshold at every level:

   | Operation | Threshold |
   |---|---|
   | anything other than a multisig modification; additions only or threshold changes only | `minApproval` |
   | deletions only | `minRemoval` |
   | additions and deletions | `max(minApproval, minRemoval)` |
7. **Opt-in:** an added key account must approve the modification that adds it, normally with its first cosignature, which carries and registers its key. This approval is an aggregate cosignature (rule 10).
8. **Bonded aggregates:** the partial transaction cache verifies each detached cosignature under rules 1–5 and keeps the aggregate pending until rule 6 is met. A valid but insufficient cosignature, for example one made by an attacker who broke Ed25519, cannot complete it. Hash locks are unchanged.
9. **Replay:** no new mechanism. The hash cache rejects an aggregate already confirmed, and every other reuse of a non-Ed25519 cosignature changes `M`.
10. **Algorithm state per role** (area A, section 6, rule 5). Every approval is checked against its algorithm's state in the role in which it is used:

    | Approval | Role |
    |---|---|
    | an ordinary account approving its own transaction; a relay approving its own embedded transaction; the initiator signing to start the aggregate | account authorization |
    | an approval counted toward a multisig threshold; an added cosignatory consenting to be added | aggregate cosignature |

    Check each use separately. Consent is a cosignature even when it directly satisfies a required address. An initiator who also consents or counts toward a threshold must pass the cosignature check for that use. An Ed25519 signature can still initiate an aggregate after retirement for cosignatures, but cannot then supply consent or threshold credit.

    An approval counts only if its algorithm is active or deprecated in that role. Ed25519 stays active for account authorization in this SIP set. It may be retired for aggregate cosignature only together with rule 12.
11. **Grants of authority.** Adding a cosignatory is rejected if any key through which the added account approves, recursively through sub-accounts, is of an algorithm not active for aggregate cosignature. This covers adding a registered key account to another multisig, adding it back after removal, and adding a sub-account that holds such a key.
12. **Authority paths** (area A, section 6, rule 7). A change to the configuration of an account that is a cosignatory of a multisig is a use of the aggregate-cosignature role: its own key may convert it into a multisig, or add cosignatories to it, only while that key's algorithm is active or deprecated for aggregate cosignature; removing the last cosignatory of such an account, which returns it to its own Ed25519 key, is a grant of authority (rule 11). Accounts that are not cosignatories are unaffected. In catapult this can be checked where a modification's account is not multisig and appears in `multisigAddresses` (code reading; not tested).
13. **Removal.** Removing a cosignatory never needs a signature of the removed key's algorithm; it needs the approvals of the remaining cosignatories. Whether those can be obtained is a property of the configuration (area A, section 6, rule 3).

### 7. Recommended wallet policy

Not enforced by consensus.

- **Removal threshold:** set `minRemoval` so that no single family can remove the others. `minRemoval = 1` lets the Ed25519 key alone remove the other keys.
- **Resilience and recoverability check:** before any multisig modification, evaluate area A's four measures (section 7 there) for each single-family event. **Use the dynamic check, not only the static one.** Example: organization P is a 2-of-2 of members A (1-of-2 of Ed25519 and ML-DSA) and B (2-of-2 of the same, but `minRemoval = 1`). With Ed25519 broken the static check finds P safe, but B can be reduced to its Ed25519 key, and then P's approval threshold is met.
- **Recoverability wording:** report both transitional and healthy-only recoverability; warn when only the transitional one holds (such an account must migrate before the broken algorithm is retired). When healthy-only recoverability cannot be shown, say "recovery with healthy keys only **cannot be guaranteed**", not "not recoverable".
- **Recommended configurations:**
  - minimum against a single break: 2-of-2 over two families. It cannot recover if either algorithm becomes unusable, and after a break it recovers only transitionally.
  - long-lived authority: 2-of-3 across three families, `minRemoval` 2 or 3. Evaluate shared dependencies, including SHA-2 for Ed25519 and SLH-DSA-SHA2.
  - with only two families, no threshold configuration has both properties.
- **Initiation:** only Ed25519 keys initiate. Either an Ed25519 key in the account's own tree initiates (its signature counts if allowed for cosignatures), or a separate Ed25519 account R initiates and adds one embedded transaction that R signs itself, which makes R eligible. With the second way, the approval tree can contain no Ed25519 key; R holds only what it needs for fees. If R's key is broken, the attacker can spend R's balance but cannot complete aggregates that need the account's non-Ed25519 approvals. A relay can initiate when the owner loses an Ed25519 key. Network-wide loss of Ed25519 initiation prevents on-chain replacement.
- **Distinct keys:** use a different Ed25519 key for the cosignatory than for the account being converted. Never use a cosignatory key as an additional block key, a remote key or a voting key. An Ed25519 main account key may serve for both cosignatures and base block signatures (area A, section 3).
- **Recipients:** never offer the address of a key account as a payment recipient.
- **Namespace aliases:** resolve aliases before signing and use explicit addresses and mosaic ids, especially in transfers and multisig modifications. An alias owned by an Ed25519 key can be relinked by an attacker who breaks Ed25519.
- **Approving key changes:** when an aggregate links, unlinks or replaces a consensus key (remote, VRF, voting or block key), decode it before collecting approvals and show the operator, account, network, role and old and new fingerprints. Match an operator's key reservation to the exact aggregate, including order, fee and deadline; a changed deadline needs a renewed key reservation for that deadline and fresh approvals (area C, section 11).
- **Mnemonics and key derivation** (informative; intended for a Library SIP): recommend 24-word BIP-39 mnemonics with ML-DSA-65 or -87. Ed25519: SLIP-10 with `ed25519 seed`, path `m/44'/4343'/i'/0'/0'`. ML-DSA-*L*: the same hardened derivation with HMAC key `"ML-DSA-L seed"`; ξ is `IL` of the final node and `ML-DSA.KeyGen_internal(ξ)` gives the key pair. Keys from one mnemonic spread the mathematical risk, not the key-management risk. This draft specifies neither mnemonic derivation nor derivation vectors for SLH-DSA. Use an independently generated key and back it up separately.

## Rationale

**Algorithms as cosignatories.** Generic hybrid signatures define a new combined algorithm. Here each algorithm is a cosignatory and the existing thresholds express the policy: a multisig account's own key loses authority (migration without a new address); added cosignatories must opt in (proof of possession without a new mechanism); a separate removal threshold stops one algorithm from removing the others; nesting composes diversity from individuals to organizations.

**Why non-Ed25519 cosignatures sign the content and the initiator's signature.**

| Attempt | Result |
|---|---|
| Re-send the same bytes, or after the deadline | rejected by the hash cache or the deadline |
| Re-sign the initiator signature, or change the initiator | new aggregate hash; `M` changes and every non-Ed25519 cosignature fails |
| Move a cosignature to different content | `M` changes |
| Copy a pending bonded aggregate under a new initiator signature, to forfeit the original's hash lock | the copy cannot carry the collected cosignatures |
| Use a cosignature on another network or for another purpose | `generationHashSeed` and `ctx` prevent it |

**Key replacement.** A 2-of-2 policy requiring both signatures for approval and removal can resist a break of either family. Losing either key prevents replacement. A planned replacement that still needs the retiring signature must take place during deprecation, before retirement. In a 2-of-3 policy, two healthy keys can authorize replacement. Completion also requires Ed25519 initiation and inclusion in a block (area A, section 8).

**Why aggregate version 4.** Version 3 counts cosignatures by fixed size and treats a non-zero `Version` as invalid padding. A new version keeps version 3 parsing and hashing unchanged.

**Why the address includes the algorithm id.** It separates hash inputs and keeps 24-byte addresses. What protects an account is the binding of section 2.

**Reference checks.** A browser model exercised relay initiation, bonded swaps, the organization example and the replay cases above. The model illustrates how a low removal threshold can undermine the approval policy. The complete version 4 transaction vectors remain pending.

## Implementation

1. **catbuffer:** `AggregateCompleteTransactionV4`, `AggregateBondedTransactionV4`; variable cosignatures and their detached form; the registration entry `(address, algId, publicKey)`.
2. **catapult:**
   - aggregate model: cosignature iteration instead of `remaining / sizeof(Cosignature)`; `IsSizeValid` for version 4;
   - notifications: cosigner addresses and algorithms instead of only public keys; a new signature notification for non-Ed25519 signatures over `M`;
   - eligibility and sufficiency validators keyed by address;
   - algorithm binding in the signature paths and at account creation and registration;
   - `merkleSupplementaryBuffers` for version 4;
   - the registration cache with observer, rollback and state hash;
   - key role record: report each registration, reject incompatible roles, undo with the creating transaction, also on the partial-execution path;
   - rules 10 to 12 in `MultisigAggregateSufficientCosignatoriesValidator` and in a validator on `MultisigNewCosignatoryNotification` and `MultisigCosignatoriesNotification`;
   - partial transaction cache: detached non-Ed25519 cosignatures;
   - crypto: vetted ML-DSA and SLH-DSA implementations that pass the NIST ACVP vectors;
   - configuration: area A's lifecycle states; size limits.
3. **Benchmarks:** verification time per algorithm against batched Ed25519; bandwidth and storage per block; the partial cache under spam; the size of the registration cache (ML-DSA-65 keys alone: 19.5 MB per 10,000).
4. **REST, SDKs and wallets:** new cosignatures and account keys; builders for `M` and version 4; the resilience check, a conversion wizard and recipient warnings.
5. **Activation:** a hard fork at a fixed height. Version 4 aggregates are invalid before it. The binding checks apply to every transaction from it. Area A must be active at that height or earlier.
6. **To settle with the catbuffer layout:** byte order of `version`, `publicKeySize`, `signatureSize`; unaligned cosignatures (parse with bounds checks); parser tests for truncation, wrong sizes, overflow and reads past the end; propagation of variable-length detached cosignatures; the new cache in the state hash; rollback across the activation height; fees when `PK_FLAG` changes the size; agreement between implementations on invalid keys and signatures.

### Test vectors

BIP-39 English mnemonic `abandon` × 11 followed by `about`, empty passphrase, account index 0, mainnet (`0x68`). This 12-word mnemonic is a vector only.

```
BIP-39 seed            5EB00BBDDCF069084889A8AB9155568165F5C453CCB85E70811AAED6F6DA5FC1
                       9A5AC40B389CD370D086206DEC8AA6C43DAEA6690F20AD3D8D48B2D2CE9E38E4
Ed25519 i=0 address    NADUDN7TCKMKTAGQRS52SFAKL3OQNJOHB64XCVY   (account being converted)
Ed25519 i=1 address    NBKBNWVQCO44FAAMS7LI2OWSRPGMULPW4HFE3BI   (Ed25519 cosignatory)

ML-DSA-44 (id 1)  xi        69395F7A530F183AE572DA07103554D8785857632D5C541FBB8D9CD72379F068
                  SHA3(pk)  8998F3DB1AEFAD841D9C43B62A0B9CC8CA725EBBD65742FBF28E9C563479E86A
                  address   NAOENGN3R526RD3G4N22AEUE7NOCJR2C3XR4RJI
ML-DSA-65 (id 2)  xi        BC2778B36E5465647BDD68C4CDF344F791107ED22A97327D45F90C4BE8812498
                  SHA3(pk)  0C1A03A2CF2641B65C1F7CE409E0FECF477844F3E20B2A0CB79D3F8E5DB83964
                  address   NDCKTVV6L4ITAEHAI54HKWMFM67FGULGFXFQPAI
ML-DSA-87 (id 3)  xi        CBEF4DB669CE01E53AAD285A90B6E86E5D6F3C9C96D86D200062A993D5E1E4F3
                  SHA3(pk)  5883AAA2D78FEF6F0685B0EE1447AC0EA6004534421B7AA447C6B644D671C1D1
                  address   ND3XVNPWX56QACNJN62NOEKXBROD3U4FZ7VGP4Y
```

A reviewer re-computed every value independently, the ML-DSA keys with OpenSSL 3.5.5. Vectors for cosignatures, `M` and complete version 4 aggregates will be added once the catbuffer layout is fixed; they must use deterministic signing.

## Impact

- **Compatibility:** formats and hashes of version 3 aggregates and all other transactions are unchanged; existing accounts and addresses are unaffected. From activation, the binding checks of section 2 also apply to them, and rules 10 to 13 apply to all versions from activation, using the state of each role. Software must understand version 4 to parse the new cosignatures.
- **Size per cosignature:** Ed25519 104 B; ML-DSA-44 2,456 B; ML-DSA-65 3,345 B (5,299 B with its key); ML-DSA-87 4,663 B; SLH-DSA-128s 7,892 B; SLH-DSA-128f 17,124 B. A hybrid transfer is about 3.6 KB.
- **Fees and node cost:** these signatures cost bandwidth, storage and verification time; fee rules should reflect them.
- **Security:** an account that passes the dynamic check for every family in its tree cannot be moved or reconfigured by an attacker who breaks any single family, as long as consensus keeps working and its transactions use explicit addresses. This concerns signatures; the hash functions are unchanged. Accounts that do not convert stay as exposed as today.

## Open Issues

1. **Enforced policy:** an optional account restriction under which nodes reject modifications that fail the resilience check. Not part of this SIP set (area A, section 9).
2. **Depth limit:** raise it, or do not count key-account leaves toward depth. A hybrid level uses one of the three allowed levels.
3. **Key accounts as signers** (top-level and embedded signers, initiation, moving mosaics held by key accounts): not part of this SIP set. It needs a variable-length transaction header, and it is the condition for retiring Ed25519 for account authorization. Such accounts would fall under rule 12 like Ed25519 accounts.
4. **Crediting key accounts:** whether nodes should reject transfers to registered key accounts.
5. **Address length:** a 256-bit address for key accounts, as an alternative to relying on the binding.
6. **Rescue of unconverted accounts**, for example a hash-based proof of knowledge of the BIP-39 seed: a separate SIP.
7. **Where registrations are stored:** a separate cache (chosen) or a variable-length key in `AccountState`.

## References

- [FIPS 204: ML-DSA](https://csrc.nist.gov/pubs/fips/204/final); [FIPS 205: SLH-DSA](https://csrc.nist.gov/pubs/fips/205/final); [NIST ACVP test vectors](https://github.com/usnistgov/ACVP-Server)
- [BIP-39](https://github.com/bitcoin/bips/blob/master/bip-0039.mediawiki); [SLIP-10](https://github.com/satoshilabs/slips/blob/master/slip-0010.md)
- [Symbol SIP-1](https://github.com/symbol/symbol/blob/dev/SIPs/sip-1.md)
- catapult (`symbol/symbol`, `client/catapult`, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`): `src/catapult/model/EntityHasher.cpp`; `plugins/txes/aggregate/src/plugins/AggregateTransactionPlugin.cpp`; `plugins/txes/aggregate/src/model/AggregateTransaction.h`, `.cpp`; `plugins/txes/multisig/src/validators/MultisigAggregateEligibleCosignatoriesValidator.cpp`, `MultisigAggregateSufficientCosignatoriesValidator.cpp`; `plugins/txes/lock_hash/src/observers/CompletedAggregateObserver.cpp`
- [@noble/post-quantum](https://github.com/paulmillr/noble-post-quantum)
- Related drafts cover key lifecycle (A), hybrid block authorization (C) and hybrid finalization (D).
