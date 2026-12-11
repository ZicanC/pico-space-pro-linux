/* android-headers 在 glibc + GCC 下使用时的兼容定义。
 * Android 16 的头文件依赖 clang 的可空性标注和 bionic <sys/cdefs.h> 的可用性宏。
 * 用法：编译时加 -include android-gcc-compat.h（android-headers.pc 的 Cflags 已带）。 */
#ifndef ANDROID_GCC_COMPAT_H_
#define ANDROID_GCC_COMPAT_H_
#ifndef __clang__
#define _Nonnull
#define _Nullable
#define _Null_unspecified
#endif
#ifndef __BIONIC__
#ifndef __INTRODUCED_IN
#define __INTRODUCED_IN(api_level)
#endif
#ifndef __DEPRECATED_IN
#define __DEPRECATED_IN(api_level, ...)
#endif
#ifndef __REMOVED_IN
#define __REMOVED_IN(api_level, ...)
#endif
#ifndef __INTRODUCED_IN_LLNDK
#define __INTRODUCED_IN_LLNDK(vendor_api_level)
#endif
#ifndef __BIONIC_AVAILABILITY_GUARD
#define __BIONIC_AVAILABILITY_GUARD(api_level) 1
#endif
#ifndef __ANDROID_API__
#define __ANDROID_API__ 36
#endif
#endif
#endif
