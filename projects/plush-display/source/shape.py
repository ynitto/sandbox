"""ぬいぐるみの形（符号付き距離）。単位は独自で全高 1.56。+X=向かって右 / -Y=正面 / +Z=上。

形・色分け・骨のウェイトが同じ寸法を参照するよう、寸法はこのファイルにだけ置く。
"""
import numpy as np

HEIGHT = 1.56
SHOULDER = np.array([.165, .01, .895])
ELBOW = np.array([.395, .01, .700])
WRIST = np.array([.560, .01, .560])
HAND = np.array([.615, .005, .512])
HIP = np.array([.115, .0, .40])
KNEE = np.array([.140, .0, .235])
ANKLE = np.array([.155, .0, .110])
EAR_ROOT = np.array([.195, .03, 1.425])
EAR_TIP = np.array([.455, .015, 1.440])
EAR_C = np.array([.325, .02, 1.415])
MUZZLE_C = np.array([0, -.178, 1.250])
MUZZLE_R = np.array([.136, .150, .156])


def smin(a, b, k):
    h = np.maximum(k - np.abs(a - b), 0) / k
    return np.minimum(a, b) - h * h * h * k / 6


def ellipsoid(p, c, r):
    q = (p - c) / r
    k0 = np.linalg.norm(q, axis=-1)
    k1 = np.linalg.norm(q / r, axis=-1)
    return k0 * (k0 - 1) / np.maximum(k1, 1e-9)


def cone(p, a, b, ra, rb):
    ab = b - a
    t = np.clip(((p - a) @ ab) / (ab @ ab), 0, 1)
    return np.linalg.norm(p - a - t[..., None] * ab, axis=-1) - (ra + (rb - ra) * t)


def rot_y(p, c, deg):
    a = np.radians(deg)
    q = p - c
    return np.stack([q[..., 0] * np.cos(a) + q[..., 2] * np.sin(a), q[..., 1],
                     -q[..., 0] * np.sin(a) + q[..., 2] * np.cos(a)], -1)


def ear(p):
    q = rot_y(p, EAR_C, 3)
    # 付け根が細く、先が丸い葉の形
    w = .100 * (1 + .8 * np.clip(q[..., 0], -.16, .1))
    d = ellipsoid(np.stack([q[..., 0], q[..., 1], q[..., 2] * .100 / w], -1), 0, np.array([.160, .046, .100]))
    dish = ellipsoid(q, np.array([.01, -.060, -.012]), np.array([.125, .050, .062]))
    return -smin(-d, dish, .03)


def parts(p):
    m = p.copy()
    m[..., 0] = np.abs(m[..., 0])
    v = np.array
    s = v([1, .92, 1])
    head = smin(ellipsoid(p, v([0, .015, 1.335]), v([.222, .208, .226])),
                cone(p * s, v([0, .012, 1.27]), v([0, .005, 1.10]), .207, .166), .06)
    s = v([1, 1.16, 1])
    body = cone(p * s, v([0, 0, .885]), v([0, 0, .60]), .165, .218)
    body = smin(body, cone(p * s, v([0, 0, .60]), v([0, 0, .44]), .218, .222), .004)
    arm = np.minimum(cone(m, SHOULDER, ELBOW, .080, .070), cone(m, ELBOW, WRIST, .070, .066))
    arm = smin(arm, ellipsoid(rot_y(m, HAND, -41), 0, v([.098, .070, .077])), .025)
    leg = np.minimum(cone(m, HIP, KNEE, .122, .108), cone(m, KNEE, ANKLE, .108, .096))
    leg = smin(leg, ellipsoid(m, v([.160, -.038, .085]), v([.108, .140, .092])), .03)
    leg = -smin(-leg, m[..., 2], .03)   # 足裏を平らにして立たせる
    return dict(head=head, muzzle=ellipsoid(p, MUZZLE_C, MUZZLE_R), ear=ear(m), body=body, arm=arm, leg=leg)


def sdf(p):
    d = parts(p)
    h = smin(d['head'], d['muzzle'], .022)
    h = smin(h, d['ear'], .022)
    b = smin(d['body'], d['leg'], .055)
    b = smin(b, d['arm'], .035)
    return smin(h, b, .035)


def normal(p, e=.002):
    g = np.stack([sdf(p + np.eye(3)[i] * e) - sdf(p - np.eye(3)[i] * e) for i in range(3)], -1)
    return g / np.maximum(np.linalg.norm(g, axis=-1, keepdims=True), 1e-9)
