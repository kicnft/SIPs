"""symbol_verify.py - 提示された Symbol のトランザクション／アカウントを、提示者を信じずに検証する。
依存: Python 3.9+ と cryptography（Ed25519 検証のみ）。秘密鍵は扱わない。
チェーンに書くのは `replay --announce` を明示したときだけ。それ以外は読み取り専用。"""
import argparse, base64, hashlib, json, os, random, re, struct, sys, threading, time, unicodedata, itertools, tempfile, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# ---- 信頼の起点（ノードから受け取ってはいけない値）----
NETS = {
    "mainnet": dict(id=0x68, seed="57F7DA205008026C776CB6AED843393F04CD458E0AA2D9F1D5F31A402072B2D6",
                    epoch=1615853185, xym=0x6BED913FA20223F8),
}
# 候補集めだけに使うノード一覧。どれか一つに依存しないよう、運営の異なるものを並べる。載っている情報は信頼せず、自分で照会し直す
SITES = ["https://symbol-tools.com/symbolTools/view/tool/nodeList.html", "https://symbolnodes.org/nodes/",
         "https://symbol.services/nodes",
         "https://symbol.fyi/nodes"]     # symbol.fyi は JavaScript 描画のため自動では読めない。ブラウザで見て --node に渡す
# セキュリティソフト（F-Secure）が危険・不審としてブロックした運営者。候補にしない（2026-12-22 時点）
EXCLUDE = {"symsym.info", "laplace666.link"}
XYM_ALIAS = 0xE74B99BA41F4AFEE          # namespace symbol.xym
QUORUM = 3                              # 一致を要求する独立運営者の数
SECRET_PROOF = 0x4252
TRANSFER, AGG_C, AGG_B = 0x4154, 0x4141, 0x4241
# 送金に見せかけて署名させると、権限や資産を失いうる型
DANGEROUS = {0x4155: "MultisigAccountModification", 0x414C: "AccountKeyLink", 0x424C: "NodeKeyLink",
             0x4143: "VotingKeyLink", 0x4243: "VrfKeyLink", 0x4150: "AccountAddressRestriction",
             0x4250: "AccountMosaicRestriction", 0x4350: "AccountOperationRestriction",
             0x424D: "MosaicSupplyChange", 0x434D: "MosaicSupplyRevocation", 0x424E: "AddressAlias",
             0x434E: "MosaicAlias"}

def sha3(*parts):
    h = hashlib.sha3_256()
    for p in parts: h.update(p)
    return h.digest()

def hx(b): return b.hex().upper()
def unhex(s): return bytes.fromhex(s)
def u(n, size): return int(n).to_bytes(size, "little")

# ---- RIPEMD160 / アドレス ----
def ripemd160(data):
    try:
        return hashlib.new("ripemd160", data).digest()
    except ValueError:                  # OpenSSL 3 で無効な環境
        return _ripemd160_py(data)

def _ripemd160_py(data):
    M = 0xFFFFFFFF
    rol = lambda x, n: ((x << n) | (x >> (32 - n))) & M
    f = [lambda x, y, z: x ^ y ^ z, lambda x, y, z: (x & y) | (~x & z), lambda x, y, z: (x | ~y) ^ z,
         lambda x, y, z: (x & z) | (y & ~z), lambda x, y, z: x ^ (y | ~z)]
    KL = [0, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E]
    KR = [0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0]
    rho = [7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8]
    rl = [list(range(16))]; rr = [[(9 * i + 5) % 16 for i in range(16)]]
    for _ in range(4):
        rl.append([rho[x] for x in rl[-1]]); rr.append([rho[x] for x in rr[-1]])
    S = [[11,14,15,12,5,8,7,9,11,13,14,15,6,7,9,8], [12,13,11,15,6,9,9,7,12,15,11,13,7,8,7,7],
         [13,15,14,11,7,7,6,8,13,14,13,12,5,5,6,9], [14,11,12,14,8,6,5,5,15,12,15,14,9,9,8,6],
         [15,12,13,13,9,5,8,6,14,11,12,11,8,6,5,5]]
    h = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
    data = data + b"\x80" + b"\0" * ((55 - len(data)) % 64) + struct.pack("<Q", len(data) * 8)
    for o in range(0, len(data), 64):
        X = struct.unpack("<16I", data[o:o + 64]); out = []
        for r, K, order in ((rl, KL, range(5)), (rr, KR, range(4, -1, -1))):
            a, b, c, d, e = h
            for j, fi in zip(range(5), order):
                for w in r[j]:
                    t = (rol((a + f[fi](b, c, d) + X[w] + K[j]) & M, S[j][w]) + e) & M
                    a, e, d, c, b = e, d, rol(c, 10), b, t
            out.append((a, b, c, d, e))
        L, R = out
        h = [(h[(i + 1) % 5] + L[(i + 2) % 5] + R[(i + 3) % 5]) & M for i in range(5)]
    return struct.pack("<5I", *h)

def address_of(pub, net_id):
    v = bytes([net_id]) + ripemd160(sha3(pub))
    return v + sha3(v)[:3]

def show(addr): return base64.b32encode(addr + b"\0").decode()[:39]

def parse_address(text, net_id):
    s = text.replace("-", "").replace(" ", "").strip().upper()
    if len(s) != 39: raise ValueError("アドレスは39文字")
    raw = base64.b32decode(s + "=")[:24]
    if show(raw) != s: raise ValueError("末尾文字が不正")
    if raw[21:] != sha3(raw[:21])[:3]: raise ValueError("checksum 不一致")
    if raw[0] != net_id: raise ValueError(f"別ネットワークのアドレス (0x{raw[0]:02X})")
    return raw

def ed_verify(pub, msg, sig):
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return any(pub)                 # 全ゼロ鍵は拒否
    except (InvalidSignature, ValueError):
        return False

# ---- 判定の記録: PASS / FAIL / UNKNOWN（確認できなかった事を PASS と混ぜない）----
def clean(text, limit=5000):
    """1項目を必ず1行に収める。ノードや取引に由来する文字列が、改行や制御文字で判定行を装えないようにする。"""
    text = str(text); more = f"…（以下 {len(text) - limit} 文字を省略）" if len(text) > limit else ""
    return "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp") else c for c in text[:limit]) + more

class Report:
    def __init__(self): self.rows, self.used, self.limits, self.state, self.cache, self.lock = [], {}, [], {}, {}, threading.RLock()   # state: 証明済みの AccountState（未使用なら None）
    def add(self, ok, name, detail=""):
        self.rows.append(({True: "PASS", False: "FAIL", None: "UNKNOWN"}[ok], name, str(detail))); return ok
    def info(self, name, detail): self.rows.append(("INFO", name, str(detail)))
    def pending(self, name, detail): self.rows.append(("PENDING", name, str(detail)))      # ブロックに入ったが、4承認に届いていない → CONFIRMED
    def ready(self, name, detail): self.rows.append(("READY", name, str(detail)))          # まだブロックにないが、成立する取引が手元にある → REPLAYABLE
    def until(self, name, end, margin=0, clock=False, late=False):
        """期限を控える。end: 高さ（clock なら time.monotonic の秒）。最後に確定した高さと時刻で、余裕 margin を判定し直す。
        late: 過ぎていたときの判定。False=FAIL / None=UNKNOWN（控えるだけの save のように、期限切れが失敗ではないとき）"""
        self.limits.append((name, end, margin, clock, late))
    def recheck(self, height=None):
        """height が None なら、時刻の期限だけを見直す。"""
        for name, end, margin, clock, late in dict.fromkeys(self.limits):
            if height is None and not clock: continue
            left = end - (time.monotonic() if clock else height)
            if left > 0 and left >= margin: continue
            ok = late if left <= 0 else None
            if left <= 0 and late is None: name += "（期限切れ）"
            if ("UNKNOWN" if ok is None else "FAIL", name) not in [x[:2] for x in self.rows]:
                self.add(ok, name, ("検証の終わりに" if clock else f"高さ {height} で") + ("期限切れ" if left <= 0 else "必要な余裕を下回った"))
    @property
    def verdict(self):
        s = {r[0] for r in self.rows}
        return "REJECT" if "FAIL" in s else "INCONCLUSIVE" if "UNKNOWN" in s or "PASS" not in s else "REPLAYABLE" if "READY" in s else "CONFIRMED" if "PENDING" in s else "ACCEPT"
    def dump(self):
        for st, n, d in self.rows: print(f"[{st:7}] {clean(n)}" + (f": {clean(d)}" if d else ""))
        print("VERDICT:", self.verdict)
        return {"ACCEPT": 0, "REJECT": 1, "INCONCLUSIVE": 2, "CONFIRMED": 3, "REPLAYABLE": 4}[self.verdict]

class NotFound(Exception): pass

class Http404(OSError):
    """404。それだけでは「対象がない」とは言えない（経路の誤りやプロキシも同じ番号を返す）。"""
    def __init__(self, path, body): super().__init__(f"404: {path[:60]}"); self.body = body

def says_absent(body, wanted):
    """REST 自身が「照会したその ID の対象はない」と答えた本文か。"""
    try: d = json.loads(body); return d["code"] == "ResourceNotFound" and d["message"].lower() == f"no resource exists with id '{wanted}'".lower()
    except (ValueError, KeyError, TypeError, AttributeError): return False

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """転送を追うと、別のURLが同じ接続先の票になりうる。ノードの REST は転送しないので、すべてエラーにする。"""
    def redirect_request(self, *a): return None

RATE = 30            # 1台のノードへ1秒間に送る照会の上限。ノード側の制限（60回/秒）の半分にし、同時に2つ実行しても超えないようにする

class Paced:
    """ノードへの通信はすべてここを通す。どの1秒間を取っても、同じホストへ RATE 回を超えて送らない。"""
    def __init__(self, opener): self.opener, self.lock, self.slots = opener, threading.Lock(), {}
    def open(self, req, timeout):
        host = urllib.parse.urlsplit(req.full_url).hostname
        with self.lock:                 # 送る時刻を先に予約し、待つのは鍵の外で行う
            q = self.slots.setdefault(host, []); at = time.monotonic()
            if len(q) >= RATE: at = max(at, q[-RATE] + 1.05)
            q.append(at); del q[:-RATE]
        while (wait := at - time.monotonic()) > 0: time.sleep(wait)
        return self.opener.open(req, timeout=timeout)

REST = Paced(urllib.request.build_opener(NoRedirect))

def get(base, path, timeout=8):
    req = urllib.request.Request(base.rstrip("/") + path, headers={"User-Agent": "symbol-verify"})
    try:
        with REST.open(req, timeout=timeout) as r: return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404: raise Http404(path, e.read(10000))
        raise

def find(base, path, wanted, timeout=8):
    """wanted（ハッシュ・アドレス・高さなど）を照会する。その ID について REST が不在と答えたときだけ NotFound。
    「ない」ことを判定に使う照会は、必ず get ではなくこれを使う。"""
    try: return get(base, path, timeout)
    except Http404 as e:
        if says_absent(e.body, wanted): raise NotFound(path)
        raise

# ---- ノード選定 ----
def operator(url):
    """運営者の近似 = 登録ドメイン。xym1.allnodes.me と xym2.allnodes.me は1票に数える。"""
    p = urllib.parse.urlparse(url).hostname.split(".")
    if all(x.isdigit() for x in p): return ".".join(p)
    return ".".join(p[-3:] if len(p) > 2 and len(p[-1]) == 2 and len(p[-2]) <= 3 else p[-2:])

def probe(url, net):
    """自己申告を固定値と照合し、最新ブロックのハッシュと時刻から同期状況を見る。"""
    try:
        h = get(url, "/node/health", 5)["status"]
        i = get(url, "/node/info", 5); c = get(url, "/chain/info", 5)
        height = int(c["height"]); f = c["latestFinalizedBlock"]
        tip = verified_block(url, height, net)
        lag = time.time() - net["epoch"] - int(tip["block"]["timestamp"]) / 1000
        ok = (h["apiNode"], h["db"]) == ("up", "up") and i["networkIdentifier"] == net["id"] \
            and i["networkGenerationHashSeed"].upper() == net["seed"] and -60 < lag < 600
        return dict(url=url, op=operator(url), key=i["nodePublicKey"].upper(), height=height, fin=int(f["height"]), fin_hash=f["hash"].upper(),
                    lag=round(lag)) if ok else None
    except Exception:
        return None

def choose_nodes(net, given=(), want=5, r=None, required=()):
    """required: 必ず一致に加わるべきノード（自分のノードなど）。1台でも使えなければ、他で代用せず空を返す。"""
    def probe_all(urls):
        with ThreadPoolExecutor(4) as ex: return [p for p in ex.map(lambda x: probe(x, net), urls) if p]
    def hosts(site):
        try:
            req = urllib.request.Request(site, headers={"User-Agent": "symbol-verify"})
            with urllib.request.urlopen(req, timeout=20) as f: page = f.read().decode("utf-8", "replace")
            found = re.findall(r"inputHostName=([A-Za-z0-9.-]+)", page) + re.findall(r"https?://([A-Za-z0-9.-]+):300[01]", page)
            return {x.lower() for x in found if "." in x}
        except Exception: return set()
    def stop(why):
        if r: r.add(None, "必須ノード", why + "。他のノードだけでは判定しない")
        return []
    required = list(dict.fromkeys(x.rstrip("/") for x in required)); mine = []
    if required:
        if not all(re.match(r"https?://[^/]", x) for x in required): return stop("http:// か https:// から始まるURLで指定する")
        if len({operator(x) for x in required}) < len(required): return stop("同じ運営者のノードは1票なので、1台だけ指定する")
        mine = [dict(p, req=True) for p in probe_all(required)]
        dead = set(required) - {p["url"] for p in mine}
        if dead: return stop(f"{', '.join(sorted(dead))} が応答しない、同期が遅れている、または mainnet ではない")
        want = max(want, len(mine))
    if given: ok = mine + probe_all(given)
    else:
        with ThreadPoolExecutor(len(SITES)) as ex: lists = list(ex.map(hosts, SITES))
        by_op = {}
        for x in set().union(*lists):
            if operator("http://" + x) not in EXCLUDE | {p["op"] for p in mine}: by_op.setdefault(operator("http://" + x), []).append(f"https://{x}:3001")
        # 運営者ごとに1台、運営者も無作為に選ぶ。見知らぬホストへの一斉接続を避け、
        # 8台ずつ照会して必要数に達したら止める（最大40台）
        ops, ok, asked = random.sample(sorted(by_op), len(by_op)), list(mine), 0
        while len({p["op"] for p in ok}) < want and asked < min(40, len(ops)):
            ok += probe_all([random.choice(by_op[o]) for o in ops[asked:asked + 8]]); asked += 8
        if r: r.info("候補", f"一覧サイト {sum(map(bool, lists))}/{len(SITES)} から {len(by_op)} 運営者、{min(asked, len(ops))} 台に照会し {len(ok) - len(mine)} 台が合格")
    top, fin = max((p["height"] for p in ok), default=0), max((p["fin"] for p in ok), default=0)
    out, ops = [], set()
    for p in ok:
        # 高さの遅れ、または最終化だけ止まっているノードを除く
        if top - p["height"] <= 5 and fin - p["fin"] <= 1440 and p["op"] not in ops: ops.add(p["op"]); out.append(p)
    out = out[:want]        # 必須ノードは先頭にあり、同じ運営者の他のノードより優先される
    lost = [p["url"] for p in mine if p not in out]
    if lost: return stop(f"{', '.join(lost)} の高さか最終化が、他のノードの申告より遅れている（自分のノードの遅れか、他のノードの虚偽）")
    keys = {}
    for p in out: keys.setdefault(p["key"], []).append(p["url"])
    same = [v for v in keys.values() if len(v) > 1]
    if same:        # どちらが本物か決められないので、片方を落とさずに止める
        if r: r.add(None, "ノードの重複", "; ".join("、".join(v) for v in same) + " が同じノード鍵を名乗る。1台を複数の票に数えないよう、指定を1つにして再実行する")
        return []
    if mine and r: r.add(True, "必須ノード", ", ".join(p["url"] for p in mine))
    if r:
        r.info("使用ノード", ", ".join(f"{p['url']} h={p['height']} fin={p['fin']}" for p in out) or "なし")
        r.add(True if len(out) >= QUORUM else None, "独立した運営者のノード数", f"{len(out)}（必要 {QUORUM}）")
    return out

# ---- ブロック ----
def block_hash(b):
    """REST の JSON からヘッダを組み直して (hash, 署名対象) を返す。"""
    body = (bytes([b["version"], b["network"]]) + u(b["type"], 2) + u(b["height"], 8) + u(b["timestamp"], 8)
            + u(b["difficulty"], 8) + unhex(b["proofGamma"]) + unhex(b["proofVerificationHash"]) + unhex(b["proofScalar"])
            + unhex(b["previousBlockHash"]) + unhex(b["transactionsHash"]) + unhex(b["receiptsHash"])
            + unhex(b["stateHash"]) + unhex(b["beneficiaryAddress"]) + u(b["feeMultiplier"], 4))
    if b["type"] in (0x8043, 0x8243):   # nemesis / importance block だけ footer も含む
        body += (u(b["votingEligibleAccountsCount"], 4) + u(b["harvestingEligibleAccountsCount"], 8)
                 + u(b["totalVotingBalance"], 8) + unhex(b["previousImportanceBlockHash"]))
    return sha3(unhex(b["signature"]), unhex(b["signerPublicKey"]), body), body

def verified_block(url, height, net):
    d = find(url, f"/blocks/{height}", str(height)); b = d["block"]; h, body = block_hash(b)
    if h != unhex(d["meta"]["hash"]) or int(b["height"]) != height or b["network"] != net["id"] \
            or not ed_verify(unhex(b["signerPublicKey"]), body, unhex(b["signature"])):
        raise ValueError(f"ブロック {height} のハッシュか署名が不正: {url}")
    d["hash"] = h
    return d

def agree_block(nodes, height, net, r, label="ブロック"):
    with r.lock: return _agree_block(nodes, height, net, r, label)      # 並列に証明しても同じ高さは1度だけ調べる

def _agree_block(nodes, height, net, r, label):
    """同じ高さのヘッダを全ノードから取り、自分で計算したハッシュ同士を比べる。一致した結果は使い回す。"""
    if ("block", height) in r.cache: return r.cache["block", height]
    def one(n):
        try:
            try: return n, verified_block(n["url"], height, net)
            except NotFound: time.sleep(3); return n, verified_block(n["url"], height, net)   # 最新ブロックの到着待ち
        except Exception as e: return n, e
    with ThreadPoolExecutor(8) as ex: got = list(ex.map(one, nodes))
    good = [(n, d) for n, d in got if isinstance(d, dict)]
    for n, d in got:
        if not isinstance(d, dict): r.info("取得失敗", f"{n['url']}: {d}")
    hashes = {d["hash"] for _, d in good}
    if len(hashes) > 1:
        r.add(None, f"{label} {height} がノード間で一致", "不一致。先頭付近なら自然な短い分岐もあるので、1〜2分後にやり直す。続くなら分岐か偽ノード。多数決で決めず調査する"); return None
    lost = [n["url"] for n, d in got if n.get("req") and not isinstance(d, dict)]
    if lost: r.add(None, f"{label} {height} がノード間で一致", f"必須ノード {', '.join(lost)} から確認できない"); return None
    ok = len(good) >= QUORUM
    r.add(True if ok else None, f"{label} {height} がノード間で一致", f"{len(good)} 運営者" + (f" {hx(good[0][1]['hash'])}" if good else ""))
    if ok: r.cache["block", height] = good[0][1]
    return good[0][1] if ok else None

def finalized_by(nodes, height):
    """指定高さを最終化済みと申告する運営者の数。"""
    return sum(n["fin"] >= height for n in nodes)

DEPTH = 4            # 事実上の確定とみなす承認数（そのブロックを含む）。実測では、2つの監視プロセスの両方が経験した巻き戻りは最大3ブロック

def depth_of(nodes, height): return max(min(x["height"] for x in nodes) - height + 1, 1)

def stage(nodes, height):
    """確定の段階の呼び名。人に説明するための表示で、判定には使わない。"""
    if finalized_by(nodes, height) >= QUORUM: return "確定的ファイナライズ済み（ノードの申告）"
    return f"事実上承認済み（{DEPTH}承認以上）" if depth_of(nodes, height) >= DEPTH else f"経済的承認済み（1〜{DEPTH - 1}承認）"

def check_depth(nodes, height, r, need=DEPTH, soft=False):
    """一致を確認したブロックの上に、必要な数だけ積まれているか。使う全ノードのうち、最も低い高さで数える。
    最終化は数日遅れることがあるので、判定には使わない。soft: 足りないときに UNKNOWN ではなく PENDING（CONFIRMED）とする。"""
    n = depth_of(nodes, height); wait = f"。あと約 {(need - n) / 2:.1f} 分" if n < need else ""
    if n < need and soft: r.pending("承認数", f"{n}（必要 {need}）{wait}"); return False
    return r.add(True if n >= need else None, "承認数", f"{n}（必要 {need}）{wait}")

# ---- マークル木（ブロック内のトランザクション）----
def merkle_root(leaves):
    if not leaves: return bytes(32)
    while len(leaves) > 1:
        if len(leaves) % 2: leaves = leaves + leaves[-1:]
        leaves = [sha3(leaves[i], leaves[i + 1]) for i in range(0, len(leaves), 2)]
    return leaves[0]

def legacy_merkle_root(leaves):
    """旧 v1 アグリゲートだけに許されている不完全な計算。一部の葉が結果に反映されないことがある。"""
    v, n = list(leaves), len(leaves)
    while n > 1:
        i = 0
        while i < n:
            new = sha3(v[i], v[i + 1]) if i + 1 < n else sha3(v[i], v[i])
            end = min(len(v), n); v[i // 2:end] = [new] + v[i // 2:end - 1]
            if i + 1 >= n: n += 1
            i += 2
        n //= 2
    return v[0] if v else bytes(32)

def merkle_path_root(leaf, path):
    for p in path:
        s = unhex(p["hash"])
        leaf = sha3(s, leaf) if p["position"] == "left" else sha3(leaf, s)
    return leaf

# ---- パトリシア木（アカウント状態）----
def parse_tree(raw):
    nodes, i = [], 0
    def take(n):
        nonlocal i
        if i + n > len(raw): raise ValueError("証明が途中で切れている")
        i += n; return raw[i - n:i]
    while i < len(raw):
        mark, n = take(1)[0], take(1)[0]
        path = take((n + 1) // 2).hex().upper()[:n]
        if mark == 0xFF: nodes.append(("leaf", path, take(32)))
        elif mark == 0x00:
            mask = int.from_bytes(take(2), "little")
            nodes.append(("branch", path, [take(32) if mask >> k & 1 else None for k in range(16)]))
        else: raise ValueError("不明なノード種別")
    return nodes

def tree_node_hash(node):
    kind, path, val = node
    flag = 0x20 if kind == "leaf" else 0
    enc = f"{flag | 0x10 | int(path[0], 16):02X}{path[1:]}" if len(path) % 2 else f"{flag:02X}{path}"
    return sha3(unhex(enc), val if kind == "leaf" else b"".join(x or bytes(32) for x in val))

def prove_state(key, raw, root):
    """root から key をたどる。戻り値: 葉の値(bytes)=存在 / None=不在の証明 / 例外=証明不成立。"""
    key, want, pos = key.hex().upper(), root, 0
    nodes = parse_tree(raw)
    for idx, node in enumerate(nodes):
        kind, path, val = node; last = idx == len(nodes) - 1
        if tree_node_hash(node) != want: raise ValueError("ノードのハッシュが親と一致しない")
        rest = key[pos:]
        if kind == "leaf":
            if not last: raise ValueError("葉の後に余分なノード")
            return val if rest == path else None       # 別キーの葉に行き着く = 不在
        if not rest.startswith(path):
            if last: return None                       # 枝のパスが食い違う = 不在
            raise ValueError("枝のパス不一致")
        pos += len(path); want = val[int(key[pos], 16)]; pos += 1
        if want is None:
            if last: return None                       # 行き止まり = 不在
            raise ValueError("空リンクの先にノードがある")
    raise ValueError("証明が葉にも行き止まりにも達していない")

def account_state_candidates(a):
    """AccountState を直列化。high value か否かは JSON に無いので両形式を作り、葉の値で決める。"""
    k = a.get("supplementalPublicKeys", {}); mask, keys = 0, b""
    for bit, name in ((1, "linked"), (2, "node"), (4, "vrf")):
        if name in k: mask |= bit; keys += unhex(k[name]["publicKey"])
    voting = k.get("voting", {}).get("publicKeys", [])
    for v in voting: keys += unhex(v["publicKey"]) + u(v["startEpoch"], 4) + u(v["endEpoch"], 4)
    bal = u(len(a["mosaics"]), 2) + b"".join(u(int(m["id"], 16), 8) + u(m["amount"], 8) for m in a["mosaics"])
    head = (u(a.get("version", 1), 2) + unhex(a["address"]) + u(a["addressHeight"], 8) + unhex(a["publicKey"])
            + u(a["publicKeyHeight"], 8) + u(a["accountType"], 1))
    tail = bytes([mask, len(voting)]) + keys
    imp = u(a["importance"], 8) + u(a["importanceHeight"], 8) + b"".join(
        u(x["startHeight"], 8) + u(x["totalFeesPaid"], 8) + u(x["beneficiaryCount"], 4) + u(x["rawScore"], 8)
        for x in a["activityBuckets"])
    return [head + b"\0" + tail + bal, head + b"\1" + tail + imp + bal]

def current_tip(nodes, r):
    """「現在」の下限にする高さ。証明を出すノードの申告ではなく、全ノードに今尋ねた高さの最大値を使う。
    正直なノードが1台でもいれば、それより古い状態は現在の証明として通らない。確認できなければ None。"""
    with r.lock:
        at, tip = r.cache.get("tip", (0, None))
        if tip is not None and time.monotonic() - at < 15: return tip
        def ask(n):
            try: return int(get(n["url"], "/chain/info")["height"])
            except Exception: return None
        with ThreadPoolExecutor(8) as ex: got = list(ex.map(ask, nodes))
        if sum(h is not None for h in got) < QUORUM or any(h is None for n, h in zip(nodes, got) if n.get("req")): return None
        tip = max([h for h in got if h is not None] + [n.get("height", 0) for n in nodes] + [tip or 0])
        r.cache["tip"] = time.monotonic(), tip
        return tip

def prove(nodes, net, r, tree, key, who, load, path, forms):
    """任意の状態を状態ルートまで証明する。戻り値 (JSON または None=不在を証明, 高さ)。証明できなければ None。
    tree: stateHashSubCacheMerkleRoots の番号 / load(url): JSON を返す（無ければ NotFound） / forms(json): 直列化の候補"""
    memo = ("state", tree, key)
    tip = current_tip(nodes, r)
    if tip is None: r.add(None, f"{who}を証明", "現在の高さを必要数のノードから確認できない"); return None
    def use(got, leaf):         # 判定に使った値を控える。最後に same_height で、すべてが同じ高さで成り立つかを確かめる
        job = lambda nodes, q: prove(nodes, net, q, tree, key, who, load, path, forms)
        r.used.setdefault(memo, (job, set()))[1].add((got[1], leaf)); return got
    if memo in r.cache and r.cache[memo][1] >= tip: return use(r.cache[memo], r.cache["leaf", tree, key, r.cache[memo][1]])     # 観測済みの高さより古ければ取り直す
    last = "ノードなし"
    for n in nodes + nodes[:1]:                 # 取得中にブロックが進んだら別ノードでやり直す
        try:
            h0 = int(get(n["url"], "/chain/info")["height"])
            with ThreadPoolExecutor(2) as ex:
                fa, fm = ex.submit(load, n["url"]), ex.submit(get, n["url"], path + "/merkle")
                raw = unhex(fm.result()["raw"])
                try: obj = fa.result()
                except NotFound: obj = None
            root = tree_node_hash(parse_tree(raw)[0])
            for h in range(max(h0, tip), max(h0, tip) + 3):     # tip より前の状態は、正しい証明でも「現在」とは認めない
                try: d = r.cache.get(("block", h)) or verified_block(n["url"], h, net)
                except NotFound: break
                roots = [unhex(x) for x in d["meta"]["stateHashSubCacheMerkleRoots"]]
                if sha3(*roots) != unhex(d["block"]["stateHash"]): raise ValueError("stateHash 不一致")
                if roots[tree] != root: continue
                leaf = prove_state(sha3(key), raw, root)
                if (obj is None) != (leaf is None): raise ValueError("JSON と証明の存在/不在が矛盾")
                if obj is not None and leaf not in [sha3(c) for c in forms(obj)]: raise ValueError("状態ハッシュ不一致")
                same = agree_block(nodes, h, net, r, "状態証明ブロック")
                if not same: return None
                if same["hash"] != d["hash"]: raise ValueError("証明に使ったヘッダが、一致を確認したヘッダと違う")
                r.cache["leaf", tree, key, h] = leaf
                r.cache["proof", tree, key, h] = hx(raw), [hx(x) for x in roots]
                with r.lock:
                    r.cache[memo] = obj, h; at, seen = r.cache["tip"]; r.cache["tip"] = at, max(seen, h)
                return use((obj, h), leaf)
        except Exception as e: last = f"{n['url']}: {type(e).__name__} {e}"
        else: last = f"{n['url']}: 現在の高さ {tip} 以降に、この証明と合うブロックがない（遅れたノードか、古い状態の提示）"
    r.add(None, f"{who}を証明", last)
    return None

def proven_account(nodes, addr, net, r, who="アカウント"):
    """残高を証明する。戻り値 (残高dict, 証明の高さ) または None。"""
    text, known = show(addr), addr in r.state
    def forms(a): return account_state_candidates(a) if unhex(a["address"]) == addr else []
    got = prove(nodes, net, r, 0, addr, f"{who}の状態", lambda url: find(url, f"/accounts/{text}", text)["account"], f"/accounts/{text}", forms)
    if not got: return None
    acc, h = got; r.state[addr] = acc
    if not known: r.add(True, f"{who}の状態を証明", f"{text} 高さ {h} " + ("未使用（不在証明）" if acc is None else "存在証明"))
    return ({} if acc is None else {int(m["id"], 16): int(m["amount"]) for m in acc["mosaics"]}), h

# ---- その他の状態（いずれも (JSON|None, 高さ) または None）----
def ids(v): return u(int(v, 16), 8)

def proven_multisig(nodes, addr, net, r):
    def forms(m):
        if unhex(m["accountAddress"]) != addr: return []
        co, up = m["cosignatoryAddresses"], m["multisigAddresses"]
        return [u(m["version"], 2) + u(m["minApproval"], 4) + u(m["minRemoval"], 4) + addr
                + b"".join(u(len(v), 8) + b"".join(sorted(map(unhex, v))) for v in (co, up))]
    p = f"/account/{show(addr)}/multisig"
    return prove(nodes, net, r, 3, addr, "マルチシグ構成", lambda url: find(url, p, show(addr))["multisig"], p, forms)

def proven_restrictions(nodes, addr, net, r):
    def forms(a):
        if unhex(a["address"]) != addr: return []
        out = u(a["version"], 2) + addr + u(len(a["restrictions"]), 8)
        for x in a["restrictions"]:
            f = x["restrictionFlags"]
            enc = unhex if f & 1 else ids if f & 2 else lambda v: u(v, 2)
            out += u(f, 2) + u(len(x["values"]), 8) + b"".join(map(enc, x["values"]))
        return [out]
    p = f"/restrictions/account/{show(addr)}"
    return prove(nodes, net, r, 6, addr, "アカウント制限", lambda url: find(url, p, show(addr))["accountRestrictions"], p, forms)

def proven_mosaic(nodes, m, net, r):
    def forms(q):
        return [u(q["version"], 2) + u(m, 8) + u(q["supply"], 8) + u(q["startHeight"], 8) + unhex(q["ownerAddress"])
                + u(q["revision"], 4) + u(q["flags"], 1) + u(q["divisibility"], 1) + u(q["duration"], 8)] if int(q["id"], 16) == m else []
    p = f"/mosaics/{m:016X}"
    return prove(nodes, net, r, 2, u(m, 8), "モザイク定義", lambda url: find(url, p, p.split("/")[-1])["mosaic"], p, forms)

def proven_mosaic_rule(nodes, m, addr, net, r):
    """addr=None なら全体ルール、指定すればそのアドレスの値。"""
    key = sha3(u(m, 8), addr or bytes(24))
    def forms(e):
        if int(e["mosaicId"], 16) != m or (e["entryType"] == 1) != (addr is None): return []
        if addr is not None and unhex(e["targetAddress"]) != addr: return []
        rows = sorted(e["restrictions"], key=lambda x: int(x["key"]))
        out = u(e["version"], 2) + u(e["entryType"], 1) + u(m, 8) + (addr or b"") + u(len(rows), 1)
        for x in rows:
            q = x.get("restriction")
            out += u(x["key"], 8) + (ids(q["referenceMosaicId"]) + u(q["restrictionValue"], 8) + u(q["restrictionType"], 1) if q else u(x["value"], 8))
        return [out]
    p = f"/restrictions/mosaic/{hx(key)}"
    return prove(nodes, net, r, 7, key, "モザイク制限", lambda url: find(url, p, p.split("/")[-1])["mosaicRestrictionEntry"], p, forms)

def proven_hash_lock(nodes, h, net, r):
    p = f"/lock/hash/{hx(h)}"
    def forms(k): return [u(k["version"], 2) + unhex(k["ownerAddress"]) + ids(k["mosaicId"]) + u(k["amount"], 8)
                          + u(k["endHeight"], 8) + u(k["status"], 1) + h]
    def load(url):                      # 使用済みは REST に残るが、状態木からは消えている
        k = find(url, p, p.split("/")[-1])["lock"]
        if k["status"] == 1: raise NotFound(p)
        return k
    return prove(nodes, net, r, 4, h, "ハッシュロック", load, p, forms)

def lock_forms(k, secret, to):
    if unhex(k["secret"]) != secret or unhex(k["recipientAddress"]) != to: return []
    return [u(k["version"], 2) + unhex(k["ownerAddress"]) + ids(k["mosaicId"]) + u(k["amount"], 8) + u(k["endHeight"], 8)
            + u(k["status"], 1) + u(k["hashAlgorithm"], 1) + secret + to]

def proven_secret_lock(nodes, secret, to, net, r):
    key = sha3(secret, to); p = f"/lock/secret/{hx(key)}"
    forms = lambda k: lock_forms(k, secret, to)
    def load(url):
        k = find(url, p, p.split("/")[-1])["lock"]
        if k["status"] == 1: raise NotFound(p)
        return k
    return prove(nodes, net, r, 5, key, "シークレットロック", load, p, forms)

def proven_metadata(nodes, source, target, key, kind, tid, net, r):
    """kind: 0=アカウント 1=モザイク 2=ネームスペース。tid はモザイク/ネームスペースのID（アカウントなら0）"""
    k = sha3(source, target, u(key, 8), u(tid, 8), u(kind, 1)); p = f"/metadata/{hx(k)}"
    def forms(e):
        v = unhex(e["value"])
        if (unhex(e["sourceAddress"]), unhex(e["targetAddress"]), int(e["scopedMetadataKey"], 16), int(e["targetId"], 16), e["metadataType"]) != (source, target, key, tid, kind): return []
        return [u(e["version"], 2) + source + target + u(key, 8) + u(tid, 8) + u(kind, 1) + u(len(v), 2) + v]
    return prove(nodes, net, r, 8, k, "メタデータ", lambda url: find(url, p, p.split("/")[-1])["metadataEntry"], p, forms)

def prefetch(nodes, r, jobs):
    """互いに独立した証明を並列に取り、結果を r.cache に置く。失敗したものは、後で順番に取り直される。
    jobs: 関数(nodes, report) のリスト。最初に使うノードをずらして負荷を分ける。"""
    subs = []
    def run(i_job):
        i, job = i_job; q = Report(); q.cache, q.lock = r.cache, r.lock; subs.append(q); k = i % len(nodes)
        try: job(nodes[k:] + nodes[:k], q)
        except Exception: pass
    with ThreadPoolExecutor(6) as ex: list(ex.map(run, enumerate(jobs)))
    r.rows += dict.fromkeys(x for q in subs for x in q.rows if x[1].startswith("状態証明ブロック") and x[0] == "PASS")

def finish(nodes, r):
    """判定の最後に必ず通る。状態の証明を使ったかどうかに関係なく、時刻の期限を見直す。"""
    try: same_height(nodes, r)
    finally: r.recheck()

def same_height(nodes, r, tries=3):
    """判定に使ったすべての状態が、ある一つのブロックで同時に成り立つかを確かめる。
    高さがばらばらなら全部を取り直し、同じ高さでそろい、使った値と変わっていないことを求める。"""
    name = "使った状態が一つの高さで成り立つ"
    if not r.used: r.recheck(); return
    seen = {m: {leaf for _, leaf in v} for m, (_, v) in r.used.items()}
    if any(len(v) > 1 for v in seen.values()): r.add(None, name, "検証中に状態が変わった。もう一度実行する"); return
    hs = {h for _, v in r.used.values() for h, _ in v}
    def settled(note=""): H = hs.pop(); r.add(True, name, f"高さ {H}{note}"); r.recheck(H)      # 値は同じでも、期限までの残りは減っている
    if len(hs) == 1: settled(); return
    for _ in range(tries):
        subs = []; base = {k: v for k, v in r.cache.items() if k[0] == "block"}; base["tip"] = 0, r.cache["tip"][1]
        lock = threading.RLock()
        def run(i_job):
            i, (memo, (job, _)) = i_job; q = Report(); q.cache, q.lock = base, lock; k = i % len(nodes)
            try: job(nodes[k:] + nodes[:k], q)
            except Exception: pass
            subs.append((memo, q.used.get(memo, (None, set()))[1]))
        with ThreadPoolExecutor(6) as ex: list(ex.map(run, enumerate(r.used.items())))
        r.cache["tip"] = 0, base["tip"][1]; now = dict(subs)
        if any(len(v) != 1 for v in now.values()): continue
        if any({leaf for _, leaf in now[m]} != seen[m] for m in seen): r.add(None, name, "検証中に状態が変わった。もう一度実行する"); return
        hs = {h for v in now.values() for h, _ in v}
        if len(hs) == 1: settled("（取り直して照合）"); return
    r.add(None, name, "同じ高さでそろえられなかった。もう一度実行する")

def account_jobs(net, addrs):
    out = []
    for a in dict.fromkeys(addrs):
        out += [lambda n, q, a=a: proven_account(n, a, net, q), lambda n, q, a=a: proven_multisig(n, a, net, q),
                lambda n, q, a=a: proven_restrictions(n, a, net, q)]
    return out

def mosaic_jobs(net, mosaics):
    out = []
    for m in {m for m in mosaics if m != net["xym"] and not m >> 63}:
        out += [lambda n, q, m=m: proven_mosaic(n, m, net, q), lambda n, q, m=m: proven_mosaic_rule(n, m, None, net, q)]
    return out

# ---- ネームスペース ----
def namespace_path(name):
    """'foo.bar' -> [root の id, 子の id]"""
    out = []
    for part in name.lower().split("."):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", part): raise ValueError(f"ネームスペース名が不正: {name}")
        out.append(int.from_bytes(sha3(u(out[-1] if out else 0, 8), part.encode())[:8], "little") | 1 << 63)
    if len(out) > 3: raise ValueError("ネームスペースは3階層まで")
    return out

def proven_alias(nodes, net, r, nid=None, path=None):
    """現在のリンク先。戻り値 dict(kind, value, owner, left=残りブロック) / None=解決できない。"""
    who = f"ネームスペース {nid or path[-1]:016X}"
    if path is None:
        for n in nodes:
            try:
                q = find(n["url"], f"/namespaces/{nid:016X}", f"{nid:016X}")["namespace"]
                path = [int(q[f"level{i}"], 16) for i in range(q["depth"])]; break
            except NotFound: continue
            except Exception: continue
        if not path or path[-1] != nid: r.add(None, who, "見つからない"); return None
    root = path[0]
    def load(url):
        rows, page = [], 1
        while True:
            got = [x["namespace"] for x in get(url, f"/namespaces?level0={root:016X}&pageSize=100&pageNumber={page}")["data"]]
            rows += got; page += 1
            if len(got) < 100: break
        if not rows: raise NotFound(root)
        start = max(int(x["startHeight"]) for x in rows)
        return [x for x in rows if int(x["startHeight"]) == start]
    def levels(x): return [int(x[f"level{i}"], 16) for i in range(x["depth"])]
    def alias(x):
        a = x["alias"]; t = a.get("type", 0)
        return u(t, 1) + (ids(a["mosaicId"]) if t == 1 else unhex(a["address"]) if t == 2 else b"")
    def forms(rows):
        top = [x for x in rows if x["depth"] == 1]
        if len(top) != 1: return []
        kids = sorted((x for x in rows if x["depth"] > 1), key=levels); a = top[0]
        if any(levels(x)[0] != root for x in rows): return []
        return [u(a["version"], 2) + u(root, 8) + unhex(a["ownerAddress"]) + u(a["startHeight"], 8) + u(a["endHeight"], 8) + alias(a)
                + u(len(kids), 8) + b"".join(u(x["depth"] - 1, 1) + b"".join(u(v, 8) for v in levels(x)[1:]) + alias(x) for x in kids)]
    got = prove(nodes, net, r, 1, u(root, 8), who, load, f"/namespaces/{root:016X}", forms)
    if not got: return None
    rows, h = got; hit = [x for x in rows or [] if levels(x) == path]
    if not hit: r.add(False, who, "登録されていない（不在を証明）"); return None
    top = next(x for x in rows if x["depth"] == 1); left = int(top["endHeight"]) - h
    if left <= 0: r.add(False, who, "有効期限切れ"); return None
    r.until(f"{who} の期限", int(top["endHeight"]), 86400)
    a = hit[0]["alias"]; t = a.get("type", 0)
    if not t: r.add(False, who, "リンク先が設定されていない"); return None
    out = dict(kind="mosaic" if t == 1 else "address", value=int(a["mosaicId"], 16) if t == 1 else unhex(a["address"]),
               owner=unhex(top["ownerAddress"]), left=left)
    r.add(True, f"{who} の現在のリンク先を証明", show(out["value"]) if t == 2 else f"{out['value']:016X}")
    if left < 86400: r.add(None, f"{who} の期限", f"残り約 {left * 30 / 86400:.1f} 日。失効後に別人が取得しうる")
    return out

def proven_alias_owner(nodes, nid, net, r):
    """ネームスペースの所有者。リンク先がなくてもよい。"""
    q = Report(); q.cache, q.lock, q.used, q.limits = r.cache, r.lock, r.used, r.limits
    proven_alias(nodes, net, q, nid)
    for (kind, tree, key), v in [(k, v) for k, v in list(r.cache.items()) if isinstance(k, tuple) and len(k) == 3]:
        if tree == 1 and v[0]:
            for x in v[0]:
                if int(x[f"level{x['depth'] - 1}"], 16) == nid and int(x["endHeight"]) > v[1]:
                    r.until(f"ネームスペース {nid:016X} の期限", int(x["endHeight"])); return unhex(x["ownerAddress"])
    return None

def resolved_at(nodes, net, r, blk, kind, raw, source):
    """承認された時点のリンク先を、ブロックの receiptsHash まで証明する。source=(tx番号, inner番号)"""
    height = int(blk["block"]["height"]); what = "address" if kind == "address" else "mosaic"
    size, code = (24, 0xF143) if kind == "address" else (8, 0xF243)
    want = hx(raw) if kind == "address" else f"{int.from_bytes(raw, 'little'):016X}"
    enc = unhex if kind == "address" else ids
    last = "解決の記録がない"
    for n in nodes:
        try:
            rows = [x["statement"] for x in get(n["url"], f"/statements/resolutions/{what}?height={height}&pageSize=100")["data"]]
            for s in rows:
                if s["unresolved"].upper() != want or int(s["height"]) != height: continue
                ent = [((e["source"]["primaryId"], e["source"]["secondaryId"]), enc(e["resolved"])) for e in s["resolutionEntries"]]
                leaf = sha3(u(1, 2), u(code, 2), raw, *[u(a, 4) + u(b, 4) + v for (a, b), v in ent])
                path = get(n["url"], f"/blocks/{height}/statements/{hx(leaf)}/merkle")["merklePath"]
                if merkle_path_root(leaf, path) != unhex(blk["block"]["receiptsHash"]): raise ValueError("receiptsHash と不一致")
                usable = [v for src, v in ent if src <= source]
                if not usable: raise ValueError("該当する時点の解決がない")
                v = usable[-1]
                r.add(True, "承認時点のリンク先を証明", f"{want} -> " + (show(v) if size == 24 else f"{int.from_bytes(v, 'little'):016X}"))
                return v if size == 24 else int.from_bytes(v, "little")
        except Exception as e: last = f"{type(e).__name__} {e}"
    r.add(None, "承認時点のリンク先を証明", f"{want}: {last}")
    return None

def alias_id(a): return f"{int.from_bytes(a[1:9], 'little'):016X}"

def alias_refs(x):
    """inner が使うネームスペース（承認時に解決されるもの）。承認前なら持ち主がリンク先を変えられる。"""
    if x["type"] == TRANSFER:
        return [alias_id(a) for a in [x.get("to_alias", x["to"])] if a[0] & 1] + x.get("mosaic_aliases", [f"{m:016X}" for m, _ in x["mosaics"] if m >> 63])
    b = x.get("body")
    if b is None: return ["解読できない型"]
    out = []
    for k, v in b.items():
        vs = v if isinstance(v, list) else [v]
        if "ddress" in k or x["type"] == 0x4150 and isinstance(v, list): out += [alias_id(a) for a in vs if isinstance(a, bytes) and a[0] & 1]
        if "osaicId" in k or x["type"] == 0x4250 and isinstance(v, list): out += [m for m in vs if int(m, 16) >> 63]
    return out

def resolve_inner(t, net, resolver):
    """inner の alias を実体に置き換える。resolver(kind, raw, i) は解決できなければ None。"""
    for i, x in enumerate(t["inner"]):
        if x["type"] != TRANSFER: continue
        if x["to"][0] & 1:
            v = resolver("address", x["to"], i)
            if v: x["to_alias"], x["to"] = x["to"], v
        x["mosaic_aliases"] = [f"{m:016X}" for m, _ in x["mosaics"] if m >> 63]
        x["mosaics"] = [((resolver("mosaic", u(m, 8), i) or m) if m >> 63 else m, a) for m, a in x["mosaics"]]

# ---- 誰の署名で動くか（マルチシグ）----
def check_signers(nodes, t, net, r, me=None):
    """署名者の構成を証明して必要署名を判定する。戻り値は、成立までに少なくともあと何人の連署が付くか（サイズと人数の再判定に使う）。"""
    adr = lambda k: address_of(k, net["id"]); signed = {adr(t["pub"])} | {adr(k) for (k, _), ok in zip(t["cosigs"], t["cosig_ok"]) if ok}
    tree, bad = {}, []
    def load(a, depth=0):
        if a in tree or bad: return
        got = proven_multisig(nodes, a, net, r)
        if got is None or depth > 3: bad.append(a); return
        m = got[0]; tree[a] = m if m and m["cosignatoryAddresses"] else None
        if tree[a]:
            r.info("マルチシグ口座", f"{show(a)} は {m['minApproval']}-of-{len(m['cosignatoryAddresses'])}（変更には {m['minRemoval']}）")
            for c in m["cosignatoryAddresses"]: load(unhex(c), depth + 1)
    needs = []                          # (必要なアドレス, 必要数の選び方)
    for x in t["inner"]:
        op = "minApproval"; extra = []
        if x["type"] == 0x4155 and "body" in x:
            b = x["body"]; extra = b["addressAdditions"]
            if b["addressDeletions"]: op = "max" if extra else "minRemoval"
        needs += [(adr(x["pub"]), op)] + [(a, op) for a in extra]
        if any(a[0] & 1 for a in extra): bad.append(extra[0])
    for a, _ in needs + [(adr(t["pub"]), "")]: load(a)
    if bad: r.add(None, "必要署名", "マルチシグ構成を証明できず、判定できない"); return 0
    def leaves(a): return {a} if not tree[a] else set().union(*[leaves(unhex(c)) for c in tree[a]["cosignatoryAddresses"]])
    def ok(a, op, who):
        m = tree[a]
        if not m: return a in who
        need = max(m["minApproval"], m["minRemoval"]) if op == "max" else m[op]
        return sum(ok(unhex(c), op, who) for c in m["cosignatoryAddresses"]) >= need
    outer = adr(t["pub"])
    if tree[outer]: r.add(False, "外側の署名者", f"{show(outer)} はマルチシグ口座。自分では発行できない"); return 0
    if t["type"] in (AGG_C, AGG_B):
        extra = signed - set().union(*[leaves(a) for a, _ in needs]) if needs else set()
        if extra: r.add(False, "余計な署名", "無関係な署名があると拒否される: " + ", ".join(map(show, extra)))
    lack = [(a, op) for a, op in needs if not ok(a, op, signed)]
    if not lack: r.add(True, "必要署名", "マルチシグの必要数を含めてそろっている"); return 0
    elif me and me not in signed and all(ok(a, op, signed | {me}) for a, op in lack):
        r.add(True, "自分以外の必要署名", "そろっている"); r.info("あなたの連署待ち", "署名すると、下記の内容すべてに同意して成立する")
    else: r.add(None, "必要署名", "不足: " + ", ".join(sorted({f"{show(a)}（{'マルチシグ' if tree[a] else '本人'}）" for a, _ in lack})))
    # 足りない連署の最少人数。少ない人数から総当たりし、多すぎるときは、不足と確かめた人数の次を下限として返す
    rest = sorted(set().union(*[leaves(a) for a, _ in lack]) - signed); tried = 0
    for n in range(1, len(rest) + 1):
        for who in itertools.combinations(rest, n):
            if all(ok(a, op, signed | set(who)) for a, op in lack): return n
            tried += 1
            if tried >= 20000: return n
    return max(1, len(rest))

# ---- 制限で拒否されないか ----
def allowed(entry, flag, value):
    """entry: AccountRestrictions(JSON) / flag: BLOCK を除いた種別 / value: JSON と同じ表記"""
    for x in (entry or {}).get("restrictions", []):
        if x["restrictionFlags"] & ~0x8000 != flag or not x["values"]: continue
        vals = [v.upper() if isinstance(v, str) else v for v in x["values"]]
        return (value in vals) != bool(x["restrictionFlags"] & 0x8000)
    return True

def rule_ok(kind, rule, value):
    if value == 2 ** 64 - 1: return kind == 2           # 値が未設定なら NE だけが成立
    return {1: value == rule, 2: value != rule, 3: value < rule, 4: value <= rule, 5: value > rule, 6: value >= rule}.get(kind, False)

def check_operation(nodes, net, r, sender, types):
    got = proven_restrictions(nodes, sender, net, r)
    if got:
        bad = [x for x in types if not allowed(got[0], 0x4004, x)]
        if got[0]: r.add(not bad, "送信者の操作制限", f"{show(sender)} " + ("禁止: " + ", ".join(f"0x{x:04X}" for x in bad) if bad else "問題なし"))

def check_transfer_rules(nodes, net, r, sender, to, mosaics):
    """アドレス制限・モザイク制限・移転可否・期限。sender=None なら受け手側だけを見る。"""
    found = False
    for who, a, other, flag in (("宛先の受取制限", to, sender, 0x0001), ("送信者の送金先制限", sender, to, 0x4001)):
        if a is None: continue
        got = proven_restrictions(nodes, a, net, r)
        if not got: continue
        if got[0] and a != other:
            if other is None:
                if any(x["restrictionFlags"] & 0x7FFF == 1 for x in got[0]["restrictions"]): r.add(None, who, "送り手を限定している。--me を付けて確認する")
            elif not allowed(got[0], flag, hx(other)): found = r.add(False, who, f"{show(a)} が {show(other)} を拒否") is False
        if got[0] and flag == 1:
            for m in mosaics:
                if not allowed(got[0], 0x0002, f"{m:016X}"): found = r.add(False, who, f"{show(a)} がモザイク {m:016X} を拒否") is False
    for m in mosaics:
        if m == net["xym"]: continue
        if m >> 63: r.add(None, "モザイクの別名", f"{m:016X} が未解決"); continue
        got = proven_mosaic(nodes, m, net, r)
        if not got: continue
        q, h = got
        if q is None: r.add(False, f"モザイク {m:016X}", "存在しない（不在を証明）"); continue
        f, owner, dur = q["flags"], unhex(q["ownerAddress"]), int(q["duration"])
        r.info(f"モザイク {m:016X}", f"XYM ではない。発行者 {show(owner)} divisibility={q['divisibility']} flags={f}")
        if dur: r.until(f"モザイク {m:016X}", int(q["startHeight"]) + dur, 2880)
        if dur and int(q["startHeight"]) + dur <= h: r.add(False, f"モザイク {m:016X}", "有効期限切れ")
        elif dur and int(q["startHeight"]) + dur - h < 2880: r.add(None, f"モザイク {m:016X}", "まもなく期限切れ")
        if not f & 2 and owner not in (sender, to): r.add(None if sender is None else False, f"モザイク {m:016X}", "発行者との間でしか移転できない")
        if f & 8: r.add(None, "回収可能モザイク", "発行者が後から取り上げられる")
        glob = proven_mosaic_rule(nodes, m, None, net, r)
        if not glob or glob[0] is None: continue
        for x in glob[0]["restrictions"]:
            q = x["restriction"]; ref = int(q["referenceMosaicId"], 16) or m; key = int(x["key"])
            for who, a in (("送信者", sender), ("宛先", to)):
                if a is None: continue
                e = proven_mosaic_rule(nodes, ref, a, net, r)
                if not e: continue
                value = next((int(y["value"]) for y in (e[0] or {}).get("restrictions", []) if int(y["key"]) == key), 2 ** 64 - 1)
                r.add(rule_ok(q["restrictionType"], int(q["restrictionValue"]), value), f"モザイク制限（{who}）", f"{m:016X} {show(a)}")
    if not found: r.info("アカウント制限", f"{show(to)} への送金を拒む制限は証明した範囲にない")

# ---- 送金以外の本体 ----
# 種類: 数字=整数のbyte長, h8=16進表記の整数, bN=固定長バイト列（名前は REST の JSON と同じ）
FIELDS = {
    0x414C: "linkedPublicKey:b32 linkAction:1", 0x424C: "linkedPublicKey:b32 linkAction:1", 0x4243: "linkedPublicKey:b32 linkAction:1",
    0x4143: "linkedPublicKey:b32 startEpoch:4 endEpoch:4 linkAction:1",
    0x4148: "mosaicId:h8 amount:8 duration:8 hash:b32",
    0x4152: "recipientAddress:b24 secret:b32 mosaicId:h8 amount:8 duration:8 hashAlgorithm:1",
    0x414D: "id:h8 duration:8 nonce:4 flags:1 divisibility:1", 0x424D: "mosaicId:h8 delta:8 action:1",
    0x434D: "sourceAddress:b24 mosaicId:h8 amount:8",
    0x424E: "namespaceId:h8 address:b24 aliasAction:1", 0x434E: "namespaceId:h8 mosaicId:h8 aliasAction:1",
    0x4151: "mosaicId:h8 referenceMosaicId:h8 restrictionKey:h8 previousRestrictionValue:8 newRestrictionValue:8 previousRestrictionType:1 newRestrictionType:1",
    0x4251: "mosaicId:h8 restrictionKey:h8 previousRestrictionValue:8 newRestrictionValue:8 targetAddress:b24",
}
META = {0x4144: "", 0x4244: "targetMosaicId", 0x4344: "targetNamespaceId"}
NAMES = {0x4154: "Transfer", 0x4148: "HashLock", 0x4152: "SecretLock", 0x4252: "SecretProof", 0x4144: "AccountMetadata",
         0x4244: "MosaicMetadata", 0x4344: "NamespaceMetadata", 0x414D: "MosaicDefinition", 0x414E: "NamespaceRegistration",
         0x4151: "MosaicGlobalRestriction", 0x4251: "MosaicAddressRestriction", **DANGEROUS}

def encode_body(j):
    """REST の JSON → 本体のバイト列。誤りがあればハッシュが合わなくなるので、ここで検査はしない。"""
    t = j["type"]; s2 = lambda v: (int(v) & 0xFFFF).to_bytes(2, "little")
    if t == TRANSFER: return transfer_body(j)
    if t in FIELDS:
        out = b""
        for f in FIELDS[t].split():
            name, k = f.split(":"); v = j[name]
            out += ids(v) if k == "h8" else unhex(v) if k[0] == "b" else u(v, int(k))
        return out
    if t in META:
        v = unhex(j.get("value", ""))
        return unhex(j["targetAddress"]) + ids(j["scopedMetadataKey"]) + (ids(j[META[t]]) if META[t] else b"") + s2(j["valueSizeDelta"]) + u(len(v), 2) + v
    if t == 0x4252:
        v = unhex(j["proof"]); return unhex(j["recipientAddress"]) + unhex(j["secret"]) + u(len(v), 2) + u(j["hashAlgorithm"], 1) + v
    if t == 0x414E:
        v = j["name"].encode(); root = j["registrationType"] == 0
        return (u(j["duration"], 8) if root else ids(j["parentId"])) + ids(j["id"]) + u(j["registrationType"], 1) + u(len(v), 1) + v
    if t == 0x4155:
        a, b = j["addressAdditions"], j["addressDeletions"]
        return bytes([j["minRemovalDelta"] & 255, j["minApprovalDelta"] & 255, len(a), len(b)]) + bytes(4) + b"".join(map(unhex, a + b))
    if t in (0x4150, 0x4250, 0x4350):
        a, b = j["restrictionAdditions"], j["restrictionDeletions"]
        enc = {0x4150: unhex, 0x4250: ids, 0x4350: s2}[t]
        return u(j["restrictionFlags"], 2) + bytes([len(a), len(b)]) + bytes(4) + b"".join(map(enc, a + b))
    raise Unsupported(f"type 0x{t:04X}")

def decode_body(t, b):
    """本体のバイト列 → 表示と判定に使う dict。長さが合わなければ例外。"""
    i = 0
    def take(n):
        nonlocal i
        if i + n > len(b): raise ValueError("本体が短い")
        i += n; return b[i - n:i]
    num = lambda n, signed=False: int.from_bytes(take(n), "little", signed=signed)
    hid = lambda: f"{num(8):016X}"
    if t in FIELDS:
        d = {}
        for f in FIELDS[t].split():
            name, k = f.split(":"); d[name] = hid() if k == "h8" else take(int(k[1:])) if k[0] == "b" else num(int(k))
    elif t in META:
        d = dict(targetAddress=take(24), scopedMetadataKey=hid())
        if META[t]: d[META[t]] = hid()
        d["valueSizeDelta"] = num(2, True); d["value"] = take(num(2))
    elif t == 0x4252:
        d = dict(recipientAddress=take(24), secret=take(32)); n = num(2); d["hashAlgorithm"] = num(1); d["proof"] = take(n)
    elif t == 0x414E:
        first = take(8); d = dict(id=hid(), registrationType=num(1)); d["name"] = take(num(1)).decode("utf-8", "replace")
        d["duration" if d["registrationType"] == 0 else "parentId"] = int.from_bytes(first, "little")
    elif t == 0x4155:
        d = dict(minRemovalDelta=num(1, True), minApprovalDelta=num(1, True)); a, c = num(1), num(1)
        if any(take(4)): raise ValueError("予約領域が不正")
        d["addressAdditions"] = [take(24) for _ in range(a)]; d["addressDeletions"] = [take(24) for _ in range(c)]
    elif t in (0x4150, 0x4250, 0x4350):
        d = dict(restrictionFlags=num(2)); a, c = num(1), num(1)
        if any(take(4)): raise ValueError("予約領域が不正")
        one = {0x4150: lambda: take(24), 0x4250: hid, 0x4350: lambda: num(2)}[t]
        d["restrictionAdditions"] = [one() for _ in range(a)]; d["restrictionDeletions"] = [one() for _ in range(c)]
    else: return None
    if i != len(b): raise ValueError("本体に余分なデータ")
    return d

def describe(d):
    def f(v):
        if isinstance(v, list): return "[" + ", ".join(map(f, v)) + "]"
        if isinstance(v, bytes): return show(v) if len(v) == 24 and not v[0] & 1 else hx(v)
        return str(v)
    return ", ".join(f"{k}=" + ("（秘密。表示しない）" if k == "proof" else f(v)) for k, v in d.items())

def holds_secret(t, r):
    """SecretProof を含むなら記録して True。中の proof は交換の秘密なので、検証・表示・保存・再送のどれも行わない。"""
    if not any(x["type"] == SECRET_PROOF for x in t["inner"]): return False
    r.add(None, "秘密を含む payload", "SecretProof が入っている。扱わずに止める。まだ公開していない秘密なら、会話・ログ・コマンド履歴に残った時点で漏れたものとみなす。承認後の確認は、payload ではなくハッシュを tx に渡す")
    return True

# ---- トランザクション: バイナリの解読 ----
def parse_transfer_body(b):
    if len(b) < 32: raise ValueError("Transfer body が短い")
    msg_n, mos_n = int.from_bytes(b[24:26], "little"), b[26]
    if any(b[27:32]) or len(b) != 32 + 16 * mos_n + msg_n: raise ValueError("Transfer body の長さ/予約領域が不正")
    mos = [struct.unpack_from("<QQ", b, 32 + 16 * i) for i in range(mos_n)]
    return dict(to=b[:24], mosaics=mos, message=b[32 + 16 * mos_n:])

def parse_tx(p, net):
    """署名済み payload を解読し、署名・連署・ハッシュまで計算する。"""
    if len(p) < 128 or int.from_bytes(p[:4], "little") != len(p) or any(p[4:8]) or any(p[104:108]):
        raise ValueError("size または予約領域が不正")
    t = dict(size=len(p), sig=p[8:72], pub=p[72:104], version=p[108], network=p[109], inner=[], cosigs=[])
    t["type"], t["fee"], t["deadline"] = struct.unpack_from("<HQQ", p, 110)
    end = len(p)
    if t["type"] in (AGG_C, AGG_B):
        n = int.from_bytes(p[160:164], "little"); q = p[168:168 + n]; cos = p[168 + n:]
        if len(p) < 168 or len(q) != n or any(p[164:168]) or len(cos) % 104 \
                or any(any(cos[j:j + 8]) for j in range(0, len(cos), 104)): raise ValueError("aggregate の長さが不正")
        end = 164 if t["version"] >= 3 else 160
        leaves, padded, i = [], [], 0
        while i < n:
            s = int.from_bytes(q[i:i + 4], "little"); e = q[i:i + s]; pad = -s % 8
            if s < 48 or len(e) != s or i + s + pad > n or any(e[4:8]) or any(e[40:44]) or any(q[i + s:i + s + pad]):
                raise ValueError("embedded の長さ/予約領域が不正")
            x = dict(pub=e[8:40], version=e[44], network=e[45], type=int.from_bytes(e[46:48], "little"))
            if x["type"] == TRANSFER: x.update(parse_transfer_body(e[48:]))
            else: x["body"] = decode_body(x["type"], e[48:])
            leaves.append(sha3(e)); padded.append(sha3(e, bytes(pad))); t["inner"].append(x); i += s + pad
        # 旧 v1 には、葉のハッシュにパディングを含めたものがある
        t["inner_ok"] = merkle_root(leaves) == p[128:160] or t["version"] == 1 and merkle_root(padded) == p[128:160]
        if not t["inner_ok"] and t["version"] == 1 and p[128:160] in (legacy_merkle_root(leaves), legacy_merkle_root(padded)):
            t["inner_ok"] = None        # ネットワークは受理するが、inner すべてを保護しているとは言えない
        t["cosigs"] = [(c[8:40], c[40:104]) for c in (cos[j:j + 104] for j in range(0, len(cos), 104))]
    elif t["type"] == TRANSFER:
        t["inner"] = [dict(pub=t["pub"], version=t["version"], network=t["network"], type=TRANSFER, **parse_transfer_body(p[128:]))]
    else:
        t["inner"] = [dict(pub=t["pub"], version=t["version"], network=t["network"], type=t["type"], body=decode_body(t["type"], p[128:]))]
    seed = unhex(net["seed"])
    t["hash"] = sha3(t["sig"], t["pub"], seed, p[108:end])
    t["sig_ok"] = ed_verify(t["pub"], seed + p[108:end], t["sig"])
    t["cosig_ok"] = [ed_verify(k, t["hash"], s) for k, s in t["cosigs"]]
    t["component"] = sha3(t["hash"], *[k for k, _ in t["cosigs"]]) if t["cosigs"] else t["hash"]
    return t

# ---- REST の JSON から payload を復元 ----
class Unsupported(Exception): pass

def transfer_body(j):
    msg, mos = unhex(j.get("message", "")), j.get("mosaics", [])
    return (unhex(j["recipientAddress"]) + u(len(msg), 2) + u(len(mos), 1) + bytes(5)
            + b"".join(u(int(m["id"], 16), 8) + u(m["amount"], 8) for m in mos) + msg)

def rebuild(j):
    if j["type"] in (AGG_C, AGG_B):
        q = b""
        for w in j["transactions"]:
            x = w["transaction"]
            e = unhex(x["signerPublicKey"]) + bytes(4) + bytes([x["version"], x["network"]]) + u(x["type"], 2) + encode_body(x)
            e = u(len(e) + 8, 4) + bytes(4) + e
            q += e + bytes(-len(e) % 8)
        body = unhex(j["transactionsHash"]) + u(len(q), 4) + bytes(4) + q + b"".join(
            u(c["version"], 8) + unhex(c["signerPublicKey"]) + unhex(c["signature"]) for c in j["cosignatures"])
    else: body = encode_body(j)
    p = (bytes(4) + unhex(j["signature"]) + unhex(j["signerPublicKey"]) + bytes(4)
         + bytes([j["version"], j["network"]]) + u(j["type"], 2) + u(j["maxFee"], 8) + u(j["deadline"], 8) + body)
    return u(len(p) + 4, 4) + p

# ---- 内容の検証 ----
def mosaic_id(v, net): return net["xym"] if v == XYM_ALIAS else v

# 公式 schema（catbuffer/schemas/symbol）にあるバージョン。これ以外は形式も意味も分からない
VERSIONS = {**{k: (1,) for k in [TRANSFER, *NAMES]}, AGG_C: (1, 2, 3), AGG_B: (1, 2, 3)}

COSIG_SIZE = 104        # 連署1件が増やす byte 数（version 8 + 公開鍵 32 + 署名 64）

def check_acceptable(t, r, soft=False):
    """未承認の取引を、いまの mainnet が形式の上で受理するか。catapult の検査と mainnet の設定値に合わせている。
    soft: 監視用に控えるだけのとき。受理されなくても FAIL にせず、再送できないとだけ伝える。"""
    bad = []
    if t["type"] in (AGG_C, AGG_B):
        keys = [t["pub"]] + [k for k, _ in t["cosigs"]]
        if t["version"] in (1, 2): bad.append(f"Aggregate v{t['version']} は、高さ 4759100 以降は受理されない（v3 だけ）")
        if not 1 <= len(t["inner"]) <= 100: bad.append(f"inner が {len(t['inner'])} 件（1〜100）")
        if len(keys) > 25: bad.append(f"署名者が {len(keys)} 人（25人まで）")
        if len(set(keys)) < len(keys): bad.append("同じ署名者が重複している")
    for x in t["inner"]:
        if x["type"] != TRANSFER: continue
        ms = [m for m, _ in x["mosaics"]]
        if any(a >= b for a, b in zip(ms, ms[1:])): bad.append("モザイクがID順に並んでいないか、重複している")
        if len(x["message"]) > 1024: bad.append(f"メッセージが {len(x['message'])} byte（1024まで）")
    why = "; ".join(dict.fromkeys(bad))
    if soft and bad: r.add(None, "再送できない形式", why + "。監視のためだけに控える")
    else: r.add(not bad, "ネットワークが受理する形式", why)

def check_header(t, net, r):
    r.add(t["network"] == net["id"], "ネットワーク", f"0x{t['network']:02X}")
    r.add(t["sig_ok"], "外側の署名", "署名者 " + show(address_of(t["pub"], net["id"])))

def check_structure(t, net, r):
    odd = [(k, v) for k, v in dict.fromkeys([(t["type"], t["version"])] + [(x["type"], x["version"]) for x in t["inner"]]) if v not in VERSIONS.get(k, ())]
    nested = t["type"] in (AGG_C, AGG_B) and any(x["type"] in (AGG_C, AGG_B) for x in t["inner"])
    r.add(None if odd or nested else True, "型とバージョン", "; ".join(f"{NAMES.get(k, {TRANSFER: 'Transfer', AGG_C: 'AggregateComplete', AGG_B: 'AggregateBonded'}.get(k, f'型 0x{k:04X}'))} v{v} は公式 schema にない" for k, v in odd)
          + ("Aggregate の中に Aggregate がある" if nested else ""))
    r.add(t["network"] == net["id"] and all(x["network"] == net["id"] for x in t["inner"]), "ネットワーク", f"0x{t['network']:02X}")
    r.add(t["sig_ok"], "外側の署名", "署名者 " + show(address_of(t["pub"], net["id"])))
    if t["type"] in (AGG_C, AGG_B):
        r.add(t["inner_ok"], "transactionsHash と inner の一致", f"{len(t['inner'])} 件" + ("。旧 v1 の不完全な計算方式か例外で、inner の改変を検出しきれない" if t["inner_ok"] is None else ""))
        r.add(all(t["cosig_ok"]), "連署の署名", f"{len(t['cosigs'])} 件")

def check_expect(t, net, r, to=None, amount=None, mosaic=None, sender=None, message=None, optional=False):
    """入金の確認。指定額「以上」が届くかだけを見る。支出の承認は check_spend。amount は最小単位の整数。"""
    mosaic = net["xym"] if mosaic is None else mosaic
    if isinstance(message, str): message = message.encode()
    got, written = 0, False
    for x in t["inner"]:
        frm = address_of(x["pub"], net["id"])
        if x["type"] != TRANSFER:
            r.info(NAMES.get(x["type"], f"type 0x{x['type']:04X}"), f"{show(frm)} " + (describe(x["body"]) if x.get("body") else "未対応の型")); continue
        alias = x["to"][0] & 1
        dst = f"alias {hx(x['to'])}" if alias else show(x["to"])
        r.info("送金", f"{show(frm)} -> {dst} " + (", ".join(f"{m:016X}:{a}" for m, a in x["mosaics"]) or "モザイクなし")
               + (f" message={x['message'][1:].decode('utf-8', 'replace')!r}" if x["message"][:1] == b"\0" else ""))
        if alias and to: r.add(None, "宛先が namespace alias", "リンク先を確認できていない")
        if to and x["to"] == to and frm != to and (sender is None or frm == sender) \
                and (message is None or x["message"] == b"\0" + message):
            got += sum(a for m, a in x["mosaics"] if mosaic_id(m, net) == mosaic)
        if amount is None and sender and message is not None and frm == sender and to in (None, x["to"]) and x["message"] == b"\0" + message: written = True
    if amount is None and sender and message is not None:
        r.add(written, "期待するメッセージ", f"{show(sender)} が書いた {len(message)} byte" + (f"（宛先 {show(to)}）" if to else "") + (" と全 byte が一致。内容が真実かは対象外" if written else " と一致する送信がない"))
    elif to and amount is not None:
        r.add(got >= amount > 0, "期待する入金", f"{show(to)} への mosaic {mosaic:016X} = {got}（必要 {amount}）")
    elif optional and not to and amount is None: r.info("期待する入金", "未指定。見返りの入金があるなら --to と --amount で照合する")
    else: r.add(None, "期待する入金", "--to と --amount が未指定。何の支払いかは判定できない")

# ---- 再アナウンス（リプレイ）できるか ----
BLOCK_TX_LIMIT = 6000        # 1ブロックの上限（catapult 既定値）。未承認がこれを超えると選別が働く

def node_time(nodes):
    return int(get(nodes[0]["url"], "/node/time")["communicationTimestamps"]["receiveTimestamp"])

RESIGN = "署名し直しはまだ頼まない。元の取引も承認されると二重払いになる（頼んでよいかは、期限切れの後に resign で判定する）"

def deadline_clock(nodes, t):
    """締め切りを手元の経過時間に直す。戻り値 (ノード時刻, time.monotonic での締め切り)。照会の前から数え、短い側に倒す。"""
    start = time.monotonic(); now = node_time(nodes)
    return now, start + (t["deadline"] - now) / 1000

def check_replayable(nodes, t, left, r, pending=0, late=False, need=600):
    """4承認が付くまでに消えても、気づいて入れ直せる時間と、受け付けられる手数料があるか。"""
    r.until("リプレイの時間的余裕", time.monotonic() + left, need, clock=True, late=late)
    r.add(True if left >= need else None, "リプレイの時間的余裕", f"残り {left / 60:.0f} 分 / 必要 {need / 60:.0f} 分")
    size = t["size"] + COSIG_SIZE * pending; mult = t["fee"] / size         # 手数料は、連署を含む最終サイズで決まる
    grown = f"（これから付く連署を最少 {pending} 件として {size} byte で計算）" if pending else ""
    def fees(n):
        try: return get(n["url"], "/network/fees/transaction")
        except Exception: return None
    with ThreadPoolExecutor(8) as ex: got = [f for f in ex.map(fees, nodes) if f]
    if not got: r.add(None, "手数料", "ノードの手数料設定を取得できない"); return
    takes = [f for f in got if t["fee"] >= f["minFeeMultiplier"] * size]; med = max(f["medianFeeMultiplier"] for f in got)      # 1台でも受け付ければ入れられる
    low = min(f["minFeeMultiplier"] for f in got)
    if not takes: r.add(None, "手数料", f"倍率 {mult:.0f} が、選んだどのノードの最低（{low} 以上）にも届かない。エラーも残さず捨てられる{grown}")
    else: r.add(True, "手数料", f"倍率 {mult:.0f} / 最近の中央値 {med}。選んだ {len(got)} 台中 {len(takes)} 台が受け付ける{grown}" + ("。混雑すると後回しになる" if mult < med else ""))
    try:
        busy = bool(get(nodes[0]["url"], f"/transactions/unconfirmed?pageSize=100&pageNumber={BLOCK_TX_LIMIT // 100}")["data"])
        r.add(None if busy else True, "現在の混雑", "未承認が約6000件以上。選別が働いている" if busy else "選別の閾値（6000件）未満")
    except Exception as e: r.add(None, "現在の混雑", e)

# ---- 送金先は安全か ----
def message_kind(raw):
    """(種類, 形)。形は数字を9、英字をAに置き換えたもの。例 'ab-123' -> 'AA-999'"""
    if not raw: return "none", ""
    if raw[0] == 1: return "encrypted", ""
    text = raw[1:].decode("utf-8", "replace").strip()
    if not text: return "none", ""
    shape = re.sub(r"[A-Za-z]", "A", re.sub(r"[0-9]", "9", text))
    return ("id" if len(text) <= 40 and re.fullmatch(r"[A9_.:-]*9[A9_.:-]*", shape) else "text"), shape

def transfers(nodes, query):
    for n in nodes:
        try: return [x["transaction"] for x in get(n["url"], f"/transactions/confirmed?type={TRANSFER}&order=desc&pageSize=100&{query}", 15)["data"]]
        except Exception: pass
    return None

def check_destination(nodes, to, net, r, me=None, message=b""):
    """自分が送る前に、宛先の利用歴・ID の要否・似たアドレスへのすり替えを調べる。message は種別 byte 込み。"""
    text = show(to)
    if to == me: r.add(None, "宛先", "自分自身"); return
    if not proven_account(nodes, to, net, r, "宛先"): return
    if to not in r.state: r.add(None, "宛先の利用歴", "状態を取得できない"); return
    acc = r.state[to]
    if acc is None:
        r.add(None, "宛先の利用歴", f"{text} は一度も使われていない新規アドレス。相手に別経路で確認し、少額で試す")
    else:
        try:
            born = agree_block(nodes, int(acc["addressHeight"]), net, r, "宛先が初めて現れたブロック")
            if not born: raise ValueError("最初のブロックをノード間で確認できない")
            born = born["block"]
            days = (time.time() - net["epoch"] - int(born["timestamp"]) / 1000) / 86400
            r.add(True if days >= 7 else None, "宛先の利用歴", f"{days:.0f} 日前（高さ {acc['addressHeight']}）から存在")
        except Exception as e: r.add(None, "宛先の利用歴", e)
        used = any(unhex(acc["publicKey"]))
        r.add(True if used else None, "宛先の公開鍵", "公開済み" if used else "未公開。送信歴がなく、鍵を持つ人がいる証拠がない")
        if acc["accountType"] == 2: r.add(False, "宛先の種類", "リモートハーベスト用の鍵。送金の宛先にできない")
    # 取引所など、ID メッセージが必要な宛先か（最近の入金からの推定）
    got = transfers(nodes, f"recipientAddress={text}")
    if got is None: r.add(None, "宛先への最近の入金", "取得できない")
    else:
        kinds = [message_kind(unhex(t.get("message", ""))) for t in got if t["signerPublicKey"] != (acc or {}).get("publicKey")]
        senders = {t["signerPublicKey"] for t in got}; ids = [shape for k, shape in kinds if k == "id"]
        r.info("宛先への最近の入金", f"{len(kinds)} 件、送信者 {len(senders)}、うち ID 形式のメッセージ {len(ids)} 件")
        if len(senders) >= 5 and len(ids) >= 0.8 * len(kinds):
            mine, shape = message_kind(message)
            if mine != "id": r.add(None, "ID メッセージ", "取引所などの共有アドレスの可能性が高い。ID が" + {"none": "ない", "encrypted": "暗号化されている", "text": "見当たらない"}[mine] + "。このまま送ると入金が反映されないおそれ")
            elif shape not in ids: r.add(None, "ID メッセージ", f"形 {shape} が最近の入金に見当たらない。打ち間違いを確認する")
            else: r.add(True, "ID メッセージ", "形は最近の入金と一致。自分の ID かどうかは入金画面で確認する")
    m = proven_multisig(nodes, to, net, r)
    if m and m[0] and m[0]["cosignatoryAddresses"]: r.info("宛先はマルチシグ口座", f"{m[0]['minApproval']}-of-{len(m[0]['cosignatoryAddresses'])}")
    # 過去の送金先との比較（アドレスポイズニング対策）
    if not me: r.info("送金実績", "--me を付けると、過去の送金先と比べて似たアドレスへのすり替えを検出する"); return
    try: pub = find(nodes[0]["url"], f"/accounts/{show(me)}", show(me))["account"]["publicKey"]
    except NotFound: pub = "00" * 32
    except Exception as e: r.add(None, "送金実績", f"取得できず、似たアドレスを調べられない: {e}"); return
    sent = transfers(nodes, f"signerPublicKey={pub}") if any(unhex(pub)) else []
    if sent is None: r.add(None, "送金実績", "取得できない"); return
    past = {unhex(t["recipientAddress"]) for t in sent}
    if to in past: r.add(True, "送金実績", "過去に送金した宛先"); return
    r.info("送金実績", "直近100件の送金にない、初めての宛先")
    for a in past - {me}:
        head, tail = show(a)[:5] == text[:5], show(a)[-4:] == text[-4:]
        if head or tail: r.add(False if head and tail else None, "似たアドレス", f"過去の宛先 {show(a)} と似ているが別物。すり替えを疑う")

# ---- コマンド ----
def look_up(nodes, txhash):
    """承認済みトランザクションを全ノードに尋ねる。JSON / None=ない / 例外 のリスト。"""
    def look(n):
        try: return find(n["url"], f"/transactions/confirmed/{txhash}", txhash)
        except NotFound: return None
        except Exception as e: return e
    with ThreadPoolExecutor(8) as ex: return list(ex.map(look, nodes))

def find_pending(nodes, txhash):
    """未承認か連署待ちの取引を、payload に戻して返す。なければ None。"""
    for n in nodes:
        for group in ("unconfirmed", "partial"):
            try: return rebuild(find(n["url"], f"/transactions/{group}/{txhash}", txhash)["transaction"])
            except Exception: pass
    return None

def cmd_tx(net, nodes, txhash, expect, r, depth=None, folder=None):
    """「送金済み」と提示されたトランザクションハッシュを検証する。"""
    res = look_up(nodes, txhash)
    if not any(isinstance(d, dict) for d in res):
        p = find_pending(nodes, txhash)
        if p is not None:               # 未承認。中身と成立条件を payload と同じ手順で調べ、そろえば REPLAYABLE
            r.info("状態", "未承認（まだブロックに入っていない）")
            try: same = parse_tx(p, net)["hash"] == unhex(txhash)
            except (ValueError, IndexError, struct.error): same = False
            if r.add(True if same else None, "取得した内容のハッシュ = 提示されたハッシュ"): cmd_payload(net, nodes, p, None, expect, r, folder=folder)
            return
        missing = sum(d is None for d in res); st = "不明"
        for n in nodes:
            try: s = get(n["url"], f"/transactionStatus/{txhash}"); st = f"{s['group']} {s['code']}"; break
            except Exception: pass
        failed = st.startswith("failed")
        if any(n.get("req") and d is not None for n, d in zip(nodes, res)): missing = 0     # 必須ノードがエラーなら「ない」と断定しない
        r.add(False if failed or missing >= QUORUM and "不明" in st else None, "承認済みとして存在", f"{missing} 運営者で未検出, status={st}")
        return
    t = prove_tx(net, nodes, txhash, res, r, depth, folder)
    if t: check_expect(t, net, r, **expect)

def prove_tx(net, nodes, txhash, res, r, depth=None, folder=None):
    """承認済みと言われたものを、内容→ハッシュ→マークルパス→一致したブロック→承認数 の順に確かめる。解読した内容を返す。"""
    found = [(n, d) for n, d in zip(nodes, res) if isinstance(d, dict)]
    n, d = found[0]; height = int(d["meta"]["height"])
    r.info("REST 応答", f"{len(found)}/{len(nodes)} 運営者が承認済みと応答, 高さ {height}")
    t = None
    try:
        p = rebuild(d["transaction"]); t = parse_tx(p, net)
        r.add(t["hash"] == unhex(txhash), "表示内容から再計算したハッシュ = 提示されたハッシュ", hx(t["hash"]))
        if t["version"] == 1 and t.get("inner_ok") is False: t["inner_ok"] = None   # 開始直後には、例外として承認された不一致がある
        check_structure(t, net, r); leaf = t["component"]
    except Unsupported as e:
        r.add(None, "内容の再構成", f"{e} は未対応。schema から直列化して確認する"); leaf = unhex(d["meta"]["merkleComponentHash"])
    blk = agree_block(nodes, height, net, r)
    if blk:
        if t:
            path = get(n["url"], f"/blocks/{height}/transactions/{hx(leaf)}/merkle")["merklePath"]
            r.add(merkle_path_root(leaf, path) == unhex(blk["block"]["transactionsHash"]), "マークルパス → transactionsHash", f"{len(path)} 段")
            index = sum(1 << k for k, x in enumerate(path) if x["position"] == "left") + 1      # ブロック内の順番（1始まり）
            top = t["type"] not in (AGG_C, AGG_B)
            resolve_inner(t, net, lambda kind, raw, i: resolved_at(nodes, net, r, blk, kind, raw, (index, 0 if top else i + 1)))
        when = net["epoch"] + int(blk["block"]["timestamp"]) / 1000
        r.info("承認時刻(UTC)", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(when)))
        deep = check_depth(nodes, height, r, max(depth or 0, DEPTH), soft=True)
        r.info("最終化（参考。判定には使わない）", f"済み（{finalized_by(nodes, height)} 運営者が申告）" if finalized_by(nodes, height) >= QUORUM else "まだ")
        r.info("確定の段階（参考）", stage(nodes, height))
        if not deep and t and r.verdict != "REJECT":
            why = hold(net, nodes, p, t, (t["deadline"] - node_time(nodes)) / 1000, folder, r)
            if folder is not None: r.info("再送の備え", "なし。" + "、".join(why) if why else "あり")
    return t

def hold(net, nodes, p, t, left, folder, r):
    """完全な控えを保存して読み直し、ノードの差し戻しが漏れても自分で入れ直せるかを調べる。戻り値は、そろわない理由の一覧（空なら再送できる）。
    巻き戻った取引は、通常はノードが自動で未承認に戻す。これはその備え。"""
    if left <= 0: return ["期限切れ"]
    if folder is None: return ["控えの場所がない"]
    if any(x["type"] == SECRET_PROOF for x in t["inner"]): return ["SecretProof は控えも再送もしない"]
    if unproven_inner(t): return ["inner を確かめられない旧 v1"]
    try:
        path = os.path.join(folder, hx(t["hash"]) + ".json"); same = False
        try: same = unhex(json.loads(read_file(path))["payload"]) == p
        except (OSError, ValueError, KeyError, TypeError): pass
        if not same: keep_copy(net, folder, p, t, r)
        if unhex(json.loads(read_file(path))["payload"]) != p: raise ValueError("読み直した内容が違う")
    except (OSError, ValueError, KeyError, TypeError) as e: return [f"控えを保存できない: {e}"]
    sub = Report(); check_acceptable(t, sub); check_replayable(nodes, t, left, sub)
    why = [f"{name}（{detail}）" for st, name, detail in sub.rows if st in ("FAIL", "UNKNOWN")]
    if t["type"] == AGG_B: why.append("Bonded は、先にハッシュロックの承認が必要")
    loose = sorted({y for x in t["inner"] for y in alias_refs(x)})
    if loose: why.append(f"ネームスペース {', '.join(loose)} のリンク先が変わりうる")
    r.info("控え", f"{path}  ダイジェスト {hx(sha3(p))}（ファイルとは別に、報告に残す）")
    until = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(net["epoch"] + t["deadline"] / 1000))
    if not why: r.info("見張り", f"replay {hx(t['hash'])} --watch --announce <ダイジェスト>（{until} UTC まで、何度でも入れ直せる）")
    return why

def cmd_account(net, nodes, addr, pubkey, need, mosaic, r):
    if pubkey: r.add(address_of(pubkey, net["id"]) == addr, "公開鍵からアドレスを導出")
    prefetch(nodes, r, account_jobs(net, [addr])[:2])
    got = proven_account(nodes, addr, net, r)
    if got:
        bal, h = got
        r.info("残高", ", ".join(f"{m:016X}:{a}" for m, a in bal.items()) or "0")
        if need is not None: r.add(bal.get(mosaic, 0) >= need, "必要残高", f"{bal.get(mosaic, 0)} / {need}")
        m = proven_multisig(nodes, addr, net, r)
        if m and m[0] and m[0]["cosignatoryAddresses"]:
            r.info("マルチシグ口座（証明済み）", f"{m[0]['minApproval']}-of-{len(m[0]['cosignatoryAddresses'])}: " + ", ".join(show(unhex(x)) for x in m[0]["cosignatoryAddresses"]))
        elif m: r.info("マルチシグ", "この口座自身の鍵だけで動く（証明済み）")
        r.info("時点", f"残高は高さ {h} の時点（先端の証明）")

def simulate(t, net, balances):
    """手数料→inner の順に適用し、不足を返す。balances: addr -> {mosaic: amount}"""
    bal = {a: dict(b) for a, b in balances.items()}; short = []
    def move(a, m, v):
        if a in bal:
            bal[a][m] = bal[a].get(m, 0) + v
            if bal[a][m] < 0: short.append((a, m, bal[a][m]))
    move(address_of(t["pub"], net["id"]), net["xym"], -t["fee"])
    for x in t["inner"]:
        for m, v in x.get("mosaics", []):
            m = mosaic_id(m, net); move(address_of(x["pub"], net["id"]), m, -v); move(x["to"], m, v)
        b, who = x.get("body") or {}, address_of(x["pub"], net["id"])
        if x["type"] in (0x4148, 0x4152): move(who, mosaic_id(int(b["mosaicId"], 16), net), -b["amount"])          # ロックで預ける
        if x["type"] == 0x434D:                                                                                    # 回収
            move(b["sourceAddress"], int(b["mosaicId"], 16), -b["amount"]); move(who, int(b["mosaicId"], 16), b["amount"])
    return short, bal

def controlled(nodes, t, net, r, me):
    """自分の署名で動きうる口座（自分と、自分が連署者の階層に入るマルチシグ）。構成を証明できなければ None。"""
    def has(a, depth=0):
        if a == me: return True
        got = proven_multisig(nodes, a, net, r)
        if got is None or depth > 3: raise ValueError(show(a))
        return any([has(unhex(c), depth + 1) for c in (got[0] or {}).get("cosignatoryAddresses", [])])
    try: return {a for a in {address_of(k, net["id"]) for k in [t["pub"]] + [x["pub"] for x in t["inner"]]} if has(a)}
    except ValueError: return None

def text_of(msg):
    return repr(msg[1:].decode("utf-8", "replace")) if msg[:1] == b"\0" else f"平文でない {hx(msg[:20])}"

def check_spend(t, net, r, mine, pay, max_fee):
    """支出の承認。自分の署名で動く口座からの支出が、許可した一覧と過不足なく一致するか。
    pay: (支払元, 宛先, モザイク, 数量, メッセージ) のリスト。メッセージは種別 byte 込み、None は未指定（全件そろえる）"""
    if mine is None: r.add(None, "支出の照合", "マルチシグ構成を証明できず、自分の口座からの支出を特定できない"); return
    out, notes = {}, []
    def spend(frm, to, m, v, msg):
        if v: out[frm, to, m, msg] = out.get((frm, to, m, msg), 0) + v
    for x in t["inner"]:
        frm = address_of(x["pub"], net["id"])
        if frm not in mine: continue
        if x["type"] == TRANSFER:
            if x["message"] and not any(v for _, v in x["mosaics"]): notes.append(f"{show(frm)} の名義: {text_of(x['message'])}")
            for m, v in x["mosaics"]:
                if x["to"] != frm: spend(frm, x["to"], mosaic_id(m, net), v, x["message"])
        elif x["type"] in (0x4148, 0x4152) and x.get("body"): spend(frm, None, mosaic_id(int(x["body"]["mosaicId"], 16), net), x["body"]["amount"], b"")
    def name(k):
        frm, to, m, msg = k
        return f"{show(frm)} から {'ロックへの預け入れ' if to is None else 'alias ' + hx(to) if to[0] & 1 else show(to)} へ {m:016X}" + (f"、メッセージ {text_of(msg)}" if msg else "")
    listing = "; ".join(f"{name(k)} 数量 {v}" for k, v in out.items()) or "なし"
    if pay:
        checked = all(msg is not None for *_, msg in pay); want, have = {}, {}
        for frm, to, m, v, msg in pay: k = frm, to, m, msg if checked else b""; want[k] = want.get(k, 0) + v
        for (frm, to, m, msg), v in out.items(): k = frm, to, m, msg if checked else b""; have[k] = have.get(k, 0) + v
        diff = [f"{name(k)}: 許可 {want.get(k, 0)} / 実際 {have.get(k, 0)}" for k in {**want, **have} if want.get(k, 0) != have.get(k, 0)]
        r.add(not diff, "支出が許可した一覧と完全に一致", "; ".join(diff) or listing)
        if not checked and any(msg for *_, msg in out): r.add(None, "支出に付くメッセージ", f"照合していない。--pay-message で指定する: {listing}")
    elif out: r.add(None, "支出の照合", f"あなたの署名で出ていくもの: {listing}。承認するなら --pay で宛先と数量を指定して照合する")
    else: r.add(True, "支出の照合", "あなたの署名で出ていくモザイクはない（手数料を除く）")
    loose = {y for x in t["inner"] if address_of(x["pub"], net["id"]) in mine for y in alias_refs(x)}
    if loose: r.add(None, "支出の宛先とモザイクが固定されていない", f"{', '.join(sorted(loose))} は承認時に解決され、それまでに変更されうる。承認しない。" + RESIGN)
    if notes: r.add(None, "モザイクを伴わないメッセージ", "; ".join(notes))
    if address_of(t["pub"], net["id"]) in mine:
        r.add(t["fee"] <= max_fee, "あなたが払う手数料の上限", f"{t['fee']}（上限 {max_fee}。変えるには --max-fee）")

def cmd_payload(net, nodes, p, me, expect, r, pay=(), max_fee=1_000_000, folder=None):
    """未アナウンスの署名済み payload（または連署依頼）を検証する。"""
    try: t = parse_tx(p, net)
    except (ValueError, IndexError, struct.error) as e: r.add(False, "payload の構造", e); return
    r.info("ハッシュ", hx(t["hash"]))
    if holds_secret(t, r): return
    check_structure(t, net, r); check_acceptable(t, r)
    # 締め切り: 自分の時計ではなくチェーンの時刻が基準
    now, end = deadline_clock(nodes, t)
    drift = abs(now / 1000 + net["epoch"] - time.time())
    r.add(True if drift < 60 else None, "ノード時刻と手元の時計", f"差 {drift:.0f} 秒")
    left = end - time.monotonic(); limit = 48 * 3600 if t["type"] == AGG_B else 6 * 3600
    r.until("締め切り", end, clock=True)
    r.add(0 < left <= limit, "締め切り", f"残り {left / 60:.1f} 分（上限 {limit // 3600} 時間）")
    # 既に使われていないか
    for n in nodes[:QUORUM]:
        try:
            s = get(n["url"], f"/transactionStatus/{hx(t['hash'])}")
            r.info("既にネットワーク上にある", f"{s['group']} {s['code']}"); break
        except Exception: pass
    # alias を現在のリンク先に置き換える
    own_alias = set()                   # 自分が所有し、自分を指すもの。自分しか変えられない
    def now_linked(kind, raw, i):
        nid = int.from_bytes(raw[1:9] if kind == "address" else raw, "little"); a = proven_alias(nodes, net, r, nid)
        if not a or a["kind"] != kind: return None
        if kind == "address" and a["owner"] == a["value"] == me: own_alias.add(alias_id(raw))
        return a["value"]
    resolve_inner(t, net, now_linked)
    moves = [x for x in t["inner"] if x["type"] == TRANSFER and not x["to"][0] & 1]
    prefetch(nodes, r, account_jobs(net, [address_of(k, net["id"]) for k in [t["pub"]] + [x["pub"] for x in t["inner"]]] + [x["to"] for x in moves])
             + mosaic_jobs(net, [mosaic_id(m, net) for x in moves for m, _ in x["mosaics"]]))
    pending = check_signers(nodes, t, net, r, me) or 0
    if left > 0: check_replayable(nodes, t, left, r, pending)
    if pending and 1 + len(t["cosigs"]) + pending > 25: r.add(False, "連署後の署名者数", f"{1 + len(t['cosigs']) + pending} 人以上になる（25人まで）")
    if t["type"] == AGG_B:
        k = proven_hash_lock(nodes, t["hash"], net, r)
        if k and k[0] is None: r.add(None, "ハッシュロック", "未承認または使用済み（不在を証明）。ロックが承認されるまで Bonded は受理されない")
        elif k:
            r.until("ハッシュロック", int(k[0]["endHeight"]))
            r.add(int(k[0]["endHeight"]) > k[1], "ハッシュロック", f"残り約 {(int(k[0]['endHeight']) - k[1]) / 2:.0f} 分")
    mine = controlled(nodes, t, net, r, me) if me else set()
    # 残高と制限
    addrs = sorted({address_of(k, net["id"]) for k in {x["pub"] for x in t["inner"]} | {t["pub"]}})
    balances = {}
    for a in addrs:
        got = proven_account(nodes, a, net, r, "署名者")
        if got: balances[a] = got[0]
        types = {x["type"] for x in t["inner"] if address_of(x["pub"], net["id"]) == a} | ({t["type"]} if address_of(t["pub"], net["id"]) == a else set())
        check_operation(nodes, net, r, a, sorted(types))
    for x in t["inner"]:
        if x["type"] == TRANSFER and not x["to"][0] & 1:
            check_transfer_rules(nodes, net, r, address_of(x["pub"], net["id"]), x["to"], [mosaic_id(m, net) for m, _ in x["mosaics"]])
    if len(balances) == len(addrs):
        short, after = simulate(t, net, balances)
        r.add(not short, "残高（手数料込みで順に適用）", "; ".join(f"{show(a)} {m:016X} が {-v} 不足" for a, m, v in short) or "足りる")
        for a in sorted(({me} | (mine or set())) & set(balances)):
            diff = {m: after[a].get(m, 0) - balances[a].get(m, 0) for m in set(after[a]) | set(balances[a])}
            r.info("あなたの増減" if a == me else f"あなたが連署する {show(a)} の増減", ", ".join(f"{m:016X}:{v:+d}" for m, v in diff.items() if v) or "なし")
    # 自分が送り手なら、宛先も調べる
    for x in t["inner"]:
        frm = address_of(x["pub"], net["id"])
        if frm in (mine or {me}) and x["type"] == TRANSFER and x["to"] != frm:
            if not x["to"][0] & 1: check_destination(nodes, x["to"], net, r, frm, x["message"])
    # 送金以外の操作
    for x in t["inner"]:
        if x["type"] != TRANSFER:
            own = address_of(x["pub"], net["id"]) in (mine or {me})
            r.add(False if own and x["type"] in DANGEROUS else None, "送金以外の操作",
                  f"{NAMES.get(x['type'], hex(x['type']))} 実行者 {show(address_of(x['pub'], net['id']))}")
    loose = {y for x in t["inner"] if not mine or address_of(x["pub"], net["id"]) not in mine for y in alias_refs(x)} - own_alias
    if loose: r.add(None, "リンク先の変更", f"{', '.join(sorted(loose))} は、承認前に持ち主が付け替えられる。確定は承認後に tx で確認する")
    if me: check_spend(t, net, r, mine, pay, max_fee)
    else: r.info("この判定の範囲", "入金の確認だけ。署名・連署してよいかの根拠にはしない（--me と --pay で支出を照合する）")
    check_expect(t, net, r, **expect, optional=bool(pay))
    if folder is None or pay or pending or r.verdict != "ACCEPT": return        # 自分が署名してよいかの判断と、連署が足りないものは、再送の対象ではない
    why = hold(net, nodes, p, t, left, folder, r)
    if why: r.add(None, "再送の備え", "なし。" + "、".join(why))
    else: r.ready("成立する取引が手元にある", "送られていなければ、見張りの --announce が送る。ブロックに入れば CONFIRMED になる")

ALGO = {0: "sha3", 1: "hash160", 2: "hash256"}

def cmd_lock(net, nodes, secret, me, a, owner, mosaic, r):
    """相手が「先にロックした」と言うシークレットロックを検証する。秘密（proof）は受け取らない・入力させない。"""
    r.info("注意", "全項目が PASS になるまで、自分のロックも、秘密の公開（SecretProof への署名や送付）もしない")
    prefetch(nodes, r, [lambda n, q: proven_secret_lock(n, secret, me, net, q), lambda n, q: proven_restrictions(n, me, net, q)] + mosaic_jobs(net, [mosaic]))
    got = proven_secret_lock(nodes, secret, me, net, r)
    if not got: return
    k, h = got
    if k is None: r.add(False, "ロックの存在", f"宛先 {show(me)} のロックはない、または使用済み（高さ {h} で不在を証明）"); return
    r.add(True, "ロックの存在を証明", f"高さ {h}、差出人 {show(unhex(k['ownerAddress']))}")
    if a.confirm: confirm_lock(net, nodes, secret, me, k, a.confirm, r)
    check_transfer_rules(nodes, net, r, None, me, [mosaic])
    if a.confirm:       # ここまでの確認の間に使われていないか、最後に今の高さで読み直し、その内容で判定する
        r.cache["tip"] = 0, r.cache["tip"][1]; got = proven_secret_lock(nodes, secret, me, net, r)
        if not got: return
        if got[0] is None: r.add(False, "最終確認", f"検証中に使用されたか失効した（高さ {got[1]} で不在を証明）"); return
        r.add(True if lock_forms(got[0], secret, me) == lock_forms(k, secret, me) else None, "最終確認: 今も未使用で同一", f"高さ {got[1]}")
        k, h = got
    who = unhex(k["ownerAddress"])
    r.add(who == owner if owner else None, "差出人", show(who) + ("" if owner else "。--owner で、合意した相手と照合する"))
    r.add(int(k["mosaicId"], 16) == mosaic, "モザイク", k["mosaicId"])
    r.add(None if a.amount is None else int(k["amount"]) >= a.amount, "金額", f"{k['amount']}（必要 {'未指定' if a.amount is None else a.amount}）")
    left = (int(k["endHeight"]) - h) / 120; r.until("期限", int(k["endHeight"]), a.hours * 120)
    r.add(False if left <= 0 else True if left >= a.hours else None, "期限", f"残り約 {left:.1f} 時間（必要 {a.hours:g} 時間）。過ぎると差出人に戻る")
    algo = ALGO.get(k["hashAlgorithm"], "不明")
    r.add(algo == a.algo if a.algo else None, "ハッシュ方式", algo + ("" if a.algo else "。--algo で、もう一方のロックと同じか照合する"))
    if a.confirm: return
    if r.verdict == "REJECT": return
    raw, roots = r.cache["proof", 5, sha3(secret, me), h]
    os.makedirs(a.dir, exist_ok=True); path = os.path.join(a.dir, f"lock_{hx(sha3(secret, me))[:16]}_{h}.json")
    write_file(path, json.dumps(dict(height=h, lock=k, raw=raw, roots=roots), indent=1).encode())
    r.add(None, "承認数", f"先端の状態。証明を控えた。4承認が付いたら（約1分半後）--confirm {path} を付けて再実行する")

def confirm_lock(net, nodes, secret, me, now, saved, r):
    """控えた証明そのものを検算し直し、それを載せたブロックに4承認が付いたことと、今も同じロックであることを確かめる。
    控えの中身は信用しない（書き換えられていれば、一致したブロックの stateHash につながらない）。"""
    H = int(saved["height"]); blk = agree_block(nodes, H, net, r, "控えた証明のブロック")
    if not blk: return
    try:
        old, raw, roots = saved["lock"], unhex(saved["raw"]), [unhex(x) for x in saved["roots"]]
        if sha3(*roots) != unhex(blk["block"]["stateHash"]): raise ValueError("ブロックの stateHash とつながらない（巻き戻しか、控えの改変）")
        if tree_node_hash(parse_tree(raw)[0]) != roots[5]: raise ValueError("状態ルートとつながらない")
        leaf, form = prove_state(sha3(sha3(secret, me)), raw, roots[5]), lock_forms(old, secret, me)
        if leaf is None or leaf not in [sha3(x) for x in form]: raise ValueError("このロックの証明ではない")
    except Exception as e: r.add(None, "控えた証明の再検算", f"{e}。--confirm なしで控えを取り直す"); return
    r.add(True, "控えた証明の再検算", f"高さ {H} にこのロックが存在した")
    r.add(True if form == lock_forms(now, secret, me) else None, "今のロックが控えと同一", "差出人・モザイク・金額・期限・方式")
    check_depth(nodes, H, r)

def cmd_meta(net, nodes, target, source, key, kind, tid, value, r):
    """メタデータの値と書き込んだアカウントを証明する。内容が真実かどうかは対象外。"""
    if kind:
        if kind == 1: q = proven_mosaic(nodes, tid, net, r); owner = q and q[0] and unhex(q[0]["ownerAddress"])
        else: q = proven_alias_owner(nodes, tid, net, r); owner = q
        if not owner: r.add(None, "対象", "所有者を証明できない（存在しない、期限切れ、または証明の失敗）"); return
        if target and target != owner: r.add(False, "対象の所有者", show(owner)); return
        target = owner; r.info("対象の所有者（証明済み）", show(owner))
    if source: pairs = [(source, key)]
    else:
        q = f"/metadata?targetAddress={show(target)}&metadataType={kind}&pageSize=100" + (f"&targetId={tid:016X}" if kind else "") + (f"&scopedMetadataKey={key:016X}" if key is not None else "")
        rows = None
        for n in nodes:
            try: rows = [x["metadataEntry"] for x in get(n["url"], q, 15)["data"]]; break
            except Exception: pass
        if rows is None: r.add(None, "メタデータの一覧", "取得できない"); return
        pairs = [(unhex(x["sourceAddress"]), int(x["scopedMetadataKey"], 16)) for x in rows][:10]
        r.add(None, "書き込んだ人", f"--source が未指定。{len(rows)} 件中 {len(pairs)} 件を表示する。対象の持ち主が同意すれば、どのアカウントの名義でも書ける。正規の発行者のアドレスを別経路で得て照合する（この一覧に漏れがないことは保証しない）")
    prefetch(nodes, r, [lambda n, q, x=x: proven_metadata(n, x[0], target, x[1], kind, tid, net, q) for x in pairs])
    for src, k in pairs:
        got = proven_metadata(nodes, src, target, k, kind, tid, net, r)
        if not got: continue
        name = f"key {k:016X}"
        if got[0] is None: r.add(False, name, f"{show(src)} が書いたメタデータはない（高さ {got[1]} で不在を証明）"); continue
        raw = unhex(got[0]["value"]); text = raw.decode("utf-8", "replace")
        try: text += f"（16進文字列。解読: {unhex(text).decode('utf-8')!r}）"
        except ValueError: pass
        r.add(True, name + " を証明", f"書き込み {show(src)}, 高さ {got[1]}, 値 {text!r}")
        if value is not None: r.add(value.encode() in (raw, ) or hx(value.encode()).encode() == raw, "期待する値")
    r.info("時点", "先端の状態で、書き込んだ人は後から値を変更できる")

def patient(job):
    """Windows では、別のプロセスが置き換えたり開いたりしている間、一瞬だけ拒否される。短く待ってやり直す。"""
    for wait in (0.05, 0.1, 0.2, 0.4):
        try: return job()
        except PermissionError: time.sleep(wait)
    return job()

def read_file(path):
    def job():
        with open(path, "rb") as f: return f.read()
    return patient(job)

def write_file(path, data, before=None):
    """書き終えた一時ファイルで置き換える。どこで失敗しても、path には前の内容か新しい内容の全体がある。
    before: 新しい内容を書き終えた後、置き換える直前に行う処理（前の内容の退避）。"""
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path)[:16] + ".", suffix=".tmp", dir=os.path.dirname(path) or ".")    # 保存ごとに別の名前
    try:
        with os.fdopen(fd, "wb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
        if before: before()
        patient(lambda: os.replace(tmp, path))
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise

def set_aside(net, path, p, t, r):
    """同じハッシュで中身の違う控え（連署の数が違うなど）があれば、別の名前で写しを残す。元のファイルは動かさない。"""
    try: raw = read_file(path)
    except FileNotFoundError: return
    fewer = False
    try:
        old = unhex(json.loads(raw)["payload"])
        if old == p: return
        o = parse_tx(old, net); good = lambda x: {k for (k, _), ok in zip(x["cosigs"], x["cosig_ok"]) if ok}
        fewer = o["hash"] == t["hash"] and bool(good(o) - good(t))
    except Exception: pass              # 読めない控えも消さない
    kept = f"{path[:-5]}.{hx(sha3(raw))[:16]}.json"
    if not os.path.exists(kept): write_file(kept, raw)
    r.info("前の控え", f"中身が違うので、写しを残した: {kept}")
    if fewer: r.add(None, "連署が前の控えより少ない", "前の控えにあった連署が、今回の payload にない。連署がそろった方を save し直す")

def keep_copy(net, folder, p, t, r, bare=False):
    path = os.path.join(folder, hx(t["hash"]) + (".header.json" if bare else ".json"))     # 見出しだけの控えは別の名前にし、完全な控えに触れない
    os.makedirs(folder, exist_ok=True)
    d = dict(hash=hx(t["hash"]), type=t["type"], deadline=t["deadline"], **({"header": hx(p[:HEADER])} if bare else {"payload": hx(p)}))
    write_file(path, json.dumps(d, indent=1).encode(), None if bare else lambda: set_aside(net, path, p, t, r))
    return path

def cmd_save(net, nodes, given, folder, r):
    """payload を検証して控える。ハッシュを渡すと REST から復元する（Transfer 系のみ）。"""
    p = unhex(given); source = None
    if len(p) == 32:
        want, p = p, None
        for n in nodes:
            for group in ("unconfirmed", "partial", "confirmed"):
                try: p = rebuild(find(n["url"], f"/transactions/{group}/{hx(want)}", hx(want))["transaction"]); source = group; break
                except NotFound: continue
                except Unsupported as e: r.add(None, "復元", f"{e} は未対応。提示者から payload をもらう"); return
                except Exception: break
            if p: break
        if not p: r.add(None, "復元", "どのノードにもない。提示者から payload をもらう"); return
    else: want = None
    try: t = parse_tx(p, net)
    except (ValueError, IndexError, struct.error) as e: r.add(False, "payload の構造", e); return
    if want: r.add(t["hash"] == want, "復元した payload のハッシュ", hx(t["hash"]))
    if holds_secret(t, r): return
    bare = unproven_inner(t) and (t["inner_ok"] is None or source == "confirmed")   # 旧 v1 の例外かもしれない。中身は控えず、見出しだけで監視する
    if bare:
        check_header(t, net, r)
        r.add(None, "取引の中身", "inner が取引ハッシュで保護されていると確かめられない旧 v1。承認済みかどうかも、ここでは証明していない。中身は保存しない")
    else: check_structure(t, net, r); check_acceptable(t, r, soft=True)
    if r.verdict == "REJECT": return
    if t["type"] in (AGG_C, AGG_B) and not bare: r.info("連署", f"{len(t['cosigs'])} 件を含む。この後に連署が増えるなら、そろった最終形で save し直す（サイズが増え、手数料の倍率が下がる）")
    path = keep_copy(net, folder, p, t, r, bare)
    r.info("保存（見出しだけ）" if bare else "保存", path)
    if bare: return
    r.info("ダイジェスト", f"{hx(sha3(p))}（連署を含む payload 全体。ファイルとは別に、ユーザーへの報告に残す。再送の許可に使う）")
    loose = sorted({y for x in t["inner"] for y in alias_refs(x)})
    if loose: r.add(None, "自動では再送できない", f"ネームスペース {', '.join(loose)} を使っている。監視だけを行う。" + RESIGN)
    r.info("締め切り(UTC)", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(net["epoch"] + t["deadline"] / 1000)))
    _, end = deadline_clock(nodes, t); left = end - time.monotonic()
    if left > 0: check_replayable(nodes, t, left, r, late=None)
    else: r.add(None, "再送の期限", "すでに期限切れ。再送はできず、監視と resign のためだけに控える")

def announce(url, p):
    req = urllib.request.Request(url.rstrip("/") + "/transactions", json.dumps({"payload": hx(p)}).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "symbol-verify"}, method="PUT")
    with REST.open(req, timeout=10) as resp: return resp.status

HEADER = 160            # 旧 v1/v2 の Aggregate で、取引ハッシュと外側の署名が保護する範囲の終わり。inner と連署はこの後にある

def unproven_inner(t):
    """inner が署名者の決めたものだと、payload だけからは言えない旧 v1 か。"""
    return t["type"] in (AGG_C, AGG_B) and t["version"] == 1 and t["inner_ok"] is not True

def parse_header(p, net):
    """見出しだけの控えを読む。ハッシュ・署名・締め切りは計算で確かめられるが、inner は含まない。"""
    t = dict(size=len(p), sig=p[8:72], pub=p[72:104], version=p[108], network=p[109], inner=[], cosigs=[])
    t["type"], t["fee"], t["deadline"] = struct.unpack_from("<HQQ", p, 110)
    if len(p) != HEADER or t["type"] not in (AGG_C, AGG_B) or t["version"] != 1: raise ValueError("見出しだけの控えは、旧 v1 の Aggregate に限る")
    seed = unhex(net["seed"]); t["hash"] = sha3(t["sig"], t["pub"], seed, p[108:]); t["sig_ok"] = ed_verify(t["pub"], seed + p[108:], t["sig"])
    return t

def load_saved(net, folder, want, r):
    """控えを読む。ファイルの記載は根拠にせず、中身から計算したハッシュを、指定されたハッシュと比べる。
    戻り値 (payload, 取引)。inner を確かめられない控えは、見出しだけを使い、payload を None にする。"""
    path = os.path.join(folder, hx(want))
    d = json.loads(read_file(path + (".json" if os.path.exists(path + ".json") else ".header.json")))
    if "payload" in d:
        p = unhex(d["payload"]); t = parse_tx(p, net)
        if unproven_inner(t): p, t = None, parse_header(p[:HEADER], net)
    else: p, t = None, parse_header(unhex(d["header"]), net)
    if not r.add(t["hash"] == want, "控えの中身が指定した取引と一致", hx(t["hash"])) or holds_secret(t, r): return None, None
    return p, t

def cmd_resign(net, nodes, want, folder, r):
    """「元の取引がもう成立しえないので、署名し直しを頼んでよいか」だけに答える。ACCEPT=頼んでよい / それ以外=頼まない。"""
    _, t = load_saved(net, folder, want, r)
    if not t: return
    check_header(t, net, r)             # 締め切りを根拠にする前に、署名とネットワークを確かめる
    if r.verdict == "REJECT": return
    h = hx(want)
    def status(n):
        try: s = find(n["url"], f"/transactionStatus/{h}", h); return s["group"], s["code"]
        except NotFound: return "absent", ""
        except Exception as e: return "error", str(e)
    with ThreadPoolExecutor(8) as ex: st = list(ex.map(status, nodes))
    r.info("状態", ", ".join(f"{n['op']}={g} {c}".strip() for n, (g, c) in zip(nodes, st)))
    found = look_up(nodes, h); groups = {g for g, _ in st}
    if "confirmed" in groups or any(isinstance(d, dict) for d in found): r.add(False, "元の取引", "承認済みと答えたノードがある。頼まない。tx で確認する"); return
    if groups - {"absent", "failed"} or any(c.endswith("Hash_Already_Exists") for _, c in st) or any(d is not None for d in found):
        r.add(None, "元の取引", "ないことを全ノードで確認できない（未承認で残っている、または照会に失敗した）"); return
    r.add(True if len(nodes) >= QUORUM else None, "元の取引", f"{len(nodes)} 運営者のどこにも承認済み・未承認の記録がない")
    height = min(n["height"] for n in nodes) - DEPTH + 1; blk = agree_block(nodes, height, net, r, "4承認の付いたブロック")
    if not blk: return
    over = int(blk["block"]["timestamp"]) > t["deadline"]
    r.add(True if over else None, "締め切り後のブロックに4承認が付いている", f"高さ {height}" + ("" if over else "。まだ。待つ"))

def cmd_replay(net, nodes, want, folder, digest, r):
    """控えた payload の現状を調べる。どのノードにもなく、digest が一致するときだけ、同じ payload を入れ直す。
    want: ユーザーが指定した取引ハッシュ / digest: save が示したダイジェスト（None なら送信しない）。ファイルの記載は根拠にしない。"""
    p, t = load_saved(net, folder, want, r); h = hx(want)
    if not t: return
    if p is not None and digest is not None and not r.add(sha3(p) == digest, "控えの payload 全体が許可したダイジェストと一致", "" if sha3(p) == digest else "連署などが変わっている。送信しない"): return
    if p is None:
        check_header(t, net, r); r.add(None, "控えは見出しだけ", "取引の中身は控えていない。監視だけを行い、再送はしない")
    else: check_structure(t, net, r)
    sound = r.verdict
    if sound == "REJECT": return
    def status(n):
        try: s = find(n["url"], f"/transactionStatus/{h}", h); return s["group"], s["code"], int(s.get("height", 0))
        except NotFound: return "absent", "", 0
        except Exception as e: return "error", str(e), 0
    with ThreadPoolExecutor(8) as ex: st = list(ex.map(status, nodes))
    r.info("状態", ", ".join(f"{n['op']}={g} {c}".strip() for n, (g, c, _) in zip(nodes, st)))
    groups = [g for g, _, _ in st]
    if "confirmed" in groups:               # 状態の申告は手掛かりにすぎない。tx と同じ包含証明ができるまで監視を終えない
        res = look_up(nodes, h)
        if any(isinstance(d, dict) for d in res): prove_tx(net, nodes, h, res, r, folder=folder)
        else: r.add(None, "承認済みの確認", "承認済みと申告したノードがあるが、トランザクションを取得できない")
        r.info("監視", "終えてよい（包含と4承認を確認した）" if r.verdict == "ACCEPT" else "続ける。4承認で ACCEPT になるまで。再送はしない")
        return
    if sound == "ACCEPT": check_acceptable(t, r); sound = r.verdict
    if sound == "REJECT": return
    now, end = deadline_clock(nodes, t); left = end - time.monotonic()
    if abs(now / 1000 + net["epoch"] - time.time()) >= 60: r.add(None, "ノード時刻と手元の時計", "60秒以上ずれている。締め切りを判定できない"); return
    # 満杯で断られたものは入っていないので、「ない」と同じに扱う。それ以外の失敗は原因を調べる
    absent = [g == "absent" or g == "failed" and c.endswith("Cache_Too_Full") for g, c, _ in st]
    if left <= 0: r.add(False if all(absent) else None, "締め切り", "期限切れ。同じ payload は二度と入らない。署名し直しを頼んでよいかは、別のコマンド resign で判定する"); return
    if p is None: return
    r.until("締め切り", end, clock=True)
    check_replayable(nodes, t, left, r)
    if t["type"] == AGG_B: r.add(None, "Bonded", "先にハッシュロックの承認が必要。自動では入れ直さない"); return
    if "unconfirmed" in groups and set(groups) <= {"unconfirmed", "absent"} and len(nodes) >= QUORUM and sound == "ACCEPT" and not any(alias_refs(x) for x in t["inner"]):
        r.ready("未承認プールにある", "ブロックに入るのを待つ。再送はまだ要らない"); return
    if not all(absent) or len(nodes) < QUORUM:
        why = {"unconfirmed": "未承認プールに残っている", "partial": "連署待ちに残っている", "failed": "失敗の記録がある。コードを読み、原因を調べる", "error": "状態を取得できないノードがある"}
        r.add(None, "再送しない", "、".join(dict.fromkeys(why.get(g, g) for g, ok in zip(groups, absent) if not ok)) or f"確認できたのが {QUORUM} 運営者未満"); return
    loose = sorted({y for x in t["inner"] for y in alias_refs(x)})
    if loose: r.add(None, "再送しない", f"ネームスペース {', '.join(loose)} を使っている。同じ payload でも、再承認の時のリンク先に届くため、元と同じ結果にならないおそれがある"); return
    if sound != "ACCEPT": r.add(None, "再送しない", "payload の構造か使用ノードに確認できない項目がある"); return
    if digest is None: r.add(None, "リプレイ", f"{len(nodes)} ノードすべてにない。入れ直すなら、save が示したダイジェストを --announce に付ける"); return
    for n in nodes:
        if time.monotonic() >= end: r.add(False, "締め切り", f"送信の直前に期限切れ。{n['url']} 以降には送信しない"); return
        try: r.info("再アナウンス", f"{n['url']} HTTP {announce(n['url'], p)}")
        except Exception as e: r.info("再アナウンス失敗", f"{n['url']} {e}")
    r.add(None, "リプレイ", "送信した。HTTP 202 は受理にすぎない。1分後に replay を再実行して状態を見る")

def watch(net, a, want, digest, every=30):
    """4承認が付くまで replay を繰り返す。消えていれば、期限まで何度でも同じ payload を入れ直す（同じハッシュなので二重払いにならない）。
    許可は最初の --announce だけでよい。送信の条件は1回だけの replay と同じ。"""
    urls, bad = a.node, 0
    while True:
        r = Report()
        try:
            nodes = choose_nodes(net, urls, r=r, required=a.require_node)
            if nodes:
                urls = a.node or [n["url"] for n in nodes if not n.get("req")]      # 毎回一覧サイトを読まない
                cmd_replay(net, nodes, want, a.dir, digest, r)
                if r.verdict != "REJECT": finish(nodes, r)
            else: r.add(None, "ノード", "使えるノードがない"); urls = a.node         # 指定がなければ、次は選び直す
        except Exception as e: r.add(None, "検証の中断", f"{type(e).__name__}: {e}"); urls = a.node
        r.recheck(); bad = bad + 1 if r.verdict == "REJECT" else 0
        if r.verdict == "ACCEPT" or bad >= 2: return r.dump()                       # 分岐の最中は一時的に食い違うので、続けて2回で止める
        news = [f"{n}（{d}）" for st, n, d in r.rows if st in ("READY", "PENDING", "FAIL", "UNKNOWN") or n.startswith("再アナウンス")]
        print(f"[WATCH  ] {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC {r.verdict}: {clean('、'.join(news))}", flush=True)
        time.sleep(every)

def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--node", action="append", default=[], help="検証に使うノードを直接指定（複数可）")
    ap.add_argument("--require-node", action="append", default=[], metavar="URL", help="必ず一致を求めるノード（自分のノードなど。複数可）。使えなければ判定しない")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("nodes")
    def expectations(p):
        p.add_argument("--to"); p.add_argument("--amount", type=int, help="最小単位（1 XYM = 1000000）")
        p.add_argument("--mosaic", help="16進ID。省略時 XYM"); p.add_argument("--sender"); p.add_argument("--message")
        p.add_argument("--message-file", help="メッセージと全 byte を照合するファイル（証明書など）")
    p = sub.add_parser("tx"); p.add_argument("hash"); expectations(p); p.add_argument("--confirmations", type=int, metavar="N", help="ACCEPT に求める承認数（既定 4）"); p.add_argument("--dir", default="symbol_payloads", help="4承認が付くまでの控えの場所")
    p = sub.add_parser("payload"); p.add_argument("hex"); p.add_argument("--me"); expectations(p); p.add_argument("--dir", default="symbol_payloads", help="控えの場所")
    p.add_argument("--pay", action="append", default=[], metavar="宛先:数量[:モザイクID][@支払元]", help="自分の署名で支出を許可するもの（複数可）。支払元の省略時は --me。過不足があれば REJECT")
    p.add_argument("--pay-message", action="append", default=[], metavar="TEXT", help="--pay と同じ順・同じ数で指定する。メッセージなしは空文字")
    p.add_argument("--max-fee", type=int, help="自分が払う手数料の上限（最小単位。省略時 1000000）")
    p = sub.add_parser("account"); p.add_argument("address"); p.add_argument("--pubkey"); p.add_argument("--need", type=int); p.add_argument("--mosaic")
    p = sub.add_parser("dest"); p.add_argument("address", help="アドレス、または foo.bar 形式のネームスペース"); p.add_argument("--me"); p.add_argument("--message", default=""); p.add_argument("--mosaic")
    p = sub.add_parser("lock"); p.add_argument("secret", help="ロックのハッシュ（64桁）。秘密そのものは渡さない"); p.add_argument("--me", required=True)
    p.add_argument("--amount", type=int); p.add_argument("--mosaic"); p.add_argument("--owner"); p.add_argument("--hours", type=float, default=24)
    p.add_argument("--algo", choices=list(ALGO.values())); p.add_argument("--confirm", help="前回の実行が保存した証明ファイル"); p.add_argument("--dir", default="symbol_proofs")
    p = sub.add_parser("meta"); p.add_argument("target", help="アドレス、モザイクID、または foo.bar"); p.add_argument("--source", help="正規の発行者")
    p.add_argument("--key", help="16進のメタデータキー"); p.add_argument("--value")
    p = sub.add_parser("save"); p.add_argument("given", help="payload の16進、または64桁のハッシュ"); p.add_argument("--dir", default="symbol_payloads")
    p = sub.add_parser("resign"); p.add_argument("hash", help="元の取引のハッシュ"); p.add_argument("--dir", default="symbol_payloads")
    p = sub.add_parser("replay"); p.add_argument("hash", help="監視する取引のハッシュ"); p.add_argument("--dir", default="symbol_payloads")
    p.add_argument("--watch", action="store_true", help="4承認が付くまで30秒おきに見張る。--announce もあれば、消えるたびに期限まで入れ直す")
    p.add_argument("--announce", metavar="ダイジェスト", help="どのノードにもなければ実際に送信する。save が示した値を指定する")
    a = ap.parse_args(argv); net = NETS["mainnet"]; r = Report()
    adr = lambda s: parse_address(s, net["id"]) if s else None
    def mosaic(x):
        if not re.fullmatch(r"(0x)?[0-9A-Fa-f]{1,16}", x): raise ValueError("モザイクIDは16桁までの16進")
        return int(x, 16)
    try:
        mos = mosaic(a.mosaic) if getattr(a, "mosaic", None) else net["xym"]
        for k in ("amount", "need", "hours"):
            v = getattr(a, k, None)
            if v is not None and not 0 < v < 2 ** 64: raise ValueError(f"--{k} は正の数")
        if a.cmd == "tx" and a.confirmations is not None and a.confirmations < DEPTH: raise ValueError(f"--confirmations は {DEPTH} 以上")
        if a.cmd in ("tx", "payload") and a.message_file is not None:
            if a.message is not None: raise ValueError("--message と --message-file は一方だけ")
            try:
                with open(a.message_file, "rb") as f: a.message = f.read(1024)
            except OSError as e: raise ValueError(f"--message-file を読めない: {e}")
            if not 0 < len(a.message) < 1024: raise ValueError("--message-file は1〜1023 byte（1件のメッセージに入る長さ）")
        if a.cmd in ("tx", "payload") and not (a.to and a.amount is not None):
            written = a.sender and a.message and a.amount is None       # 入金を伴わないメッセージ（証明書など）の照合
            idle = [f"--{k}" for k in (("mosaic",) if written else ("message", "sender", "mosaic")) if getattr(a, k) is not None]
            if idle: raise ValueError(f"{'、'.join(idle)} は --to と --amount による入金の照合に使う（入金のないメッセージの照合は --sender と --message の両方）。支出には --pay と --pay-message を使う")
        if a.cmd == "account" and a.mosaic and a.need is None: raise ValueError("--mosaic は --need と一緒に使う")
        if a.cmd in ("tx", "payload"): ex = dict(to=adr(a.to), amount=a.amount, mosaic=mos, sender=adr(a.sender), message=a.message)
        if a.cmd == "account": target, pub = adr(a.address), unhex(a.pubkey) if a.pubkey else None
        if a.cmd == "payload":
            raw, me, pay = unhex(a.hex), adr(a.me), []
            if (a.pay or a.max_fee is not None) and not me: raise ValueError("--pay と --max-fee には --me も必要")
            if a.max_fee is None: a.max_fee = 1_000_000
            if a.max_fee < 0: raise ValueError("--max-fee は0以上")
            if a.pay_message and len(a.pay_message) != len(a.pay): raise ValueError("--pay-message は --pay と同じ数だけ、同じ順で指定する")
            for i, x in enumerate(a.pay):
                x, at, frm = x.partition("@"); q = x.split(":")
                if at and not frm or len(q) not in (2, 3) or not re.fullmatch(r"[0-9]+", q[1]) or int(q[1]) == 0: raise ValueError("--pay は 宛先:正の整数[:モザイクID][@支払元]")
                msg = None if not a.pay_message else b"\0" + a.pay_message[i].encode() if a.pay_message[i] else b""
                pay.append((parse_address(frm, net["id"]) if frm else me, parse_address(q[0], net["id"]), mosaic(q[2]) if len(q) == 3 else net["xym"], int(q[1]), msg))
        if a.cmd == "dest":
            me = adr(a.me); plain = len(a.address.replace("-", "").replace(" ", "")) == 39 and "." not in a.address
            target, name = (adr(a.address), None) if plain else (None, namespace_path(a.address))
        if a.cmd == "lock":
            secret, me, owner = unhex(a.secret), adr(a.me), adr(a.owner)
            if len(secret) != 32: raise ValueError("ロックのハッシュは64桁の16進（hash160 は末尾をゼロで埋める）")
            if a.confirm:
                try:
                    with open(a.confirm, encoding="utf-8") as f: a.confirm = json.load(f)
                    int(a.confirm["height"])
                except (OSError, ValueError, KeyError, TypeError) as e: raise ValueError(f"--confirm の証明ファイルを読めない: {e}")
        if a.cmd == "meta":
            source, key, x = adr(a.source), int(a.key, 16) if a.key else None, a.target.replace("-", "")
            if source and key is None: raise ValueError("--source には --key も必要")
            if len(x) == 39 and "." not in x: target, kind, tid = adr(x), 0, 0
            elif re.fullmatch(r"[0-9A-Fa-f]{16}", x): target, tid = None, int(x, 16); kind = 2 if tid >> 63 else 1
            else: target, kind, tid = None, 2, namespace_path(a.target)[-1]
        if a.cmd == "save": unhex(a.given)
        if a.cmd == "replay":
            want, digest = unhex(a.hash), unhex(a.announce) if a.announce is not None else None
            if len(want) != 32 or digest is not None and len(digest) != 32: raise ValueError("ハッシュとダイジェストは64桁の16進")
        if a.cmd == "resign":
            want = unhex(a.hash)
            if len(want) != 32: raise ValueError("ハッシュは64桁の16進")
        if a.cmd == "tx" and len(unhex(a.hash)) != 32: raise ValueError("ハッシュは64桁の16進")
    except ValueError as e:
        r.add(False, "入力", e); return r.dump()
    if a.cmd == "replay" and a.watch: return watch(net, a, want, digest)
    nodes = choose_nodes(net, a.node, r=r, required=a.require_node)
    if not nodes: r.add(None, "ノード", "使えるノードがない"); return r.dump()
    try:
        if a.cmd == "nodes": agree_block(nodes, min(n["height"] for n in nodes) - DEPTH + 1, net, r, "4承認の付いたブロック")
        elif a.cmd == "tx": cmd_tx(net, nodes, a.hash.upper(), ex, r, a.confirmations, a.dir)
        elif a.cmd == "dest":
            if name:
                q = proven_alias(nodes, net, r, path=name)
                if not q: return r.dump()
                if q["kind"] != "address": r.add(False, "宛先", "このネームスペースはアドレスではなくモザイクを指す"); return r.dump()
                target = q["value"]
                if q["owner"] != target: r.add(None, "ネームスペースの所有者", f"{show(q['owner'])} はリンク先と別。所有者はリンク先を付け替えられる")
                r.info("送り方", "ネームスペースではなく、証明したアドレスを直接宛先にすると、付け替えの影響を受けない")
            prefetch(nodes, r, account_jobs(net, [target]) + (account_jobs(net, [me])[2:] if me else []) + mosaic_jobs(net, [mos]))
            check_destination(nodes, target, net, r, me, b"\0" + a.message.encode() if a.message else b"")
            if target != me: check_transfer_rules(nodes, net, r, me, target, [mos])
        elif a.cmd == "lock": cmd_lock(net, nodes, secret, me, a, owner, mos, r)
        elif a.cmd == "meta": cmd_meta(net, nodes, target, source, key, kind, tid, a.value, r)
        elif a.cmd == "save": cmd_save(net, nodes, a.given, a.dir, r)
        elif a.cmd == "resign": cmd_resign(net, nodes, want, a.dir, r)
        elif a.cmd == "replay": cmd_replay(net, nodes, want, a.dir, digest, r)
        elif a.cmd == "account": cmd_account(net, nodes, target, pub, a.need, mos, r)
        else: cmd_payload(net, nodes, raw, me, ex, r, pay, a.max_fee, a.dir)
        if r.verdict != "REJECT": finish(nodes, r)
    except Exception as e: r.add(None, "検証の中断", f"{type(e).__name__}: {e}")
    r.recheck()
    return r.dump()

if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
