"""Cut the capture base mat, and the hidden underside Meshroom closes below it, off a reconstruction.

Photos never see an object's underside, so Meshroom's mesher closes it with a flap that spreads
past the object. Gate B (14 Dec 2026) measured that flap on a 240 x 160 x 90 mm box: the seen walls
came out at 161 x 242 mm, the whole mesh at 303 x 265 mm, and measured scaling used the flap.
The capture kit stands the object on a patterned base mat, so the reconstruction holds a flat
layer at the object's foot. The camera rings are all above the object, so they give "up". This
slices the mesh just above that layer, keeps the largest piece, closes the cut with a flat base
at the mat's height, and turns the model upright (+Y up, footprint along X and Z) so its
axis-aligned extents are its real width, height and depth.
"""
import json
from pathlib import Path

import numpy as np
import trimesh

# Meshroom writes the OBJ with Y and Z negated from the structure-from-motion frame.
OBJ_TO_SFM = np.array([1.0, -1.0, -1.0])
# A real mat is a large share of the mesh; below this the layer is something else, so keep all.
MIN_LAYER_SHARE = 0.05
# Slice this far above the mat (as a share of the median camera distance), then drop the base back.
# Meshroom rounds the foot into the mat with a fillet a few millimetres high. Gate B swept this on a
# real mesh (0.62 m rings): 0.004 kept the fillet and the box came out 163.4 mm wide for 160 (fails the
# forge's 2%); 0.008 gave 161.8 x 89.7 x 240 for 160 x 90 x 240.
MARGIN_OF_CAMERA_DISTANCE = 0.008


def camera_centres(cache):
    """Camera centres in Meshroom's OBJ frame, from the one structure-from-motion result."""
    files = sorted(Path(cache).glob("StructureFromMotion/*/cameras.sfm"))
    if len(files) != 1:
        return None
    poses = json.loads(files[0].read_text())["poses"]
    centres = np.array([[float(x) for x in pose["pose"]["transform"]["center"]] for pose in poses])
    return centres * OBJ_TO_SFM


def _labels(edges, count):
    """Connected piece of each vertex (min-label propagation; the image has no scipy)."""
    labels = np.arange(count)
    while True:
        lowest = np.minimum(labels[edges[:, 0]], labels[edges[:, 1]])
        changed = labels.copy()
        np.minimum.at(changed, edges[:, 0], lowest)
        np.minimum.at(changed, edges[:, 1], lowest)
        changed = changed[changed]
        if np.array_equal(changed, labels):
            return labels
        labels = changed


def _face_edges(faces):
    return np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])


def _upright(up, footprint):
    """Rotation taking up to +Y and the footprint's minimum-area rectangle onto X and Z."""
    to_y = trimesh.geometry.align_vectors(up, [0.0, 1.0, 0.0])
    flat = trimesh.transform_points(footprint, to_y)[:, [0, 2]]
    best = None
    for angle in np.radians(np.arange(0.0, 90.0, 0.25)):
        c, s = np.cos(angle), np.sin(angle)
        turned = flat @ np.array([[c, -s], [s, c]])
        area = float(np.prod(np.ptp(turned, axis=0)))
        if best is None or area < best[0]:
            best = (area, angle)
    return trimesh.transformations.rotation_matrix(best[1], [0.0, 1.0, 0.0]) @ to_y


def trim(mesh, centres):
    """Return (mesh standing on a closed base, report). With no cameras or no mat, keep the mesh."""
    report = {"trimmed": False}
    if centres is None or len(centres) < 8 or len(mesh.faces) == 0:
        report["reason"] = "no cameras"
        return mesh, report
    points = np.asarray(mesh.vertices, float)
    _, _, axes = np.linalg.svd(centres - centres.mean(0))
    up = axes[2] / np.linalg.norm(axes[2])
    if (centres.mean(0) - np.median(points, 0)) @ up < 0:
        up = -up
    height = points @ up
    low, high = np.percentile(height, [0.5, 99.5])
    if high <= low:
        report["reason"] = "flat mesh"
        return mesh, report
    step = (high - low) / 400
    lower = height[height < low + 0.6 * (high - low)]
    counts, edges = np.histogram(lower, bins=np.arange(low, low + 0.6 * (high - low) + step, step))
    peak = int(counts.argmax())
    share = float(counts[peak] / len(height))
    report["layer_share"] = round(share, 3)
    if share < MIN_LAYER_SHARE:
        report["reason"] = "no base mat layer"
        return mesh, report
    near = (height >= edges[max(peak - 2, 0)]) & (height < edges[min(peak + 3, len(edges) - 1)])
    plane = float(np.median(height[near]))
    margin = MARGIN_OF_CAMERA_DISTANCE * float(np.median(np.linalg.norm(centres - np.median(points, 0), axis=1)))
    cut = plane + margin
    source_uv = getattr(mesh.visual, "uv", None)
    if source_uv is not None and len(source_uv) != len(points):
        source_uv = None
    vertices, faces, uv = trimesh.intersections.slice_faces_plane(
        points, np.asarray(mesh.faces), plane_normal=up, plane_origin=up * cut, uv=source_uv)
    if len(faces) == 0:
        report["reason"] = "nothing above the mat"
        return mesh, report
    vertices, faces = np.array(vertices, float), np.asarray(faces)
    # Seam copies of a vertex share one position; weld them for pieces and the base outline.
    tolerance = margin * 1e-4
    _, weld = np.unique(np.round(vertices / tolerance), axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    welded = weld[faces]
    labels = _labels(_face_edges(welded), int(weld.max()) + 1)
    piece = labels[welded[:, 0]]
    keep = piece == np.bincount(piece).argmax()
    faces, welded = faces[keep], welded[keep]
    # Edges used once are the open outline; the ones on the cut get the flat base.
    directed = _face_edges(welded)
    key = np.sort(directed, axis=1)
    _, first, uses = np.unique(key, axis=0, return_index=True, return_counts=True)
    outline = directed[first[uses == 1]]
    representative = np.zeros(int(weld.max()) + 1, int)
    representative[weld] = np.arange(len(weld))
    on_cut = np.abs(vertices[representative[outline]] @ up - cut).max(axis=1) < margin * 0.01
    outline = outline[on_cut]
    report["open_edges_off_base"] = int((~on_cut).sum())
    base_faces, new_points = [], []
    if len(outline):
        following = {int(a): int(b) for a, b in outline}
        seen = set()
        for start in list(following):
            if start in seen:
                continue
            loop, node = [], start
            while node not in seen and node in following:
                seen.add(node)
                loop.append(node)
                node = following[node]
            if len(loop) < 3:
                continue
            centre_index = len(vertices) + len(new_points)
            new_points.append(vertices[representative[loop]].mean(0))
            for a, b in zip(loop, loop[1:] + loop[:1]):
                base_faces.append([representative[b], representative[a], centre_index])
    vertices = np.vstack([vertices] + ([np.array(new_points)] if new_points else []))
    all_faces = np.vstack([faces] + ([np.array(base_faces)] if base_faces else []))
    # Drop the cut back to the mat: the walls there are upright, so this restores the foot.
    foot = np.abs(vertices @ up - cut) < margin * 0.01
    vertices[foot] -= up * margin
    visual = None
    if uv is not None:
        uv = np.vstack([uv] + ([np.zeros((len(new_points), 2))] if new_points else []))
        visual = trimesh.visual.TextureVisuals(uv=uv, material=mesh.visual.material)
    result = trimesh.Trimesh(vertices=vertices, faces=all_faces, visual=visual, process=False)
    result.remove_unreferenced_vertices()
    standing = _upright(up, result.vertices)
    result.apply_transform(standing)
    lowest, middle = result.vertices[:, 1].min(), result.bounds.mean(0)
    result.apply_translation([-middle[0], -lowest, -middle[2]])
    report.update(trimmed=True, faces_before=int(len(mesh.faces)), faces_after=int(len(result.faces)),
                  base_loops=int(len(new_points)))
    return result, report
