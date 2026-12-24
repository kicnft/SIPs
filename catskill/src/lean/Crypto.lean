/-! Symbol が使うハッシュ（SHA3-256, SHA-512, RIPEMD-160）と Ed25519 署名 -/

abbrev Bytes := List UInt8

/-! ## バイト列 -/

/-- little endian の `size` バイト -/
def le (size n : Nat) : Bytes := (List.range size).map fun i => UInt8.ofNat (n >>> (8 * i))
def be (size n : Nat) : Bytes := (le size n).reverse
def fromLE (bs : Bytes) : Nat := bs.foldr (fun b n => n * 256 + b.toNat) 0
def fromBE (bs : Bytes) : Nat := fromLE bs.reverse
def zeros (n : Nat) : Bytes := List.replicate n 0

def slice (bs : Bytes) (start size : Nat) : Bytes := (bs.drop start).take size

/-- `size` バイトずつに区切る -/
def chunks (size : Nat) (bs : Bytes) : Array Bytes :=
  (Array.range (bs.length / size)).map fun i => slice bs (size * i) size

def rotl64 (x : UInt64) (n : Nat) : UInt64 := ⟨x.toBitVec.rotateLeft n⟩
def rotr64 (x : UInt64) (n : Nat) : UInt64 := ⟨x.toBitVec.rotateRight n⟩
def rotl32 (x : UInt32) (n : Nat) : UInt32 := ⟨x.toBitVec.rotateLeft n⟩

/-! ## SHA3-256（FIPS 202） -/

def keccakRC : List UInt64 := [
  0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
  0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
  0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
  0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
  0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
  0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]

/-- 回転量。添字は x + 5y -/
def keccakRot : Array Nat :=
  #[0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39, 41, 45, 15, 21, 8, 18, 2, 61, 56, 14]

def keccakRound (a : Array UInt64) (rc : UInt64) : Array UInt64 := Id.run do
  -- θ
  let c := (Array.range 5).map fun x =>
    a[x]! ^^^ a[x + 5]! ^^^ a[x + 10]! ^^^ a[x + 15]! ^^^ a[x + 20]!
  let d := (Array.range 5).map fun x => c[(x + 4) % 5]! ^^^ rotl64 c[(x + 1) % 5]! 1
  -- ρ と π
  let mut b := a
  for x in [0:5] do
    for y in [0:5] do
      b := b.set! (y + 5 * ((2 * x + 3 * y) % 5)) (rotl64 (a[x + 5 * y]! ^^^ d[x]!) keccakRot[x + 5 * y]!)
  -- χ と ι
  let chi := (Array.range 25).map fun i =>
    let row := i / 5 * 5
    b[i]! ^^^ (~~~b[row + (i + 1) % 5]! &&& b[row + (i + 2) % 5]!)
  return chi.modify 0 (· ^^^ rc)

def sha3_256 (msg : Bytes) : Bytes := Id.run do
  let rate := 136
  let pad := 0x06 :: zeros (rate - 1 - msg.length % rate)
  let pad := pad.dropLast ++ [pad.getLast! ||| 0x80]
  let mut state := Array.replicate 25 (0 : UInt64)
  for block in chunks rate (msg ++ pad) do
    let words := (chunks 8 block).map (UInt64.ofNat ∘ fromLE)
    state := keccakRC.foldl keccakRound (state.mapIdx fun i s => s ^^^ words.getD i 0)
  return (state.toList.take 4).flatMap (le 8 ·.toNat)

/-! ## SHA-512（FIPS 180-4） -/

def primes : List Nat :=
  (List.range 410).filter fun n => 2 ≤ n ∧ (List.range n).all fun d => d < 2 ∨ n % d ≠ 0

/-- `r ^ k ≤ n` となる最大の `r`（上のビットから決める） -/
def root (k n : Nat) : Nat :=
  (List.range 68).foldr (fun i r => if (r + 2 ^ i) ^ k ≤ n then r + 2 ^ i else r) 0

/-- 定数は素数の平方根・立方根の小数部 64 bit（規格の定義どおりに計算する） -/
def sha512H : Array UInt64 := (primes.take 8).toArray.map fun p => UInt64.ofNat (root 2 (p <<< 128))
def sha512K : Array UInt64 := primes.toArray.map fun p => UInt64.ofNat (root 3 (p <<< 192))

def sha512Block (state : Array UInt64) (block : Bytes) : Array UInt64 := Id.run do
  let mut w := (chunks 8 block).map (UInt64.ofNat ∘ fromBE)
  let mut s := state
  for t in [0:80] do
    if t ≥ 16 then
      let x := w[t - 15]!
      let y := w[t - 2]!
      w := w.push (w[t - 16]! + w[t - 7]! + (rotr64 x 1 ^^^ rotr64 x 8 ^^^ (x >>> 7))
        + (rotr64 y 19 ^^^ rotr64 y 61 ^^^ (y >>> 6)))
    let #[a, b, c, d, e, f, g, h] := s | unreachable!
    let t1 := h + (rotr64 e 14 ^^^ rotr64 e 18 ^^^ rotr64 e 41) + ((e &&& f) ^^^ (~~~e &&& g))
      + sha512K[t]! + w[t]!
    let t2 := (rotr64 a 28 ^^^ rotr64 a 34 ^^^ rotr64 a 39) + ((a &&& b) ^^^ (a &&& c) ^^^ (b &&& c))
    s := #[t1 + t2, a, b, c, d + t1, e, f, g]
  return state.zipWith (· + ·) s

def sha512 (msg : Bytes) : Bytes :=
  let padded := msg ++ [0x80] ++ zeros ((239 - msg.length % 128) % 128) ++ be 16 (8 * msg.length)
  ((chunks 128 padded).foldl sha512Block sha512H).toList.flatMap (be 8 ·.toNat)

/-! ## RIPEMD-160 -/

/-- 次のラウンドで読むワードの並べ替え -/
def rmdRho : Array Nat := #[7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8]

/-- 回転量 [ラウンド][ワード番号]（左右の系列で共通） -/
def rmdShift : Array (Array Nat) := #[
  #[11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8],
  #[12, 13, 11, 15, 6, 9, 9, 7, 12, 15, 11, 13, 7, 8, 7, 7],
  #[13, 15, 14, 11, 7, 7, 6, 8, 13, 14, 13, 12, 5, 5, 6, 9],
  #[14, 11, 12, 14, 8, 6, 5, 5, 15, 12, 15, 14, 9, 9, 8, 6],
  #[15, 12, 13, 13, 9, 5, 8, 6, 14, 11, 12, 11, 8, 6, 5, 5]]

def rmdF : List (UInt32 → UInt32 → UInt32 → UInt32) := [
  fun x y z => x ^^^ y ^^^ z,
  fun x y z => (x &&& y) ||| (~~~x &&& z),
  fun x y z => (x ||| ~~~y) ^^^ z,
  fun x y z => (x &&& z) ||| (y &&& ~~~z),
  fun x y z => x ^^^ (y ||| ~~~z)]

/-- 定数は 2, 3, 5, 7 の平方根（左）・立方根（右）の 2^30 倍 -/
def rmdKLeft : List UInt32 := 0 :: [2, 3, 5, 7].map fun p => UInt32.ofNat (root 2 (p <<< 60))
def rmdKRight : List UInt32 := [2, 3, 5, 7].map (fun p => UInt32.ofNat (root 3 (p <<< 90))) ++ [0]

/-- 左右どちらかの系列（16 ステップ × 5 ラウンド） -/
def rmdLine (state words : Array UInt32) (firstOrder : List Nat)
    (rounds : List ((UInt32 → UInt32 → UInt32 → UInt32) × UInt32)) : Array UInt32 := Id.run do
  let mut s := state
  let mut order := firstOrder
  for (f, k) in rounds, shift in rmdShift do
    for i in order do
      let #[a, b, c, d, e] := s | unreachable!
      s := #[e, rotl32 (a + f b c d + words[i]! + k) shift[i]! + e, b, rotl32 c 10, d]
    order := order.map (rmdRho[·]!)
  return s

def rmdBlock (h : Array UInt32) (block : Bytes) : Array UInt32 :=
  let words := (chunks 4 block).map (UInt32.ofNat ∘ fromLE)
  let left := rmdLine h words (List.range 16) (rmdF.zip rmdKLeft)
  let right := rmdLine h words ((List.range 16).map fun i => (9 * i + 5) % 16) (rmdF.reverse.zip rmdKRight)
  (Array.range 5).map fun i => h[(i + 1) % 5]! + left[(i + 2) % 5]! + right[(i + 3) % 5]!

def ripemd160 (msg : Bytes) : Bytes :=
  let padded := msg ++ [0x80] ++ zeros ((119 - msg.length % 64) % 64) ++ le 8 (8 * msg.length)
  let init := #[0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0]
  ((chunks 64 padded).foldl rmdBlock init).toList.flatMap (le 4 ·.toNat)

/-! ## Ed25519（RFC 8032） -/
namespace Ed25519

def P : Nat := 2 ^ 255 - 19
/-- 基点の位数 -/
def L : Nat := 2 ^ 252 + 27742317777372353535851937790883648493

/-- 演算 `op` で `x` を `n` 回合成する（冪乗にも、点のスカラー倍にも使う） -/
def repeated (op : α → α → α) (unit x : α) (n : Nat) : α :=
  (List.range 256).foldr (fun i r => if n.testBit i then op (op r r) x else op r r) unit

def inv (x : Nat) : Nat := repeated (· * · % P) 1 x (P - 2)

def d : Nat := (P - 121665) * inv 121666 % P

/-- 拡張座標。x = X/Z, y = Y/Z, xy = T/Z -/
structure Point where (X Y Z T : Nat)

def base : Point :=
  let x := 15112221349535400772501151409588531511454012693041857206046113283949847762202
  let y := 46316835694926478169428394003475163141307993866256225615783033603165251855960
  ⟨x, y, 1, x * y % P⟩

def add (p q : Point) : Point :=
  let a := (p.Y + P - p.X) * (q.Y + P - q.X) % P
  let b := (p.Y + p.X) * (q.Y + q.X) % P
  let c := 2 * d * p.T * q.T % P
  let z := 2 * p.Z * q.Z % P
  let (e, f, g, h) := (b + P - a, z + P - c, z + c, b + a)
  ⟨e * f % P, g * h % P, f * g % P, e * h % P⟩

/-- 基点の `n` 倍を 32 byte にしたもの -/
def mulBase (n : Nat) : Bytes :=
  let p := repeated add ⟨0, 1, 1, 0⟩ base n
  let x := p.X * inv p.Z % P
  let y := p.Y * inv p.Z % P
  le 32 (y + x % 2 * 2 ^ 255)

/-- 秘密鍵から決まる秘密スカラー（clamp 済み） -/
def secretScalar (seed : Bytes) : Nat :=
  fromLE ((sha512 seed).take 32) % 2 ^ 254 / 8 * 8 + 2 ^ 254

def publicKey (seed : Bytes) : Bytes := mulBase (secretScalar seed)

def sign (seed msg : Bytes) : Bytes :=
  let r := fromLE (sha512 ((sha512 seed).drop 32 ++ msg)) % L
  let R := mulBase r
  let k := fromLE (sha512 (R ++ publicKey seed ++ msg)) % L
  R ++ le 32 ((r + k * secretScalar seed) % L)

end Ed25519
