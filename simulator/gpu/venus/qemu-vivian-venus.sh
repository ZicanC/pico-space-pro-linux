#!/bin/bash
# psl displaytest --gpu venus 的 QEMU（devtools/local/emu/backends/*-venus.json 的 native_qemu_binary 指向这里，WORK 下的副本）。
# 真正的二进制是 build-vivian-qemu.py 编的 WORK/gpu/venus/prefix/bin/qemu-system-aarch64-vivian（vivian-ep + Venus 补丁）。
# 包一层做两件事：virglrenderer 的 render server 用 dlopen("libvulkan.dylib") 找宿主 Vulkan（Homebrew 的
# vulkan-loader + MoltenVK 在 /opt/homebrew/lib，不在 dyld 的默认回退路径里）；宿主 Vulkan 固定只用 MoltenVK。
# psl displaytest 的证据记录里，model_image_id 是真正的二进制的 sha256，这个包装的 sha256 另记（selftest.frames.gpu）。
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${PSL_WORK:-$(cd "$HERE/../../.." && pwd)}
# 宿主 Vulkan 只认 MoltenVK（Apple GPU）：环境里别的 ICD（例如宿主上装的 lavapipe）不让 render server 选到。
# 客体那边 psl displaytest 还要求设备名是 "Virtio-GPU Venus (Apple …)"（selftest.frames.gpu.device_regex）。
MVK_ICD=/opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json
[ -f "$MVK_ICD" ] || { echo "qemu-vivian-venus.sh: 没有 MoltenVK 的 ICD $MVK_ICD" >&2; exit 1; }
export VK_DRIVER_FILES="$MVK_ICD" VK_ICD_FILENAMES="$MVK_ICD"
unset VK_ADD_DRIVER_FILES
export DYLD_FALLBACK_LIBRARY_PATH="$WORK/gpu/venus/prefix/lib:/opt/homebrew/lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
# 只在测量 Metal 执行证据时用（profile-gpu.py --trace）：/bin/bash 受 SIP 保护，dyld 启动它时就把 DYLD_* 去掉了，
# 所以注入库换个名字传进来，在这里才设成 DYLD_INSERT_LIBRARIES（QEMU 和它起的 render server 都继承）
[ -n "${PSL_VENUS_INSERT:-}" ] && export DYLD_INSERT_LIBRARIES="$PSL_VENUS_INSERT"
unset PSL_VENUS_INSERT
# 只在新旧模型交替对照时用：PSL_VENUS_QEMU=<另一个 qemu-system-aarch64-vivian>（同样的 prefix 库），平时不设
exec "${PSL_VENUS_QEMU:-$WORK/gpu/venus/prefix/bin/qemu-system-aarch64-vivian}" "$@"
