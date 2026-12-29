"""骨・ウェイト・動きを付けて models/ へ書き出す。引数: work テクスチャのフォルダ 出力フォルダ"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
import bpy, numpy as np
from math import sin, cos, pi, radians
from mathutils import Matrix, Quaternion, Vector
from shape import *
work, tex, out = sys.argv[1:4]
K = .30 / HEIGHT      # 仕上がりの身長 30cm（メートル）
FPS = 30

bpy.ops.wm.open_mainfile(filepath=work + '/base.blend')
sc = bpy.context.scene; sc.render.fps = FPS
o = bpy.data.objects['Plush']; me = o.data
n = len(me.vertices); P = np.empty(n * 3); me.vertices.foreach_get('co', P); P = P.reshape(-1, 3)

# --- 材質
mat = bpy.data.materials.new('PlushFabric'); mat.use_nodes = True
nt = mat.node_tree; b = nt.nodes['Principled BSDF']; b.inputs['Roughness'].default_value = .95; b.inputs['Metallic'].default_value = 0
t = nt.nodes.new('ShaderNodeTexImage'); t.image = bpy.data.images.load(os.path.abspath(tex + '/plush_basecolor.jpg')); nt.links.new(t.outputs[0], b.inputs['Base Color'])
t = nt.nodes.new('ShaderNodeTexImage'); t.image = bpy.data.images.load(os.path.abspath(tex + '/plush_normal.jpg')); t.image.colorspace_settings.name = 'Non-Color'
nm = nt.nodes.new('ShaderNodeNormalMap'); nt.links.new(t.outputs[0], nm.inputs['Color']); nt.links.new(nm.outputs[0], b.inputs['Normal'])
me.materials.clear(); me.materials.append(mat)

# --- 骨（Left = ぬいぐるみ自身の左 = +X）
def mir(v, s): return (v[0] * s, v[1], v[2])
B = [('Root', None, (0, 0, 0), (0, 0, .12)), ('Hips', 'Root', (0, 0, .42), (0, 0, .55)), ('Spine', 'Hips', (0, 0, .55), (0, 0, .76)),
     ('Chest', 'Spine', (0, 0, .76), (0, 0, 1.0)), ('Head', 'Chest', (0, 0, 1.015), (0, 0, 1.50))]
for S, s in (('Left', 1), ('Right', -1)):
    B += [(S + 'UpperArm', 'Chest', mir(SHOULDER, s), mir(ELBOW, s)), (S + 'LowerArm', S + 'UpperArm', mir(ELBOW, s), mir(WRIST, s)),
          (S + 'Hand', S + 'LowerArm', mir(WRIST, s), mir(HAND + (HAND - WRIST), s)),
          (S + 'UpperLeg', 'Hips', mir(HIP, s), mir(KNEE, s)), (S + 'LowerLeg', S + 'UpperLeg', mir(KNEE, s), mir(ANKLE, s)),
          (S + 'Foot', S + 'LowerLeg', mir(ANKLE, s), (.16 * s, -.14, .05)),
          (S + 'Ear', 'Head', mir(EAR_ROOT, s), mir((EAR_ROOT + EAR_TIP) / 2, s)), (S + 'EarTip', S + 'Ear', mir((EAR_ROOT + EAR_TIP) / 2, s), mir(EAR_TIP, s))]
ad = bpy.data.armatures.new('Rig'); arm = bpy.data.objects.new('PlushRig', ad); sc.collection.objects.link(arm)
bpy.ops.object.select_all(action='DESELECT'); bpy.context.view_layer.objects.active = arm; arm.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
for name, par, h, tl in B:
    e = ad.edit_bones.new(name); e.head = Vector(h) * K; e.tail = Vector(tl) * K
    if par: e.parent = ad.edit_bones[par]
ad.edit_bones['Root'].use_deform = False
bpy.ops.object.mode_set(mode='OBJECT')

# --- ウェイト
def st(a, b, x):
    q = np.clip((x - a) / (b - a), 0, 1); return q * q * (3 - 2 * q)
d = parts(P); x, y, z = P.T; m = np.stack([abs(x), y, z], -1); W = {q[0]: np.zeros(n) for q in B}
al = (WRIST - SHOULDER) / np.linalg.norm(WRIST - SHOULDER); s = (m - SHOULDER) @ al
le, lw = (ELBOW - SHOULDER) @ al, (WRIST - SHOULDER) @ al
wa = st(-.05, .07, s) * st(.02, -.02, d['arm'] - d['body'])
wl = st(.05, -.03, d['leg'] - d['body']) * st(.50, .32, z) * (1 - wa)
rest = 1 - wa - wl; hd = rest * st(.985, 1.045, z)
we = hd * st(.02, -.02, d['ear'] - d['head']) * st(.185, .255, abs(x)); W['Head'] = hd - we
tr = rest - hd; c1 = st(.46, .64, z); c2 = st(.68, .86, z)
W['Hips'] = tr * (1 - c1); W['Spine'] = tr * c1 * (1 - c2); W['Chest'] = tr * c1 * c2
for S, sg in (('Left', 1), ('Right', -1)):
    side = st(-.03, .03, x * sg)
    f1, f2 = st(le - .08, le + .08, s), st(lw - .04, lw + .03, s)
    W[S+'UpperArm'] = wa * side * (1 - f1); W[S+'LowerArm'] = wa * side * f1 * (1 - f2); W[S+'Hand'] = wa * side * f1 * f2
    k1, k2 = st(.30, .17, z), st(.15, .08, z)
    W[S+'UpperLeg'] = wl * side * (1 - k1); W[S+'LowerLeg'] = wl * side * k1 * (1 - k2); W[S+'Foot'] = wl * side * k1 * k2
    e2 = st(.27, .40, abs(x)); W[S+'Ear'] = we * side * (1 - e2); W[S+'EarTip'] = we * side * e2
names = [q[0] for q in B if q[0] != 'Root']; M = np.stack([W[q] for q in names], 1)
ed = np.empty(len(me.edges) * 2, int); me.edges.foreach_get('vertices', ed); ed = ed.reshape(-1, 2)
deg = np.bincount(ed.ravel(), minlength=n)[:, None]
for _ in range(6):
    A = np.zeros_like(M); np.add.at(A, ed[:, 0], M[ed[:, 1]]); np.add.at(A, ed[:, 1], M[ed[:, 0]]); M = .5 * M + .5 * A / deg
M[np.argsort(np.argsort(-M, 1), 1) >= 4] = 0; M[M < .004] = 0; M /= M.sum(1, keepdims=True)   # 1頂点4本まで
for j, q in enumerate(names):
    g = o.vertex_groups.new(name=q)
    for i in np.nonzero(M[:, j])[0]: g.add([int(i)], float(M[i, j]), 'REPLACE')
me.vertices.foreach_set('co', (P * K).ravel()); me.update()
o.parent = arm; md = o.modifiers.new('Armature', 'ARMATURE'); md.object = arm

# --- 動き。回転は立ち姿での世界軸まわりの度数、移動は身長比、伸縮は骨の向き
rest_q = {q.name: q.matrix_local.to_quaternion() for q in ad.bones}
for pb in arm.pose.bones: pb.rotation_mode = 'QUATERNION'
def ease(a, b, v): return float(st(a, b, np.float64(v)))
def bump(a, b, c, e, v): return ease(a, b, v) * (1 - ease(c, e, v))
def base(t):   # 腕を軽く下ろし、息をする
    br = sin(2 * pi * t / 3)
    return {'LeftUpperArm': [0, 14 + 1.5 * br, 0], 'RightUpperArm': [0, -14 - 1.5 * br, 0], 'Spine': [.6 * br, 0, 0], 'Chest': [-.8 * br, 0, 0],
            'Head': [1.2 * sin(2 * pi * t / 3 - .6), 0, 0], 'scale': {'Spine': (1 + .012 * br,) * 3}, 'loc': (0, 0, 0)}
def add(p, q, *r): p[q] = [a + c for a, c in zip(p.get(q, [0, 0, 0]), r)]
def idle(t):
    p = base(t); w = sin(2 * pi * t / 6); add(p, 'Spine', 0, 2.2 * w, 0); add(p, 'Head', 0, 2.5 * sin(2 * pi * t / 6 - .7), 5 * w)
    for c, S, g in ((1.5, 'Left', 1), (1.8, 'Left', 1), (4.4, 'Right', -1)):
        k = bump(c - .1, c, c, c + .18, t); add(p, S + 'Ear', 0, -16 * g * k, 0); add(p, S + 'EarTip', 0, -14 * g * k, 0)
    return p
def doze(t):
    p = base(t); k = ease(.3, 3.6, t) * (1 - ease(3.9, 4.15, t)); q = bump(3.9, 4.15, 4.3, 5.4, t)
    add(p, 'Head', 26 * k - 7 * q, 5 * k, 0); add(p, 'Spine', 6 * k - 2 * q, 0, 0)
    for S, g in (('Left', 1), ('Right', -1)): add(p, S + 'Ear', 0, g * (18 * k - 14 * q), 0); add(p, S + 'EarTip', 0, g * (12 * k - 10 * q), 0)
    return p
def wave(t):
    p = base(t); k = bump(.2, .8, 2.7, 3.4, t); s = sin(2 * pi * (t - .8) * 1.6) * bump(.7, 1, 2.4, 2.8, t)
    add(p, 'LeftUpperArm', 0, -86 * k + 5 * s, 0); add(p, 'LeftLowerArm', 0, -4 * k + 15 * s, 0); add(p, 'LeftHand', 0, 14 * s, 0)
    add(p, 'Head', 0, 8 * k, 0); add(p, 'Spine', 0, 3 * k, 0); add(p, 'LeftEar', 0, -8 * k, 0); add(p, 'RightEar', 0, 8 * k, 0)
    return p
def jump(t):
    p = base(t); h = 0; sq = 0
    for a, H in ((.35, .13), (.95, .09)):
        v = (t - a) / .42
        if 0 < v < 1: h = 4 * H * v * (1 - v); sq -= .05 * sin(pi * v)
        sq += .11 * bump(a - .16, a - .03, a - .01, a + .06, t)
    sq += .09 * bump(1.35, 1.43, 1.43, 1.7, t); u = min(h / .10, 1)
    p['loc'] = (0, 0, h); p['scale']['Root'] = (1 + .5 * sq, 1 - sq, 1 + .5 * sq)
    for S, g in (('Left', 1), ('Right', -1)):
        add(p, S + 'UpperArm', 0, -58 * g * u, 0); add(p, S + 'Ear', 0, g * (22 * u - 90 * sq * .3), 0); add(p, S + 'UpperLeg', 0, -9 * g * u, 0)
    add(p, 'Head', -6 * u, 0, 0); return p
def stretch(t):
    p = base(t); k = bump(.3, 1.5, 2.6, 3.4, t); r = bump(1.4, 1.8, 2.3, 2.7, t) * sin(2 * pi * 1.2 * (t - 1.4))
    for S, g in (('Left', 1), ('Right', -1)):
        add(p, S + 'UpperArm', 0, g * -84 * k, 0); add(p, S + 'LowerArm', 0, g * -8 * k, 0); add(p, S + 'Ear', 0, g * 14 * k, 0)
    add(p, 'Head', -13 * k, 0, 0); add(p, 'Spine', -4 * k, 5 * r, 0); p['scale']['Spine'] = (1 - .01 * k, 1 + .05 * k, 1 - .01 * k); return p
CLIPS = [('Idle', idle, 6), ('Doze', doze, 6), ('Wave', wave, 3.6), ('Jump', jump, 1.8), ('Stretch', stretch, 3.6)]
def pose(p):
    for pb in arm.pose.bones:
        r = p.get(pb.name, [0, 0, 0]); q = Quaternion((0, 0, 1), radians(r[2])) @ Quaternion((0, 1, 0), radians(r[1])) @ Quaternion((1, 0, 0), radians(r[0]))
        R = rest_q[pb.name]; pb.rotation_quaternion = R.inverted() @ q @ R
        pb.scale = p['scale'].get(pb.name, (1, 1, 1)); pb.location = (rest_q['Root'].inverted() @ (Vector(p['loc']) * HEIGHT * K)) if pb.name == 'Root' else (0, 0, 0)
arm.animation_data_create()
for name, f, L in CLIPS:
    a = bpy.data.actions.new(name); a.use_fake_user = True; arm.animation_data.action = a
    N = round(L * FPS); first = f(0)
    for i in range(0, N + 1):
        t = i / FPS; p = f(t)
        e = ease(L - .5, L, t) if L % 3 else float(i == N)   # 継ぎ目なしで繰り返せるよう最初の姿勢へ寄せる
        if e:
            for q in arm.pose.bones.keys():
                if q in p or q in first: p[q] = [(1 - e) * u + e * v for u, v in zip(p.get(q, [0]*3), first.get(q, [0]*3))]
            for q in set(p['scale']) | set(first['scale']): p['scale'][q] = tuple((1 - e) * u + e * v for u, v in zip(p['scale'].get(q, (1,)*3), first['scale'].get(q, (1,)*3)))
        pose(p)
        for pb in arm.pose.bones:
            pb.keyframe_insert('rotation_quaternion', frame=i)
            if pb.name in ('Root', 'Spine'): pb.keyframe_insert('scale', frame=i)
            if pb.name == 'Root': pb.keyframe_insert('location', frame=i)
arm.animation_data.action = bpy.data.actions['Idle']; sc.frame_start = 0; sc.frame_end = 180; sc.frame_set(0)
bpy.ops.object.select_all(action='DESELECT'); o.select_set(True); arm.select_set(True)
bpy.ops.export_scene.gltf(filepath=out + '/plush_rigged.glb', use_selection=True, export_animation_mode='ACTIONS', export_yup=True, export_image_format='AUTO')
bpy.ops.export_scene.fbx(filepath=out + '/plush_rigged.fbx', use_selection=True, add_leaf_bones=False, bake_anim_use_all_actions=True, bake_anim_use_nla_strips=False,
                         bake_anim_simplify_factor=0, apply_scale_options='FBX_SCALE_ALL', path_mode='COPY', embed_textures=True, mesh_smooth_type='FACE', use_armature_deform_only=False)

# --- 静止モデル: 骨なし。軽く腕を広げた姿勢で固め、毛足を実際の凹凸にする
arm.animation_data.action = None
p = {'scale': {}, 'loc': (0, 0, 0), 'LeftUpperArm': [0, 22, 0], 'RightUpperArm': [0, -24, 0], 'LeftLowerArm': [0, 4, 0], 'RightLowerArm': [0, -4, 0], 'Head': [0, 3, 0]}
pose(p); bpy.context.view_layer.update()
import texture
tile = texture.terry_tile()
o.modifiers.remove(md)
# 先に細分して立ち姿の位置で凹凸を求め、そのあと姿勢を付ける
sub = o.modifiers.new('s', 'SUBSURF'); sub.levels = 2; sub.subdivision_type = 'CATMULL_CLARK'
bpy.context.view_layer.objects.active = o; bpy.ops.object.modifier_apply(modifier='s')
V = np.empty(len(me.vertices) * 3); me.vertices.foreach_get('co', V); V = V.reshape(-1, 3) / K
Nn = normal(V); _, h, _ = texture.surface(V.astype(np.float32), Nn.astype(np.float32), tile)
me.vertices.foreach_set('co', ((V + Nn * (h * 1.5)[:, None]) * K).ravel()); me.update()
md = o.modifiers.new('Armature', 'ARMATURE'); md.object = arm; bpy.ops.object.modifier_apply(modifier='Armature')
o.parent = None; o.vertex_groups.clear(); o.name = me.name = 'PlushStatic'
bpy.ops.object.select_all(action='DESELECT'); o.select_set(True)
bpy.ops.export_scene.gltf(filepath=out + '/plush_static.glb', use_selection=True, export_animations=False, export_image_format='AUTO')
print('static tris', sum(len(q.vertices) - 2 for q in me.polygons))
