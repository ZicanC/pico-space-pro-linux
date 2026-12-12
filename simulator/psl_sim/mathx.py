"""Small vector / quaternion helpers. Quaternions are (x, y, z, w), right-handed, metres, radians."""
import math


def vadd(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def vsub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def vscale(a, s):
    return [a[0] * s, a[1] * s, a[2] * s]


def vdot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def vcross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def vnorm(a):
    return math.sqrt(vdot(a, a))


def vunit(a):
    n = vnorm(a)
    if n == 0.0:
        raise ValueError("zero vector")
    return [a[0] / n, a[1] / n, a[2] / n]


def vlerp(a, b, s):
    return [a[i] + (b[i] - a[i]) * s for i in range(3)]


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz]


def qconj(q):
    return [-q[0], -q[1], -q[2], q[3]]


def qunit(q):
    n = math.sqrt(sum(c * c for c in q))
    return [c / n for c in q]


def qrot(q, v):
    """Rotate v by q."""
    x, y, z, w = q
    # v + 2 w (u x v) + 2 u x (u x v)
    u = [x, y, z]
    c1 = vcross(u, v)
    c2 = vcross(u, c1)
    return [v[i] + 2.0 * (w * c1[i] + c2[i]) for i in range(3)]


def qrot_inv(q, v):
    return qrot(qconj(q), v)


def q_axis_angle(axis, angle):
    s = math.sin(angle / 2.0)
    return [axis[0] * s, axis[1] * s, axis[2] * s, math.cos(angle / 2.0)]


def q_yaw_pitch(yaw, pitch):
    """Ry(yaw) * Rx(pitch): yaw about +Y (left is positive), pitch about +X (up is positive)."""
    return qmul(q_axis_angle([0.0, 1.0, 0.0], yaw), q_axis_angle([1.0, 0.0, 0.0], pitch))


def q_look(direction):
    """Orientation with -Z along direction and no roll."""
    d = vunit(direction)
    yaw = math.atan2(-d[0], -d[2])
    pitch = math.asin(max(-1.0, min(1.0, d[1])))
    return q_yaw_pitch(yaw, pitch)


def yaw_pitch_to(direction):
    d = vunit(direction)
    return math.atan2(-d[0], -d[2]), math.asin(max(-1.0, min(1.0, d[1])))


def pose_mul(a, b):
    """Compose poses (p, q): a * b, b expressed in a's frame."""
    return (vadd(a[0], qrot(a[1], b[0])), qmul(a[1], b[1]))


def pose_inv(a):
    qi = qconj(a[1])
    return (vscale(qrot(qi, a[0]), -1.0), qi)


def q_angle(a, b):
    """Angle between two orientations (radians). atan2 of the relative rotation's vector and
    scalar parts: acos of the dot product would turn a 1e-7 rounding error into 4e-4 rad."""
    d = qmul(qconj(a), b)
    return 2.0 * math.atan2(math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]), abs(d[3]))


def v_angle(a, b):
    """Angle between two directions (radians), well conditioned for small angles."""
    return math.atan2(vnorm(vcross(a, b)), vdot(a, b))


def minjerk(tau):
    """Minimum-jerk blend and its first two derivatives with respect to tau, tau clamped to [0, 1]."""
    if tau <= 0.0:
        return 0.0, 0.0, 0.0
    if tau >= 1.0:
        return 1.0, 0.0, 0.0
    t2 = tau * tau
    t3 = t2 * tau
    s = 10.0 * t3 - 15.0 * t3 * tau + 6.0 * t3 * t2
    ds = 30.0 * t2 - 60.0 * t3 + 30.0 * t2 * t2
    dds = 60.0 * tau - 180.0 * t2 + 120.0 * t3
    return s, ds, dds
