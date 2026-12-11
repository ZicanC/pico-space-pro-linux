/* SDK 自测：链接 OpenXR loader，枚举 API 层（不需要运行时）。 */
#include <stdio.h>
#include <openxr/openxr.h>

int main(void)
{
	uint32_t n = 0;
	XrResult r = xrEnumerateApiLayerProperties(0, &n, NULL);
	printf("psl-sdk hello-openxr: headers %u.%u.%u, xrEnumerateApiLayerProperties -> %d, %u API layers\n",
	       (unsigned)XR_VERSION_MAJOR(XR_CURRENT_API_VERSION), (unsigned)XR_VERSION_MINOR(XR_CURRENT_API_VERSION),
	       (unsigned)XR_VERSION_PATCH(XR_CURRENT_API_VERSION), (int)r, (unsigned)n);
	return r == XR_SUCCESS ? 0 : 1;
}
