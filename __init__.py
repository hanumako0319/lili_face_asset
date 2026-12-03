"""Make one pose asset (with a face preview) per face shape key control.

The face shape keys are driven by custom properties on rig control bones, so each asset keys
exactly one of those properties. Applying assets one after another stacks them.
"""

bl_info = {
    "name": "Face Pose Assets",
    "author": "hanumako",
    "version": (1, 0, 0),
    "blender": (4, 5, 0),
    "location": "View3D > Sidebar > Item",
    "category": "Rigging",
    "description": "Register every face shape of a rig as a pose asset with a preview",
}

import os
import re
import uuid

import bpy
import gpu
from mathutils import Matrix, Vector

TAG = "face_pose_asset"
RESET_NAME = "Reset Face"
PREVIEW_SIZE = 256
CATALOG_FILE = "blender_assets.cats.txt"
DRIVEN = re.compile(r'key_blocks\["(.+)"\]\.value')
TARGET = re.compile(r'pose\.bones\["(.+?)"\]\["(.+?)"\]')


def face_controls(rig):
    """(face mesh, [(property, bone, property)]), one per property, from the mesh with the most
    shape keys driven by this rig. Several keys may share a property."""
    best = (None, [])
    for obj in bpy.data.objects:
        keys = obj.data.shape_keys if obj.type == 'MESH' else None
        if keys is None or keys.animation_data is None:
            continue
        found = []
        for curve in keys.animation_data.drivers:
            shape = DRIVEN.fullmatch(curve.data_path)
            if shape is None:
                continue
            for variable in curve.driver.variables:
                target = variable.targets[0]
                prop = TARGET.fullmatch(target.data_path)
                if target.id == rig and prop and prop[1] in rig.pose.bones:
                    found.append((shape[1], prop[1], prop[2]))
                    break
        if len(found) > len(best[1]):
            best = (obj, found)
    order = {name: i for i, name in enumerate(k.name for k in best[0].data.shape_keys.key_blocks)} if best[0] else {}
    controls = {}
    for shape, bone, prop in sorted(best[1], key=lambda item: order[item[0]]):
        controls.setdefault((bone, prop), (prop, bone, prop))
    return best[0], list(controls.values())


def find_rig(context):
    active = context.active_object
    candidates = [active] if active is not None and active.type == 'ARMATURE' else []
    candidates += [o for o in context.view_layer.objects if o.type == 'ARMATURE' and o != active]
    return next((rig for rig in candidates if face_controls(rig)[1]), None)


def category(bone):
    name = bone.lower()
    for key, label in (("eyebrow", "Eyebrow"), ("eye", "Eye"), ("mouth", "Mouth")):
        if key in name:
            return label
    return "Face"


def catalog_ids():
    """Catalog UUIDs under Face/, added to the catalog file next to the blend."""
    path = os.path.join(os.path.dirname(bpy.data.filepath), CATALOG_FILE)
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    known = {line.split(":")[1]: line.split(":")[0] for line in lines if line.count(":") >= 2}
    if not any(line.startswith("VERSION") for line in lines):
        lines = ["VERSION 1", ""] + lines
    # The parent must be listed too, or Blender invents it and marks it unsaved.
    for catalog in ("Face", "Face/Mouth", "Face/Eye", "Face/Eyebrow", "Face/Face"):
        if catalog not in known:
            known[catalog] = str(uuid.uuid4())
            lines.append(f"{known[catalog]}:{catalog}:{catalog.replace('/', '-')}")
    ids = {label: known["Face/" + label] for label in ("Mouth", "Eye", "Eyebrow", "Face")}
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    return ids


def make_action(rig, name, values):
    action = bpy.data.actions.new(name)
    slot = action.slots.new(id_type='OBJECT', name=rig.name)
    bag = action.layers.new("Layer").strips.new(type='KEYFRAME').channelbag(slot, ensure=True)
    groups = {}
    for bone, prop, value in values:
        # Pose assets match channels to bones through the group name.
        group = groups.get(bone) or groups.setdefault(bone, bag.groups.new(bone))
        curve = bag.fcurves.new(f'pose.bones["{bone}"]["{bpy.utils.escape_identifier(prop)}"]')
        curve.group = group
        curve.keyframe_points.insert(0.0, value)
    action[TAG] = True
    action.asset_mark()
    return action


def preview_camera(face):
    """Front orthographic view and projection framing the face mesh."""
    points = [face.matrix_world @ Vector(corner) for corner in face.bound_box]
    low = Vector([min(p[i] for p in points) for i in range(3)])
    high = Vector([max(p[i] for p in points) for i in range(3)])
    centre = (low + high) / 2
    half = max(high.x - low.x, high.z - low.z) * 0.55
    distance = 5.0
    eye = Matrix.Translation(centre + Vector((0, -distance, 0))) @ Matrix.Rotation(1.5707963, 4, 'X')
    near, far = 0.1, distance * 2
    projection = Matrix(((1 / half, 0, 0, 0), (0, 1 / half, 0, 0),
                         (0, 0, -2 / (far - near), -(far + near) / (far - near)), (0, 0, 0, 1)))
    return eye.inverted(), projection


def capture(context, area, camera, offscreen):
    region = next(r for r in area.regions if r.type == 'WINDOW')
    offscreen.draw_view3d(context.scene, context.view_layer, area.spaces.active, region,
                          camera[0], camera[1], do_color_management=True, draw_background=True)
    with offscreen.bind():
        buffer = gpu.state.active_framebuffer_get().read_color(
            0, 0, PREVIEW_SIZE, PREVIEW_SIZE, 4, 0, 'FLOAT')
    buffer.dimensions = PREVIEW_SIZE * PREVIEW_SIZE * 4
    pixels = list(buffer)
    pixels[3::4] = [1.0] * (PREVIEW_SIZE * PREVIEW_SIZE)
    return pixels


def set_preview(action, pixels):
    preview = action.preview_ensure()
    preview.image_size = (PREVIEW_SIZE, PREVIEW_SIZE)
    preview.image_pixels_float.foreach_set(pixels)


def set_values(context, rig, values):
    for bone, prop, value in values:
        pose_bone = rig.pose.bones[bone]
        pose_bone[prop] = type(pose_bone[prop])(value)
    rig.update_tag()
    context.view_layer.update()


def create_assets(context, rig, area):
    face, controls = face_controls(rig)
    for action in [a for a in bpy.data.actions if a.get(TAG)]:
        bpy.data.actions.remove(action)
    ids = catalog_ids()
    before = [(bone, prop, rig.pose.bones[bone][prop]) for _, bone, prop in controls]
    neutral = [(bone, prop, 0.0) for _, bone, prop in controls]
    camera = preview_camera(face)
    overlay = area.spaces.active.overlay
    overlays = overlay.show_overlays
    offscreen = gpu.types.GPUOffScreen(PREVIEW_SIZE, PREVIEW_SIZE)
    window_manager = context.window_manager
    window_manager.progress_begin(0, len(controls))
    try:
        overlay.show_overlays = False
        set_values(context, rig, neutral)
        reset = make_action(rig, RESET_NAME, neutral)
        reset.asset_data.catalog_id = ids["Face"]
        set_preview(reset, capture(context, area, camera, offscreen))
        for index, (shape, bone, prop) in enumerate(controls):
            set_values(context, rig, [(bone, prop, 1.0)])
            action = make_action(rig, shape, [(bone, prop, 1.0)])
            action.asset_data.catalog_id = ids[category(bone)]
            action.asset_data.tags.new(category(bone), skip_if_exists=True)
            set_preview(action, capture(context, area, camera, offscreen))
            set_values(context, rig, [(bone, prop, 0.0)])
            window_manager.progress_update(index)
    finally:
        window_manager.progress_end()
        set_values(context, rig, before)
        overlay.show_overlays = overlays
        offscreen.free()
    return len(controls)


class FACEASSETS_OT_create(bpy.types.Operator):
    bl_idname = "face_assets.create"
    bl_label = "Create Face Pose Assets"
    bl_description = ("Register every face shape as a pose asset with a preview, using the shading of "
                      "this 3D viewport. Replaces assets made by this button before")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({'ERROR'}, "Save the blend file first.")
            return {'CANCELLED'}
        rig = find_rig(context)
        if rig is None:
            self.report({'ERROR'}, "No rig with property-driven shape keys was found.")
            return {'CANCELLED'}
        count = create_assets(context, rig, context.area)
        self.report({'INFO'}, f"Created {count} face pose assets and '{RESET_NAME}'.")
        return {'FINISHED'}


class FACEASSETS_OT_reset(bpy.types.Operator):
    bl_idname = "face_assets.reset"
    bl_label = "Reset Face"
    bl_description = "Set every face shape control back to 0"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        rig = find_rig(context)
        if rig is None:
            return {'CANCELLED'}
        set_values(context, rig, [(bone, prop, 0.0) for _, bone, prop in face_controls(rig)[1]])
        return {'FINISHED'}


class FACEASSETS_PT_panel(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Item'
    bl_label = 'Face Pose Assets'
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == 'ARMATURE'

    def draw(self, context):
        self.layout.operator('face_assets.create', icon='ASSET_MANAGER')
        self.layout.operator('face_assets.reset', icon='LOOP_BACK')


CLASSES = (FACEASSETS_OT_create, FACEASSETS_OT_reset, FACEASSETS_PT_panel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
