# psl_dw_edma: unmodified mainline dw-edma as an external module

Verbatim copies of `linux-6.12.58` (tarball sha256 `5f1c4c54...13ac`, signature
verified, `$WORK/stageA/cache/kernel/linux-6.12.58.tar.xz`). Nothing in this
directory is edited; there is no patch directory, and `drivers/build.sh` applies
none. If a change ever becomes necessary it belongs in `patches/NNNN-*.patch`
(same convention as `drivers/psl_virtio_rpmsg_bus`), never in the files below.

| file in this module | source in the tarball | sha256 |
|---|---|---|
| `dw-edma/dw-edma-core.c` | `drivers/dma/dw-edma/dw-edma-core.c` | `1c834f2c1a3489bedf21cd47226ad3c88bf258d9c79477978fb02158b41bb2a8` |
| `dw-edma/dw-edma-core.h` | `drivers/dma/dw-edma/dw-edma-core.h` | `7f8064cc61293d8056e62597ad14bbcf5c84c0a5c4cf6ff7237aa7150860092d` |
| `dw-edma/dw-edma-v0-core.c` | `drivers/dma/dw-edma/dw-edma-v0-core.c` | `42569d6a8529d022eab4d3b0c88b9ef5ba0ce23ac31a12c01daa9fcfeb472d20` |
| `dw-edma/dw-edma-v0-core.h` | `drivers/dma/dw-edma/dw-edma-v0-core.h` | `d9f14cb751405397eb8fd987582694ebaf59817de37909a680f960d1b09dc58d` |
| `dw-edma/dw-edma-v0-debugfs.c` | `drivers/dma/dw-edma/dw-edma-v0-debugfs.c` | `07781d3965fd1f528af87eb8e64295c72415b31cadbaa0960d490481670882b3` |
| `dw-edma/dw-edma-v0-debugfs.h` | `drivers/dma/dw-edma/dw-edma-v0-debugfs.h` | `6afba07a76abd763389a34f8e0a6cf3db6a25f857b3ed7d835f95f39c36f778f` |
| `dw-edma/dw-edma-v0-regs.h` | `drivers/dma/dw-edma/dw-edma-v0-regs.h` | `603e18a904c5782a03e4815b48c67a2f80db6594f122b7f3320f581cf9ffe5b5` |
| `dw-edma/dw-hdma-v0-core.c` | `drivers/dma/dw-edma/dw-hdma-v0-core.c` | `37087c8990b9a259bec75c4726989efc81ac99fdbadc0986e2727fa2093af082` |
| `dw-edma/dw-hdma-v0-core.h` | `drivers/dma/dw-edma/dw-hdma-v0-core.h` | `477847a382394bf5f2280943563235c2847ddb7fc8b095cd968a5757d92db79a` |
| `dw-edma/dw-hdma-v0-debugfs.c` | `drivers/dma/dw-edma/dw-hdma-v0-debugfs.c` | `cd5702514d841b7886b03d30eb7509c2cd2dbbce14de3a2098856d4e5a5756f6` |
| `dw-edma/dw-hdma-v0-debugfs.h` | `drivers/dma/dw-edma/dw-hdma-v0-debugfs.h` | `c49b5a620efaf3aa081c36031327d625f0430b50f1cac407bf58ad7bdab100ba` |
| `dw-edma/dw-hdma-v0-regs.h` | `drivers/dma/dw-edma/dw-hdma-v0-regs.h` | `693becb629288bf4021f7b8a6769a738cd4b7aa1bb3877a78ca2d303161660b3` |
| `dmaengine.h` | `drivers/dma/dmaengine.h` | `09d1c31b6a025adc25a6529854642689ab4302ae19007923f9cfa68f7733ec28` |
| `virt-dma.h` | `drivers/dma/virt-dma.h` | `695955f347bf51c852fd527c46943277694f812416d3e142991a6f120c3ddad3` |

`dw-edma-core.c` includes `"../dmaengine.h"` and `"../virt-dma.h"`, which is why
those two headers sit one directory above `dw-edma/` here, exactly as in the
kernel tree. `drivers/dma/virt-dma.c` is **not** copied: both build targets
export the `vchan_*` functions (and the stock GKI permits importing them), so
the copy would collide with the kernel's own virtual-channel implementation.

Not built: `dw-edma-pcie.c` (it would have to bind the endpoint's PCI function,
which `psl_vivian_pci` owns) and `Kconfig`/`Makefile` (replaced by `Kbuild`).

Details, build and measurements: `docs/b6-driver.md`.
