"""Headless Cycles studio preset, executed by Blender's Python."""

import sys

import bpy
from mathutils import Vector


def aim(obj, point):
    obj.rotation_euler = (point - obj.location).to_track_quat("-Z", "Y").to_euler()


def render(mesh_path, output_path, width, height, samples):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.stl_import(filepath=mesh_path)
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        raise ValueError("The STL contains no mesh objects.")
    points = [obj.matrix_world @ Vector(corner) for obj in meshes for corner in obj.bound_box]
    lower = Vector(tuple(min(p[i] for p in points) for i in range(3)))
    upper = Vector(tuple(max(p[i] for p in points) for i in range(3)))
    center = (lower + upper) / 2
    size = max(upper - lower)
    if size <= 0:
        raise ValueError("The STL has no measurable extent.")
    material = bpy.data.materials.new("Neutral plastic")
    material.diffuse_color = (0.22, 0.29, 0.36, 1)
    material.roughness = 0.32
    for obj in meshes:
        obj.location = (obj.location - center) / size
        obj.scale /= size
        obj.data.materials.append(material)

    bpy.ops.mesh.primitive_plane_add(size=200, location=(0, 0, (lower.z - center.z) / size - 0.005))
    bpy.ops.object.camera_add(location=(2.1, -2.6, 1.7))
    camera = bpy.context.object
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = 1.85 * max(1.0, width / height)
    aim(camera, Vector((0, 0, 0)))
    scene = bpy.context.scene
    scene.camera = camera
    for location, power, area in [((2, -3, 4), 600, 3), ((-3, -1, 2), 380, 3), ((1, 3, 3), 700, 2)]:
        bpy.ops.object.light_add(type="AREA", location=location)
        light = bpy.context.object
        light.data.energy = power
        light.data.size = area
        aim(light, Vector((0, 0, 0)))
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = output_path
    bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    mesh, output, width, height, samples = sys.argv[sys.argv.index("--") + 1:]
    render(mesh, output, int(width), int(height), int(samples))
