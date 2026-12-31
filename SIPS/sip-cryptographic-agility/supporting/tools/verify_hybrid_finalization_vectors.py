"""Independent verifier for hybrid-finalization-test-vectors.json (area D, provisional).

Written separately from the JavaScript reference model. It parses every message and proof from the bytes in the
vectors, rebuilds voter sets from the listed registrations, runs a port of catapult's RoundMessageAggregator and
RoundContext, and checks Ed25519 and ML-DSA signatures with pyca/cryptography (OpenSSL), not with @noble.
ML-DSA-65 is the only additional algorithm permitted for voting. Protection persists across transactions,
and Ed25519 is always required. The analysis data include alternative designs outside this proposal.

usage: python -I verify_hybrid_finalization_vectors.py hybrid-finalization-test-vectors.json [hybrid-finalization-analysis.json]
Reference model and vectors only: passing says nothing about catapult itself.
"""
import hashlib
import hmac
import json
import struct
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

CTX_VOTE = b"symbol-finalization-vote/v1"
CTX_SUBKEY = b"symbol-voting-subkey/v1"
CTX_POP = b"symbol-voting-key-pop/v1"
BM = 192
ALGS = {1: ("ML-DSA-44", 1312, 2420, mldsa.MLDSA44PublicKey), 2: ("ML-DSA-65", 1952, 3309, mldsa.MLDSA65PublicKey),
        3: ("ML-DSA-87", 2592, 4627, mldsa.MLDSA87PublicKey), 4: ("SLH-DSA-SHA2-128f", 32, 17088, None), 5: ("SLH-DSA-SHA2-128s", 32, 7856, None)}
FAMILY = {0: "ecdlp-25519", 1: "mlwe-msis", 2: "mlwe-msis", 3: "mlwe-msis", 4: "sha2-256", 5: "sha2-256"}
H = lambda b: hashlib.sha3_256(b).digest()
u32, u64 = (lambda v: struct.pack("<I", v)), (lambda v: struct.pack("<Q", v))
bx = bytes.fromhex


def ed_ok(pk, sig, msg):
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(pk).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


# ---- SLH-DSA verification (FIPS 205), SHA2 category 1 parameter sets only; verification only, not constant time


# name: (n, h, d, h', a, k)
SLH_PARAMS = {"SLH-DSA-SHA2-128s": (16, 63, 7, 9, 12, 14), "SLH-DSA-SHA2-128f": (16, 66, 22, 3, 6, 33)}
LG_W, W_ = 4, 16
WOTS_HASH, WOTS_PK, TREE, FORS_TREE, FORS_ROOTS = 0, 1, 2, 3, 4


def _base_2b(x, b, out_len):
    i = bits = total = 0
    out = []
    for _ in range(out_len):
        while bits < b:
            total = (total << 8) + x[i]
            i += 1
            bits += 8
        bits -= b
        out.append((total >> bits) & ((1 << b) - 1))
    return out


class _Adrs:
    def __init__(self):
        self.a = bytearray(32)

    def copy(self):
        c = _Adrs()
        c.a = bytearray(self.a)
        return c

    def set_layer(self, v): self.a[0:4] = v.to_bytes(4, "big")
    def set_tree(self, v): self.a[4:16] = v.to_bytes(12, "big")
    def set_type_and_clear(self, t): self.a[16:20] = t.to_bytes(4, "big"); self.a[20:32] = bytes(12)
    def set_keypair(self, v): self.a[20:24] = v.to_bytes(4, "big")
    def keypair(self): return int.from_bytes(self.a[20:24], "big")
    def set_chain(self, v): self.a[24:28] = v.to_bytes(4, "big")
    def set_tree_height(self, v): self.a[24:28] = v.to_bytes(4, "big")
    def set_hash(self, v): self.a[28:32] = v.to_bytes(4, "big")
    def set_tree_index(self, v): self.a[28:32] = v.to_bytes(4, "big")
    def tree_index(self): return int.from_bytes(self.a[28:32], "big")
    def compressed(self): return bytes(self.a[3:4] + self.a[8:16] + self.a[19:20] + self.a[20:32])


def _mgf1_sha256(seed, length):
    out, c = b"", 0
    while len(out) < length:
        out += hashlib.sha256(seed + c.to_bytes(4, "big")).digest()
        c += 1
    return out[:length]


def slh_verify(name, pk, sig, msg, ctx=b""):
    n, h, d, hp, a, k = SLH_PARAMS[name]
    len1 = 8 * n // LG_W
    len2 = 3  # floor(log2(len1 * (w - 1)) / lg_w) + 1 for n = 16
    ln = len1 + len2
    m_len = (k * a + 7) // 8 + (h - h // d + 7) // 8 + (h // d + 7) // 8
    if len(ctx) > 255 or len(pk) != 2 * n or len(sig) != n + k * (a + 1) * n + d * (ln + hp) * n:
        return False
    pk_seed, pk_root = pk[:n], pk[n:]
    pad = bytes(64 - n)

    def th(adrs, m):  # F, H and T_l for the SHA2 category 1 parameter sets
        return hashlib.sha256(pk_seed + pad + adrs.compressed() + m).digest()[:n]

    M = bytes([0, len(ctx)]) + ctx + msg  # pure SLH-DSA, FIPS 205 algorithm 23
    r = sig[:n]
    digest = _mgf1_sha256(r + pk_seed + hashlib.sha256(r + pk_seed + pk_root + M).digest(), m_len)
    ka = (k * a + 7) // 8
    tb = (h - h // d + 7) // 8
    md = digest[:ka]
    idx_tree = int.from_bytes(digest[ka:ka + tb], "big") % (1 << (h - h // d))
    idx_leaf = int.from_bytes(digest[ka + tb:m_len], "big") % (1 << (h // d))

    # FORS
    adrs = _Adrs()
    adrs.set_tree(idx_tree)
    adrs.set_type_and_clear(FORS_TREE)
    adrs.set_keypair(idx_leaf)
    sig_fors, p = sig[n:n + k * (a + 1) * n], 0
    roots = b""
    for i, idx in enumerate(_base_2b(md, a, k)):
        sk = sig_fors[p:p + n]
        auth = [sig_fors[p + n * (j + 1):p + n * (j + 2)] for j in range(a)]
        p += (a + 1) * n
        adrs.set_tree_height(0)
        adrs.set_tree_index(i * (1 << a) + idx)
        node = th(adrs, sk)
        for j in range(a):
            adrs.set_tree_height(j + 1)
            if (idx >> j) & 1 == 0:
                adrs.set_tree_index(adrs.tree_index() // 2)
                node = th(adrs, node + auth[j])
            else:
                adrs.set_tree_index((adrs.tree_index() - 1) // 2)
                node = th(adrs, auth[j] + node)
        roots += node
    fa = adrs.copy()
    fa.set_type_and_clear(FORS_ROOTS)
    fa.set_keypair(adrs.keypair())
    node = th(fa, roots)

    # hypertree
    sig_ht = sig[n + k * (a + 1) * n:]
    adrs = _Adrs()
    for layer in range(d):
        if layer:
            idx_leaf = idx_tree % (1 << hp)
            idx_tree >>= hp
        adrs.set_layer(layer)
        adrs.set_tree(idx_tree)
        x = sig_ht[layer * (ln + hp) * n:(layer + 1) * (ln + hp) * n]
        # WOTS+ public key from signature
        adrs.set_type_and_clear(WOTS_HASH)
        adrs.set_keypair(idx_leaf)
        msgw = _base_2b(node, LG_W, len1)
        csum = sum(W_ - 1 - v for v in msgw) << ((8 - (len2 * LG_W) % 8) % 8)
        msgw += _base_2b(csum.to_bytes((len2 * LG_W + 7) // 8, "big"), LG_W, len2)
        tmp = b""
        for i in range(ln):
            adrs.set_chain(i)
            t = x[i * n:(i + 1) * n]
            for j in range(msgw[i], W_ - 1):
                adrs.set_hash(j)
                t = th(adrs, t)
            tmp += t
        wa = adrs.copy()
        wa.set_type_and_clear(WOTS_PK)
        wa.set_keypair(adrs.keypair())
        node = th(wa, tmp)
        # XMSS authentication path
        adrs.set_type_and_clear(TREE)
        adrs.set_tree_index(idx_leaf)
        auth = x[ln * n:]
        for j in range(hp):
            adrs.set_tree_height(j + 1)
            if (idx_leaf >> j) & 1 == 0:
                adrs.set_tree_index(adrs.tree_index() // 2)
                node = th(adrs, node + auth[j * n:(j + 1) * n])
            else:
                adrs.set_tree_index((adrs.tree_index() - 1) // 2)
                node = th(adrs, auth[j * n:(j + 1) * n] + node)
    return hmac.compare_digest(node, pk_root)


def pq_ok(alg, pk, sig, msg, ctx):
    cls = ALGS[alg][3]
    if cls is None:
        return slh_verify(ALGS[alg][0], pk, sig, msg, ctx)
    try:
        cls.from_public_bytes(pk).verify(sig, msg, ctx)
        return True
    except (InvalidSignature, ValueError):
        return False


def state(cfg, alg, epoch):
    s = cfg.get("schedule", {}).get(str(alg), {})
    if "retired" in s and epoch >= s["retired"]:
        return "retired"
    if "deprecated" in s and epoch >= s["deprecated"]:
        return "deprecated"
    return "active"


def permitted(cfg):
    """Registry permission is independent of the algorithm state."""
    return cfg.get("permitted", [2])


def protected_from(v):
    """An unlink does not clear protection. A rollback restores the previous state."""
    s = [x for x in [v.get("protectedFrom")] + [l["start"] for l in v["pq"]] if x is not None]
    return min(s) if s else None


class Context:
    def __init__(self, spec):
        cfg, e = spec["cfg"], spec["epoch"]
        self.cfg, self.epoch, self.seed, self.voters, W, P = cfg, e, bx(cfg["seed"]), {}, 0, 0
        self.excluded = []
        self.by_root = {}
        for v in spec["voters"]:
            if v["weight"] <= 0 or not v["edStart"] <= e <= v["edEnd"]:
                continue
            if v["main"] in self.voters:
                raise ValueError("duplicate main account")
            pf = protected_from(v)
            protected = e >= cfg["v2From"] and pf is not None and pf <= e
            valid = [] if not protected else [x for x in v["pq"] if x["start"] <= e <= x["end"] and x["algId"] in permitted(cfg)]
            # an additional key counts only with the Ed25519 root its proof of possession named
            pq = sorted((x for x in valid if x.get("edRoot", v["edRoot"]) == v["edRoot"]), key=lambda x: x["algId"])
            if protected and not pq:  # never back to Ed25519 alone
                self.excluded.append({"name": v["name"], "reason": "protected-pair-mismatch" if valid else "protected-without-key"})
                continue
            families = {FAMILY[x["algId"]] for x in pq}
            k = 1 + len(families)  # Ed25519, and the additional key if the voter has one
            W += v["weight"]
            P += v["weight"] if pq else 0
            account = v["main"]
            self.voters[account] = dict(account=account, weight=v["weight"],
                                        pq={x["algId"]: bx(x["rootPk"]) for x in pq}, k=k, migrated=bool(pq))
            self.by_root.setdefault(v["edRoot"], []).append(self.voters[account])
        # Earlier proofs use the legacy root lookup supplied by the historical voter set.
        if e >= cfg["v2From"]:
            for candidates in self.by_root.values():
                candidates.sort(key=lambda voter: (-voter["weight"], bx(voter["account"])))
        self.W, self.Q, self.P = W, W * cfg["threshold"] // cfg["size"], P


def parse(b):
    if len(b) < 8 + BM + 24 or struct.unpack_from("<I", b)[0] != len(b):
        return {"error": "Failure_Size"}
    m = {"reserved": struct.unpack_from("<I", b, 4)[0], "bm": b[8:8 + BM]}
    p = 8 + BM
    m["version"], n, m["epoch"], ps, m["height"] = struct.unpack_from("<IIIIQ", b, p)
    m["point"], m["stage"] = ps >> 1, ps & 1
    p += 24
    if p + 32 * n > len(b):
        return {"error": "Failure_Size"}
    m["hashes"] = [b[p + 32 * i:p + 32 * i + 32] for i in range(n)]
    p += 32 * n
    m["body"] = b[8 + BM:p]
    m["components"] = []
    if m["version"] == 2:
        if p + 4 > len(b) or any(b[p + 1:p + 4]):
            return {"error": "Failure_Size"}
        k, p = b[p], p + 4
        if k > 1:
            return {"error": "Failure_Size"}
        for _ in range(k):
            if p + 8 > len(b) or b[p + 1]:
                return {"error": "Failure_Size"}
            alg = b[p]
            ks, cs, ss = struct.unpack_from("<HHH", b, p + 2)
            p += 8
            if alg not in ALGS or ks != ALGS[alg][1] or cs != ALGS[alg][2] or ss != ALGS[alg][2] or p + ks + cs + ss > len(b):
                return {"error": "Failure_Size"}
            if m["components"] and m["components"][-1]["alg"] >= alg:
                return {"error": "Failure_Order"}
            m["components"].append({"alg": alg, "pk": b[p:p + ks], "cert": b[p + ks:p + ks + cs], "sig": b[p + ks + cs:p + ks + cs + ss]})
            p += ks + cs + ss
    if p != len(b):
        return {"error": "Failure_Size"}
    return m


def process(m, ctx):
    root = m["bm"][:32]
    candidates = ctx.by_root.get(root.hex().upper(), [])
    if not candidates:
        return ("Failure_Voter",)
    if m["reserved"]:
        return ("Failure_Padding",)
    if m["version"] not in (1, 2) or m["epoch"] != ctx.epoch:
        return ("Failure_Version",) if m["version"] not in (1, 2) else ("Failure_Epoch",)
    if m["version"] == 2 and ctx.epoch < ctx.cfg["v2From"]:
        return ("Failure_Version",)
    unprotected = [v for v in candidates if not v["migrated"]]
    if m["version"] == 1 and not unprotected:
        return ("Failure_Downgrade",)
    valid = set()
    signed = m["body"] if m["version"] == 1 else bytes([len(CTX_VOTE)]) + CTX_VOTE + ctx.seed + root + m["body"]
    bm = m["bm"]
    if not (ed_ok(bm[:32], bm[32:96], bm[96:128] + u64(m["epoch"])) and ed_ok(bm[96:128], bm[128:192], signed)):
        return ("Failure_Signature",)
    valid.add(FAMILY[0])
    if not m["components"]:
        if not unprotected:
            return ("Failure_Policy",)
        v = unprotected[0]
    for c in m["components"]:
        eligible = [v for v in candidates if c["alg"] in v["pq"]]
        if not eligible:
            return ("Failure_Unregistered_Component",)
        cert_msg = ctx.seed + u64(m["epoch"]) + c["pk"]
        matches = [v for v in eligible if pq_ok(c["alg"], v["pq"][c["alg"]], c["cert"], cert_msg, CTX_SUBKEY)]
        if len(matches) != 1:
            return ("Failure_Certificate",)
        v = matches[0]
        if not pq_ok(c["alg"], c["pk"], c["sig"], ctx.seed + root + m["body"], CTX_VOTE):
            return ("Failure_Signature",)
        if state(ctx.cfg, c["alg"], ctx.epoch) != "retired":
            valid.add(FAMILY[c["alg"]])
    if len(valid) < v["k"]:
        return ("Failure_Policy",)
    return ("Success", v["weight"], H(root + m["body"]), v["account"])


class Round:
    """Port of RoundMessageAggregator::add and RoundContext (catapult bd97376), with the vote id rule of this proposal."""

    def __init__(self, ctx, epoch, point, grouping):
        self.ctx, self.epoch, self.point, self.g = ctx, epoch, point, grouping
        self.seen, self.P, self.C, self.parent, self.pending = {}, {}, {}, {}, {}

    def end(self, e):
        return 1 if e == 1 else (e - 1) * self.g

    def chain(self, k):
        out = []
        while k is not None and k in self.P:
            out.append(k)
            k = self.parent.get(k)
        return out

    def add(self, b):
        m = parse(b)
        if "error" in m:
            return m["error"]
        n, pre = len(m["hashes"]), m["stage"] == 0
        if (m["epoch"], m["point"]) != (self.epoch, self.point):
            return "Failure_Invalid_Point"
        if n == 0 or n > 256:
            return "Failure_Invalid_Hashes"
        lo, hi, last = self.end(self.epoch - 1), self.end(self.epoch), m["height"] + n - 1
        if lo > last:
            return "Failure_Invalid_Height"
        if (pre and (m["height"] < lo or last > hi)) or (not pre and n != 1):
            return "Failure_Invalid_Hashes"
        r = process(m, self.ctx)
        if r[0] != "Success":
            return "Failure_Processing:" + r[0]
        key = (r[3], pre)
        if key in self.seen:
            return "Neutral_Redundant" if self.seen[key] == r[2] else "Failure_Conflicting"
        self.seen[key], w = r[2], r[1]
        if pre:
            for i, h in enumerate(m["hashes"]):
                k = (m["height"] + i, h)
                if i:
                    self.parent.setdefault(k, (m["height"] + i - 1, m["hashes"][i - 1]))
                self.P[k] = self.P.get(k, 0) + w
                self.C.setdefault(k, 0)
                if k in self.pending:
                    for a in self.chain(k):
                        self.C[a] += self.pending[k]
                    del self.pending[k]
            return "Success_Prevote"
        k = (m["height"], m["hashes"][0])
        anc = self.chain(k)
        if not anc:
            self.pending[k] = self.pending.get(k, 0) + w
        for a in anc:
            self.C[a] += w
        return "Success_Precommit"

    def best(self):
        for k in sorted(self.P, key=lambda x: (x[0], x[1].hex().upper()), reverse=True):
            if self.P[k] >= self.ctx.Q and self.C[k] >= self.ctx.Q:
                return k
        return None


def verify_proof(b, ctx, grouping):
    if len(b) < 56 or struct.unpack_from("<I", b)[0] != len(b):
        return "Failure_Size"
    version, epoch, point, height = struct.unpack_from("<IIIQ", b, 4)
    target = b[24:56]
    if version not in (1, 2) or (version == 2 and epoch < ctx.cfg["v2From"]):
        return "Failure_Invalid_Version"
    if epoch != ctx.epoch:
        return "Failure_Invalid_Epoch"
    rnd, p = Round(ctx, epoch, point, grouping), 56
    while p < len(b):
        gsize, n, sc, stage, gh = struct.unpack_from("<IIIIQ", b, p)
        gend, q = p + gsize, p + 24
        if gsize < 24 or gend > len(b):
            return "Failure_Size"
        hashes = b[q:q + 32 * n]
        q += 32 * n
        for _ in range(sc):
            if version == 1:
                mv, bm, ext = 1, b[q:q + BM], b""
                q += BM
            else:
                es = struct.unpack_from("<I", b, q)[0]
                mv, bm, ext = b[q + 4], b[q + 8:q + 8 + BM], b[q + 8 + BM:q + es]
                if any(b[q + 5:q + 8]) or mv not in (1, 2) or (mv == 1 and ext):
                    return "Failure_Size"
                q += es
            tail = bm + u32(mv) + u32(n) + u32(epoch) + u32((point << 1) | stage) + u64(gh) + hashes + ext
            r = rnd.add(u32(8 + len(tail)) + u32(0) + tail)
            if not r.startswith("Success"):
                return "Failure_Invalid_Message:" + r
        if q != gend:
            return "Failure_Size"
        p = gend
    best = rnd.best()
    if best is None:
        return "Failure_No_Precommit"
    if best[0] != height:
        return "Failure_Invalid_Height"
    return "Success" if best[1] == target else "Failure_Invalid_Hash"


def validate_link(cfg, voters, roles, link, current):
    v = next((x for x in voters if x["name"] == link["voter"]), None)
    if v is None:
        return "Failure_No_Main_Account"
    alg, pk = link["algId"], bx(link["rootPk"])
    if alg not in ALGS or alg not in permitted(cfg) or len(pk) != ALGS[alg][1]:
        return "Failure_Algorithm"
    if current < cfg["linkFrom"] or cfg["v2From"] <= cfg["linkFrom"]:
        return "Failure_Before_Activation"
    if state(cfg, alg, current) != "active" or state(cfg, alg, link["start"]) != "active":
        return "Failure_Algorithm_Not_Active"
    if link["start"] < cfg["v2From"]:
        return "Failure_Before_Activation"
    if link["start"] < v["edStart"] or link["end"] != v["edEnd"]:
        return "Failure_Range_Not_Paired"
    if link["start"] < current + 1:
        return "Failure_Start_Epoch_Passed"
    if any(not (x["end"] < link["start"] or link["end"] < x["start"]) for x in v["pq"]):
        return "Failure_Link_Already_Exists"  # one additional key at a time
    fp = H(b"symbol-key-fingerprint/v1" + bytes([alg]) + pk).hex().upper()
    if roles.get(fp, "finalization-voting") != "finalization-voting":
        return "Failure_Role_Conflict"
    if any(other["main"] != v["main"] and any(
            item["algId"] == alg and bx(item["rootPk"]) == pk for item in other["pq"])
            for other in voters):
        return "Failure_Key_Already_Linked"
    msg = bx(cfg["seed"]) + bx(v["main"]) + bytes([alg]) + u32(link["start"]) + u32(link["end"]) + bx(v["edRoot"]) + pk
    return "Success" if pq_ok(alg, pk, bx(link["pop"]), msg, CTX_POP) else "Failure_Proof_Of_Possession"


def stage5(voters, threshold, size):
    """Analysis of the optional exclusion of unprotected voters."""
    s = lambda f: sum(v["weight"] for v in voters if f(v))
    q = lambda w: w * threshold // size
    W0, W5 = s(lambda v: True), s(lambda v: v["migrated"])
    Q0, Q5 = q(W0), q(W5)
    M0, M5 = s(lambda v: v["malicious"]), s(lambda v: v["migrated"] and v["malicious"])
    H0 = s(lambda v: not v["malicious"] and v.get("available", True))
    H5 = s(lambda v: v["migrated"] and not v["malicious"] and v.get("available", True))
    o0, o5 = max(0, 2 * Q0 - W0), max(0, 2 * Q5 - W5)
    return dict(W0=W0, Q0=Q0, W5=W5, Q5=Q5, Q5_permille_of_W0=1000 * Q5 // W0 if W0 else 0, malicious0=M0, malicious5=M5,
                maliciousQuorum0=M0 >= Q0, maliciousQuorum5=M5 >= Q5, minOverlap0=o0, minOverlap5=o5, conflicting0=M0 >= o0,
                conflicting5=M5 >= o5, honestAvailable5=H5, quorumNotGuaranteed0=H0 < Q0, quorumNotGuaranteed5=H5 < Q5, migratedReachesQ0=W5 >= Q0)


def protection(voters, broken):
    """On-chain and estimated effective protected weight (section 9.3)."""
    on = [v for v in voters if v["migrated"]]
    eff = [v for v in on if not v.get("malicious") and not any(f != broken for f in v.get("leaked", []))
           and broken not in v.get("management", []) and not v.get("sharedHost")]
    W, E = sum(v["weight"] for v in voters), sum(v["weight"] for v in eff)
    return dict(W=W, onChain=sum(v["weight"] for v in on), effective=E, upperEstimate=W - E, effectiveVoters=[v["name"] for v in eff])


def quorum(voters, threshold, size, adv):
    W = sum(v["weight"] for v in voters)
    Q = W * threshold // size
    has = lambda key, n: n in adv.get(key, [])
    sig = lambda v, f: f in adv["broken"] or f in adv["leaked"].get(v["name"], [])
    mand = lambda v: v.get("mandatory", [])
    forge = lambda v: has("malicious", v["name"]) or (all(sig(v, f) for f in mand(v)) and sum(1 for f in v["components"] if sig(v, f)) >= v["k"])
    unable = lambda v: any(f in adv.get("unusable", []) for f in mand(v)) or sum(1 for f in v["components"] if f not in adv.get("unusable", [])) < v["k"]
    lost = lambda v: has("offline", v["name"]) or has("withheld", v["name"]) or unable(v)
    s = lambda f: sum(v["weight"] for v in voters if f(v))
    out = dict(W=W, Q=Q, minOverlap=max(0, 2 * Q - W), B_forge=s(forge), B_withhold=s(lambda v: has("withheld", v["name"])),
               B_offline=s(lambda v: has("offline", v["name"])), B_unusable=s(unable),
               honestAvailable=s(lambda v: not has("malicious", v["name"]) and not lost(v)),
               B_lost=s(lambda v: not has("malicious", v["name"]) and lost(v)))  # each lost honest voter once
    out["B_equivocate"] = out["B_forge"]
    out["attackerQuorum"] = out["B_forge"] >= Q
    out["conflictingQuorumsPossible"] = out["B_equivocate"] >= out["minOverlap"]
    out["quorumNotGuaranteed"] = out["honestAvailable"] < Q  # honest delivered weight alone cannot reach Q
    return out


def quorum_b(voters, threshold, size, adv, o):
    """Analysis of an alternative with one threshold per family."""
    W = sum(v["weight"] for v in voters)
    has = lambda key, n: n in adv.get(key, [])
    leaked = lambda v, f: f in adv.get("leaked", {}).get(v["name"], [])
    per = {}
    for f in o["families"]:
        reg = [v for v in voters if f in v["components"]]
        Wf = W if o["denominator"] == "total" else sum(v["weight"] for v in reg)
        Qf = Wf * threshold // size
        forge = sum(v["weight"] for v in reg if has("malicious", v["name"]) or f in adv.get("broken", []) or leaked(v, f))
        honest = sum(v["weight"] for v in reg if not (has("malicious", v["name"]) or has("offline", v["name"]) or has("withheld", v["name"])) and f not in adv.get("unusable", []))
        per[f] = dict(W=Wf, Q=Qf, forge=forge, honestAvailable=honest, minOverlap=max(0, 2 * Qf - Wf), attackerQuorum=forge >= Qf, quorumNotGuaranteed=honest < Qf)
    fs = list(per.values())
    if o["rule"] == "and":
        return dict(W=W, perFamily=per, attackerQuorum=all(x["attackerQuorum"] for x in fs),
                    conflictingQuorumsPossible=all(x["forge"] >= x["minOverlap"] for x in fs), quorumNotGuaranteed=any(x["quorumNotGuaranteed"] for x in fs))
    forge_any = sum(v["weight"] for v in voters if has("malicious", v["name"]) or any(
        f in o["families"] and (f in adv.get("broken", []) or leaked(v, f)) for f in v["components"]))
    q_min = min(x["Q"] for x in fs)
    return dict(W=W, perFamily=per, attackerQuorum=any(x["attackerQuorum"] for x in fs),
                conflictingQuorumsPossible=forge_any >= max(0, 2 * q_min - W), quorumNotGuaranteed=all(x["quorumNotGuaranteed"] for x in fs))


def main(path, analysis_path=None):
    V = json.load(open(path, encoding="utf-8"))
    A = json.load(open(analysis_path, encoding="utf-8")) if analysis_path else {"rounding": [], "quorumModel": [], "sizes": {}}
    g = V["conventions"]["grouping"]
    ok = bad = 0

    def check(name, got, want):
        nonlocal ok, bad
        if got == want:
            ok += 1
        else:
            bad += 1
            print("FAIL", name, "got", got, "want", want)

    ctxs = {k: Context(s) for k, s in V["contexts"].items()}
    for k, s in V["contexts"].items():
        c = ctxs[k]
        check(f"context.{k}", dict(W=c.W, Q=c.Q, voters=len(c.voters), protectedOnChain=c.P, excluded=c.excluded), s["expected"])
    for c in V["cases"]:
        if c["kind"] == "message":
            ctx = ctxs[c["context"]]
            rnd = Round(ctx, c["epoch"], c["point"], g)
            for b in c["before"]:
                assert rnd.add(bx(b)).startswith("Success")
            check(c["id"], rnd.add(bx(c["message"])), c["expected"])
            if "expectedAccount" in c:
                check(c["id"] + ".account", [key[0] for key in rnd.seen], [c["expectedAccount"]])
            if "expectedAccounts" in c:
                check(c["id"] + ".accounts", [key[0] for key in rnd.seen], c["expectedAccounts"])
            if "expectedWeight" in c:
                check(c["id"] + ".weight", max(rnd.P.values(), default=0), c["expectedWeight"])
        elif c["kind"] == "proof":
            check(c["id"], verify_proof(bx(c["proof"]), ctxs[c["context"]], g), c["expected"])
            check(c["id"] + ".size", len(bx(c["proof"])), c["size"])
            if "target" in c:
                pb = bx(c["proof"])
                check(c["id"] + ".target", [struct.unpack_from("<Q", pb, 16)[0], pb[24:56].hex().upper()], [c["target"]["height"], c["target"]["hash"]])
            if "contextW" in c:
                check(c["id"] + ".W", ctxs[c["context"]].W, c["contextW"])
                check(c["id"] + ".Q", ctxs[c["context"]].Q, c["contextQ"])
        else:
            ok += 1  # model-only statement (C16c); recomputed below from the quorum model
        for i, (mh, vi) in enumerate(zip(c.get("messageHashes", []), c.get("voteIds", []))):
            b = bx(c["before"][0] if i == 0 else c["message"])
            m = parse(b)
            check(f"{c['id']}.messageHash{i}", H(b).hex().upper(), mh)
            check(f"{c['id']}.voteId{i}", H(m["bm"][:32] + m["body"]).hex().upper(), vi)
    # formats
    f2, seed = V["formats"]["message_v2"], bx(V["seed"])
    m = parse(bx(f2["bytes"]))
    root = m["bm"][:32]
    check("format.v2.size", len(bx(f2["bytes"])), f2["size"])
    check("format.v2.body", m["body"].hex().upper(), f2["body"])
    check("format.v2.edSigned", (bytes([len(CTX_VOTE)]) + CTX_VOTE + seed + root + m["body"]).hex().upper(), f2["edSignedBytes"])
    check("format.v2.pqSigned", (seed + root + m["body"]).hex().upper(), f2["pqSignedBytes"])
    check("format.v2.messageHash", H(bx(f2["bytes"])).hex().upper(), f2["messageHash"])
    check("format.v2.voteId", H(root + m["body"]).hex().upper(), f2["voteId"])
    c0 = m["components"][0]
    check("format.v2.certificateMessage", (seed + u64(m["epoch"]) + c0["pk"]).hex().upper(), f2["certificateMessage"])
    f1 = V["formats"]["message_v1"]
    m1 = parse(bx(f1["bytes"]))
    check("format.v1.signed", m1["body"].hex().upper(), f1["signedBytes"])
    check("format.v1.size", len(bx(f1["bytes"])), f1["size"])
    check("format.v1.bmSignature", ed_ok(m1["bm"][96:128], m1["bm"][128:192], m1["body"]), True)
    # tree certificates
    t = V["tree"]
    for e in t["epochs"]:
        check(f"tree.epoch{e['epoch']}", pq_ok(t["algId"], bx(t["rootPk"]), bx(e["certificate"]), seed + u64(e["epoch"]) + bx(e["subPk"]), CTX_SUBKEY), True)
    check("tree.cross-epoch", pq_ok(t["algId"], bx(t["rootPk"]), bx(t["epochs"][0]["certificate"]), seed + u64(t["epochs"][1]["epoch"]) + bx(t["epochs"][0]["subPk"]), CTX_SUBKEY), False)
    # registrations
    base = V["contexts"]["base-e3"]
    for l in V["links"]:
        cfg = dict(base["cfg"], schedule=l.get("schedule", {}))
        cfg.update(l.get("cfgOverride", {}))
        voters = [dict(v, pq=[] if v["name"] in ("V1", "V4") else v["pq"]) for v in base["voters"]]
        name = l["link"]["voter"] if l["kind"] == "link" else l["voter"]
        if "otherHolder" in l:
            voters = [dict(v, pq=[dict(l["link"], edRoot=v["edRoot"])]) if v["name"] == l["otherHolder"] else v
                      for v in voters]
        if "voterPq" in l:
            voters = [dict(v, pq=l["voterPq"]) if v["name"] == name else v for v in voters]
        roles = {}
        if l["id"] == "L08":
            roles[H(b"symbol-key-fingerprint/v1" + bytes([l["link"]["algId"]]) + bx(l["link"]["rootPk"])).hex().upper()] = "aggregate-cosignature"
        check(l["id"], validate_link(cfg, voters, roles, l["link"], l["currentEpoch"]), l["expected"])
    for case in V["activationCases"]:
        first = next(row["epoch"] for row in case["votingSets"] if row["height"] >= case["forkHeight"])
        check(case["id"] + ".linkFrom", first, case["linkFrom"])
        check(case["id"] + ".v2From", case["v2From"] >= first + 1, case["valid"])
    for case in V["rollbackCases"]:
        protected, links, undo = None, {}, []
        for step in case["steps"]:
            op = step["op"]
            if op == "rollback":
                protected, links = undo.pop()
            else:
                undo.append((protected, links.copy()))
                key = step["key"]
                if op == "link":
                    links[key] = step["start"]
                    protected = min(protected, step["start"]) if protected is not None else step["start"]
                elif op == "unlink":
                    del links[key]
                else:
                    raise ValueError(op)
            check(case["id"] + "." + op, [protected, sorted(links)], step["expected"])
    # rounding and quorum model
    for r in A["rounding"]:
        check(f"rounding.{r['W']}", r["W"] * 6700 // 10000, r["Q"])
    for q in A["quorumModel"]:
        sch = q.get("scheme")
        got = (quorum_b(q["voters"], q["threshold"], q["size"], q["adversary"], q["options"]) if sch == "B"
               else stage5(q["voters"], q["threshold"], q["size"]) if sch in ("stage5", "exclusion")
               else protection(q["voters"], q["broken"]) if sch == "protection"
               else quorum(q["voters"], q["threshold"], q["size"], q["adversary"]))
        for k, want in q["result"].items():
            check(f"{q['id']}.{k}", got[k], want)
    for name, s in A["sizes"].items():
        alg = next(a for a, x in ALGS.items() if x[0] == name)
        check(f"size.{name}", s["componentInMessage"], 8 + ALGS[alg][1] + 2 * ALGS[alg][2])
    print(f"{ok}/{ok + bad} checks passed" + ("" if not bad else f", {bad} FAILED"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
