// SPDX-License-Identifier: BSL-1.0
#define _GNU_SOURCE
#include "environment.h"

#include <math.h>
#include <pthread.h>
#include <string.h>

/*
 * Small things
 */

typedef struct
{
	float x, y, z;
} v3;

static inline v3 v(float x, float y, float z) { return (v3){x, y, z}; }
static inline v3 add(v3 a, v3 b) { return v(a.x + b.x, a.y + b.y, a.z + b.z); }
static inline v3 mul(v3 a, float s) { return v(a.x * s, a.y * s, a.z * s); }
static inline v3 mix(v3 a, v3 b, float t) { return v(a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t); }
static inline float dot(v3 a, v3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static inline float clamp01(float x) { return x < 0 ? 0 : x > 1 ? 1 : x; }

static inline float
smooth(float a, float b, float x)
{
	x = clamp01((x - a) / (b - a));
	return x * x * (3 - 2 * x);
}

static v3
norm(v3 a)
{
	return mul(a, 1 / sqrtf(dot(a, a)));
}

// A colour as it is written in a drawing program, in linear light
static v3
rgb(int hex)
{
	float c[3];
	for (int i = 0; i < 3; i++) {
		float s = (float)(hex >> (16 - 8 * i) & 255) / 255;
		c[i] = s <= 0.04045f ? s / 12.92f : powf((s + 0.055f) / 1.055f, 2.4f);
	}
	return v(c[0], c[1], c[2]);
}

static inline uint32_t
hash3(int x, int y, int z)
{
	uint32_t h = (uint32_t)x * 0x8da6b343u ^ (uint32_t)y * 0xd8163841u ^ (uint32_t)z * 0xcb1ab31fu;
	h = (h ^ (h >> 15)) * 0x2c1b3c6du;
	h = (h ^ (h >> 12)) * 0x297a2d39u;
	return h ^ (h >> 15);
}

static inline float
rnd(uint32_t h)
{
	return (float)(h >> 8) * (1.0f / 16777216);
}

static inline float
grad(uint32_t h, float x, float y, float z)
{
	switch (h & 15) {
	case 0: case 12: return x + y;
	case 1: case 14: return y - x;
	case 2: return x - y;
	case 3: return -x - y;
	case 4: return x + z;
	case 5: return z - x;
	case 6: return x - z;
	case 7: return -x - z;
	case 8: return y + z;
	case 9: case 13: return z - y;
	case 10: return y - z;
	default: return -y - z;
	}
}

// Smooth noise, about -1 ... 1
static float
noise(float x, float y, float z)
{
	float fx = floorf(x), fy = floorf(y), fz = floorf(z);
	int i = (int)fx, j = (int)fy, k = (int)fz;
	x -= fx, y -= fy, z -= fz;
	float u = x * x * x * (x * (x * 6 - 15) + 10), w = y * y * y * (y * (y * 6 - 15) + 10), t = z * z * z * (z * (z * 6 - 15) + 10);
	float c[2][2][2];
	for (int a = 0; a < 8; a++) {
		int dx = a & 1, dy = a >> 1 & 1, dz = a >> 2;
		c[dx][dy][dz] = grad(hash3(i + dx, j + dy, k + dz), x - (float)dx, y - (float)dy, z - (float)dz);
	}
	float r = 0;
	for (int a = 0; a < 8; a++) {
		int dx = a & 1, dy = a >> 1 & 1, dz = a >> 2;
		r += c[dx][dy][dz] * (dx ? u : 1 - u) * (dy ? w : 1 - w) * (dz ? t : 1 - t);
	}
	return r;
}

// Several of them on top of each other, each twice as fine and half as strong
static float
fbm(float x, float y, float z, int n)
{
	float r = 0, a = 0.5f;
	for (int i = 0; i < n; i++, a *= 0.5f) {
		r += a * noise(x, y, z);
		x = x * 2.03f + 17.1f, y = y * 2.03f - 9.7f, z = z * 2.03f + 4.3f;
	}
	return r;
}

// The same with sharp crests, 0 ... 1
static float
ridged(float x, float y, float z, int n)
{
	float r = 0, a = 0.5f, w = 1;
	for (int i = 0; i < n; i++, a *= 0.5f) {
		float s = 1 - fabsf(noise(x, y, z));
		s *= s * w;
		w = clamp01(s * 1.8f);
		r += a * s;
		x = x * 2.03f + 17.1f, y = y * 2.03f - 9.7f, z = z * 2.03f + 4.3f;
	}
	return r;
}

/*
 * Mountains far away: several ranges, one behind the other. Each is a line over the longitude (it closes at the back).
 */

struct range
{
	float freq, base, high; // how many mountains around, how high its foot and its peaks are (degrees)
	int seed, octaves;
	float far; // 0 near ... 1 lost in the haze
};

static float
range_height(const struct range *r, float sinl, float cosl)
{
	float s = (float)r->seed * 13.7f;
	float broad = 0.5f + 0.5f * noise(sinl * r->freq * 0.31f + s, cosl * r->freq * 0.31f, s);
	return r->base + r->high * (0.35f + 0.65f * broad) * ridged(sinl * r->freq + s, cosl * r->freq - s, 0.5f + s, r->octaves) * 1.5f;
}

/*
 * Stars: the same ones every time. Each row looks only at those near it.
 */

struct star
{
	float lat, lon, power, warm;
};

static const v3 star_cold = {0.75f, 0.86f, 1.0f}, star_warm = {1.0f, 0.86f, 0.68f};

static v3
stars_at(float lat, float lon, float coslat, float pixel)
{
	// The sphere in strips of 2 degrees, each with as many cells as fit around it.
	v3 sum = v(0, 0, 0);
	const float strip = 2 * (float)M_PI / 180;
	int row = (int)floorf(lat / strip);
	float size = fmaxf(pixel * 0.75f, 0.00055f); // no smaller than the picture can show
	for (int i = row - 1; i <= row + 1; i++) {
		float middle = ((float)i + 0.5f) * strip, cm = cosf(middle);
		int cells = (int)(2 * (float)M_PI * fmaxf(cm, 0.01f) / strip) + 1;
		float at = (lon + (float)M_PI) / (2 * (float)M_PI) * (float)cells;
		int col = (int)floorf(at);
		for (int j = col - 1; j <= col + 1; j++) {
			int jj = ((j % cells) + cells) % cells;
			for (int k = 0; k < 3; k++) { // up to three in a cell
				uint32_t h = hash3(i * 7 + k, jj, 911 + k);
				float lat0 = ((float)i + rnd(h)) * strip;
				float lon0 = ((float)j + rnd(h * 0x9e3779b1u)) / (float)cells * 2 * (float)M_PI - (float)M_PI;
				float dy = lat - lat0, dx = (lon - lon0) * coslat;
				float d2 = (dx * dx + dy * dy) / (size * size);
				if (d2 > 30) {
					continue;
				}
				uint32_t g = hash3(jj, i, 77 + k);
				float m = rnd(g), power = 0.05f + 1.6f * powf(m, 14); // many weak ones, few strong ones
				float s = power * (expf(-d2) + 0.06f * expf(-d2 * 0.16f) * m);
				float keep = (0.00055f * 0.00055f) / (size * size); // the same light when it is drawn larger
				sum = add(sum, mul(mix(star_cold, star_warm, rnd(g * 0x9e3779b1u) * 0.8f), s * (0.35f + 0.65f * keep)));
			}
		}
	}
	return sum;
}

/*
 * 1. A lake in the evening
 */

static const struct range lake_ranges[] = {
    {2.6f, 1.2f, 15.0f, 3, 6, 0.86f},
    {4.1f, 0.4f, 9.5f, 8, 6, 0.62f},
    {6.5f, 0.0f, 5.6f, 21, 6, 0.34f},
};

static v3 lake_sun;

static v3
lake_sky(v3 d)
{
	float up = fmaxf(d.y, 0), s = fmaxf(dot(d, lake_sun), 0);
	float side = 0.5f + 0.5f * (d.x * lake_sun.x + d.z * lake_sun.z) / sqrtf((d.x * d.x + d.z * d.z) * (lake_sun.x * lake_sun.x + lake_sun.z * lake_sun.z) + 1e-9f);
	v3 low = mix(rgb(0x7f8fb0), rgb(0xf2b184), side * side), mid = mix(rgb(0x55719f), rgb(0xb99bab), side), high = rgb(0x223a66);
	v3 c = mix(low, mid, smooth(0.0f, 0.24f, up));
	c = mix(c, high, smooth(0.12f, 0.85f, up));
	c = add(c, mul(rgb(0xffb070), 0.42f * powf(s, 9)));
	c = add(c, mul(rgb(0xffd9a8), 0.55f * powf(s, 70)));
	// Thin clouds, drawn out along the wind
	if (d.y > 0.01f) {
		float k = 1 / (d.y + 0.12f), x = d.x * k, z = d.z * k;
		float f = fbm(x * 0.62f + 3.1f, 4.2f, z * 1.75f, 6) + 0.35f * fbm(x * 0.21f, 9.4f, z * 0.6f, 3);
		float a = smooth(0.03f, 0.42f, f) * smooth(0.01f, 0.13f, d.y) * 0.62f;
		v3 lit = mix(rgb(0x8e93b4), rgb(0xffc7a0), clamp01(side * side * 1.1f - up * 0.35f));
		c = mix(c, lit, a);
	}
	return c;
}

// With the mountains in front of it. elev: degrees
static v3
lake_far(v3 d, float elev, float sinl, float cosl)
{
	v3 c = lake_sky(d);
	float side = 0.5f + 0.5f * dot(norm(v(d.x, 0, d.z)), norm(v(lake_sun.x, 0, lake_sun.z)));
	v3 haze = mix(rgb(0x8493b4), rgb(0xeab590), side * side);
	for (int i = 0; i < 3; i++) {
		const struct range *r = &lake_ranges[i];
		float h = range_height(r, sinl, cosl);
		float in = smooth(0.02f, -0.02f, elev - h);
		if (in <= 0) {
			continue;
		}
		// Slopes: lighter where they face the light, haze that lies in the valleys
		float rough = fbm(sinl * r->freq * 5 + 7, elev * 0.45f, cosl * r->freq * 5, 5);
		v3 rock = mix(rgb(0x1f3140), rgb(0x3c4a58), clamp01(0.5f + rough * 1.4f));
		float low = expf(-fmaxf(elev, 0) * 0.55f / (1 + (float)i * 0.4f));
		float t = clamp01(r->far + (1 - r->far) * 0.55f * low);
		c = mix(c, mix(rock, haze, t), in);
	}
	return c;
}

static v3
lake(v3 d, float elev, float sinl, float cosl)
{
	if (d.y >= 0) {
		return lake_far(d, elev, sinl, cosl);
	}
	// The water: what is above it, mirrored by small waves
	float t = 1.6f / fmaxf(-d.y, 1e-4f), x = d.x * t, z = d.z * t;
	float fine = clamp01(1 / (1 + t * 0.045f)), near = clamp01(1 / (1 + t * 0.35f));
	float nx = 0.030f * noise(x * 0.9f, 1.5f, z * 2.6f) * fine + 0.022f * noise(x * 2.7f, 7.5f, z * 7.0f) * near +
	           0.010f * noise(x * 0.11f, 3.5f, z * 0.34f);
	float nz = 0.060f * noise(x * 0.8f + 40, 2.5f, z * 2.4f) * fine + 0.035f * noise(x * 2.5f, 5.5f, z * 6.6f + 9) * near +
	           0.022f * noise(x * 0.09f, 6.5f, z * 0.31f);
	v3 r = norm(v(d.x + nx, -d.y + fabsf(nz) * 0.9f + 0.004f, d.z + nz * 0.4f));
	float rl = sqrtf(r.x * r.x + r.z * r.z), e = atan2f(r.y, rl) * 180 / (float)M_PI;
	v3 mirror = lake_far(r, e, r.x / rl, -r.z / rl);
	float graze = 1 + d.y, fresnel = 0.06f + 0.94f * graze * graze * graze * graze * graze;
	v3 deep = mix(rgb(0x14303a), rgb(0x0b1c26), clamp01(-d.y * 1.3f));
	v3 c = mix(deep, mirror, clamp01(fresnel * 0.94f + 0.05f));
	// Mist over the far shore
	float side = 0.5f + 0.5f * dot(norm(v(d.x, 0, d.z)), norm(v(lake_sun.x, 0, lake_sun.z)));
	v3 haze = mix(rgb(0x8493b4), rgb(0xeab590), side * side);
	return mix(c, haze, 0.55f * expf(elev * 0.75f));
}

/*
 * 2. Above the clouds, in the morning
 */

static v3 cloud_sun;

static v3
cloud_sky(v3 d)
{
	float s = fmaxf(dot(d, cloud_sun), 0), up = fmaxf(d.y, 0);
	v3 c = mix(rgb(0xcfe0ee), rgb(0x86b2dc), smooth(0, 0.22f, up));
	c = mix(c, rgb(0x2f66ab), smooth(0.12f, 0.95f, up));
	c = add(c, mul(rgb(0xfff0d8), 0.30f * powf(s, 6) + 0.6f * powf(s, 90)));
	if (d.y > 0.02f) {
		float k = 1 / (d.y + 0.1f), f = fbm(d.x * k * 0.5f + 9, 2.2f, d.z * k * 1.3f, 6);
		c = mix(c, rgb(0xf4f8fc), smooth(0.08f, 0.5f, f) * smooth(0.02f, 0.2f, d.y) * 0.45f);
	}
	return c;
}

static float
cloud_top(float x, float z, int n)
{
	return fbm(x * 0.045f, 3.3f, z * 0.045f, n) + 0.45f * fabsf(fbm(x * 0.13f + 5, 8.1f, z * 0.13f, n - 1));
}

static v3
clouds(v3 d, float elev, float sinl, float cosl)
{
	v3 sky = cloud_sky(d);
	// Two peaks look out of the sea of clouds.
	static const struct range peaks = {3.4f, -2.2f, 8.6f, 5, 6, 0.55f};
	float h = range_height(&peaks, sinl, cosl);
	if (elev < h) {
		float rough = fbm(sinl * 19, elev * 0.5f, cosl * 19, 5), snow = smooth(0.8f, 3.6f, elev + rough * 5);
		v3 rock = mix(mix(rgb(0x5d7087), rgb(0x7d8da0), clamp01(0.5f + rough)), rgb(0xeaf1f8), snow * 0.85f);
		sky = mix(sky, mix(rock, rgb(0xcfe0ee), 0.42f + 0.5f * expf(-fmaxf(elev, 0) * 1.1f)), smooth(0.03f, -0.03f, elev - h));
	}
	if (d.y >= 0) {
		float edge = expf(-elev * 1.4f); // the haze at the horizon
		return mix(sky, rgb(0xdfe9f2), 0.75f * edge);
	}
	// The upper side of the clouds, as a landscape 14 m below: a few steps along the ray until it is under them.
	float t = 9 / -d.y, step = 0;
	int n = t > 400 ? 3 : 5;
	for (int i = 0; i < 7; i++) {
		float x = d.x * t, y = d.y * t, z = d.z * t;
		step = (y + 14 - 7.5f * cloud_top(x, z, 3)) / fmaxf(-d.y, 0.05f) * 0.55f;
		t += step;
	}
	float x = d.x * t, z = d.z * t, e = 0.6f + t * 0.012f;
	float c0 = cloud_top(x, z, n), cx = cloud_top(x + e, z, n), cz = cloud_top(x, z + e, n);
	v3 normal = norm(v(-(cx - c0) * 9 / e, 1, -(cz - c0) * 9 / e));
	float light = clamp01(0.28f + 0.85f * dot(normal, cloud_sun)), thick = clamp01(0.55f + c0 * 1.5f);
	v3 c = mix(rgb(0x8fa9c8), rgb(0xfffaf2), light * (0.55f + 0.45f * thick));
	return mix(c, rgb(0xdfe9f2), clamp01(1 - expf(-t / 420)) * 0.95f);
}

/*
 * 3. A clear night
 */

static const struct range night_ranges[] = {
    {3.1f, 0.6f, 8.5f, 31, 6, 0.30f},
    {5.3f, -0.6f, 5.5f, 44, 7, 0.0f},
};
static v3 galaxy;

static v3
night(v3 d, float elev, float lat, float lon, float coslat, float sinl, float cosl, float pixel)
{
	float up = fmaxf(d.y, 0);
	v3 c = mix(rgb(0x2b3f63), rgb(0x0b1226), smooth(0, 0.42f, up));
	c = add(c, mul(rgb(0x3a6a7c), 0.35f * expf(-up * 11) * (0.6f + 0.4f * d.x)));
	if (d.y > -0.12f) {
		// The band of the galaxy: a great circle, with dark clouds in it
		float off = dot(d, galaxy), wide = off + 0.09f * fbm(d.x * 2.3f, d.y * 2.3f, d.z * 2.3f, 4);
		float band = expf(-wide * wide * 26), core = expf(-wide * wide * 130);
		float dust = fbm(d.x * 5.5f + 3, d.y * 5.5f, d.z * 5.5f, 6), lane = smooth(-0.05f, 0.33f, dust + 0.10f);
		v3 glow = mix(rgb(0x36466f), rgb(0x8f7f86), core);
		c = add(c, mul(glow, (0.55f * band + 0.55f * core) * (0.35f + 0.9f * fbm(d.x * 9, d.y * 9 + 5, d.z * 9, 5) + 0.35f) * (1 - 0.72f * lane * band)));
		v3 s = stars_at(lat, lon, coslat, pixel);
		c = add(c, mul(s, (0.45f + 0.9f * band) * smooth(-0.02f, 0.12f, d.y)));
	}
	for (int i = 0; i < 2; i++) {
		const struct range *r = &night_ranges[i];
		float h = range_height(r, sinl, cosl), in = smooth(0.025f, -0.025f, elev - h);
		if (in > 0) {
			v3 rock = mix(rgb(0x070c17), rgb(0x26395a), r->far + 0.25f * expf(-fmaxf(elev, 0) * 0.6f));
			c = mix(c, rock, in);
		}
	}
	if (d.y < 0) {
		// A meadow in the dark: hardly more than its shape
		float t = 1.6f / fmaxf(-d.y, 1e-3f), x = d.x * t, z = d.z * t;
		float tex = fbm(x * 1.7f, 2, z * 1.7f, 5) * clamp01(6 / t) + 0.4f * fbm(x * 0.12f, 5, z * 0.12f, 4);
		v3 g = mix(rgb(0x060b12), rgb(0x15232e), clamp01(0.45f + tex));
		c = mix(g, rgb(0x0d1626), expf(elev * 0.5f));
	}
	return c;
}

/*
 * 4. A quiet room without anything in it: light from above, a floor
 */

static v3
studio(v3 d)
{
	v3 wall = mix(rgb(0x4e625e), rgb(0x2b3a38), smooth(-0.05f, 0.75f, d.y));
	float lamp = fmaxf(dot(d, norm(v(0, 0.86f, -0.5f))), 0);
	v3 c = add(wall, mul(rgb(0xbfd2ca), 0.16f * powf(lamp, 5)));
	if (d.y < 0) {
		float t = 1.6f / -d.y, x = d.x * t, z = d.z * t + 1.9f, r2 = x * x + z * z;
		v3 floor = mix(rgb(0x3c4c49), rgb(0x24312f), smooth(0, 1, -d.y));
		floor = add(floor, mul(rgb(0xcfe0d8), 0.17f * expf(-r2 * 0.16f)));
		c = mix(floor, c, expf(d.y * 26)); // the edge between floor and wall is round
	}
	return c;
}

/*
 * All of them
 */

static const struct env_info infos[] = {
    {"lake", "Lakeside", "湖边", 0.42f},
    {"clouds", "Above the clouds", "云海", 0.75f},
    {"night", "Night sky", "夜空", 0.07f},
    {"studio", "Studio", "摄影棚", 0.10f},
};

int env_count(void) { return (int)(sizeof(infos) / sizeof(infos[0])); }

const struct env_info *
env_info(int i)
{
	return i >= 0 && i < env_count() ? &infos[i] : NULL;
}

int
env_find(const char *id)
{
	for (int i = 0; i < env_count(); i++) {
		if (!strcmp(infos[i].id, id)) {
			return i;
		}
	}
	return -1;
}

// Bright parts are not cut off but come close to white slowly.
static float
shoulder(float x)
{
	return x < 0.8f ? x : 1 - 0.2f * expf(-(x - 0.8f) / 0.2f);
}

static uint8_t
byte(float x, float dither)
{
	x = shoulder(fmaxf(x, 0));
	x = x <= 0.0031308f ? 12.92f * x : 1.055f * powf(x, 1 / 2.4f) - 0.055f;
	x = x * 255 + 0.5f + dither;
	return x <= 0 ? 0 : x >= 255 ? 255 : (uint8_t)x;
}

// d: a unit vector, -z is straight ahead. pixel: how far apart the points of the picture are (radians)
static v3
env_color(int i, v3 d, float pixel)
{
	float coslat = sqrtf(d.x * d.x + d.z * d.z), lat = atan2f(d.y, coslat), sinl = 0, cosl = 1;
	if (coslat > 1e-6f) {
		sinl = d.x / coslat, cosl = -d.z / coslat;
	}
	float elev = lat * 180 / (float)M_PI;
	switch (i) {
	case 0: return lake(d, elev, sinl, cosl);
	case 1: return clouds(d, elev, sinl, cosl);
	case 2: return night(d, elev, lat, atan2f(sinl, cosl), coslat, sinl, cosl, pixel);
	default: return studio(d);
	}
}

static pthread_once_t once = PTHREAD_ONCE_INIT;

static void
begin(void)
{
	lake_sun = norm(v(-0.36f, 0.085f, -0.93f));
	cloud_sun = norm(v(0.55f, 0.42f, -0.72f));
	galaxy = norm(v(0.72f, 0.52f, 0.46f));
}

// The pixel of a colour, at x, y: a little noise instead of steps in the slow gradients
static uint32_t
pixel_of(v3 c, int x, int y)
{
	uint32_t n = hash3(x, y, 5);
	float dither = (rnd(n) + rnd(n * 0x9e3779b1u) - 1) * 0.75f;
	return 0xff000000u | (uint32_t)byte(c.x, dither) << 16 | (uint32_t)byte(c.y, dither) << 8 | byte(c.z, dither);
}

void
env_rows(int i, enum env_form form, uint32_t *px, int w, int h, int y0, int y1)
{
	const float pi = (float)M_PI, pixel = pi / (float)h;
	pthread_once(&once, begin);
	for (int y = y0; y < y1; y++) {
		float a = ((float)y + 0.5f) * pixel, sa = sinf(a), ca = cosf(a); // from the pole at the top
		uint32_t *p = px + (size_t)(y - y0) * (size_t)w;
		for (int x = 0; x < w; x++) {
			float b = ((float)x + 0.5f) / (float)w * 2 * pi - pi, sb = sinf(b), cb = cosf(b);
			v3 u = v(sb * sa, ca, -cb * sa); // the layer's own frame: the pole is +y
			p[x] = pixel_of(env_color(i, form == ENV_POLE_AHEAD ? v(u.x, -u.z, -u.y) : u, pixel), x, y);
		}
	}
}

void
env_look(int i, float yaw, float pitch, float fov, uint32_t *px, int w, int h)
{
	const float k = tanf(fov / 2) * 2 / (float)w, sy = sinf(yaw), cy = cosf(yaw), sp = sinf(pitch), cp = cosf(pitch);
	pthread_once(&once, begin);
	for (int y = 0; y < h; y++) {
		for (int x = 0; x < w; x++) {
			float right = ((float)x + 0.5f - (float)w / 2) * k, up = ((float)h / 2 - (float)y - 0.5f) * k;
			float dy = up * cp + sp, dz = up * sp - cp; // turned up, then to the left
			px[y * w + x] = pixel_of(env_color(i, norm(v(right * cy + dz * sy, dy, dz * cy - right * sy)), k), x, y);
		}
	}
}
