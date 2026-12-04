// Zig 0.13 standard library primitives. No private material is linked into the binary.
const std = @import("std");
export fn ac_mac(out: *[32]u8, key: *const [32]u8, data: [*]const u8, n: usize) void {
    std.crypto.auth.hmac.sha2.HmacSha256.create(out, data[0..n], key);
}
export fn ac_sha(out: *[32]u8, data: [*]const u8, n: usize) void {
    std.crypto.hash.sha2.Sha256.hash(data[0..n], out, .{});
}
export fn ac_crc(data: [*]const u8, n: usize) u32 {
    return std.hash.Crc32.hash(data[0..n]);
}
