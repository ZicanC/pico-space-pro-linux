// SPDX-License-Identifier: BSL-1.0
/*
 * psl-vk-instance-ext - does the Vulkan instance offer all of the named instance extensions?
 *
 *   psl-vk-instance-ext <extension>...
 *
 * Used by psl-xr-env to decide how Monado scans out on a leased DRM connector: through the
 * Vulkan driver (needs VK_KHR_display, VK_EXT_direct_mode_display, VK_EXT_acquire_drm_display)
 * or through KMS dumb buffers. Only asks the loader for the instance extension list (which is
 * the union over the installed drivers); no instance or device is created.
 *
 * Exit status: 0 all present, 1 at least one missing (the missing ones are printed),
 *              2 usage, 3 the Vulkan loader failed.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

int
main(int argc, char **argv)
{
	if (argc < 2) {
		fprintf(stderr, "usage: %s <instance extension>...\n", argv[0]);
		return 2;
	}

	uint32_t count = 0;
	VkResult ret = vkEnumerateInstanceExtensionProperties(NULL, &count, NULL);
	if (ret != VK_SUCCESS) {
		fprintf(stderr, "%s: vkEnumerateInstanceExtensionProperties failed (%d)\n", argv[0], (int)ret);
		return 3;
	}
	VkExtensionProperties *props = calloc(count ? count : 1, sizeof(*props));
	if (props == NULL) {
		return 3;
	}
	ret = vkEnumerateInstanceExtensionProperties(NULL, &count, props);
	if (ret != VK_SUCCESS && ret != VK_INCOMPLETE) {
		fprintf(stderr, "%s: vkEnumerateInstanceExtensionProperties failed (%d)\n", argv[0], (int)ret);
		free(props);
		return 3;
	}

	int missing = 0;
	for (int a = 1; a < argc; a++) {
		int found = 0;
		for (uint32_t i = 0; i < count && !found; i++) {
			found = strcmp(props[i].extensionName, argv[a]) == 0;
		}
		if (!found) {
			printf("missing %s\n", argv[a]);
			missing = 1;
		}
	}
	free(props);

	return missing;
}
