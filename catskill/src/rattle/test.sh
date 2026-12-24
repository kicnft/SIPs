#!/bin/bash
# cat_skill.md の正解値（mainnet・使い捨て鍵）と照合する
here=$(dirname "$(realpath "$0")")
address=NB6QOVCUOFRCF5QJSKPIQMLUVWGJS3KYFC6J77Y
result=$(printf '%s\n' 0000000000000000000000000000000000000000000000000000000000000001 \
  57F7DA205008026C776CB6AED843393F04CD458E0AA2D9F1D5F31A402072B2D6 6BED913FA20223F8 \
  $address 1000000 100000000000 test | "$here/build/symbol-transfer" | head -2)
expected=$address$'\n'D09D83904A071F6FAFA5DD9215C95854A002C6DA680C44A6FCBD5555B6542DDB
if [ "$result" = "$expected" ]; then echo OK; else echo NG; exit 1; fi
