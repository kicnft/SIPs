"""Independent check of hybrid-block-test-vectors.json.

Uses pyca/cryptography (OpenSSL backend) for Ed25519 and ML-DSA, and hashlib for SHA3-256 and
RIPEMD-160. Parsing and message construction are written from the SIP text, not from hb-core.mjs.
"""
import hashlib
import json
import struct
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.backends.openssl.backend import backend
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

ML = {1: (mldsa.MLDSA44PrivateKey, mldsa.MLDSA44PublicKey, 2420),
      2: (mldsa.MLDSA65PrivateKey, mldsa.MLDSA65PublicKey, 3309),
      3: (mldsa.MLDSA87PrivateKey, mldsa.MLDSA87PublicKey, 4627)}
CTX_BLOCK = b"symbol-block-auth/v1"
CTX_POP = b"symbol-block-key-pop/v1"
MAX_BLOCK_AUTHORIZATION_KEYS = 1
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))


def sha3(b):
    return hashlib.sha3_256(b).digest()


def address(pk, net):
    body = bytes([net]) + hashlib.new("ripemd160", sha3(pk)).digest()
    return body + sha3(body)[:3]


def ed_verify(pk, msg, sig):
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(pk).verify(sig, msg)
        return True
    except InvalidSignature:
        return False


def ml_verify(alg_id, pk, msg, sig, ctx):
    try:
        ML[alg_id][1].from_public_bytes(pk).verify(sig, msg, ctx)
        return True
    except (InvalidSignature, ValueError):
        return False


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def parse(b):
    require(len(b) >= 376, "truncated header")
    size, = struct.unpack_from("<I", b, 0)
    require(size == len(b), "size")
    version, network, btype = b[108], b[109], struct.unpack_from("<H", b, 110)[0]
    importance = btype in (0x8043, 0x8243)
    hs = 424 if importance else 376
    require(size >= hs, "truncated header")
    data = b[108:424 if importance else 372]
    p, auths, ext = hs, [], b""
    if version == 2:
        require(size - hs >= 8, "truncated extension header")
        ext_size, count = struct.unpack_from("<IB", b, p)
        require(8 <= ext_size <= size - hs and ext_size % 8 == 0, "extension size")
        require(count <= MAX_BLOCK_AUTHORIZATION_KEYS, "authorization count")
        require(b[p + 5:p + 8] == b"\0\0\0", "ext header")
        limit = p + ext_size
        q = p + 8
        for _ in range(count):
            require(limit - q >= 8, "truncated entry header")
            alg_id = b[q]
            require(b[q + 1:q + 4] == b"\0\0\0", "entry reserved")
            sig_size, = struct.unpack_from("<I", b, q + 4)
            require(alg_id in ML and sig_size == ML[alg_id][2], "size fixed per algorithm")
            end = q + 8 + sig_size
            padded = end + (-(8 + sig_size)) % 8
            require(padded <= limit, "entry exceeds extension")
            require(b[end:padded] == b"\0" * (padded - end), "padding")
            auths.append((alg_id, b[q + 8:end]))
            q = padded
        require(q == limit, "ext size")
        ext = b[p:limit]
    return {"sig": b[8:72], "pk": b[72:104], "data": data, "ext": ext, "auths": auths, "version": version, "network": network}


def validate(b, gen, policy):
    """Returns (valid, reason). policy = (algId, publicKey) or None."""
    try:
        x = parse(b)
    except ValueError as e:
        return False, "parse: " + str(e)
    need = 1 if policy else 0
    if x["version"] != 2:
        return False, "version 1 after activation"
    if len(x["auths"]) != need:
        return False, f"authorizations {len(x['auths'])} != required {need}"
    if not ed_verify(x["pk"], x["data"], x["sig"]):
        return False, "ed25519"
    if policy:
        alg_id, sig = x["auths"][0]
        if alg_id != policy[0]:
            return False, "algorithm"
        if not ml_verify(alg_id, policy[1], gen + x["sig"] + x["pk"] + x["data"], sig, CTX_BLOCK):
            return False, "authorization"
    return True, "ok"


v = json.load(open(sys.argv[1], encoding="utf-8"))
H = bytes.fromhex
gen = H(v["constants"]["generationHashSeed"])
net = v["constants"]["network"]
keys = v["keys"]

# keys and addresses
main_pk = ed25519.Ed25519PrivateKey.from_private_bytes(H(keys["main"]["secretKey"])).public_key().public_bytes_raw()
check("main Ed25519 public key", main_pk.hex().upper() == keys["main"]["publicKey"])
remote_pk = ed25519.Ed25519PrivateKey.from_private_bytes(H(keys["remote"]["secretKey"])).public_key().public_bytes_raw()
check("remote Ed25519 public key", remote_pk.hex().upper() == keys["remote"]["publicKey"])
check("main address", address(main_pk, net).hex().upper() == keys["main"]["addressBytes"])
for name, k in keys["blockKeys"].items():
    pk = ML[k["algId"]][0].from_seed_bytes(H(k["xi"])).public_key().public_bytes_raw()
    check(f"{name} public key from xi", pk.hex().upper() == k["publicKey"])
    check(f"{name} SHA3(pk)", sha3(pk).hex().upper() == k["publicKeySha3"])

# proof of possession
pop = v["proofOfPossession"]
pop_msg = gen + H(pop["mainAddress"]) + bytes([2]) + H(keys["blockKeys"]["ML-DSA-65"]["publicKey"])
check("PoP message", pop_msg.hex().upper() == pop["message"])
check("PoP signature (ML-DSA-65, ctx symbol-block-key-pop/v1)", ml_verify(2, H(keys["blockKeys"]["ML-DSA-65"]["publicKey"]), pop_msg, H(pop["signature"]), CTX_POP))
check("PoP is not valid as a block authorization (ctx separation)", not ml_verify(2, H(keys["blockKeys"]["ML-DSA-65"]["publicKey"]), pop_msg, H(pop["signature"]), CTX_BLOCK))
body = bytes([2, 1]) + struct.pack("<HI", 1952, len(H(pop["signature"]))) + H(keys["blockKeys"]["ML-DSA-65"]["publicKey"]) + H(pop["signature"])
check("registration body", body.hex().upper() == pop["registrationBody"])
unlink = bytes([2, 0]) + struct.pack("<HI", 1952, 0) + H(keys["blockKeys"]["ML-DSA-65"]["publicKey"])
check("unlink body: key, unlink action and zero proof length", unlink.hex().upper() == pop["unlinkBody"])

# blocks
by_id = {k["algId"]: H(k["publicKey"]) for k in keys["blockKeys"].values()}
for blk in v["blocks"]:
    b = H(blk["block"])
    x = parse(b)
    check(blk["name"] + ": header data", x["data"].hex().upper() == blk["headerDataBuffer"])
    check(blk["name"] + ": Ed25519 signature", ed_verify(x["pk"], x["data"], x["sig"]))
    bh = sha3(x["sig"] + x["pk"] + x["data"])
    check(blk["name"] + ": block hash (extension not hashed)", bh.hex().upper() == blk["blockHash"])
    check(blk["name"] + ": recency key = SHA3-256(whole block)", sha3(b).hex().upper() == blk["recencyKey"])
    for alg_id, sig in x["auths"]:
        msg = gen + x["sig"] + x["pk"] + x["data"]
        check(blk["name"] + ": authorization message", msg.hex().upper() == blk["authorizationMessage"])
        check(blk["name"] + f": ML-DSA (id {alg_id}) authorization", ml_verify(alg_id, by_id[alg_id], msg, sig, CTX_BLOCK))
    pol = (2, by_id[2]) if blk["authorizations"] and blk["authorizations"][0]["algId"] == 2 else ((blk["authorizations"][0]["algId"], by_id[blk["authorizations"][0]["algId"]]) if blk["authorizations"] else None)
    ok, why = validate(b, gen, pol)
    if blk["fields"]["version"] == 1:
        check(blk["name"] + ": rejected after activation", not ok, why)
        continue
    check(blk["name"] + ": valid under its policy", ok, why)
    if pol:
        ok, why = validate(b, gen, None)
        check(blk["name"] + ": invalid if no policy were registered", not ok, why)

by_name = {b["name"]: b for b in v["blocks"]}
a, r = by_name["v2-remote-mldsa65"], by_name["v2-remote-mldsa65-resigned"]
check("re-signed variant: same block hash", a["blockHash"] == r["blockHash"])
check("re-signed variant: different authorization and recency key", a["authorizations"][0]["signature"] != r["authorizations"][0]["signature"] and a["recencyKey"] != r["recencyKey"])

policy = (v["policyForBlocks"]["algId"], H(v["policyForBlocks"]["publicKey"]))

# Exercise the parser independently of the signature and policy checks.
normal = H(a["block"])
header_size = 376
for label, offset, value, reason in (
        ("too many authorizations", header_size + 4, bytes([MAX_BLOCK_AUTHORIZATION_KEYS + 1]), "authorization count"),
        ("extension exceeds block", header_size, struct.pack("<I", len(normal) - header_size + 8), "extension size"),
        ("extension shorter than header", header_size, struct.pack("<I", 0), "extension size"),
        ("entry exceeds extension", header_size, struct.pack("<I", 16), "entry exceeds extension")):
    malformed = bytearray(normal)
    malformed[offset:offset + len(value)] = value
    ok, why = validate(bytes(malformed), gen, policy)
    check(label, not ok and why == "parse: " + reason, why)

for n in v["negatives"]:
    ok, why = validate(H(n["block"]), gen, policy)
    check("negative " + n["name"], not ok, why)
    if n["name"] == "tampered-authorization":
        x = parse(H(n["block"]))
        same = sha3(x["sig"] + x["pk"] + x["data"]).hex().upper() == a["blockHash"]
        check("tampered authorization keeps the block hash (why the recency key covers the extension)", same)

width = max(len(r[0]) for r in results)
for name, ok, detail in results:
    print(("PASS " if ok else "FAIL ") + name.ljust(width) + ("  [" + detail + "]" if detail else ""))
print(f"{sum(r[1] for r in results)} / {len(results)} passed; backend {backend.openssl_version_text()}")
sys.exit(0 if all(r[1] for r in results) else 1)
