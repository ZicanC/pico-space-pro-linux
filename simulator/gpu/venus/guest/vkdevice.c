// SPDX-License-Identifier: MIT
// psl-venus-device: print the Vulkan physical devices the loader gives this process, one line each:
//   device index=<i> name="<deviceName>" driverID=<id> driver="<driverName>" info="<driverInfo>" type=<deviceType>
// Used by `psl displaytest --gpu venus` to confirm in the guest which device the selected ICD really is
// (with VK_DRIVER_FILES=/usr/share/psl-venus/psl_venus_icd.json it must be "Virtio-GPU Venus (...)", never llvmpipe).
// Exit 0 when at least one device was listed, 1 otherwise.
#include <stdio.h>
#include <vulkan/vulkan.h>

int main(void) {
    VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "psl-venus-device",
                            .apiVersion = VK_API_VERSION_1_2};
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &ai};
    VkInstance inst;
    VkResult r = vkCreateInstance(&ici, NULL, &inst);
    if (r != VK_SUCCESS) { printf("error vkCreateInstance=%d\n", r); return 1; }
    VkPhysicalDevice pd[8];
    uint32_t n = 8;
    r = vkEnumeratePhysicalDevices(inst, &n, pd);
    if ((r != VK_SUCCESS && r != VK_INCOMPLETE) || n == 0) { printf("error no physical device (%d)\n", r); return 1; }
    for (uint32_t i = 0; i < n; i++) {
        VkPhysicalDeviceDriverProperties drv = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES};
        VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &drv};
        vkGetPhysicalDeviceProperties2(pd[i], &p2);
        printf("device index=%u name=\"%s\" driverID=%d driver=\"%s\" info=\"%s\" type=%d\n", i, p2.properties.deviceName,
               drv.driverID, drv.driverName, drv.driverInfo, p2.properties.deviceType);
    }
    vkDestroyInstance(inst, NULL);
    return 0;
}
