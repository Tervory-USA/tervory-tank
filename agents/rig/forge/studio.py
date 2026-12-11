"""Studio product media. Run only as Blender's separate GPL program:

    blender -b --disable-autoexec -t 2 -P studio.py -- MODEL.glb OUT_DIR SIZE FRAMES SAMPLES

Renders packshots (transparent PNG with a soft shadow, plus a white-background
JPEG for marketplaces) from fixed camera angles and a turntable MP4 on a white
sweep. Everything is local: no network, no add-ons, no external textures. The
model is never changed; only the scene around it is built.
"""
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

# Camera directions (azimuth degrees from the front, elevation degrees).
ANGLES = {
    "front": (0, 8),
    "three-quarter": (35, 18),
    "side": (90, 8),
    "top": (20, 62),
}


def arguments():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    source, output, size, frames, samples = argv[:5]
    return Path(source), Path(output), int(size), int(frames), int(samples)


def import_model(source: Path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(source))
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise ValueError("Empty geometry")
    points = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
    low = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    high = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    # Stand the product on the floor, centred. glTF import is already Z-up.
    pivot = bpy.data.objects.new("product", None)
    bpy.context.scene.collection.objects.link(pivot)
    for obj in bpy.context.scene.objects:
        if obj.parent is None and obj is not pivot:
            obj.parent = pivot
    centre = (low + high) / 2
    pivot.location = (-centre.x, -centre.y, -low.z)
    dimensions = high - low
    radius = max(dimensions.length / 2, 1e-4)
    return pivot, radius, dimensions


def material(name, colour, roughness):
    value = bpy.data.materials.new(name)
    value.use_nodes = True
    shader = value.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*colour, 1)
    shader.inputs["Roughness"].default_value = roughness
    return value


def studio_world(strength=1.0):
    """A soft grey-to-white dome so metal and gloss have something to reflect."""
    world = bpy.data.worlds.new("studio")
    bpy.context.scene.world = world
    world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    background = nodes["Background"]
    coords = nodes.new("ShaderNodeTexCoord")
    separate = nodes.new("ShaderNodeSeparateXYZ")
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.35
    ramp.color_ramp.elements[0].color = (0.18, 0.19, 0.21, 1)
    ramp.color_ramp.elements[1].position = 0.75
    ramp.color_ramp.elements[1].color = (1, 1, 1, 1)
    links.new(coords.outputs["Generated"], separate.inputs["Vector"])
    links.new(separate.outputs["Z"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], background.inputs["Color"])
    background.inputs["Strength"].default_value = strength


def area_light(name, radius, azimuth, elevation, energy, size):
    data = bpy.data.lights.new(name, "AREA")
    data.energy, data.size = energy, size
    light = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(light)
    place(light, radius, azimuth, elevation, Vector((0, 0, 0)))
    return light


def place(obj, distance, azimuth, elevation, target):
    a, e = math.radians(azimuth), math.radians(elevation)
    # Blender's front view looks along +Y, so the product's front faces -Y.
    obj.location = target + Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e))) * distance
    direction = target - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def build_scene(radius, dimensions, size, samples):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.02
    # Product shots need few light bounces; this keeps CPU renders short.
    scene.cycles.max_bounces = 4
    scene.cycles.diffuse_bounces, scene.cycles.glossy_bounces = 2, 3
    scene.cycles.transmission_bounces, scene.cycles.transparent_max_bounces = 4, 4
    scene.cycles.volume_bounces = 0
    scene.cycles.caustics_reflective = scene.cycles.caustics_refractive = False
    scene.cycles.denoiser = "OPENIMAGEDENOISE"
    scene.cycles.denoising_prefilter = "FAST"
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 2
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    # Standard keeps true white white, which marketplaces require.
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    studio_world(0.8)
    scale = radius * 2
    area_light("key", scale * 4, -40, 45, 400 * scale * scale, scale * 2)
    area_light("fill", scale * 4, 60, 20, 120 * scale * scale, scale * 3)
    area_light("rim", scale * 4, 170, 35, 250 * scale * scale, scale * 1.5)
    floor = bpy.data.objects.new("floor", bpy.data.meshes.new("floor"))
    scene.collection.objects.link(floor)
    half = scale * 20
    floor.data.from_pydata([(-half, -half, 0), (half, -half, 0), (half, half, 0), (-half, half, 0)], [], [(0, 1, 2, 3)])
    floor.data.materials.append(material("white sweep", (0.92, 0.92, 0.92), 0.6))
    camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
    camera.data.lens = 85
    camera.data.clip_start, camera.data.clip_end = scale * 0.01, scale * 100
    scene.collection.objects.link(camera)
    scene.camera = camera
    # Fit the bounding sphere in the 85 mm lens's narrower field, with margin.
    distance = radius / math.sin(camera.data.angle / 2) * 1.12
    return scene, camera, floor, Vector((0, 0, dimensions.z / 2)), distance


def white_background(scene):
    """Composite the transparent render (and its catcher shadow) over pure white."""
    scene.use_nodes = True
    tree = scene.node_tree
    tree.nodes.clear()
    layers = tree.nodes.new("CompositorNodeRLayers")
    over = tree.nodes.new("CompositorNodeAlphaOver")
    over.inputs[1].default_value = (1, 1, 1, 1)
    tree.links.new(layers.outputs["Image"], over.inputs[2])
    composite = tree.nodes.new("CompositorNodeComposite")
    tree.links.new(over.outputs["Image"], composite.inputs["Image"])


def flat_on_white(png: Path, jpg: Path):
    """Write a white-background JPEG from the transparent PNG (display values)."""
    import numpy
    image = bpy.data.images.load(str(png))
    width, height = image.size
    pixels = numpy.empty(width * height * 4, dtype=numpy.float32)
    image.pixels.foreach_get(pixels)
    rgba = pixels.reshape(-1, 4)
    rgba[:, :3] = rgba[:, :3] * rgba[:, 3:4] + (1 - rgba[:, 3:4])
    rgba[:, 3] = 1
    flat = bpy.data.images.new(jpg.stem, width, height, alpha=False)
    flat.pixels.foreach_set(pixels)
    flat.filepath_raw = str(jpg)
    flat.file_format = "JPEG"
    bpy.context.scene.render.image_settings.quality = 92
    flat.save()
    bpy.data.images.remove(image)
    bpy.data.images.remove(flat)


def packshots(scene, camera, floor, target, distance, output: Path):
    floor.is_shadow_catcher = True
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.compression = 90
    files = []
    for name, (azimuth, elevation) in ANGLES.items():
        place(camera, distance, azimuth, elevation, target)
        scene.render.filepath = str(output / (name + ".png"))
        bpy.ops.render.render(write_still=True)
        flat_on_white(output / (name + ".png"), output / (name + ".jpg"))
        files += [name + ".png", name + ".jpg"]
    return files


def turntable(scene, camera, floor, target, distance, output: Path, frames: int):
    # Same soft shadow on pure white as the packshots, frame by frame.
    floor.is_shadow_catcher = True
    scene.render.film_transparent = True
    white_background(scene)
    rig = bpy.data.objects.new("turntable", None)
    scene.collection.objects.link(rig)
    camera.parent = rig
    place(camera, distance, 0, 15, target)
    scene.frame_start, scene.frame_end = 1, frames
    scene.render.fps = 12
    rig.rotation_euler = (0, 0, 0)
    rig.keyframe_insert("rotation_euler", index=2, frame=1)
    rig.rotation_euler = (0, 0, math.tau * (frames - 1) / frames)
    rig.keyframe_insert("rotation_euler", index=2, frame=frames)
    for curve in rig.animation_data.action.fcurves:
        for point in curve.keyframe_points:
            point.interpolation = "LINEAR"
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.ffmpeg.constant_rate_factor = "HIGH"
    scene.render.ffmpeg.ffmpeg_preset = "GOOD"
    scene.render.ffmpeg.audio_codec = "NONE"
    scene.render.filepath = str(output / "turntable.mp4")
    scene.render.use_file_extension = False
    bpy.ops.render.render(animation=True)
    return ["turntable.mp4"]


def main():
    source, output, size, frames, samples = arguments()
    if not 256 <= size <= 4096 or not 24 <= frames <= 240 or not 4 <= samples <= 512:
        raise ValueError("Unsupported studio settings")
    output.mkdir(parents=True, exist_ok=True)
    _, radius, dimensions = import_model(source)
    scene, camera, floor, target, distance = build_scene(radius, dimensions, size, samples)
    files = packshots(scene, camera, floor, target, distance, output)
    # The turntable is for product pages and social posts: 720 px is enough
    # and keeps CPU time bounded. Fewer samples; the denoiser does the rest.
    scene.render.resolution_x = scene.render.resolution_y = min(size, 720)
    scene.cycles.samples = max(4, samples // 2)
    files += turntable(scene, camera, floor, target, distance, output, frames)
    (output / "studio.json").write_text(json.dumps({"files": files, "size": size, "frames": frames}))
    print(json.dumps({"studio": files}))


if __name__ == "__main__":
    main()
