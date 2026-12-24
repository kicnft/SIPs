//! Symbol のアドレスと TransferTransaction
const std = @import("std");
const ripemd160 = @import("ripemd160.zig");
const Allocator = std.mem.Allocator;
pub const KeyPair = std.crypto.sign.Ed25519.KeyPair;

fn sha3(parts: []const []const u8) [32]u8 {
    var hasher: std.crypto.hash.sha3.Sha3_256 = .init(.{});
    for (parts) |part| hasher.update(part);
    var out: [32]u8 = undefined;
    hasher.final(&out);
    return out;
}

// ---- アドレス（24 バイト ⇔ 39 文字の Base32）

pub const Address = [24]u8;
const base32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

fn withChecksum(body: [21]u8) Address {
    return body ++ sha3(&.{&body})[0..3].*;
}

pub fn addressOf(public_key: [32]u8, network: u8) Address {
    return withChecksum([1]u8{network} ++ ripemd160.hash(sha3(&.{&public_key})));
}

/// 192 bit の末尾に 0 を 3 bit 足し、5 bit ずつ 39 文字にする
pub fn showAddress(address: Address) [39]u8 {
    var bits = @as(u195, std.mem.readInt(u192, &address, .big)) << 3;
    var text: [39]u8 = undefined;
    for (0..39) |i| {
        text[38 - i] = base32[@intCast(bits % 32)];
        bits >>= 5;
    }
    return text;
}

pub fn parseAddress(text: []const u8) ?Address {
    if (text.len != 39) return null;
    var bits: u195 = 0;
    for (text) |char| bits = (bits << 5) | (std.mem.findScalar(u8, base32, char) orelse return null);
    var address: Address = undefined;
    std.mem.writeInt(u192, &address, @intCast(bits >> 3), .big);
    const valid = bits % 8 == 0 and std.mem.eql(u8, &address, &withChecksum(address[0..21].*));
    return if (valid) address else null;
}

// ---- TransferTransaction

/// ノードの /network/properties から取る値
pub const Network = struct {
    id: u8, // 0x68 mainnet / 0x98 testnet
    generation_hash: [32]u8,
    epoch: u64, // 秒
    currency: u64, // XYM の mosaic id
};

pub const max_message = 1023; // 平文の印の 1 バイトと合わせて 1024

/// XYM とメッセージを送る署名済みの TransferTransaction。整数はすべて little endian
pub fn signTransfer(
    arena: Allocator,
    net: Network,
    keys: KeyPair,
    recipient: Address,
    amount: u64,
    message: []const u8,
    deadline: u64,
) ![]u8 {
    const message_size = if (message.len == 0) 0 else 1 + message.len;
    const mosaic_count: u8 = if (amount == 0) 0 else 1;
    const size = 160 + 16 * @as(usize, mosaic_count) + message_size;

    const tx = try arena.alloc(u8, size);
    var out: std.Io.Writer = .fixed(tx);
    try out.writeInt(u32, @intCast(size), .little);
    try out.splatByteAll(0, 4 + 64); // 予約、署名（最後に入れる）
    try out.writeAll(&keys.public_key.toBytes());
    try out.splatByteAll(0, 4);
    try out.writeAll(&.{ 1, net.id }); // version, network
    try out.writeInt(u16, 0x4154, .little); // type
    try out.writeInt(u64, 100 * size, .little); // 最大手数料
    try out.writeInt(u64, deadline, .little);
    try out.writeAll(&recipient);
    try out.writeInt(u16, @intCast(message_size), .little);
    try out.writeByte(mosaic_count);
    try out.splatByteAll(0, 5);
    if (mosaic_count == 1) {
        try out.writeInt(u64, net.currency, .little);
        try out.writeInt(u64, amount, .little);
    }
    if (message.len > 0) {
        try out.writeByte(0); // 平文の印
        try out.writeAll(message);
    }

    // 署名の対象は generationHash と offset 108（version）以降
    const signed_part = try std.mem.concat(arena, u8, &.{ &net.generation_hash, tx[108..] });
    const signature = try keys.sign(signed_part, null);
    tx[8..72].* = signature.toBytes();
    return tx;
}

/// transaction hash = SHA3-256(署名 ‖ 公開鍵 ‖ generationHash ‖ offset 108 以降)
pub fn txHash(net: Network, tx: []const u8) [32]u8 {
    return sha3(&.{ tx[8..104], &net.generation_hash, tx[108..] });
}
