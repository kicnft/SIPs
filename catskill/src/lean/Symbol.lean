import Crypto
/-! Symbol のアドレスと TransferTransaction -/
namespace Symbol

/-! ## 16 進文字列 -/

def toHex (bs : Bytes) : String :=
  let digit (n : UInt8) := (Nat.digitChar n.toNat).toUpper
  String.ofList (bs.flatMap fun b => [digit (b / 16), digit (b % 16)])

/-- `0x` と桁区切りの `'` は無視する -/
def fromHex? (s : String) : Option Bytes := do
  let digits := ((s.replace "0x" "").replace "'" "").toUpper.toList
  let values ← digits.mapM ("0123456789ABCDEF".toList.idxOf? ·)
  if values.length % 2 ≠ 0 then none
  return be (values.length / 2) (values.foldl (16 * · + ·) 0)

/-! ## アドレス（24 byte ⇔ 39 文字の Base32） -/

def base32 : List Char := "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".toList

def withChecksum (body : Bytes) : Bytes := body ++ (sha3_256 body).take 3

def addressOf (publicKey : Bytes) (networkId : Nat) : Bytes :=
  withChecksum (UInt8.ofNat networkId :: ripemd160 (sha3_256 publicKey))

/-- 24 byte = 192 bit の末尾に 0 を 3 bit 足し、5 bit ずつ 39 文字にする -/
def showAddress (address : Bytes) : String :=
  let n := fromBE address <<< 3
  String.ofList ((List.range 39).map fun i => base32[(n >>> (5 * (38 - i))) % 32]!)

def parseAddress? (s : String) : Option Bytes := do
  let text := (s.replace "-" "").toUpper
  let values ← text.toList.mapM (base32.idxOf? ·)
  let address := be 24 (values.foldl (32 * · + ·) 0 >>> 3)
  if showAddress address = text ∧ withChecksum (address.take 21) = address then address else none

/-! ## TransferTransaction -/

/-- ノードの `/network/properties` から取る値 -/
structure Network where
  id : Nat               -- 0x68 mainnet / 0x98 testnet
  generationHash : Bytes
  epochAdjustment : Nat  -- 秒
  currency : Nat         -- XYM の mosaic id

/-- 署名の対象は offset 108（version）以降 -/
def signedPart (net : Network) (tx : Bytes) : Bytes := net.generationHash ++ tx.drop 108

/-- transaction hash = SHA3-256(署名 ‖ 公開鍵 ‖ generationHash ‖ offset 108 以降) -/
def txHash (net : Network) (tx : Bytes) : Bytes :=
  sha3_256 (slice tx 8 64 ++ slice tx 72 32 ++ signedPart net tx)

/-- XYM とメッセージを送る署名済み TransferTransaction。整数はすべて little endian -/
def signTransfer (net : Network) (seed recipient : Bytes) (amount : Nat) (text : String)
    (deadline : Nat) : Bytes :=
  let message := if text.isEmpty then [] else 0 :: text.toUTF8.toList  -- 先頭の 0 は平文の印
  let mosaics := if amount = 0 then [] else [(net.currency, amount)]
  let size := 160 + 16 * mosaics.length + message.length
  let build (signature : Bytes) : Bytes :=
    le 4 size ++ zeros 4 ++ signature ++ Ed25519.publicKey seed ++ zeros 4
      ++ le 1 1 ++ le 1 net.id ++ le 2 0x4154         -- version, network, type
      ++ le 8 (100 * size) ++ le 8 deadline           -- 最大手数料, deadline
      ++ recipient ++ le 2 message.length ++ le 1 mosaics.length ++ zeros 5
      ++ mosaics.flatMap (fun (id, amount) => le 8 id ++ le 8 amount)
      ++ message
  build (Ed25519.sign seed (signedPart net (build (zeros 64))))

end Symbol
