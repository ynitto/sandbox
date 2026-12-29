# ぬいぐるみの3Dモデル（ELF-MN1 用）

写真 3 枚から作った、ピンクのぬいぐるみの 3D モデルです。見本は [preview.jpg](docs/preview.jpg) と [preview.mp4](docs/preview.mp4) にあります。

| ファイル | 用途 | 内容 |
|---|---|---|
| `models/plush_static.glb` | Deskrium などのビューワー | 静止モデル。毛足を実際の凹凸で表現（約 44 万三角形、21MB） |
| `models/plush_rigged.fbx` | Unity で作るアプリ | 骨と動き 5 種入り（約 2.8 万三角形） |
| `models/plush_rigged.glb` | Unity 以外で動かすとき | FBX と同じ内容 |
| `models/plush_basecolor.jpg` / `plush_normal.jpg` | Unity の材質 | 色（4096px）と凹凸（2048px） |

身長は 0.30m、原点は足元の中央です。実物の寸法は写真から分からないため、30cm は仮の値です。写真に写っていない背面は推測で作っています（しっぽとタグはありません）。

## Deskrium で見る

`plush_static.glb` をスマートフォンに保存し、Deskrium で読み込みます。

## Unity で使う（Mac + MN1Hub）

プロジェクトの準備とビルドは [MN1Hub の手順](https://github.com/YamaguchiAHI/MN1Hub/blob/main/docs/UNITY.md)に従ってください（URP、`PortraitSRDisplayManager` を配置）。モデルは次のように入れます。

1. `plush_rigged.fbx` と画像 2 枚を `Assets/Plush/` に入れます。
2. FBX の Rig タブで Animation Type を **Generic** にします。Humanoid では耳の動きが失われます。
3. Animation タブで各クリップの Loop Time を有効にします。どのクリップも最初と最後の姿勢が同じです。
4. `plush_normal.jpg` の Texture Type を **Normal map** にします。
5. URP/Lit の材質を作り、Base Map と Normal Map に画像を割り当てます。Metallic は 0、Smoothness は 0.05 にします。
6. シーンに置き、背中が見えるときは Y 軸で 180 度回します。

| クリップ | 長さ | 動き |
|---|---|---|
| Idle | 6.0 秒 | 呼吸、ゆっくり揺れる、耳がぴくっと動く |
| Doze | 6.0 秒 | うとうとして、はっと起きる |
| Wave | 3.6 秒 | 左手を振る |
| Jump | 1.8 秒 | 2 回跳ねる |
| Stretch | 3.6 秒 | 両手を上げて伸びをする |

Wave・Jump・Stretch では腕が横に広がります。画面は縦長なので、手まで収めるには Idle のときより小さく映す必要があります。

顔を見る人の方へ向けるなど、スクリプトで動かすときは `Head`、`LeftEar`、`RightEar` などの骨を `LateUpdate` で回します。左右はぬいぐるみ自身から見た向きです。

## 作り直す

形は `source/shape.py`、色と模様は `source/texture.py`、骨と動きは `source/rig.py` にあります。Blender の画面操作は不要です。

```sh
pip install bpy numpy scipy scikit-image pillow   # Python 3.13
source/build.sh
```
