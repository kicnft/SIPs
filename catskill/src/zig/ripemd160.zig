//! RIPEMD-160（標準ライブラリにないので自作）。Symbol では 32 バイトの入力にだけ使うので 1 ブロックで足りる
const std = @import("std");

/// 次のラウンドで読むワードの並べ替え
const rho = [16]u4{ 7, 4, 13, 1, 10, 6, 15, 3, 12, 0, 9, 5, 2, 14, 11, 8 };

/// 回転量 [ラウンド][ワード番号]（左右の系列で共通）
const shifts = [5][16]u5{
    .{ 11, 14, 15, 12, 5, 8, 7, 9, 11, 13, 14, 15, 6, 7, 9, 8 },
    .{ 12, 13, 11, 15, 6, 9, 9, 7, 12, 15, 11, 13, 7, 8, 7, 7 },
    .{ 13, 15, 14, 11, 7, 7, 6, 8, 13, 14, 13, 12, 5, 5, 6, 9 },
    .{ 14, 11, 12, 14, 8, 6, 5, 5, 15, 12, 15, 14, 9, 9, 8, 6 },
    .{ 15, 12, 13, 13, 9, 5, 8, 6, 14, 11, 12, 11, 8, 6, 5, 5 },
};

const k_left = [5]u32{ 0x00000000, 0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xA953FD4E };
const k_right = [5]u32{ 0x50A28BE6, 0x5C4DD124, 0x6D703EF3, 0x7A6D76E9, 0x00000000 };
const initial = [5]u32{ 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0 };

fn mix(kind: usize, x: u32, y: u32, z: u32) u32 {
    return switch (kind) {
        0 => x ^ y ^ z,
        1 => (x & y) | (~x & z),
        2 => (x | ~y) ^ z,
        3 => (x & z) | (y & ~z),
        else => x ^ (y | ~z),
    };
}

/// 左右どちらかの系列（16 ステップ × 5 ラウンド）
fn line(words: [16]u32, side: enum { left, right }) [5]u32 {
    var a, var b, var c, var d, var e = initial;
    for (0..5) |round| {
        for (0..16) |step| {
            var word = if (side == .left) step else (9 * step + 5) % 16;
            for (0..round) |_| word = rho[word];
            const kind = if (side == .left) round else 4 - round;
            const k = if (side == .left) k_left[round] else k_right[round];
            const sum = a +% mix(kind, b, c, d) +% words[word] +% k;
            const next = std.math.rotl(u32, sum, shifts[round][word]) +% e;
            a = e;
            e = d;
            d = std.math.rotl(u32, c, 10);
            c = b;
            b = next;
        }
    }
    return .{ a, b, c, d, e };
}

pub fn hash(message: [32]u8) [20]u8 {
    var words: [16]u32 = @splat(0);
    for (words[0..8], 0..) |*word, i| word.* = std.mem.readInt(u32, message[4 * i ..][0..4], .little);
    words[8] = 0x80;
    words[14] = 256; // ビット長
    const left = line(words, .left);
    const right = line(words, .right);
    var out: [20]u8 = undefined;
    for (0..5) |i| {
        const word = initial[(i + 1) % 5] +% left[(i + 2) % 5] +% right[(i + 3) % 5];
        std.mem.writeInt(u32, out[4 * i ..][0..4], word, .little);
    }
    return out;
}
