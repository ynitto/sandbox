"""UV の各画素が表す立体上の位置を求め、そこの色と毛足の高さを計算して焼く。
毛並みは写真の腹の部分（terry.png）から取る。引数: work 出力フォルダ 解像度。"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
import bpy, numpy as np
from PIL import Image
from scipy import ndimage as nd
from shape import *


def step(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def terry_tile():
    a = np.asarray(Image.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'terry.png')).convert('RGB')).astype(np.float32).mean(-1)
    a = a - nd.gaussian_filter(a, 14)
    a /= nd.gaussian_filter(a * a, 30) ** .5 + 1e-3
    n = 512; w = step(.25, .75, np.abs(np.linspace(-1, 1, n)))   # 端を半周ずらした面でぼかし継ぎ
    for ax in (0, 1):
        ww = w[:, None] if ax == 0 else w[None]
        a = (a * (1 - ww) + np.roll(a, n // 2, ax) * ww) / np.sqrt((1 - ww) ** 2 + ww ** 2)
    return np.clip(a, -2.5, 2.5)


def raster(uv, tri, n):
    """各画素の (三角形番号, 重心座標)"""
    tid = np.full((n, n), -1, np.int32); bc = np.zeros((n, n, 2), np.float32)
    for i, t in enumerate(uv * n - .5):
        lo = np.maximum(np.floor(t.min(0)).astype(int), 0); hi = np.minimum(np.ceil(t.max(0)).astype(int) + 1, n)
        X, Y = np.meshgrid(np.arange(lo[0], hi[0]), np.arange(lo[1], hi[1]))
        a, b, c = t; d = (b[0]-a[0])*(c[1]-a[1]) - (c[0]-a[0])*(b[1]-a[1])
        if abs(d) < 1e-9: continue
        u = ((X-a[0])*(c[1]-a[1]) - (c[0]-a[0])*(Y-a[1])) / d
        v = ((b[0]-a[0])*(Y-a[1]) - (X-a[0])*(b[1]-a[1])) / d
        k = (u >= -1e-4) & (v >= -1e-4) & (u + v <= 1.0001)
        tid[Y[k], X[k]] = i; bc[Y[k], X[k]] = np.stack([u[k], v[k]], -1)
    return tid, bc


def seg(x, z, pts):
    """折れ線までの距離と、線に沿った位置 0..1"""
    best = np.full(x.shape, 9., np.float32); at = np.zeros_like(best)
    for i in range(len(pts) - 1):
        a, b = np.array(pts[i]), np.array(pts[i + 1]); ab = b - a
        t = np.clip(((x-a[0])*ab[0] + (z-a[1])*ab[1]) / (ab @ ab), 0, 1)
        d = np.hypot(x-a[0]-t*ab[0], z-a[1]-t*ab[1]); k = d < best
        best[k] = d[k]; at[k] = (i + t[k]) / (len(pts) - 1)
    return best, at


def surface(p, n, tile):
    """位置 p での色(sRGB 0..1)・高さ(形と同じ単位)・刺繍の割合"""
    S = 512 / .22
    def samp(a, b): return nd.map_coordinates(tile, [a * S % 512, b * S % 512], order=1, mode='grid-wrap')
    w = np.abs(n) ** 6; w /= w.sum(-1, keepdims=True)
    t = samp(p[:, 2], p[:, 1] + .3) * w[:, 0] + samp(p[:, 2], p[:, 0]) * w[:, 2 - 1] + samp(p[:, 1], p[:, 0]) * w[:, 2]
    x, y, z = p.T; ax = np.abs(x); m = np.stack([ax, y, z], -1)
    d = parts(p.astype(np.float64))
    wob = t * .0022
    # 生地の境目（正 = クリーム側）
    face = np.where(y < .02, 1 - np.hypot(x / .203, (z - 1.340) / .205), -1) * .18
    face = np.where(d['ear'] < d['head'], -1, face)
    muz = np.where(y < -.05, d['head'] - d['muzzle'], -1)
    q = rot_y(m, EAR_C, 3)
    # 耳の内側。付け根の上側は外側のピンクが折り返して見える
    inner = np.where(n[:, 1] < -.15, .030 - .055 * step(.05, -.13, q[:, 0]) - q[:, 2] + .05 * step(-.02, .10, q[:, 0]), -1)
    inner = np.where(d['ear'] < np.minimum(d['head'], d['muzzle']) + .004, inner, -1)
    al = (HAND - ELBOW) / np.linalg.norm(HAND - ELBOW)
    hand = np.where(d['arm'] < np.minimum(d['body'], d['leg']), (m - WRIST) @ al + .012, -1)
    foot = np.where(d['leg'] < d['body'], .118 - z - .55 * (y + .04), -1)
    cream = np.max([face, muz, inner, hand, foot], 0)
    c = step(-.002, .002, cream + wob)
    seam = np.exp(-(cream / .0045) ** 2)
    neck = np.where(d['arm'] > .03, np.exp(-((z - 1.012 - .003 * np.sin(x * 23) - wob) / .008) ** 2), 0)
    chin = np.where((y < 0) & (z < 1.11) & (z > 1.01), np.exp(-((x + wob + .003 * np.sin(z * 90)) / .005) ** 2), 0)
    crease = np.where(y < -.05, np.exp(-(muz / .006) ** 2), 0)
    groove = np.max([seam, neck, .7 * chin, .8 * crease], 0)
    k = step(-1.6, 1.5, t)[:, None]
    pink = np.array([.840, .705, .698]) * (1 - k) + np.array([.970, .895, .884]) * k
    crm = np.array([.850, .820, .735]) * (1 - k) + np.array([.975, .965, .910]) * k
    col = pink * (1 - c[:, None]) + crm * c[:, None]
    big = np.sin(x * 9 + 1) * np.sin(y * 11) * np.sin(z * 8 + 2)
    col *= (1 + .02 * big - .055 * groove)[:, None]
    h = t * .0010 - groove * .0035
    # 刺繍: 鼻・鼻下・口・閉じた目
    fr = y < -.12
    nz = (z - 1.318) / .024; hw = np.where(nz > 0, .037 - .004 * nz, .037 * np.clip(1.02 + nz, 0, 1) ** .72)
    nose = np.where(fr, np.minimum(hw - ax, .024 - np.abs(z - 1.318 - .004 * (ax / .037) ** 2)), -1)
    philt = np.where(fr, .0030 - seg(ax, z, [(0, 1.300), (0, 1.255)])[0], -1)
    mp = [(s, 1.255 - .034 * np.sin(min(s / .088, 1) * 2.15) ** 1.0) for s in np.linspace(0, .098, 14)]
    dm, tm = seg(ax, z, mp); mouth = np.where(fr, .0015 + .0024 * tm - dm, -1)
    a = np.linspace(np.radians(188), np.radians(318), 14)
    ep = [(.160 + .034 * np.cos(s), 1.350 + .040 * np.sin(s)) for s in a]
    de, te = seg(ax, z, ep); eye = np.where((y < -.08) & (muz < 0), .0022 + .0048 * np.sin(np.pi * np.clip(te * .8 + .12, 0, 1)) - de, -1)
    gold = np.maximum(nose, eye); rust = np.maximum(philt, mouth)
    g = step(-.0008, .0008, gold); r = step(-.0008, .0008, rust) * (1 - g)
    th = .5 + .5 * np.sin(np.where(nose > eye, x, x * .8 + z * .6) * 2 * np.pi / .0042)
    e = np.maximum(g, r)
    thc = (np.array([.80, .55, .20]) * g[:, None] + np.array([.72, .42, .17]) * r[:, None]) / np.maximum(g + r, 1e-6)[:, None]
    col = col * (1 - e[:, None]) + thc * (.78 + .34 * th[:, None]) * e[:, None]
    dent = np.exp(-(np.minimum(np.abs(gold), np.abs(rust)) / .005) ** 2) * (1 - e)
    h = h * (1 - e) + e * (.0012 * th + .001) - dent * .003
    return np.clip(col, 0, 1), h, e


if __name__ == '__main__':
    work, out, N = sys.argv[1], sys.argv[2], int(sys.argv[3])
    bpy.ops.wm.open_mainfile(filepath=work + '/base.blend'); me = bpy.data.objects['Plush'].data
    me.calc_loop_triangles(); T = len(me.loop_triangles)
    tl = np.empty(T * 3, int); me.loop_triangles.foreach_get('loops', tl)
    tv = np.empty(T * 3, int); me.loop_triangles.foreach_get('vertices', tv)
    uv = np.empty(len(me.loops) * 2, np.float32); me.uv_layers.active.data.foreach_get('uv', uv); uv = uv.reshape(-1, 2)[tl].reshape(-1, 3, 2)
    co = np.empty(len(me.vertices) * 3, np.float32); me.vertices.foreach_get('co', co); co = co.reshape(-1, 3)[tv].reshape(-1, 3, 3)
    tid, bc = raster(uv, tv, N)
    k = tid >= 0; print('UV fill', k.mean())
    i = tid[k]; b = bc[k]; C = co[i]
    p = C[:, 0] + b[:, :1] * (C[:, 1] - C[:, 0]) + b[:, 1:] * (C[:, 2] - C[:, 0])
    tile = terry_tile(); col = np.zeros((N, N, 3), np.float32); H = np.zeros((N, N), np.float32); E = np.zeros((N, N), np.float32)
    rc, rh, re = [], [], []
    for s in range(0, len(p), 1000000):
        q = p[s:s+1000000]; a_, b_, c_ = surface(q, normal(q.astype(np.float64)), tile); rc.append(a_); rh.append(b_); re.append(c_)
    col[k] = np.concatenate(rc); H[k] = np.concatenate(rh); E[k] = np.concatenate(re)
    j = nd.distance_transform_edt(~k, return_distances=False, return_indices=True)
    col, H, E = col[tuple(j)], H[tuple(j)], E[tuple(j)]
    # 1画素の長さ（三角形ごとの UV 面積比）から高さの傾きを法線にする
    au = np.abs(np.cross(np.c_[uv[:, 1]-uv[:, 0], np.zeros(T)], np.c_[uv[:, 2]-uv[:, 0], np.zeros(T)])[:, 2])
    a3 = np.linalg.norm(np.cross(co[:, 1]-co[:, 0], co[:, 2]-co[:, 0]), axis=-1)
    px = np.median(np.sqrt(a3 / np.maximum(au, 1e-12))) / N; print('texel', px)
    gy, gx = np.gradient(nd.gaussian_filter(H, .6), px)
    nr = np.stack([-gx, -gy, np.ones_like(gx)], -1); nr /= np.linalg.norm(nr, axis=-1, keepdims=True)
    im = lambda a: Image.fromarray((np.clip(a[::-1], 0, 1) * 255 + .5).astype(np.uint8))
    im(col).save(out + '/plush_basecolor.jpg', quality=90, subsampling=0)
    # 法線は半分の大きさで足りる（表示器の画素より細かい）
    im(nr * .5 + .5).resize((N // 2, N // 2), Image.BOX).save(out + '/plush_normal.jpg', quality=92, subsampling=0)
