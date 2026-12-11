# 启动镜像

由 `analysis/scripts/50_boot_images.sh` 生成（AOSP `unpack_bootimg`）。

## `boot`

```
boot magic: ANDROID!
kernel_size: 45033984
ramdisk size: 0
os version: 16.0.0
os patch level: 2026-11
boot image header version: 4
command line args: 
boot.img signature size: 0
```

- 内核：`Linux version 6.12.58-android16-6-maybe-dirty-4k (kleaf@build-host) (Android (14043575, +pgo, +bolt, +lto, +mlgo, based on r536225) clang version 19.0.1 (https://android.googlesource.com/toolchain/llvm-project b3a530ec6537146650e42be89f1089e9a3588460), LLD 19.0.1) #1 SMP PREEMPT Thu Dec  3 18:23:42 UTC 2026`
- 内核格式：Linux kernel ARM64 boot executable Image, little-endian, 4K pages

## `init_boot`

```
boot magic: ANDROID!
kernel_size: 0
ramdisk size: 2902772
os version: 16.0.0
os patch level: 2026-11
boot image header version: 4
command line args: 
boot.img signature size: 0
```
- ramdisk `ramdisk`：LZ4 compressed data (v0.1-v0.9)，2.8M

## `vendor_boot`

```
boot magic: VNDRBOOT
vendor boot image header version: 4
page size: 0x00001000
kernel load address: 0x00008000
ramdisk load address: 0x01000000
vendor ramdisk total size: 10319916
vendor command line args: video=vfb:640x400,bpp=32,memsize=3072000 nosoftlockup console=ttynull qcom_geni_serial.con_enabled=0 erofs.reserved_pages=64 bootconfig
kernel tags load address: 0x00000100
product name: 
vendor boot image header size: 2128
dtb size: 10809384
dtb address: 0x0000000001f00000
vendor ramdisk table size: 108
vendor ramdisk table: [
    vendor_ramdisk00: {
        size: 10319916
        offset: 0
        type: 0x1
        name: 
        board_id: [
            0x00000000, 0x00000000, 0x00000000, 0x00000000,
            0x00000000, 0x00000000, 0x00000000, 0x00000000,
            0x00000000, 0x00000000, 0x00000000, 0x00000000,
            0x00000000, 0x00000000, 0x00000000, 0x00000000,
        ]
    }
]
vendor bootconfig size: 270
```
- ramdisk `vendor_ramdisk00`：LZ4 compressed data (v0.1-v0.9)，9.8M
- dtb： 10M

## `recovery`

```
boot magic: ANDROID!
kernel_size: 0
ramdisk size: 16969053
os version: 16.0.0
os patch level: 2026-11
boot image header version: 4
command line args: 
boot.img signature size: 0
```
- ramdisk `ramdisk`：LZ4 compressed data (v0.1-v0.9)， 16M

## `kernel` 分区

这不是 Android 启动镜像，而是 Vivian 协处理器的系统，见 [vivian.md](vivian.md)。
