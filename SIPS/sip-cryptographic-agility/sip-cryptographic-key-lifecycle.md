| Field              | Description                                                                 |
|--------------------|-----------------------------------------------------------------------------|
| **SIP**            | SIP-XXXX                                                                    |
| **Title**          | Cryptographic Key Lifecycle and Migration for Symbol                        |
| **Author**         | TBD                                                                         |
| **Discussions-to** | TBD                                                                         |
| **Status**         | Draft                                                                       |
| **Category**       | Core                                                                        |
| **Created**        | 2026-12-06                                                                  |
| **Maintainer**     | TBD                                                                         |

# SIP-XXXX: Cryptographic Key Lifecycle and Migration for Symbol

This draft defines the rules shared by the proposals on multisig (B), block authorization (C) and finalization (D). See the [overview](sip-cryptographic-agility.md).

## Abstract

When Symbol accepts a new signature algorithm, nodes need to agree on where the algorithm is allowed, which keys have used it and when the rules change. This SIP defines those shared rules for account cosignatures, block authorization and finalization voting. Each of those proposals defines the format and validation of its own signatures.

The specification defines an algorithm registry, key and algorithm states, and a consensus record of the roles a key has held (`KeyRoleRecord`). It also specifies shared context strings and proof-of-possession rules, how changes take effect and roll back, and when new caches enter the state hash. Wallets and indexers can use the four resilience and recovery measures in section 7 to assess account configurations.

## Motivation

A signature algorithm can be suitable for one role and withdrawn from another. Recording its state per role lets nodes reach the same decision at the same block height. To plan a withdrawal, operators also need to identify accounts that would lose the ability to approve a replacement.

Key use needs a shared record. A key registered as an online block or voting key must not later acquire incompatible authority over an account. Checking only the currently linked keys in one component would overlook earlier uses and registrations made in another component. The common record supplies this check while each SIP keeps the registration state it needs.

## Current Situation

Established by reading catapult (`symbol/symbol`, `client/catapult`, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`). Configuration values are those of the templates in `resources/`. Nothing was run on a node.

- **Account state.** `AccountState` holds one 32-byte public key, recorded once (`PublicKeyHeight`), and supplemental keys: `linked` (remote), `node`, `vrf` (32 bytes each) and a list of pinned `voting` keys with epoch ranges.
- **Key links.** `AccountKeyLink` is the only existing role separation: a key already known as an account key cannot become a remote key. `VrfKeyLink`, `NodeKeyLink` and `VotingKeyLink` have no proof of possession and no check that the key is unused elsewhere. All links take effect when their transaction executes.
- **Multisig.** `MultisigEntry` keeps cosignatories and the reverse index `multisigAddresses`. Limits in the template: depth 3, 10 cosignatories, 5 cosigned accounts. At most one deletion per modification. The threshold of an embedded transaction depends on its operation type: `minApproval` for anything except deletions, `minRemoval` for deletions, `max(minApproval, minRemoval)` for additions with deletions; `GetOperationType` looks only at additions and deletions. A multisig account whose last cosignatory is deleted becomes an ordinary account under its own key. **Any account can become multisig** with its own signature and the opt-in of the new cosignatories, including an account that is a cosignatory elsewhere.
- **Eligibility.** An initiator that is not a cosignatory of the multisig needs an embedded transaction of its own, which it approves as an ordinary account.
- **Order inside an aggregate.** Cosignature eligibility is checked first; then, for each embedded transaction, the sufficiency check and the transaction's own notifications. Each notification is validated and then observed immediately, so a later embedded transaction sees the state left by an earlier one. Signature notifications are verified in a stateless batch before stateful processing.
- **State hash.** Sub-caches have fixed ids (`CacheId` 0 to 10) and are ordered by id. `CalculateStateHash` hashes their Merkle roots in that order. An empty Patricia tree has the zero root, so an empty new cache still changes the state hash. `enableVerifiableState` is `false` in the template; the mainnet value was not checked.
- **Fork activation.** Fork heights are network configuration, identical on every node. There is no on-chain configuration. Rollback replays notifications in reverse (`NotifyMode::Rollback`), up to `maxRollbackBlocks` (40 in the template).

## Proposed Changes

### 1. Principles and scope

The following principles apply across these proposals.

1. **Replacing an algorithm changes neither addresses nor assets.**
2. **Retirement never relaxes a requirement implicitly.** A requirement that names a retired algorithm becomes unsatisfiable, not optional.
3. **A broken family cannot register its own replacement.** Only signatures of other families count for that.
4. **Unusable is not broken.** A broken key can be used by the owner and the attacker alike; an unusable key by no one.
5. **Mathematics, implementation and operation are separate.** The registry records mathematical assumptions. Implementation flaws and shared seeds are risks that no on-chain rule can see.
6. **Consensus state is decided by height and agreed configuration only.** No node-local setting may change which keys or algorithms are valid.
7. **A common registry does not imply a common cache.** Areas B, C and D keep their own registration state.

### 2. Algorithm registry

#### Fields

| Field | Meaning |
|---|---|
| id | one byte; assigned once, never reused, never changed in meaning |
| kind | signature for every id so far; a VRF or KEM would get ids of its own kind from the same space |
| family | the primary mathematical assumption |
| components | everything the algorithm's security rests on, including the hash functions it uses |
| sizes | public key and signature sizes, fixed per id |
| encoding | the byte encoding of public keys and signatures |
| checks | what a verifier must check beyond the standard's verification |
| roles | roles in which the id may be registered or used (section 3) |
| standard | the reference specification |

#### Entries

| Id | Algorithm | Family | Primary assumption | Other components | Public key | Signature | Standard |
|---|---|---|---|---|---:|---:|---|
| 0 | Ed25519 | elliptic curve | discrete logarithms on edwards25519 | SHA-512 | 32 B | 64 B | RFC 8032 |
| 1 | ML-DSA-44 | module lattice | MLWE and MSIS | SHAKE128/256 (Keccak) | 1,312 B | 2,420 B | FIPS 204 |
| 2 | ML-DSA-65 | module lattice | MLWE and MSIS | SHAKE128/256 (Keccak) | 1,952 B | 3,309 B | FIPS 204 |
| 3 | ML-DSA-87 | module lattice | MLWE and MSIS | SHAKE128/256 (Keccak) | 2,592 B | 4,627 B | FIPS 204 |
| 4 | SLH-DSA-SHA2-128f | hash-based | properties of SHA-256 | — | 32 B | 17,088 B | FIPS 205 |
| 5 | SLH-DSA-SHA2-128s | hash-based | properties of SHA-256 | — | 32 B | 7,856 B | FIPS 205 |

Encodings and checks:

- **Ed25519:** 32-byte compressed point; signature `R ‖ S`. Catapult rejects a non-canonical `S` (`IsCanonicalS`). Ed25519 has no context parameter. Purposes are separated by message structure; a registered context string may appear inside an Ed25519 message as part of that structure (section 11).
- **ML-DSA:** the FIPS 204 encodings of `pk` and `σ`, exact sizes. Verification is FIPS 204 `ML-DSA.Verify`, pure (no pre-hash), with a context string of at most 255 bytes, including the norm bound on `z` and the well-formedness of the hint.
- **SLH-DSA:** `pk = PK.seed ‖ PK.root`; the FIPS 205 signature encoding, exact sizes; pure, with a context string.
- **All ids:** sizes are fixed per id, so no length field can disagree with the id. Implementations must agree on rejecting malformed keys and signatures; differential tests between implementations are required before activation.

Permitted roles:

| Id | Account authorization | Aggregate cosignature | Block signature (base) | Block authorization (additional) | Finalization voting | Node identity |
|---|---|---|---|---|---|---|
| 0 | yes | yes | yes | no | yes (existing tree) | yes (existing) |
| 1, 3 | no | yes (B) | no | yes (C) | no | no |
| 2 | no | yes (B) | no | yes (C) | **yes (D)** | no |
| 4, 5 | no | yes (B) | no | yes (C) | no | no |

- "Permitted" means the id may be given an algorithm state in that role (section 6). Whether it is active, and from when, is decided only by the lifecycle configuration.
- **Finalization voting:** only id 2 is permitted as the additional voting key. Permitting another id later is a change of that role's permitted set by a fork.
- **Account authorization** stays Ed25519 alone in this SIP set: no other algorithm signs or initiates transactions.
- **VRF:** the existing ECVRF has no id; a later SIP assigns one if a format needs it. No ids are assigned here for RSA, post-quantum VRFs or KEMs.

#### Ids, families and shared designs

A different id does not mean a different assumption: ML-DSA-44, -65 and -87 are three ids and one family. Resilience is judged per failure event, and an event names **components**, not ids. Two families can also share a design:

- **SHA-2:** Ed25519 uses SHA-512 and SLH-DSA-SHA2 rests on SHA-256.
- **Keccak:** ML-DSA uses SHAKE, which the chain's own commitments (SHA3-256) also use.

The registry records components and their design lineage, and wallets warn when the families of one configuration share a design. Implementation libraries and seeds are not in the registry: they are per node and per user.

#### Allocation

A new id is assigned by the SIP that first needs it, with its family, components, sizes, encoding, checks and roles. The one-byte space is shared by all kinds; when it runs short, a later SIP defines an extension.

### 3. Key roles

| Role | Class | Key | Algorithms | Registered by | Proof of possession |
|---|---|---|---|---|---|
| Account authorization | authority | `AccountState.PublicKey` | 0 | the account's first signature | yes: a signature |
| Aggregate cosignature | authority | Ed25519 accounts; key accounts of area B | 0; 1–5 | first cosignature (B) | yes: the cosignature |
| Block signature (base) | online | main or remote key | 0 | `AccountKeyLink` for remote keys | no |
| Block authorization (additional) | online | block key of area C | 1–5 | `BlockKeyLink` (C) | yes: explicit proof |
| VRF | online | VRF key | ECVRF | `VrfKeyLink` | no |
| Finalization voting | online | Ed25519 voting tree; additional voting key of area D | Ed25519 tree; 2 | `VotingKeyLink`; additional keys by area D's link | no for Ed25519; yes for additional keys (D) |
| Node identity | online | node key | Ed25519 (TLS) | `NodeKeyLink` | no |
| Key agreement | confidentiality | node key and ephemeral keys in delegation | X25519 | — | — |

**Separation rule.**
- **Allowed:** an Ed25519 main account key may serve for account authorization, aggregate cosignature and the base block signature, in any combination. This preserves direct block signing by a main account, including a multisig main account whose own key has no transaction authority. The exception never covers the additional block key, a remote key or a voting key.
- **Other combinations:** prohibited, both concurrently and in succession.
- **Same role, several holders:** allowed unless the role's SIP forbids it. Area C permits one block key in several policies. Area D forbids it: an additional voting key is held by one account (area D, section 4.4, rule 6), checked through the holder count of the role record.

**Two kinds of separation.** Context strings separate **signatures**: a signature made for one role does not verify in another. They do not separate **private keys**: a leaked key signs in every role in which its public key is accepted. Only separation of keys limits that damage. Section 4 enforces the part of it that is visible on chain.

| # | Case | Visible on chain | Result |
|---|---|---|---|
| 1 | Cosignatory key first, then additional block key or voting key | yes | rejected |
| 2 | Additional block key or voting key first, then cosignatory key | yes | rejected |
| 3 | Additional block key unlinked, then registered as a cosignatory key | yes, because past roles are kept | rejected |
| 4 | Several harvesters use one additional block key | yes | allowed (same role) |
| 5a | One private key, two roles, same algorithm | yes: same public key | rejected except for combinations allowed in section 3 |
| 5b | One secret, two parameter sets (for example ML-DSA-44 and ML-DSA-65 from one seed) | no: different public keys | not detected |
| 6 | One mnemonic, different derivation paths | no | not detected |
| 7 | Rollback removes a registration | yes | the role disappears with the transaction that created it |
| 8 | Both roles registered in one aggregate | yes | the second registration fails, so the aggregate fails |

Cases 5b and 6 are operational: wallets must not derive keys of different roles from one seed without separate derivation domains (area B gives each algorithm its own HMAC root key; roles need the same).

### 4. Key role record

**Cache.** `KeyRoleRecord`, keyed by

```
KeyFingerprint = SHA3-256("symbol-key-fingerprint/v1" ‖ u8 algId ‖ publicKey)
```

`publicKey` has the fixed size of `algId`, so the encoding is unambiguous. An entry holds, for each role the key has ever held, the operation that first gave it that role (height, top-level transaction index in the block and operation index within that transaction) and the number of current holders. In area B the holder count counts permanent address bindings, not multisig memberships; in areas C and D it counts current links. A role remains after its last holder leaves. Only undoing the creating operation removes it.

**Rules.**

1. A registration of key `k` in role `r` is rejected if the record holds a role of `k` that is not compatible with `r` (section 3).
2. The record is updated when the registration executes, in execution order. A later registration in the same block or aggregate sees an earlier one.
3. **Which registrations count.** Only registrations that prove possession of the key:
   - area B's first cosignature (role aggregate cosignature);
   - area C's `BlockKeyLink` (role block authorization);
   - area D's link of an additional voting key (role finalization voting).

   Links without a proof (`VrfKeyLink`, the Ed25519 `VotingKeyLink`, `NodeKeyLink`) do not count. If they did, anyone could mark a victim's public key as an online key and block its registration as an authority key.
4. **Unlinking** decreases the holder count. The role stays recorded (case 3).
5. **Rollback** undoes operations in reverse order. Record whether each registration created the role. Undoing a registration decrements its holder count and removes the role only if that operation created it. Undoing a release restores the count. For link, unlink and relink in one aggregate, undoing the relink leaves the original role with zero holders. Undoing the unlink restores one holder. Only undoing the first link removes the role if it created it. Apply the same rule to a partially executed aggregate.

**Other properties.**
- **Collisions.** Blocking a victim's future key needs a second preimage of a 256-bit fingerprint the attacker does not know yet.
- **Activation.** Registrations made before the record exists cannot be reconstructed (area C's unlinks leave no trace). The record activates **no later than** the first of areas B, C and D.
- **Ed25519 account keys** are not entered by first use, which would add every account to the record. Additional block and voting keys are never Ed25519, so case 1 does not arise for them.
- **Consensus history and private-key history differ.** A rollback removes a role from the record, but not the fact that a node held the private key. Section 16 gives the operational rule.

### 5. Key lifecycle

A key state belongs to a key **in one role, held by one holder**. It is distinct from the holder's eligibility (balance, importance, harvesting or voting eligibility).

| State | Meaning | Entered by | Leaves by | Effect |
|---|---|---|---|---|
| Active | registered and usable in its role | registration, approved by the role's management authority | suspension, revocation | signatures by the key count, subject to the algorithm state |
| Suspended | key data removed to bound state; **the requirement stays** | a consensus rule of the role's SIP, if it uses suspension | re-registration by management; revocation | no stored key satisfies the requirement, so the holder cannot use the role until it re-registers |
| Revoked | removed by its holder | unlink, removal from the multisig, or the end of an epoch range | — | does not count; the fingerprint keeps the role |

Whether a key counts is derived from its own state and from the algorithm state (section 6):

```
effective(key, role, h) = keyState(key) = active  ∧  algorithmState(alg(key), role, h) ∈ {active, deprecated}
```

- **Retiring an algorithm changes no key state.** Its keys stop counting, and a requirement that names it becomes unsatisfiable until management replaces the key.
- **Reactivating an algorithm does not reactivate keys.** An active key that was never revoked counts again. A suspended key stays suspended. A revoked key stays revoked.

**No downgrade.**
1. A transition never lowers the authorization that the holder's role requires.
2. A suspended requirement, or one that names a retired algorithm, is still a requirement.
3. A requirement is removed only by the role's management authority, and only where the role's SIP allows it. Area C allows it by unlink. Area D does not: a voter's protection is a recorded state that nothing clears (area D, section 4.5).

**Suspension is optional.** It exists only for a state bound that area C may want (area C, Open Issue 8). Whether a network uses it is open.

**Areas differ, and stay different.** Area B's registration binds an address to a key forever, and revocation removes the key account from the multisig. Area C's policy is replaceable, and revocation is an unlink. Area D's keys are bounded by epoch ranges and end by expiry or unlink. All three report to the same role record.

### 6. Algorithm lifecycle

An algorithm has a state **per role**, fixed by fork heights in the network configuration (format illustrative):

```
[key_lifecycle]
# <algId>/<role> = active@<height> | deprecated@<height>, retired@<height>[, reactivated@<height>]
2/aggregate-cosignature = active@<area B fork>
5/aggregate-cosignature = active@<area B fork>
2/block-authorization   = active@<area C fork>
2/finalization-voting   = active@<area D fork>
```

The proposed initial set for new cosignatures is ML-DSA-65 (2) and SLH-DSA-SHA2-128s (5). Only ML-DSA-65 is initially proposed for additional block and voting signatures. The network selects the enabled set at the fork. Every node must implement all algorithms enabled for each role.

This configuration is the only source of algorithm states for areas B, C and D; they keep no lists of enabled algorithms of their own. An id that is not permitted for a role (section 2) cannot be given a state in it. Values must be identical on every node.

| Operation | Active | Deprecated | Retired |
|---|---|---|---|
| Register a new key | yes | **no** | no |
| Grant authority to a key that is already registered: add it to another multisig, add it again after removal, or link it again. This includes adding an account through which the key approves, and dissolving a cosignatory multisig back to its own Ed25519 key | yes | **no** | no |
| Approve a change to the configuration of an account that is itself a cosignatory: its own key converts it into a multisig, or adds cosignatories to it (rule 7) | yes | yes | **no** |
| Authorize a new transaction with an existing key | yes | yes | **no** |
| Sign a block with an existing key | yes | yes | **no** |
| Vote with an existing key | yes | yes | **no** |
| Unregister or remove a key, approved by other keys | yes | yes | **yes**: permitted; the approvals must still be obtained |
| Verify a past signature; re-synchronize past blocks | yes | yes | yes: the rules of each height apply |

**Registering and granting are separate.** In area B a registration binds an address to a key forever. If deprecation stopped only new registrations, a registered key could still be added to new multisig accounts during the migration period. Deprecation therefore stops both.

**Finalization voting.** For voting, a state applies per epoch: a change at a fork height takes effect from the first epoch whose voter set is taken at or after that height, never inside an epoch. A new link is checked both at the epoch in which it executes and at its start epoch. A retired additional key no longer counts, and the voter's requirement is not relaxed (area D, section 5.2).

Rules:

1. **Per role.** An algorithm can be retired in one role and stay active in others.
2. **Retiring does not make requirements optional** (principle 2).
3. **Removal stays permitted; its approvals must still be obtained.** Removing a key never needs a signature of that key's algorithm: catapult's deletion needs approvals of the remaining cosignatories. Two conditions must be kept apart:
   - **direct removal** needs `minRemoval` approvals from the remaining keys;
   - **eventual removal** needs only `min(minApproval, minRemoval)`: if the remaining keys meet `minApproval` but not `minRemoval`, they first lower `minRemoval` with a settings-only modification (a normal operation), then remove the key.

   Retirement blocks its own clean-up exactly when the remaining usable keys miss `min(minApproval, minRemoval)` along the path to the account.
4. **History.** Verification code stays for every height before retirement.
5. **Roles in aggregate approval.** Only Ed25519 accounts initiate aggregates in this SIP set. An account whose tree needs no Ed25519 approval uses a separate Ed25519 account (a relay) as initiator; the relay needs an embedded transaction of its own, which it approves as an ordinary account.

   | Use | What the Ed25519 signature does | Role |
   |---|---|---|
   | Initiation | signs the aggregate and pays its fee | account authorization |
   | Own-account authorization | approves a transaction whose required signer is the account itself, including a relay's own embedded transaction | account authorization |
   | Cosignature | counts toward a multisig threshold or expresses consent to join | aggregate cosignature |

   - Ed25519 **must not** be retired for account authorization while no other algorithm can initiate: every aggregate would fail.
   - Ed25519 **may** be retired for aggregate cosignature, only together with rule 7. Relays keep working.
   - Classify each use by its purpose. Consent to become a cosignatory is an aggregate cosignature even when it directly satisfies a required address. The initiator signs under account authorization. If the same signature also counts toward a multisig threshold or expresses consent to join, check aggregate cosignature separately. Retirement in that role prevents counting the signature there while leaving initiation available.
6. **Reactivation.** An algorithm retired because of an implementation failure, with its mathematics intact, may be reactivated for a role at a later fork height. A family retired because of a mathematical break is never reactivated; a changed scheme gets a new id.
7. **Retirement covers authority paths.** Catapult counts a cosignatory's approval recursively. If Ed25519 were retired only for cosignatures, an Ed25519 cosignatory account could still sign its own transactions, convert itself into a multisig of a new key, and count again for its parent. Rule: **a change to the configuration of an account that is a cosignatory of a multisig is a use of the aggregate-cosignature role.** Concretely:
   - an account's own key may convert it into a multisig, or add cosignatories to it, only while that key's algorithm is active or deprecated for aggregate cosignature, whenever the account is a cosignatory of some multisig;
   - a grant of authority checks every key through which the added account approves, recursively through sub-accounts;
   - removing the last cosignatory of a cosignatory account, which returns it to its own Ed25519 key, is a grant of authority to that key.

   Accounts that are not cosignatories are unaffected. After retirement, an Ed25519 cosignatory account can no longer be migrated in place; it must be migrated during deprecation, or replaced through its parent.

### 7. Resilience and recoverability measures

These measures are for wallets and indexers. Consensus does not evaluate them in this SIP set (section 9).

**Model.** A configuration is a tree (or a directed acyclic graph) of multisig accounts whose leaves are keys. A **failure event** names components that are broken (attacker and owner can both sign), algorithms that are unusable (nobody can sign), keys that are lost (the owner cannot use them) and keys that have leaked (the attacker can use them too). `t(M) = min(minApproval(M), minRemoval(M))`; `thr(M, mode)` follows the operation types.

**Leaf predicates** (per event):

```
attacker has(leaf) = algorithm broken ∨ key leaked
owner has(leaf)    = key not lost
canApproveNow(p, leaf) = algorithm counts for aggregate cosignature ∧ algorithm is usable ∧ p has(leaf)
attacker(leaf) = canApproveNow(attacker, leaf)
usable(leaf)   = canApproveNow(owner, leaf)
healthy(leaf)  = usable(leaf) in the event where every broken algorithm is unusable and every leaked key lost
```

With rule 7 of section 6, a leaf can modify itself only while its algorithm counts for cosignatures, so "can eventually approve" equals `canApproveNow`. Without rule 7 it does not, and the measures below would miss takeovers.

**The four measures.**

```
static:       staticBroken(leaf, m) = attacker(leaf)
              staticBroken(M, m)    = |{c : staticBroken(c, m)}| ≥ thr(M, m)
              static resilience     = ¬staticBroken(root, m)

dynamic:      takeover(leaf) = attacker(leaf)
              takeover(M)    = |{c : takeover(c)}| ≥ t(M)
              dynamic resilience = ¬takeover(root)

transitional: control(leaf) = usable(leaf)
              control(M)    = |{c : control(c)}| ≥ t(M)
              transitional  = control(root) ∧ ¬takeover(root) ∧ C

healthy-only: secure(leaf) = healthy(leaf)
              secure(M)    = ¬takeover(M) ∧ |{c : secure(c)}| ≥ t(M)
              healthy-only = secure(root) ∧ C
```

`C` requires an available Ed25519 initiator and blocks that can include the transaction. Losing one Ed25519 key can be handled by a separate relay. Network-wide loss of Ed25519 initiation prevents on-chain recovery even if the remaining keys meet the threshold.

- **Dynamic, not static.** A multisig whose approval or removal threshold the attacker meets can be restructured until the attacker holds it; the static check misses this. Wallets must use the dynamic check.
- **Model checks.** The reference model compares `takeover` and `control` with a bounded search of multisig modifications. It tests `secure(root)` against cases in which the attacker moves first. The search covers selected thresholds, deletion, consent and dissolution. Recovery also depends on fees, account and depth limits, lifecycle rules and `C`. These checks cover the tested configurations.
- **Transitional recovery is a race.** It relies on broken keys, or on sub-accounts the attacker can also take over, and holds only before the broken algorithm is retired and only if the owner acts first. Healthy-only recoverability excludes both.

**What is evaluated.** The leaf predicates describe a key account as a cosignatory. Other kinds of authority use their own role:

| What is evaluated | Role whose algorithm state applies |
|---|---|
| An ordinary single-key account | account authorization |
| A key account that is a cosignatory | aggregate cosignature, and rule 7 for changes to it |
| A managed multisig account | the recursive measures above |
| The initiator of an aggregate | account authorization for initiation, aggregate cosignature for threshold credit or consent |

**Wallet wording.**

| Condition | Verdict |
|---|---|
| `secure(root)` and `C` | the model predicts recovery with healthy keys only |
| `C` and healthy `control(root)`, but not `secure(root)` | recovery with healthy keys only **cannot be guaranteed** |
| `C` fails or healthy `control(root)` fails | recovery with healthy keys only is impossible |

A wallet must not say "not recoverable" in the second case.

**How many families are needed.** At one level with `n_F` keys of family `F`: resisting the break of `F` needs `n_F < t`; recovering when `G` is unusable needs `Σ_{F≠G} n_F ≥ t`. **With two families no configuration has both properties**; multi-level trees and per-role retirement do not escape this. With three families, 2-of-3 (removal threshold 2 or 3) meets both threshold conditions. On-chain recovery also requires `C`. This is a property of threshold authorization, not a general impossibility. After a break of Ed25519 the registry has two families left, so keeping both properties needs a third family, which must not be adopted before it is well analysed.

| Management authority (independent keys, one level) | Resists a single family break | Recovers with healthy keys only, assuming `C` |
|---|---|---|
| one algorithm | no | no |
| two families, 2-of-2 | yes | no |
| three families, 2-of-3 | yes | yes |
| three families, 3-of-3 | yes | no |

A 2-of-3 policy can authorize replacement with two healthy keys. Ed25519 and SLH-DSA-SHA2 share the SHA-2 design, so assess shared failures separately. The management layer governs assets and key replacement. The execution layer uses Ed25519 and one additional key for blocks or votes.

### 8. Deadlocks and the conditions for recovery

| Situation | On-chain recovery | Needs external coordination |
|---|---|---|
| The remaining keys miss `min(minApproval, minRemoval)` after one algorithm becomes unusable (for example 2-of-2) | no | yes: a hard fork, or the account stays frozen |
| 3-of-3, one algorithm scheduled for retirement | only during the deprecation period | after retirement, as above |
| One family broken, configuration only transitionally recoverable | only before that family is retired for cosignatures, and only if the owner acts first | otherwise, as above |
| A sub-account cannot be recovered | the parent can remove it if the other cosignatories meet `minRemoval`, or first lower `minRemoval` if they meet `minApproval` | otherwise, as above |
| Every harvester's block policy uses one algorithm, which fails | harvesters without a policy keep producing (policies are voluntary in this SIP set) | — |
| No block can be produced | no: nothing reaches the chain | yes |
| Finalization stops | block production continues and key changes can be included, but a new voting key cannot take effect while finalization is stopped across an epoch end: the next voter set is taken from the last block of the epoch, which must be finalized (area D, section 9.6) | if the current voters can reach the quorum again, the stall ends without a fork; otherwise a fork |
| Ed25519 retired for account authorization while no other algorithm can initiate | no | yes; hence rule 5 of section 6 |
| Ed25519 broken, account protected by Ed25519 alone | no: the owner cannot be told from the attacker | overview, section 3 |

Recovery by ordinary on-chain processing needs all of: blocks are produced and include the transaction; an Ed25519 account can initiate; the owner's usable keys meet `min(minApproval, minRemoval)` along a path to the account; the attacker cannot take the account over first; the new keys' algorithms are active and the approvals use algorithms that count in their role.

**No bypass.** No rule lets a retired or unusable algorithm, a timeout or a smaller threshold authorize a recovery. Such an exception would be a downgrade available to the attacker too.

**Planned retirement** comes with a deprecation period long enough to migrate, and, before the retirement height, a published count of the accounts the retirement would freeze (recoverable now, not with the algorithm unusable). The count does not block the retirement; the hard fork that sets the height is a social decision.

**Planning a voting migration.** Once the old algorithm is deprecated, no new key can be linked under it. If a pair expires before migration, the voter's weight leaves the total even before retirement. Activate the replacement before deprecation and compare the expiry epochs of both keys with the time needed to migrate (area D, sections 5.1 and 9.4).

Use the total weight and quorum of the epoch immediately before deprecation as the baseline. Sum the baseline weights of voters who have migrated and can vote, and compare the sum with the baseline quorum. Also check whether the honest available weight in the voter set after retirement reaches its quorum. If either check fails, the default is to postpone retirement. This is an operational decision.

Set a decision deadline well before the retirement height to allow time to distribute the change to all nodes. Decide earlier if expiring keys could concentrate voting weight before then. When postponing, assess which keys will expire if the old algorithm stays deprecated. Returning it from deprecated to active for voting requires a separate fork to define that transition.

### 9. Protection of consensus participants

**Wallets and indexers assess management resilience.** Areas C and D make protection voluntary. Consensus checks the execution layer (the additional block or vote signature) but does not check how the management layer is protected. Whether a harvester's or voter's main account resists a single break is evaluated by wallets and indexers with the measures of section 7, and enters the **effective** protected importance or weight as an estimate (area C, section 12; area D, section 9.3).

**If a later SIP enforces protection,** it must keep the evaluation true between checks. An evaluation at importance recalculation alone goes stale: the owner can weaken the multisig in between. Such a proposal would need the following:
- a per-account, per-event flag recomputed after every change to a multisig entry, a registration or a policy, walking `multisigAddresses` upward in **level order** (lowest level first, ties by address), checked at the end of each top-level transaction, and recomputed after rollback;
- deterministic generation of the flags for every existing multisig account at activation;
- flags computed without the algorithm schedule, which errs on the safe side;
- an explicit, protected way to leave the protected status.

None of this is specified here, and no `CacheId` is assigned for it.

### 10. Scenarios

The account is a harvester's main account `M`, single-level 2-of-3 over Ed25519, ML-DSA-65 and SLH-DSA-SHA2-128s, `minRemoval = 2`, with an ML-DSA-65 block key.

| Scenario | Who signs | What happens | Afterwards |
|---|---|---|---|
| Concern about Ed25519, not broken | the account's Ed25519 key and the new keys (opt-in) | conversion to multisig (B); `BlockKeyLink` (C); additional voting key (D). Must happen **before** a break | two healthy keys can authorize replacement, subject to `C` and shared dependencies |
| Ed25519 unavailable network-wide | ML-DSA and SLH-DSA can approve, but no account can initiate | no aggregate can be submitted | on-chain replacement is blocked |
| Ed25519 broken | ML-DSA and SLH-DSA authorize the change. An Ed25519 account, usually a relay, initiates it. | remove the Ed25519 cosignatory, add a new key; replace remote and VRF links if needed | the attacker's Ed25519 approvals reach 1 of 2: insufficient |
| ML-DSA broken | Ed25519 and SLH-DSA | remove the ML-DSA cosignatory; replace the block key with one of another family, if such an id is active for block authorization | ML-DSA deprecated, then retired, by fork |
| ML-DSA implementation unusable | Ed25519 and SLH-DSA | as above, possibly by emergency retirement; reactivation later | a 2-of-2 of Ed25519 and ML-DSA could not recover |
| One private key lost | the other two keys | remove the lost key's account, add a new one | 2-of-3 restored |
| Ed25519 and ML-DSA broken together | — | the attacker reaches 2 of 2 | **not protected** |

After a break, only signatures of families registered before the break authenticate the owner. A proof of possession of a new key never shows ownership of an existing account.

### 11. Proofs of possession and context strings

#### Context string registry

| Context string | Use | Defined by |
|---|---|---|
| `symbol-hybrid/v1` | aggregate cosignature | area B |
| `symbol-block-auth/v1` | block authorization | area C |
| `symbol-block-key-pop/v1` | proof of possession of a block key | area C |
| `symbol-finalization-vote/v1` | vote signatures | area D, section 6.2 |
| `symbol-voting-subkey/v1` | certificate of an epoch sub-key by the additional voting root | area D, section 4.1 |
| `symbol-voting-key-pop/v1` | proof of possession of an additional voting key | area D, section 4.3 |

Rules:
- **Form:** `symbol-<use>[-<detail>]/v<n>`, lowercase ASCII, at most 255 bytes.
- **Registration:** here, by the SIP that needs one. Never reused for another use; a new message layout for the same use gets a new version.
- **Passing:** for FIPS 204 and 205 the string is the context parameter, not prepended to the message.
- **Ed25519:** a registered string may also appear inside an Ed25519 message, length-prefixed at the start, as message structure. It is the same registered use (area D, section 6.2).

#### What a proof of possession shows

| Property | Area B: first cosignature | Area C: block key proof | Area D: voting key proof |
|---|---|---|---|
| Possession | when the aggregate was signed | when the proof was made | when the proof was made |
| Subject | the key account's address, derived from the key | `mainAddress` | `mainAddress`, range and paired Ed25519 voting root |
| Network | `generationHashSeed` | `generationHashSeed` | `generationHashSeed` |
| Role | context string | context string | context string |
| Freshness | one aggregate, with its deadline and the hash cache | **none** | **none** |

Freshness is not needed when the registration is separately authorized by its subject's management, as in all three. It is needed when a proof authenticates a live party, for example a node offering a key it generated to an owner (section 16).

### 12. When state takes effect, and rollback

1. **Transactions see execution order.** Each transaction, and each embedded transaction, is validated against the state left by everything executed before it in the block.
2. **Block-level authorization sees the state before the block** (area C). A key registered in block `H` authorizes blocks from `H + 1`.
3. **Voter sets see the state at `votingSetHeight`** (area D). A key linked for epoch `e` counts only if its link is in that state.
4. **The role record follows rule 1.** Identify the creating operation by height, top-level transaction index and operation index within the transaction (section 4).

| Case | Expected behaviour |
|---|---|
| Several registrations in one block | executed in order; each sees the previous ones |
| Register and use in one aggregate (area B) | use means a carried key, verified without state |
| Register, unregister, register again | allowed in the same role; the record keeps the first creating operation |
| A key changes role | rejected, also after unregistering |
| Different keys on different forks | each fork's state is independent; the record rolls back with its fork |
| Rollback across a fork height | the rules of each height apply (section 13) |
| Restored caches | must equal recomputed state, including the role record |

**Area B's registrations** are observed on the aggregate's cosignature notification, before the embedded transactions. A cosignature without a carried key needs a stateful validator or a key-resolving pre-pass. When a block is built, a transaction that fails part-way is undone by replaying the observers that already ran in rollback mode (`HarvestingUtFacadeFactory`, `ProcessingNotificationSubscriber::undo`); the registration and role-record observers must undo exactly what ran. Established by reading the code.

### 13. State hash across fork heights

For every new consensus cache:

1. **Ids.** Fixed `CacheId`s after the existing 0 to 10:

   | `CacheId` | Cache | Defined by | Activates |
   |---:|---|---|---|
   | 11 | `KeyRegistration` | area B | with area B |
   | 12 | `BlockAuthorizationPolicy` | area C | with area C |
   | 13 | `KeyRoleRecord` | this SIP | no later than areas B, C and D |

   The numbers are **provisional** and must be confirmed against other Symbol development before activation. An id stays assigned even if its cache never activates. The order in the state hash is ascending `CacheId`; plugin registration order and activation order have no influence.
2. **Activation.** Each cache has an activation height `F_c`. The state after block `h` includes its root if and only if `h ≥ F_c`.
3. **Empty caches.** From `F_c` an empty cache contributes its empty root (zero hash). Below `F_c` it contributes nothing.
4. **Several caches** may activate at the same height; they are ordered by `CacheId`.
5. **Persistence.** Loading state without the cache is valid below `F_c` and an error at or above it. `setSubCacheMerkleRoots` follows the same rule.
6. **Rollback** below `F_c` removes the root again.
7. **Account state.** Area D stores additional voting keys and `protectedFromEpoch` in account state. This changes the account state serialization, and so the state hash, from area D's fork height. It needs no new `CacheId`.
8. **Tests** before activation: order; persistence and restore; the empty cache at `F_c`; recomputing every state hash from genesis; rollback across `F_c`; two caches at one height.

This applies only where verifiable state is enabled.

### 14. State size and node load

Estimates, not measurements.

| Item | Size | Bounded by |
|---|---|---|
| Role record entry | about 50 B raw (fingerprint and about 17 B per role); with tree overhead about 100–250 B | registrations with proof of possession, each a transaction of several KB with its fee: a cost, not a strict bound |
| Area B registration | 1,952 B key and address, permanent | the same transactions |
| Area C policy | about 2 KB (ML-DSA-65); about 30 B if suspended | registrations |
| Area D additional voting key | about 2 KB per key in account state | voters and their key ranges |

Entries are never deleted: deleting history would reopen case 3, since a node that held an unlinked online key cannot be shown to have erased it. Load is one lookup and one insert per registration.

### 15. Responsibilities

| Item | Area A | Area B | Area C | Area D |
|---|---|---|---|---|
| Algorithm ids, families, components, encodings | defines | uses | uses | uses |
| Context strings | registry | `symbol-hybrid/v1` | two strings | three strings |
| Roles and the role record | defines | reports cosignature registrations | reports block keys | reports additional voting keys |
| Key states | defines | removal from multisig | unlink; suspension if used | expiry and unlink; protection is not removable |
| Algorithm states per role | defines | applies to cosignatures | applies to block keys | applies to voting, per epoch |
| Resilience measures | defines, for wallets | wallet checks | effective protected importance | effective protected weight |
| State update timing | principles | aggregate rules | state before the block | voter set at `votingSetHeight` |
| State hash for new state | rule and cache ids | its cache | its cache | account state |
| Formats | — | aggregate version 4 | block version 2 | message and proof version 2 |

Later SIPs on VRFs or key delivery assign ids and register context strings when they need them.

### 16. Operational requirements for keys

Consensus cannot check these. Node software, key tools and wallets must follow them.

1. **Fresh offers.** A proof that authenticates a live party, for example a node offering an owner a key it generated, binds a nonce chosen by the verifier, the selected operator, the exact keys and roles, the network and the owner. It is distinct from the on-chain proofs, and the reservation it creates is scoped to the exact registration intent.
2. **Rolled-back keys.** A key whose registration was rolled back must not be reused in another role, or by another owner or node.
3. **Exposure survives rollback.** A key that is quarantined as exposed stays unusable even if its link returns after a rollback. Local role and quarantine records persist across restart and reorganization.
4. **Old keys.** A replaced key's private material is erased once finalization makes the old authorization obsolete. Before that, a healthy old key may be kept in protected, inactive custody and reactivated only by an explicit decision under the current authorization and the same protection policy.
5. **Derivation domains.** Keys of different roles are never derived from one seed without separate derivation domains.
6. **Transport keys** (TLS, KEM) stay in their own namespaces and are not registered roles of this SIP.

### 17. Conformance material

The [test vectors](supporting/key-lifecycle-test-vectors.json) and [verifier](supporting/tools/verify_key_lifecycle_vectors.py) cover registry entries, role and context assignments, fingerprints, lifecycle cases, selected multisig configurations and state hashes from supplied cache roots. The data retain the provenance of the original reference model. The verifier checks the current assignments and selected cases. These results do not establish Catapult conformance.

## Rationale

- **One registry, separate caches.** Areas agree on what an id means, not on what a registration is.
- **A role record by fingerprint.** It is the smallest state that sees both directions and the past.
- **Only registrations with proof of possession.** Otherwise anyone could put a victim's key into a role.
- **Suspension keeps the requirement.** Otherwise a state bound would be a downgrade on demand.
- **Algorithm state per role and by height.** Uses fail and are replaced at different times; height-based activation is how catapult already changes rules.
- **Two recoverability measures.** Recovery that uses broken keys works only until retirement and only if the owner moves first; counting it as recovery would hide the accounts that retirement freezes.
- **Retirement covers configuration changes.** Otherwise an account's own authorization is a way back into a retired role.
- **No enforcement in this set.** Enforcing management resilience in consensus needs a new cache, a re-evaluation walk and an end-of-transaction notification. The guarantee of this SIP set is per properly protected participant (overview, section 3), and voluntary protection with published measures does not need it.

## Backwards Compatibility

- **Activation:** the registry, the role record (`CacheId` 13) and the per-role algorithm states activate together, no later than the first of areas B, C and D. There is no second stage in this SIP set.
- **Existing state, accounts, keys and transactions** are unchanged. The state hash is unchanged below the activation heights.
- **Software:** SDKs and wallets must understand role-record rejections and report the measures before multisig changes.

## Forward Compatibility

- **New algorithms:** a new id with its components, encoding, checks and roles; activation in a role by the lifecycle configuration.
- **Other kinds** (VRF, KEM): ids from the same space.
- **New roles:** an entry in the role table, and the role record once their registrations prove possession.
- **Enforcement of management resilience:** a separate SIP (section 9).

## Implementation

Proposed changes; nothing is implemented in catapult.

| Component | Change |
|---|---|
| new `crypto/AlgorithmRegistry` | ids, sizes, roles, components; used by the parsers of areas B, C and D |
| new plugin `key_lifecycle`; `CacheId::KeyRoleRecord` | Patricia tree cache by fingerprint; validators and observers for registrations with proof of possession; undo by creating operation |
| `model/BlockchainConfiguration`, `config-network.properties` | `[key_lifecycle]` states per algorithm and role, by height; checks in the validators of areas B, C and D |
| `MultisigAggregateSufficientCosignatoriesValidator` | account authorization versus aggregate cosignature, each against its role's state (section 6, rule 5) |
| a validator on `MultisigNewCosignatoryNotification` and `MultisigCosignatoriesNotification`, using `multisigAddresses` | grants through sub-accounts; changes to cosignatory accounts (section 6, rule 7) |
| `cache/CatapultCache.cpp`, `CacheConstants.h`, `extensions/LocalNodeStateFileStorage.cpp` | activation height per cache; new ids; load without new caches below their activation |
| REST, SDKs, wallets | expose roles and states; report the four measures |

## Security Considerations

- **Protected:** reuse of a key across authority and online roles, when visible on chain; downgrades through key or algorithm state changes; retirement deadlocks that the owner could have avoided.
- **Not protected:** reuse of secrets that yields different public keys (cases 5b and 6); implementation monocultures; owners whose configurations cannot recover; anything after the break of a family an account relied on alone; management layers that wallets report as weak (no enforcement, section 9).
- **Griefing:** links without proof of possession are excluded from the record.
- **The two-family limit** is a property of thresholds. Wallets must not present a two-family configuration as both resilient and recoverable.
- **Indirect re-acquisition of authority:** a role retired separately in future must be checked for paths like the one rule 7 closes.
- **Racing the attacker:** recovery that depends on keys or sub-accounts the attacker can also use is a race; wallets report healthy-only recoverability.
- **Fee draining:** a broken Ed25519 relay key lets the attacker spend the relay's fee balance, but not complete aggregates that need non-Ed25519 approvals.
- **Model limits:** the checks cover bounded cases of the multisig model. Independent review of the general claims and tests on Catapult remain open.

## Open Issues

1. **Tests on catapult:** the multisig behaviour the measures assume (operation types, deletion limit, dissolution), the notification order inside aggregates, and rule 7 for every way a configuration changes, including bonded aggregates.
2. **Third post-quantum family:** none in the registry.
3. **SLH-DSA-SHA2 or SLH-DSA-SHAKE:** which shared design is preferable.
4. **Roles without proof of possession** (VRF, Ed25519 voting, node): when their links require proofs.
5. **Suspension:** whether networks use it, and which rule triggers it.
6. **Retirement impact count:** where it is published and by whom.
7. **Wallet derivation domains per role,** for a Library SIP.
8. **Review of the section 7 measures:** establish the scope of the claims beyond the tested configurations.
9. **Reactivation:** which evidence a network requires before reactivating an algorithm.
10. **Cache ids:** 11 to 13 are new ids proposed here (catapult defines 0 to 10); the final numbers, against other Symbol development.

## References

- SIP-XXXX, Cryptographic Agility and Diversity for Symbol.
- SIP-XXXX, Hybrid Block Authorization for Symbol.
- SIP-XXXX, Hybrid Finalization for Symbol.
- SIP-XXXX, Cryptographic Agility through Heterogeneous Multi-Level Multisig.
- `symbol/symbol`, `client/catapult`, commit `bd973764cf8da4aa8f051c9054d3bf0ad0117282`.
- NIST FIPS 204 (ML-DSA), FIPS 205 (SLH-DSA), 2024. RFC 8032 (EdDSA), 2017.
- [Symbol SIP-1: SIP Process and Guidelines](https://github.com/symbol/symbol/blob/dev/SIPs/sip-1.md)
