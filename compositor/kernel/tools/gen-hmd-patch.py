import re,sys,shutil,os
p='drivers/gpu/drm/virtio/virtgpu_display.c'
if not os.path.exists(p+'.orig'): shutil.copy(p,p+'.orig')
s=open(p+'.orig').read()
helper='''
#include <linux/moduleparam.h>
/*
 * PSL test only: make one virtio-gpu output stand in for the PICO Space Pro
 * head-mounted display link, so that compositor / OpenXR runtime configuration
 * can be exercised in QEMU.
 *   virtio_gpu.psl_hmd=N          output N-1 gets the two link timings of the
 *                                 device ("dpu" 4160x2176@90, "bypass" 3552x3840@72)
 *   virtio_gpu.psl_non_desktop=1  ...and is flagged non-desktop, which is what
 *                                 the real panel driver is expected to do, so
 *                                 Wayland compositors offer it for DRM leasing
 *                                 instead of using it as a desktop output.
 * Never meant for a device kernel.
 */
static int virtio_gpu_psl_hmd;
module_param_named(psl_hmd, virtio_gpu_psl_hmd, int, 0400);
static int virtio_gpu_psl_non_desktop;
module_param_named(psl_non_desktop, virtio_gpu_psl_non_desktop, int, 0400);

static const struct drm_display_mode virtio_gpu_psl_hmd_modes[] = {
	/* DT timing@1: h fp/pw/bp 301/4/12, v fp/pw/bp 28/1/4, 90 Hz */
	{ DRM_MODE("4160x2176", DRM_MODE_TYPE_DRIVER, 890072,
		   4160, 4461, 4465, 4477, 0, 2176, 2204, 2205, 2209, 0, 0) },
	/* DT timing@0: h fp/pw/bp 16/4/12, v fp/pw/bp 30/1/18, 72 Hz */
	{ DRM_MODE("3552x3840", DRM_MODE_TYPE_DRIVER, 1003549,
		   3552, 3568, 3572, 3584, 0, 3840, 3870, 3871, 3889, 0, 0) },
};

static bool virtio_gpu_output_is_psl_hmd(struct virtio_gpu_output *output)
{
	return virtio_gpu_psl_hmd > 0 && output->index == virtio_gpu_psl_hmd - 1;
}

void virtio_gpu_psl_hmd_apply(struct drm_connector *connector)
{
	struct virtio_gpu_output *output =
		drm_connector_to_virtio_gpu_output(connector);

	if (!virtio_gpu_output_is_psl_hmd(output) || !virtio_gpu_psl_non_desktop)
		return;
	/*
	 * The EDID update resets this, so it is re-applied on every probe and
	 * after every EDID update (virtgpu_vq.c).
	 */
	connector->display_info.non_desktop = true;
	drm_object_property_set_value(&connector->base,
				      connector->dev->mode_config.non_desktop_property,
				      1);
}

static int virtio_gpu_psl_hmd_add_modes(struct drm_connector *connector)
{
	struct virtio_gpu_output *output =
		drm_connector_to_virtio_gpu_output(connector);
	struct drm_display_mode *mode;
	int i, count = 0;

	if (!virtio_gpu_output_is_psl_hmd(output))
		return 0;
	for (i = 0; i < ARRAY_SIZE(virtio_gpu_psl_hmd_modes); i++) {
		mode = drm_mode_duplicate(connector->dev,
					  &virtio_gpu_psl_hmd_modes[i]);
		if (!mode)
			continue;
		drm_mode_probed_add(connector, mode);
		count++;
	}
	return count;
}
'''
a='static int virtio_gpu_conn_get_modes(struct drm_connector *connector)\n'
assert a in s
s=s.replace(a,helper.lstrip('\n')+'\n'+a)
old='''	count = drm_edid_connector_add_modes(connector);
	if (count)
		return count;
'''
new='''	virtio_gpu_psl_hmd_apply(connector);
	count = drm_edid_connector_add_modes(connector);
	if (count)
		return count + virtio_gpu_psl_hmd_add_modes(connector);
'''
assert old in s; s=s.replace(old,new)
old='''	drm_connector_attach_encoder(connector, encoder);
	drm_connector_register(connector);
'''
new='''	drm_connector_attach_encoder(connector, encoder);
	virtio_gpu_psl_hmd_apply(connector);
	drm_connector_register(connector);
'''
assert old in s; s=s.replace(old,new)
open(p,'w').write(s)

# virtgpu_drv.h：声明；virtgpu_vq.c：EDID 更新之后重新应用
for p,old,new in (
 ('drivers/gpu/drm/virtio/virtgpu_drv.h','void virtio_gpu_modeset_fini(struct virtio_gpu_device *vgdev);\n','void virtio_gpu_modeset_fini(struct virtio_gpu_device *vgdev);\nvoid virtio_gpu_psl_hmd_apply(struct drm_connector *connector);\n'),
 ('drivers/gpu/drm/virtio/virtgpu_vq.c','	drm_edid_connector_update(&output->conn, new_edid);\n','	drm_edid_connector_update(&output->conn, new_edid);\n	virtio_gpu_psl_hmd_apply(&output->conn);\n'),
):
    if not os.path.exists(p+'.orig'): shutil.copy(p,p+'.orig')
    t=open(p+'.orig').read(); assert t.count(old)==1, p
    open(p,'w').write(t.replace(old,new))
