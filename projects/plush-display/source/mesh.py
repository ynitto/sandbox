"""形 → 四角形メッシュ + UV。work/base.blend に保存する。"""
import sys, os
sys.path.insert(0, os.path.dirname(__file__))
import bpy, numpy as np
from skimage.measure import marching_cubes
from shape import sdf, normal
work = sys.argv[1]
r = .008
ax = [np.arange(a, b, r) for a, b in ((-.7613, .7613), (-.4217, .3217), (-.0427, 1.64))]
g = np.stack(np.meshgrid(*ax, indexing='ij'), -1)
v, f, *_ = marching_cubes(sdf(g), 0, spacing=(r, r, r))
v += [a[0] for a in ax]
bpy.ops.wm.read_factory_settings(use_empty=True)
me = bpy.data.meshes.new('Plush'); me.from_pydata(v.tolist(), [], f.tolist())
o = bpy.data.objects.new('Plush', me); bpy.context.collection.objects.link(o)
bpy.context.view_layer.objects.active = o; o.select_set(True)
# 格子点が面にちょうど乗ると潰れた三角形ができるので、格子は半端な位置から始めている
bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.remove_doubles(threshold=4e-4); bpy.ops.mesh.normals_make_consistent(inside=False)
bpy.ops.object.mode_set(mode='OBJECT')
res = bpy.ops.object.quadriflow_remesh(target_faces=14000, use_mesh_symmetry=False, smooth_normals=True)
assert res == {'FINISHED'}, res
me = o.data
p = np.empty(len(me.vertices) * 3); me.vertices.foreach_get('co', p); p = p.reshape(-1, 3)
for _ in range(4):
    p -= normal(p) * sdf(p)[:, None]
me.vertices.foreach_set('co', p.ravel())
bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.normals_make_consistent(inside=False)
bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=.004)
bpy.ops.object.mode_set(mode='OBJECT'); bpy.ops.object.shade_smooth()
print(len(me.vertices), len(me.polygons), 'resid', abs(sdf(p)).max())
bpy.ops.wm.save_as_mainfile(filepath=work + '/base.blend')
