const std = @import("std");

pub fn build(b: *std.Build) void {
    const exe = b.addExecutable(.{
        .name = "symbol-transfer",
        .root_module = b.createModule(.{
            .root_source_file = b.path("main.zig"),
            .target = b.standardTargetOptions(.{}),
            .optimize = .ReleaseSafe, // 桁あふれや範囲外を実行時にも検査する
        }),
    });
    b.installArtifact(exe);
}
