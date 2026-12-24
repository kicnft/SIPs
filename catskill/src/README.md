# symbol-3lang

Symbol ブロックチェーンに `TransferTransaction`（XYM とメッセージの送金）を送る最小のサンプルです。
Symbol SDK を使わずに、同じことを 3 つの言語で書いています。

| フォルダ | 言語 | 動作を確認した環境 | 通信 |
|---|---|---|---|
| [`lean/`](lean) | Lean 4.37.1 | Windows 11 | `curl` を呼ぶ |
| [`rattle/`](rattle) | Rattle（commit `3237c14`） | WSL2（Ubuntu 24.04） | シェルスクリプトから `curl` を呼ぶ |
| [`zig/`](zig) | Zig 0.17.1 | Windows 11 | 標準ライブラリ |

3 つとも、メインネットで承認されることを確認しました（2026-12-24）。

## 注意

- **学習用のサンプルです。** 大きな金額を扱う鍵では使わないでください。
- Lean 版と Rattle 版の Ed25519 は自作で、処理時間が秘密鍵によって変わります。他人と共有しているマシンでは使わないでください。
- Rattle 版は、証明を省く方法でコンパイルしています。正しさの保証はありません。
- 秘密鍵は環境変数 `SYMBOL_PRIVATE_KEY` から読みます。ソースコードやコマンドの引数に書かないでください。

## ビルド

### Lean

[elan](https://github.com/leanprover/elan) を入れてから:

```bash
cd lean
lake build
./.lake/build/bin/symbol-transfer test    # OK と出れば成功
```

### Zig

[Zig 0.17.1](https://ziglang.org/download/) を入れてから（版が違うとビルドできないことがあります）:

```bash
cd zig
zig build
./zig-out/bin/symbol-transfer test        # OK と出れば成功
```

### Rattle（x86-64 Linux / WSL2 のみ）

`gcc` と `rustup` が必要です。初回は 20 分ほどかかり、メモリを 8 GB ほど使います。

```bash
git clone https://github.com/anthropics/rattle ~/rattle
git -C ~/rattle checkout 3237c1496bb7566637d2bacf51c67d8c984d4e56
cd rattle
bash build.sh ~/rattle                    # 最後に OK と出れば成功
```

正式な Rattle コンパイラは作らず、証明支援系の AnTT だけでコンパイルします。

## 使い方

`sign` は署名して表示するだけで、送信しません。内容を確かめてから `announce` で送ります。
金額は µXYM の整数です（1 XYM = 1000000）。

```bash
read -rs SYMBOL_PRIVATE_KEY && export SYMBOL_PRIVATE_KEY   # 画面と履歴に残さずに入力する

symbol-transfer sign     <ノードURL> <宛先アドレス> <µXYM> [メッセージ]
symbol-transfer announce <ノードURL> <ペイロード>
```

Rattle 版は `bash symbol-transfer.sh` を使います。`announce` の最後に、`sign` が表示した hash も付けてください。

同じペイロードは、何度 `announce` しても承認は 1 回だけです。
一方、`sign` をやり直すと別のトランザクションになるので、両方送ると 2 回送金されます。
