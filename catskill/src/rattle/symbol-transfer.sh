#!/bin/bash
# Symbol の送金。組み立てと署名は Rattle（build/symbol-transfer）、通信は curl が受け持つ。
#   symbol-transfer.sh sign <ノードURL> <宛先アドレス> <µXYM> [メッセージ]   署名して表示（送信しない）
#   symbol-transfer.sh announce <ノードURL> <ペイロード> <hash>              送信して承認を待つ
# 秘密鍵は環境変数 SYMBOL_PRIVATE_KEY から読む。同じペイロードは何度送っても承認は 1 回だけ。
set -euo pipefail
here=$(dirname "$(realpath "$0")")
key=${SYMBOL_PRIVATE_KEY:-}
unset SYMBOL_PRIVATE_KEY # curl に渡さない

fail() { echo "エラー: $1" >&2; exit 1; }
rest() { curl -sS -m 15 "$@"; }
# field 名前: 標準入力の JSON から文字列の値を 1 つ取り出す
field() { grep -oE "\"$1\":\"[^\"]*\"" | head -1 | cut -d'"' -f4; }

sign() {
  local node=$1 to=${2//-/} amount=$3 message=${4:-} properties network epoch mosaic deadline result
  [[ $message != *$'\n'* ]] || fail "メッセージに改行は使えません"
  properties=$(rest "$node/network/properties")
  network=$(field identifier <<< "$properties")
  case $network$to in mainnetN* | testnetT*) ;; *) fail "宛先とノードのネットワークが違います" ;; esac
  epoch=$(field epochAdjustment <<< "$properties")
  mosaic=$(field currencyMosaicId <<< "$properties" | tr -d "'")
  deadline=$((($(date +%s) - ${epoch%s} + 2 * 60 * 60) * 1000)) # 2 時間後
  mapfile -t result < <(printf '%s\n' "$key" "$(field generationHashSeed <<< "$properties")" "${mosaic#0x}" \
    "$to" "$amount" "$deadline" "$message" | "$here/build/symbol-transfer")
  [ ${#result[@]} = 3 ] || fail "秘密鍵・宛先・金額・メッセージのどれかが不正です"
  echo "ネットワーク: $network"
  echo "送信元      : ${result[0]}"
  echo "宛先        : $to"
  echo "金額        : $amount µXYM（最大手数料 $((${#result[2]} / 2 * 100)) µXYM）"
  echo "hash        : ${result[1]}"
  echo "ペイロード  : ${result[2]}"
}

announce() {
  local node=$1 payload=$2 hash=$3 status
  rest -X PUT -H 'Content-Type: application/json' -d "{\"payload\":\"$payload\"}" "$node/transactions"
  echo
  for _ in {1..40}; do
    sleep 3
    status=$(rest "$node/transactionStatus/$hash" || true)
    case $(field group <<< "$status") in
      confirmed) echo "承認されました（ブロック $(field height <<< "$status")）"; return ;;
      failed) fail "$(field code <<< "$status")" ;;
    esac
  done
  echo "まだ承認を確認できません。同じ announce をもう一度実行しても、二重には送金されません"
  exit 3
}

case "${1:-} $#" in
  "sign 4" | "sign 5" | "announce 4") "$@" ;;
  *) sed -n '2,5s/^# *//p' "$0"; exit 2 ;;
esac
