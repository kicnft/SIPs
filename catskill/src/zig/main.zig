const std = @import("std");
const symbol = @import("symbol.zig");
const Io = std.Io;

const usage =
    \\使い方:
    \\  symbol-transfer sign <ノードURL> <宛先アドレス> <µXYM> [メッセージ]
    \\      署名済みペイロードを表示する（送信はしない）。1 XYM = 1000000 µXYM
    \\      秘密鍵は環境変数 SYMBOL_PRIVATE_KEY から読む
    \\  symbol-transfer announce <ノードURL> <ペイロード>
    \\      ペイロードを送信して承認を待つ。同じペイロードは何度送っても承認は 1 回だけ
    \\  symbol-transfer test
    \\      既知の正解値と照合する
;

const App = struct {
    arena: std.mem.Allocator,
    io: Io,
    out: *Io.Writer,
    http: std.http.Client,

    fn print(app: *App, comptime format: []const u8, args: anytype) !void {
        try app.out.print(format ++ "\n", args);
        try app.out.flush();
    }

    /// REST を呼ぶ。body があれば PUT、なければ GET
    fn rest(app: *App, url: []const u8, body: ?[]const u8) ![]u8 {
        var reply: Io.Writer.Allocating = .init(app.arena);
        _ = try app.http.fetch(.{
            .location = .{ .url = url },
            .method = if (body == null) .GET else .PUT,
            .payload = body,
            .headers = .{ .content_type = .{ .override = "application/json" } },
            .response_writer = &reply.writer,
        });
        return reply.written();
    }

    fn get(app: *App, comptime T: type, comptime path: []const u8, args: anytype) !T {
        const reply = try app.rest(try std.fmt.allocPrint(app.arena, path, args), null);
        return std.json.parseFromSliceLeaky(T, app.arena, reply, .{ .ignore_unknown_fields = true });
    }

    fn getNetwork(app: *App, node: []const u8) !symbol.Network {
        const Properties = struct {
            network: struct { identifier: []const u8, generationHashSeed: []const u8, epochAdjustment: []const u8 },
            chain: struct { currencyMosaicId: []const u8 },
        };
        const it = try app.get(Properties, "{s}/network/properties", .{node});
        const currency = try std.mem.replaceOwned(u8, app.arena, it.chain.currencyMosaicId, "'", "");
        return .{
            .id = if (std.mem.eql(u8, it.network.identifier, "mainnet")) 0x68 else 0x98,
            .generation_hash = parseHex(32, it.network.generationHashSeed) orelse return error.BadGenerationHash,
            .epoch = try std.fmt.parseInt(u64, std.mem.trimEnd(u8, it.network.epochAdjustment, "s"), 10),
            .currency = try std.fmt.parseInt(u64, currency, 0),
        };
    }
};

fn parseHex(comptime size: usize, text: []const u8) ?[size]u8 {
    var bytes: [size]u8 = undefined;
    if (text.len != 2 * size) return null;
    _ = std.fmt.hexToBytes(&bytes, text) catch return null;
    return bytes;
}

fn fail(comptime message: []const u8) noreturn {
    std.debug.print("エラー: " ++ message ++ "\n", .{});
    std.process.exit(1);
}

fn sign(app: *App, private_key: []const u8, node: []const u8, to: []const u8, amount: []const u8, message: []const u8) !u8 {
    const seed = parseHex(32, private_key) orelse fail("SYMBOL_PRIVATE_KEY に秘密鍵の hex（64 文字）が必要です");
    const recipient = symbol.parseAddress(to) orelse fail("宛先アドレスが不正です");
    const micro_xym = std.fmt.parseInt(u64, amount, 10) catch fail("金額は µXYM の整数で指定してください");
    if (message.len > symbol.max_message) fail("メッセージが長すぎます");
    const net = try app.getNetwork(node);
    if (recipient[0] != net.id) fail("宛先とノードのネットワークが違います");

    const keys: symbol.KeyPair = try .generateDeterministic(seed);
    const now: u64 = @intCast(Io.Clock.real.now(app.io).toMilliseconds());
    const deadline = now - net.epoch * 1000 + 2 * 60 * 60 * 1000; // 2 時間後
    const tx = try symbol.signTransfer(app.arena, net, keys, recipient, micro_xym, message, deadline);

    try app.print("ネットワーク: {s}", .{if (net.id == 0x68) "mainnet" else "testnet"});
    try app.print("送信元      : {s}", .{symbol.showAddress(symbol.addressOf(keys.public_key.toBytes(), net.id))});
    try app.print("宛先        : {s}", .{to});
    try app.print("金額        : {d} µXYM（最大手数料 {d} µXYM）", .{ micro_xym, 100 * tx.len });
    try app.print("hash        : {X}", .{&symbol.txHash(net, tx)});
    try app.print("ペイロード  : {X}", .{tx});
    return 0;
}

fn announce(app: *App, node: []const u8, payload: []const u8) !u8 {
    const buffer = try app.arena.alloc(u8, payload.len / 2);
    const tx = std.fmt.hexToBytes(buffer, payload) catch fail("ペイロードが hex ではありません");
    if (tx.len < 160 or std.mem.readInt(u32, tx[0..4], .little) != tx.len) fail("ペイロードの長さが不正です");
    const hash = symbol.txHash(try app.getNetwork(node), tx);

    const url = try std.fmt.allocPrint(app.arena, "{s}/transactions", .{node});
    const body = try std.fmt.allocPrint(app.arena, "{{\"payload\":\"{s}\"}}", .{payload});
    try app.print("ノードの応答: {s}\nhash: {X}", .{ try app.rest(url, body), &hash });

    const Status = struct { group: []const u8 = "", code: []const u8 = "" };
    for (0..40) |_| {
        try app.io.sleep(.fromSeconds(3), .awake);
        const status = app.get(Status, "{s}/transactionStatus/{X}", .{ node, &hash }) catch continue;
        if (std.mem.eql(u8, status.group, "confirmed")) {
            try app.print("承認されました", .{});
            return 0;
        }
        if (std.mem.eql(u8, status.group, "failed")) {
            try app.print("失敗しました: {s}", .{status.code});
            return 1;
        }
    }
    try app.print("まだ承認を確認できません。同じ announce をもう一度実行しても、二重には送金されません", .{});
    return 3;
}

/// cat_skill.md の正解値（mainnet・使い捨て鍵）。鍵から hash まで全部通る
fn selfTest(app: *App) !u8 {
    const net: symbol.Network = .{
        .id = 0x68,
        .generation_hash = parseHex(32, "57F7DA205008026C776CB6AED843393F04CD458E0AA2D9F1D5F31A402072B2D6").?,
        .epoch = 0,
        .currency = 0x6BED913FA20223F8,
    };
    const keys: symbol.KeyPair = try .generateDeterministic(@as([31]u8, @splat(0)) ++ [1]u8{1});
    const address = symbol.parseAddress("NB6QOVCUOFRCF5QJSKPIQMLUVWGJS3KYFC6J77Y").?;
    const tx = try symbol.signTransfer(app.arena, net, keys, address, 1000000, "test", 100000000000);
    const expected = parseHex(32, "D09D83904A071F6FAFA5DD9215C95854A002C6DA680C44A6FCBD5555B6542DDB").?;
    const ok = std.mem.eql(u8, &address, &symbol.addressOf(keys.public_key.toBytes(), net.id)) and
        std.mem.eql(u8, &expected, &symbol.txHash(net, tx));
    try app.print("{s}", .{if (ok) "OK" else "NG"});
    return if (ok) 0 else 1;
}

extern "kernel32" fn SetConsoleOutputCP(code_page: u32) callconv(.winapi) i32;

pub fn main(init: std.process.Init) !u8 {
    if (@import("builtin").os.tag == .windows) _ = SetConsoleOutputCP(65001); // UTF-8 で表示する

    const arena = init.arena.allocator();
    var buffer: [4096]u8 = undefined;
    var stdout: Io.File.Writer = .initStreaming(.stdout(), init.io, &buffer); // 追記リダイレクトでも上書きしない
    var app: App = .{
        .arena = arena,
        .io = init.io,
        .out = &stdout.interface,
        .http = .{ .allocator = arena, .io = init.io },
    };

    const args = try init.minimal.args.toSlice(arena);
    const command = if (args.len > 1) args[1] else "";
    if (std.mem.eql(u8, command, "sign") and (args.len == 5 or args.len == 6)) {
        const private_key = init.environ_map.get("SYMBOL_PRIVATE_KEY") orelse "";
        return sign(&app, private_key, args[2], args[3], args[4], if (args.len == 6) args[5] else "");
    }
    if (std.mem.eql(u8, command, "announce") and args.len == 4) return announce(&app, args[2], args[3]);
    if (std.mem.eql(u8, command, "test") and args.len == 2) return selfTest(&app);
    try app.print(usage, .{});
    return 2;
}
