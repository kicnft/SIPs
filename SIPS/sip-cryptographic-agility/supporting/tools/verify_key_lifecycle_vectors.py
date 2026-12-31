"""Independent check of key-lifecycle-test-vectors.json (Draft SIP "Cryptographic Key Lifecycle and Migration").

Written from the SIP text, not from the JavaScript reference model. Uses pyca/cryptography for Ed25519 and
ML-DSA key generation, and hashlib for SHA3-256. SLH-DSA public keys are taken from the file (pyca has no SLH-DSA).

usage: python -I verify_key_lifecycle_vectors.py key-lifecycle-test-vectors.json
"""
import hashlib
import json
import sys
from collections import deque

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)
results = []


def check(name, cond):
    results.append((name, bool(cond)))


def sha3(b):
    return hashlib.sha3_256(b).digest()


# ------------------------------------------------------------------ registry (SIP section 2)
SIZES = {0: (32, 64), 1: (1312, 2420), 2: (1952, 3309), 3: (2592, 4627), 4: (32, 17088), 5: (32, 7856)}
FAMILY = {0: "elliptic-curve", 1: "module-lattice", 2: "module-lattice", 3: "module-lattice", 4: "hash-based", 5: "hash-based"}
COMPONENTS = {0: {"ecdlp-25519", "sha2-512"}, 1: {"mlwe-msis", "keccak"}, 2: {"mlwe-msis", "keccak"}, 3: {"mlwe-msis", "keccak"},
              4: {"sha2-256"}, 5: {"sha2-256"}}
PRIMARY = {0: "ecdlp-25519", 1: "mlwe-msis", 2: "mlwe-msis", 3: "mlwe-msis", 4: "sha2-256", 5: "sha2-256"}


def fingerprint(alg_id, pk):
    assert len(pk) == SIZES[alg_id][0]
    return sha3(b"symbol-key-fingerprint/v1" + bytes([alg_id]) + pk)


# ------------------------------------------------------------------ role record (SIP sections 3 and 4)
MAIN_KEY_ROLES = {"account-authorization", "aggregate-cosignature", "block-signature"}
ADDITIONAL_ROLES = {"aggregate-cosignature", "block-authorization"}
PERMITTED_ROLES = {
    0: MAIN_KEY_ROLES | {"finalization-voting", "node-identity"},
    1: ADDITIONAL_ROLES,
    2: ADDITIONAL_ROLES | {"finalization-voting"},
    3: ADDITIONAL_ROLES,
    4: ADDITIONAL_ROLES,
    5: ADDITIONAL_ROLES,
}
CONTEXT_USES = {
    "symbol-hybrid/v1": "aggregate cosignature (area B)",
    "symbol-block-auth/v1": "block authorization (area C)",
    "symbol-block-key-pop/v1": "proof of possession of a block key (area C)",
    "symbol-finalization-vote/v1": "vote signatures (area D)",
    "symbol-voting-subkey/v1": "certificate of an epoch sub-key by the additional voting root (area D)",
    "symbol-voting-key-pop/v1": "proof of possession of an additional voting key (area D)",
}


def compatible(a, b):
    return a == b or {a, b} <= MAIN_KEY_ROLES


def approval_allowed(case):
    # Classify the use, even when consent directly satisfies a required address.
    if case["usage"] == "initiation":
        return case["id"] == 0
    if case["usage"] == "consent":
        return case["state"] == "active"
    if case["usage"] == "threshold":
        return case["state"] in ("active", "deprecated")
    raise ValueError(case["usage"])


class Ledger:
    """Policies, immutable cosignatory registrations, role record, balances; undo by transaction."""

    def __init__(self, opts, keyfn):
        self.h = 1
        self.sched = opts.get("schedule", {})
        self.minbal = opts.get("minBalance", 10000)
        self.operation = 0
        self.roles = {}  # fp -> {role: [since, holders]}
        self.pol = {}  # main -> (alg, pk or None, state)
        self.cos = {}
        self.bal = {}
        self.members = {}  # multisig -> set of cosignatory addresses
        self.blocks = []
        self.pending = []
        self.key = keyfn

    def state_of(self, alg, role):
        s = self.sched.get(f"{alg}/{role}", {})
        if "reactivated" in s and self.h >= s["reactivated"]:
            return "active"
        if "retired" in s and self.h >= s["retired"]:
            return "retired"
        if "deprecated" in s and self.h >= s["deprecated"]:
            return "deprecated"
        return "active"

    def conflict(self, fp, role):
        return any(not compatible(r, role) for r in self.roles.get(fp, {}))

    def add_role(self, fp, role, tx):
        e = self.roles.setdefault(fp, {})
        created = role not in e
        if created:
            e[role] = [tx, 0]
        e[role][1] += 1

        def undo():
            e[role][1] -= 1
            if created:
                del e[role]
                if not e:
                    del self.roles[fp]
        return undo

    def release(self, fp, role):
        self.roles[fp][role][1] -= 1

        def undo():
            self.roles[fp][role][1] += 1
        return undo

    def op(self, s):
        """returns (ok, [undo...])"""
        t = s["op"]
        tx = f"{self.h}:{len(self.pending)}:{self.operation}"
        self.operation += 1
        if t == "register-cosignatory-key":
            alg, pk = self.key(s["key"])
            fp = fingerprint(alg, pk)
            if self.state_of(alg, "aggregate-cosignature") != "active" or s["address"] in self.cos:
                return False, []
            if self.conflict(fp, "aggregate-cosignature"):
                return False, []
            self.cos[s["address"]] = (alg, pk)
            u = self.add_role(fp, "aggregate-cosignature", tx)
            return True, [u, lambda: self.cos.pop(s["address"])]
        if t in ("link-block-key", "relink-suspended"):
            alg, pk = self.key(s["key"])
            fp = fingerprint(alg, pk)
            prev = self.pol.get(s["main"])
            if self.state_of(alg, "block-authorization") != "active":
                return False, []
            if t == "link-block-key" and prev and prev[1] is not None:
                return False, []
            if t == "relink-suspended" and (not prev or prev[2] != "suspended"):
                return False, []
            if self.conflict(fp, "block-authorization"):
                return False, []
            self.pol[s["main"]] = (alg, pk, "active")
            u = self.add_role(fp, "block-authorization", tx)
            return True, [u, (lambda m=s["main"], p=prev: self.pol.__setitem__(m, p) if p else self.pol.pop(m))]
        if t == "unlink-block-key":
            alg, pk = self.key(s["key"])
            prev = self.pol.get(s["main"])
            if not prev or prev[1] != pk or prev[0] != alg:
                return False, []
            del self.pol[s["main"]]
            u = self.release(fingerprint(alg, pk), "block-authorization")
            return True, [u, lambda m=s["main"], p=prev: self.pol.__setitem__(m, p)]
        if t == "replace-block-key":
            ok1, u1 = self.op({"op": "unlink-block-key", "main": s["main"], "key": s["oldKey"]})
            if not ok1:
                return False, []
            ok2, u2 = self.op({"op": "link-block-key", "main": s["main"], "key": s["key"]})
            if not ok2:
                for u in reversed(u1):
                    u()
                return False, []
            return True, u1 + u2
        if t == "convert-account":
            # an Ed25519 account makes itself multisig with its own approval; while it is a cosignatory anywhere,
            # that approval is a use of the aggregate-cosignature role (path rule, SIP section 6 rule 7)
            if self.members.get(s["account"]):
                return False, []
            is_cos = any(s["account"] in m for m in self.members.values())
            if self.state_of(0, "aggregate-cosignature" if is_cos else "account-authorization") == "retired":
                return False, []
            return self.op({"op": "add-cosignatory", "multisig": s["account"], "address": s["address"]})
        if t == "add-cosignatory":
            # granting authority is separate from registering; it covers every key reachable through the added account
            def algs_under(addr, d=0):
                m = self.members.get(addr)
                if not m or d > 3:
                    return {self.cos[addr][0] if addr in self.cos else 0}
                return set().union(*(algs_under(x, d + 1) for x in m))
            bad = any(self.state_of(a, "aggregate-cosignature") != "active" for a in algs_under(s["address"]))
            mem = self.members.setdefault(s["multisig"], set())
            if bad or s["address"] in mem:
                if not mem:
                    del self.members[s["multisig"]]
                return False, []
            mem.add(s["address"])

            def undo(m=s["multisig"], a=s["address"]):
                self.members[m].discard(a)
                if not self.members[m]:
                    del self.members[m]
            return True, [undo]
        if t == "remove-cosignatory":
            mem = self.members.get(s["multisig"], set())
            if s["address"] not in mem:
                return False, []
            if len(mem) == 1 and any(s["multisig"] in m for m in self.members.values()) \
                    and self.state_of(0, "aggregate-cosignature") != "active":
                return False, []  # dissolution would give the account's own Ed25519 key new authority
            mem.discard(s["address"])
            return True, [lambda m=mem, a=s["address"]: m.add(a)]
        if t == "set-balance":
            prev = self.bal.get(s["main"], 0)
            self.bal[s["main"]] = s["amount"]
            return True, [lambda m=s["main"], p=prev: self.bal.__setitem__(m, p)]
        if t == "suspend-policy":
            prev = self.pol.get(s["main"])
            if not prev or prev[2] != "active" or self.bal.get(s["main"], 0) >= self.minbal:
                return False, []
            self.pol[s["main"]] = (prev[0], None, "suspended")
            u = self.release(fingerprint(prev[0], prev[1]), "block-authorization")
            return True, [u, lambda m=s["main"], p=prev: self.pol.__setitem__(m, p)]
        if t == "aggregate":
            undos = []
            for x in s["ops"]:
                ok, u = self.op(x)
                if not ok:
                    for f in reversed(undos):
                        f()
                    return False, []
                undos += u
            return True, undos
        raise ValueError(t)

    def block(self, main, sig):
        if self.bal.get(main, 0) < self.minbal:
            return False
        p = self.pol.get(main)
        if p is None:
            return sig is None
        if sig is None or p[1] is None:
            return False
        if self.state_of(p[0], "block-authorization") == "retired":
            return False
        alg, pk = self.key(sig)
        return (alg, pk) == (p[0], p[1])

    def snap(self):
        return json.dumps([self.h, sorted((k, v[0], v[1].hex() if v[1] else None, v[2]) for k, v in self.pol.items()),
                           sorted((k, v[0], v[1].hex()) for k, v in self.cos.items()), sorted(self.bal.items()), sorted((k, sorted(v)) for k, v in self.members.items()),
                           sorted((k.hex(), sorted((r, e[0], e[1]) for r, e in v.items())) for k, v in self.roles.items())])


def run_case(case, keyfn, name):
    lg = Ledger(case["opts"], keyfn)
    saved = None
    for i, s in enumerate(case["steps"]):
        t = s["op"]
        if t == "block":
            ok = lg.block(s["main"], s["sig"])
        elif t == "commit":
            lg.blocks.append(lg.pending)
            lg.pending = []
            lg.h += 1
            ok = True
        elif t == "save":
            saved, ok = lg.snap(), True
        elif t == "rollback":
            for _ in range(s["n"]):
                for undos in reversed(lg.blocks.pop()):
                    for u in reversed(undos):
                        u()
                lg.h -= 1
            ok = True
        elif t == "compare":
            ok = lg.snap() == saved
        else:
            lg.operation = 0
            ok, u = lg.op(s)
            if ok:
                lg.pending.append(u)
        check(f"{name} / {case['name']} / step {i} ({t}) = {s['result']}", ok == s["result"] and ("expect" not in s or s["expect"] == ok))


# ------------------------------------------------------------------ resilience (SIP section 7) and reference search
def is_ms(a):
    return a is not None and "cos" in a and len(a["cos"]) > 0


def usable(alg, ev):
    return alg not in ev.get("unusable", [])


def cosign_ok(alg, ev):
    return usable(alg, ev) and alg not in ev.get("authOnly", [])


def comp_broken(alg, ev):
    return bool(COMPONENTS[alg] & set(ev.get("broken", [])))


def path_rule(ev):
    return ev.get("pathRule", True) is not False


# capabilities of a leaf (SIP section 7): now = counted toward a threshold; self = reconfigure its own account
# (only Ed25519 accounts sign their own transactions in area D stage 1; with the path rule, only while Ed25519 is active
# for aggregate cosignature, because the leaf is a cosignatory)
def att_now(leaf, alg, ev):
    return cosign_ok(alg, ev) and (comp_broken(alg, ev) or leaf in ev.get("leaked", []))


def own_now(leaf, alg, ev):
    return cosign_ok(alg, ev) and leaf not in ev.get("lost", [])


def att_self(leaf, alg, ev):
    return usable(alg, ev) and alg == 0 and (comp_broken(alg, ev) or leaf in ev.get("leaked", [])) and (not path_rule(ev) or cosign_ok(alg, ev))


def own_self(leaf, alg, ev):
    return usable(alg, ev) and alg == 0 and leaf not in ev.get("lost", []) and (not path_rule(ev) or cosign_ok(alg, ev))


def fresh_for(party, ev):
    return next((x for x in range(6) if cosign_ok(x, ev) and (party == "attacker" or not comp_broken(x, ev))), None)


def att(leaf, alg, ev):
    return att_now(leaf, alg, ev) or (att_self(leaf, alg, ev) and fresh_for("attacker", ev) is not None)


def own(leaf, alg, ev):
    return own_now(leaf, alg, ev) or (own_self(leaf, alg, ev) and fresh_for("owner", ev) is not None)


def healthy_event(ev):
    """keys that are neither broken nor leaked: broken algorithms become unusable in every role, leaked keys lost"""
    bad = [a for a in range(6) if comp_broken(a, ev)]
    out = {"broken": [], "unusable": sorted(set(ev.get("unusable", [])) | set(bad)),
           "authOnly": [a for a in ev.get("authOnly", []) if a not in bad],
           "lost": sorted(set(ev.get("lost", [])) | set(ev.get("leaked", []))), "leaked": []}
    if "pathRule" in ev:
        out["pathRule"] = ev["pathRule"]
    return out


def leafcap(fn, accs, i, ev):
    a = accs.get(i)
    return fn(i, a["leaf"], ev) if a is not None and "leaf" in a else fn(i + "#own", 0, ev)


def thr(a, mode):
    return a["minR"] if mode == "removal" else max(a["minA"], a["minR"]) if mode == "max" else a["minA"]


def static(accs, i, ev, mode):
    a = accs[i]
    if not is_ms(a):
        return leafcap(att_now, accs, i, ev)
    return sum(static(accs, c, ev, mode) for c in a["cos"]) >= thr(a, mode)


def control(fn, accs, i, ev):
    a = accs[i]
    if not is_ms(a):
        return leafcap(fn, accs, i, ev)
    return sum(control(fn, accs, c, ev) for c in a["cos"]) >= min(a["minA"], a["minR"])


def search(cfg, ev, party, cap=4, fresh_max=1, conv_max=4, limit=200000):
    now, slf = (att_now, att_self) if party == "attacker" else (own_now, own_self)
    fresh_alg = fresh_for(party, ev)

    def leaf_sat(accs, i):
        return i.startswith("~") or leafcap(now, accs, i, ev)

    def sat(accs, i, mode):
        a = accs.get(i)
        if not is_ms(a):
            return leaf_sat(accs, i)
        return sum(sat(accs, c, mode) for c in a["cos"]) >= thr(a, mode)

    def canon(accs, nf, nc):
        return (tuple(sorted((k, json.dumps(v, sort_keys=True)) for k, v in accs.items())), nf, nc)

    start = ({k: dict(v) for k, v in cfg["accounts"].items()}, 0, 0)
    seen = {canon(*start)}
    q = deque([start])
    steps = 0
    while q:
        accs, nf, nc = q.popleft()
        if sat(accs, cfg["root"], "approval"):
            return True
        steps += 1
        if steps > limit:
            return None
        for i, a in list(accs.items()):
            nxt = []
            if not is_ms(a):
                if not i.startswith("~") and fresh_alg is not None and nc < conv_max and not leaf_sat(accs, i) and leafcap(slf, accs, i, ev):
                    f = f"~{party[0]}c{nc + 1}"
                    nxt.append(({**accs, f: {"leaf": fresh_alg}, i: {"cos": [f], "minA": 1, "minR": 1}}, nf, nc + 1))
            else:
                n = len(a["cos"])
                if sat(accs, i, "approval"):
                    for x in range(1, n + 1):
                        for y in range(1, n + 1):
                            if (x, y) != (a["minA"], a["minR"]):
                                nxt.append(({**accs, i: {"cos": a["cos"], "minA": x, "minR": y}}, nf, nc))
                    if fresh_alg is not None and nf < fresh_max and n < cap:
                        f = f"~{party[0]}{nf + 1}"
                        for x in range(1, n + 2):
                            for y in range(1, n + 2):
                                nxt.append(({**accs, f: {"leaf": fresh_alg}, i: {"cos": sorted(a["cos"] + [f]), "minA": x, "minR": y}}, nf + 1, nc))
                if sat(accs, i, "removal"):
                    for c in a["cos"]:
                        rest = [z for z in a["cos"] if z != c]
                        if not rest:
                            nxt.append(({**accs, i: {"cos": [], "minA": 0, "minR": 0}}, nf, nc))
                            continue
                        for x in range(1, len(rest) + 1):
                            for y in range(1, len(rest) + 1):
                                nxt.append(({**accs, i: {"cos": rest, "minA": x, "minR": y}}, nf, nc))
            for t in nxt:
                k = canon(*t)
                if k not in seen:
                    seen.add(k)
                    q.append(t)
    return False


def secure(accs, i, ev):
    """healthy-only: a sub-account counts only if the attacker cannot take it over"""
    a = accs[i]
    if control(att, accs, i, ev):
        return False
    if not is_ms(a):
        return leafcap(own, accs, i, healthy_event(ev))
    return sum(secure(accs, c, ev) for c in a["cos"]) >= min(a["minA"], a["minR"])


def verdict(accs, root, ev):
    if not usable(0, ev):
        return "impossible"
    if secure(accs, root, ev):
        return "guaranteed"
    return "not guaranteed" if control(own, accs, root, healthy_event(ev)) else "impossible"


def recoverable(cfg, ev, ctx, healthy=False):
    accs, root = cfg["accounts"], cfg["root"]
    owner_ok = secure(accs, root, ev) if healthy else control(own, accs, root, ev)
    can_initiate = ctx["initiator"] and usable(0, ev)
    return can_initiate and ctx["blocks"] and owner_ok and not control(att, accs, root, ev)


def game(cfg, ev, limit=5000):
    """attacker first (modifications, its own keys, converting leaf accounts it can modify); then the owner alone with healthy keys"""
    fresh_alg = fresh_for("attacker", ev)

    def signs(accs, i):
        return i.startswith("~") or leafcap(att_now, accs, i, ev)

    def sat(accs, i, mode):
        a = accs.get(i)
        if not is_ms(a):
            return signs(accs, i)
        return sum(sat(accs, c, mode) for c in a["cos"]) >= thr(a, mode)

    def canon(accs, mine):
        return (tuple(sorted((k, json.dumps(v, sort_keys=True)) for k, v in accs.items())), tuple(mine))

    start = ({k: dict(v) for k, v in cfg["accounts"].items()}, ())
    seen = {canon(*start): start}
    q = deque([start])
    while q:
        accs, mine = q.popleft()
        if len(seen) > limit:
            return None
        nxt = []
        for i, a in list(accs.items()):
            if not is_ms(a):
                if not i.startswith("~") and fresh_alg is not None and len(mine) < 4 and leafcap(att_self, accs, i, ev):
                    f = f"~x{len(mine)}"
                    nxt.append(({**accs, f: {"leaf": fresh_alg}, i: {"cos": [f], "minA": 1, "minR": 1}}, mine + (f,)))
                continue
            n = len(a["cos"])
            if sat(accs, i, "approval"):
                for x in range(1, n + 1):
                    for y in range(1, n + 1):
                        if (x, y) != (a["minA"], a["minR"]):
                            nxt.append(({**accs, i: {"cos": a["cos"], "minA": x, "minR": y}}, mine))
                if fresh_alg is not None and len(mine) < 2 and n < 4:
                    f = f"~x{len(mine)}"
                    for x in range(1, n + 2):
                        for y in range(1, n + 2):
                            nxt.append(({**accs, f: {"leaf": fresh_alg}, i: {"cos": sorted(a["cos"] + [f]), "minA": x, "minR": y}}, mine + (f,)))
            if sat(accs, i, "removal"):
                for c in a["cos"]:
                    rest = [z for z in a["cos"] if z != c]
                    if not rest:
                        nxt.append(({**accs, i: {"cos": [], "minA": 0, "minR": 0}}, mine))
                        continue
                    for x in range(1, len(rest) + 1):
                        for y in range(1, len(rest) + 1):
                            nxt.append(({**accs, i: {"cos": rest, "minA": x, "minR": y}}, mine))
        for t in nxt:
            k = canon(*t)
            if k not in seen:
                seen[k] = t
                q.append(t)
    h = healthy_event(ev)
    for accs, mine in seen.values():
        r = search({"root": cfg["root"], "accounts": accs}, {**h, "lost": h["lost"] + list(mine)}, "owner", limit=20000)
        if not r:
            return r
    return True


# ------------------------------------------------------------------ enumeration (same order and names as the SIP's vectors)
ALGS = [0, 2, 5]


def combos(arr, k):
    if k == 0:
        return [[]]
    return [[x] + r for i, x in enumerate(arr) for r in combos(arr[i:], k - 1)]


def configs():
    for n in (2, 3):
        for ls in combos(ALGS, n):
            for a in range(1, n + 1):
                for r in range(1, n + 1):
                    acc = {"R": {"cos": [f"k{i}" for i in range(n)], "minA": a, "minR": r}}
                    for i, al in enumerate(ls):
                        acc[f"k{i}"] = {"leaf": al}
                    yield {"name": f"1L:{','.join(map(str, ls))}:{a}/{r}", "root": "R", "accounts": acc}
    kids = [{"leaf": al, "name": f"L{al}"} for al in ALGS]
    for ls in combos(ALGS, 2):
        for a in (1, 2):
            for r in (1, 2):
                kids.append({"ms": ls, "a": a, "r": r, "name": f"M{','.join(map(str, ls))}:{a}/{r}"})
    for i in range(len(kids)):
        for j in range(i, len(kids)):
            for a in (1, 2):
                for r in (1, 2):
                    acc = {"R": {"cos": ["A", "B"], "minA": a, "minR": r}}
                    for k, cid in ((kids[i], "A"), (kids[j], "B")):
                        if "leaf" in k:
                            acc[cid] = {"leaf": k["leaf"]}
                        else:
                            acc[cid] = {"cos": [cid + "0", cid + "1"], "minA": k["a"], "minR": k["r"]}
                            acc[cid + "0"] = {"leaf": k["ms"][0]}
                            acc[cid + "1"] = {"leaf": k["ms"][1]}
                    yield {"name": f"2L:{kids[i]['name']}|{kids[j]['name']}:{a}/{r}", "root": "R", "accounts": acc}


def events(cfg):
    leaves = sorted(k for k, v in cfg["accounts"].items() if "leaf" in v)
    ev = [{"name": "broken:" + c, "broken": [c]} for c in ("ecdlp-25519", "mlwe-msis", "sha2-256")]
    ev += [{"name": f"unusable:{u}", "unusable": [u]} for u in ALGS]
    ev += [{"name": "lost:" + l, "lost": [l]} for l in leaves]
    ev.append({"name": "broken:ecdlp-25519+unusable:2", "broken": ["ecdlp-25519"], "unusable": [2]})
    ev.append({"name": "broken:mlwe-msis+ecdlp-25519", "broken": ["mlwe-msis", "ecdlp-25519"]})
    ev.append({"name": "broken:ecdlp-25519+leaked:" + leaves[0], "broken": ["ecdlp-25519"], "leaked": [leaves[0]]})
    ev.append({"name": "authOnly:0", "authOnly": [0]})
    ev.append({"name": "authOnly:0+noPathRule", "authOnly": [0], "pathRule": False})
    ev.append({"name": "broken:ecdlp-25519+authOnly:0", "broken": ["ecdlp-25519"], "authOnly": [0]})
    ev.append({"name": "broken:ecdlp-25519+authOnly:0+noPathRule", "broken": ["ecdlp-25519"], "authOnly": [0], "pathRule": False})
    return ev


def main():
    v = json.load(open(sys.argv[1], encoding="utf-8"))

    # registry
    for r in v["registry"]:
        check(f"registry {r['name']}: sizes and family", (r["pk"], r["sig"]) == SIZES[r["id"]] and r["family"] == FAMILY[r["id"]] and r["primary"] == PRIMARY[r["id"]])
    check("registry: ids 0..5, none reused", sorted(r["id"] for r in v["registry"]) == list(range(6)))
    for row in v["registry"]:
        roles = row["roles"]
        check(f"registry {row['name']}: permitted roles",
              len(roles) == len(set(roles)) and set(roles) == PERMITTED_ROLES[row["id"]])
    check("main account key roles", v["conventions"]["compatibleRoles"] ==
          [["account-authorization", "aggregate-cosignature", "block-signature"]])
    contexts = v["contextStrings"]
    check("six distinct context strings and their assigned uses",
          len(contexts) == len(CONTEXT_USES) and
          {c["ctx"]: c["use"] for c in contexts} == CONTEXT_USES)
    for case in v["approvalCases"]:
        check(case["name"], approval_allowed(case) == case["expected"])

    # keys and fingerprints
    keys = v["keys"]
    for i, k in enumerate(keys["ed"]):
        pk = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(k["seed"])).public_key().public_bytes(*RAW)
        check(f"Ed25519 key {i} from seed", pk.hex().upper() == k["pk"])
    for alg, cls in (("1", mldsa.MLDSA44PrivateKey), ("2", mldsa.MLDSA65PrivateKey), ("3", mldsa.MLDSA87PrivateKey)):
        for i, k in enumerate(keys["ml"][alg]):
            pk = cls.from_seed_bytes(bytes.fromhex(k["seed"])).public_key().public_bytes(*RAW)
            check(f"ML-DSA id {alg} key {i} from seed", pk.hex().upper() == k["pk"])
    check("case 5b premise: ML-DSA-44 and ML-DSA-65 index 0 share a seed", keys["ml"]["1"][0]["seed"] == keys["ml"]["2"][0]["seed"])

    def keyfn(ref):
        alg, i = ref
        if alg == 0:
            return 0, bytes.fromhex(keys["ed"][i]["pk"])
        if alg <= 3:
            return alg, bytes.fromhex(keys["ml"][str(alg)][i]["pk"])
        return alg, bytes.fromhex(keys["slh"][str(alg)][i]["pk"])

    for f in v["fingerprints"]:
        alg, pk = keyfn([f["algId"], f["index"]])
        check(f"fingerprint alg {f['algId']} key {f['index']}", fingerprint(alg, pk).hex().upper() == f["fingerprint"])

    for c in v["roleCases"]:
        run_case(c, keyfn, "role")
    for c in v["lifecycleCases"]:
        run_case(c, keyfn, "lifecycle")

    m = v["algorithmMatrix"]
    check("matrix: deprecated forbids new registrations and new authority for registered keys, nothing else",
          sorted(k for k, x in m["deprecated"].items() if not x) == ["grant-authority", "register-new-key"])
    check("matrix: retired still allows unregistering and historical verification",
          m["retired"]["unregister-key"] and m["retired"]["verify-historical-signature"] and m["retired"]["resync-historical-block"])
    check("matrix: retired gives no new authority",
          not any(m["retired"][k] for k in ("register-new-key", "grant-authority", "change-cosignatory-account", "authorize-new-transaction", "sign-block", "vote", "approve-key-replacement")))

    for r in v["resilience"]:
        accs = r["accounts"]
        cfg = {"root": r["root"], "accounts": accs}
        for x in r["results"]:
            ev = x["event"]
            got = (static(accs, r["root"], ev, "approval"), static(accs, r["root"], ev, "removal"),
                   control(att, accs, r["root"], ev), control(own, accs, r["root"], ev),
                   recoverable(cfg, ev, {"initiator": True, "blocks": True}), search(cfg, ev, "attacker"), search(cfg, ev, "owner"),
                   control(own, accs, r["root"], healthy_event(ev)), recoverable(cfg, ev, {"initiator": True, "blocks": True}, True),
                   search(cfg, healthy_event(ev), "owner"), secure(accs, r["root"], ev))
            check(f"wallet verdict {r['name']} / {ev['name']} = {x['healthyVerdict']}", verdict(accs, r["root"], ev) == x["healthyVerdict"])
            exp = (x["staticApproval"], x["staticRemoval"], x["takeover"], x["ownerControl"], x["recoverable"], x["searchAttacker"], x["searchOwner"],
                   x["healthyControl"], x["healthyRecoverable"], x["searchOwnerHealthy"], x["healthySecure"])
            g = game(cfg, ev) if got[7] and not got[2] else False
            check(f"resilience {r['name']} / {ev['name']}", got == exp and got[2] == got[5] and got[3] == got[6] and got[7] == got[9]
                  and g == x["game"] and g == got[10])

    named = [{"root": r["root"], "accounts": r["accounts"]} for r in v["resilience"]]
    for d in v["deadlocks"]:
        check(f"deadlock {d['name']} = {d['recoverable']} / healthy-only {d['healthyRecoverable']}",
              recoverable(named[d["cfg"]], d["event"], d["ctx"]) == d["recoverable"]
              and recoverable(named[d["cfg"]], d["event"], d["ctx"], True) == d["healthyRecoverable"])

    lines, agree, total, only_t, regrant = [], 0, 0, 0, 0
    for cfg in configs():
        for ev in events(cfg):
            hev = healthy_event(ev)
            hs = secure(cfg["accounts"], "R", ev)
            fa, fo, fh = control(att, cfg["accounts"], "R", ev), control(own, cfg["accounts"], "R", ev), control(own, cfg["accounts"], "R", hev)
            sa, so, sh = search(cfg, ev, "attacker"), search(cfg, ev, "owner"), search(cfg, hev, "owner")
            total += 1
            agree += (fa == sa and fo == so and fh == sh)
            only_t += (not fa and fo and not fh)
            regrant += (ev.get("pathRule") is False and fa and not control(att, cfg["accounts"], "R", {**ev, "pathRule": True}))
            lines.append(f"{cfg['name']}|{ev['name']}|{int(fa)}{int(sa)}{int(fo)}{int(so)}{int(fh)}{int(sh)}{int(hs)}")
    ex = v["exhaustive"]
    check(f"exhaustive: {total} cases, formulas agree with search in {agree}", total == ex["total"] and agree == total == ex["agree"])
    check(f"exhaustive: {only_t} cases recoverable only while broken keys are still accepted", only_t == ex["recoverableOnlyTransitionally"])
    check(f"exhaustive: {regrant} cases where, without the path rule, a cosignature-retired Ed25519 account regains authority by converting itself",
          regrant == ex["indirectRegrantWithoutPathRule"] and regrant > 0)
    gm = ex["game"]
    check("exhaustive game (reported by the JavaScript run, not recomputed here): agrees with the secure formula in every finished case",
          gm["unknown"] == 0 and gm["agreeWithHealthySecure"] == gm["cases"])
    check("exhaustive: digest of all results equals the JavaScript run", sha3("\n".join(lines).encode()).hex().upper() == ex["digest"])


    for re_ in v["retirementEffect"]:
        cfg = named[re_["cfg"]]
        outs = [[0], [2], [5]]
        before = [recoverable(cfg, {"unusable": u}, {"initiator": True, "blocks": True}, True) for u in outs]
        after = [recoverable(cfg, {"unusable": sorted(set(u) | set(re_["retired"]))}, {"initiator": True, "blocks": True}, True) for u in outs]
        fam = [{"broken": [c]} for c in ("ecdlp-25519", "mlwe-msis", "sha2-256")]
        ign = [control(att, cfg["accounts"], cfg["root"], e) for e in fam]
        sch = [control(att, cfg["accounts"], cfg["root"], {**e, "unusable": re_["retired"]}) for e in fam]
        check(f"retirement of {re_['retired']} without a transaction, {re_['cfgName']}: recoverability changes, flags stay conservative",
              before == re_["recoverableBefore"] and after == re_["recoverableAfter"] and before != after
              and ign == re_["takeoverFlagsIgnoringSchedule"] and all((not b) or a for a, b in zip(ign, sch)))

    for fs in v["familyCount"]:
        checked = both = 0
        fams = sorted({PRIMARY[x] for x in fs["algs"]})
        for n in range(1, 5):
            for ls in combos(fs["algs"], n):
                for a in range(1, n + 1):
                    for r in range(1, n + 1):
                        acc = {"R": {"cos": [f"k{i}" for i in range(n)], "minA": a, "minR": r}}
                        for i, al in enumerate(ls):
                            acc[f"k{i}"] = {"leaf": al}
                        cfg = {"root": "R", "accounts": acc}
                        ok = all(not search(cfg, {"broken": [f]}, "attacker", cap=5)
                                 and search(cfg, {"unusable": [x for x in fs["algs"] if PRIMARY[x] == f]}, "owner", cap=5) for f in fams)
                        checked += 1
                        both += ok
        check(f"family count, {fs['name']}: {both} of {checked} single-level configurations are resilient and recoverable (by search)",
              checked == fs["configurations"] and both == fs["resilientAndRecoverable"] and fs["agreeWithSearch"] == checked)
    check("two families never give both properties; three can", [f["resilientAndRecoverable"] for f in v["familyCount"]][:2] == [0, 0] and v["familyCount"][2]["resilientAndRecoverable"] > 0)

    sh = v["stateHash"]
    caches = {c["id"]: c["name"] for c in sh["caches"]}
    check("cache ids and areas", set(caches) == set(range(14)) and
          len(sh["caches"]) == 14 and caches[11] == "KeyRegistration (area B)" and
          caches[12] == "BlockAuthorizationPolicy (area C)" and caches[13] == "KeyRoleRecord (area A)")
    for hrow in sh["heights"]:
        inc = sorted((c for c in sh["caches"] if hrow["height"] >= c["activation"]), key=lambda c: c["id"])
        val = sha3(b"".join(bytes.fromhex(c["root"]) for c in inc)) if inc else bytes(32)
        check(f"state hash at height {hrow['height']}", val.hex().upper() == hrow["stateHash"])

    for n, ok in results:
        if not ok:
            print("FAIL", n)
    print(f"{sum(ok for _, ok in results)} / {len(results)} passed")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
