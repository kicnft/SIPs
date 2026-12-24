import Lean.Data.Json
import Std.Time
import Symbol
open Lean Symbol

def usage := "使い方:
  symbol-transfer sign <ノードURL> <宛先アドレス> <µXYM> [メッセージ]
      署名済みペイロードを表示する（送信はしない）。1 XYM = 1000000 µXYM
      秘密鍵は環境変数 SYMBOL_PRIVATE_KEY から読む
  symbol-transfer announce <ノードURL> <ペイロード>
      ペイロードを送信して承認を待つ。同じペイロードは何度送っても承認は 1 回だけ
  symbol-transfer test
      既知の正解値と照合する"

def orFail (value : Option α) (message : String) : IO α :=
  value.getDM (throw (IO.userError message))

/-- curl で REST を呼び、JSON を返す（秘密鍵は子プロセスに渡さない） -/
def rest (url : String) (options : Array String := #[]) : IO Json := do
  let out ← IO.Process.output {
    cmd := "curl", args := #["-sS", "-m", "15"] ++ options ++ #["--url", url]
    env := #[("SYMBOL_PRIVATE_KEY", none)] }
  if out.exitCode ≠ 0 then throw (IO.userError out.stderr)
  IO.ofExcept (Json.parse out.stdout)

def getNetwork (node : String) : IO Network := do
  let json ← rest s!"{node}/network/properties"
  let text (section_ key : String) : IO String :=
    IO.ofExcept do (← (← json.getObjVal? section_).getObjVal? key).getStr?
  return {
    id := if (← text "network" "identifier") = "mainnet" then 0x68 else 0x98
    generationHash := ← orFail (fromHex? (← text "network" "generationHashSeed")) "generationHashSeed が不正"
    epochAdjustment := ← orFail ((← text "network" "epochAdjustment").replace "s" "").toNat? "epochAdjustment が不正"
    currency := fromBE (← orFail (fromHex? (← text "chain" "currencyMosaicId")) "currencyMosaicId が不正") }

def sign (node recipient amount message : String) : IO UInt32 := do
  let seed ← orFail ((← IO.getEnv "SYMBOL_PRIVATE_KEY").bind fromHex?) "SYMBOL_PRIVATE_KEY に秘密鍵の hex が必要です"
  if seed.length ≠ 32 then throw (IO.userError "秘密鍵は 32 byte です")
  let net ← getNetwork node
  let to ← orFail (parseAddress? recipient) "宛先アドレスが不正です"
  if to.head? ≠ some (UInt8.ofNat net.id) then throw (IO.userError "宛先とノードのネットワークが違います")
  let microXym ← orFail amount.toNat? "金額は µXYM の整数で指定してください"
  if microXym ≥ 2 ^ 64 ∨ message.utf8ByteSize > 1023 then throw (IO.userError "金額かメッセージが大きすぎます")
  let now := (← Std.Time.Timestamp.now).toMillisecondsSinceUnixEpoch.toInt.toNat
  let deadline := now - net.epochAdjustment * 1000 + 2 * 60 * 60 * 1000  -- 2 時間後
  let tx := signTransfer net seed to microXym message deadline
  IO.println s!"ネットワーク: {if net.id = 0x68 then "mainnet" else "testnet"}"
  IO.println s!"送信元      : {showAddress (addressOf (Ed25519.publicKey seed) net.id)}"
  IO.println s!"宛先        : {showAddress to}"
  IO.println s!"金額        : {microXym} µXYM（最大手数料 {100 * tx.length} µXYM）"
  IO.println s!"hash        : {toHex (txHash net tx)}"
  IO.println s!"ペイロード  : {toHex tx}"
  return 0

def announce (node payload : String) : IO UInt32 := do
  let tx ← orFail (fromHex? payload) "ペイロードが hex ではありません"
  let hash := toHex (txHash (← getNetwork node) tx)
  let body := (Json.mkObj [("payload", payload)]).compress
  let reply ← rest s!"{node}/transactions" #["-X", "PUT", "-H", "Content-Type: application/json", "-d", body]
  IO.println s!"ノードの応答: {reply.compress}\nhash: {hash}"
  for _ in [0:40] do
    IO.sleep 3000
    let status ← try rest s!"{node}/transactionStatus/{hash}" catch _ => pure Json.null
    match status.getObjValD "group" with
    | "confirmed" => IO.println "承認されました"; return 0
    | "failed" => IO.println s!"失敗しました: {status.getObjValD "code"}"; return 1
    | _ => pure ()
  IO.println "まだ承認を確認できません。同じ announce をもう一度実行しても、二重には送金されません"
  return 3

/-- cat_skill.md の GOLDEN（mainnet・使い捨て鍵）。鍵からペイロードまで全部通る -/
def test : IO UInt32 := do
  let net : Network := {
    id := 0x68, epochAdjustment := 0, currency := 0x6BED913FA20223F8
    generationHash := (fromHex? "57F7DA205008026C776CB6AED843393F04CD458E0AA2D9F1D5F31A402072B2D6").get! }
  let seed := be 32 1
  let address := addressOf (Ed25519.publicKey seed) net.id
  let tx := signTransfer net seed address 1000000 "test" 100000000000
  let ok := showAddress address = "NB6QOVCUOFRCF5QJSKPIQMLUVWGJS3KYFC6J77Y"
    ∧ parseAddress? "NB6QOVCUOFRCF5QJSKPIQMLUVWGJS3KYFC6J77Y" = some address
    ∧ toHex (txHash net tx) = "D09D83904A071F6FAFA5DD9215C95854A002C6DA680C44A6FCBD5555B6542DDB"
  IO.println (if ok then "OK" else "NG")
  return if ok then 0 else 1

def main (args : List String) : IO UInt32 :=
  match args with
  | ["sign", node, recipient, amount] => sign node recipient amount ""
  | ["sign", node, recipient, amount, message] => sign node recipient amount message
  | ["announce", node, payload] => announce node payload
  | ["test"] => test
  | _ => do IO.println usage; return 2
