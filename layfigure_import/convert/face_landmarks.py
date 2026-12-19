"""Face landmarks of rendered head pictures, with MediaPipe's Face Landmarker.

Not run in Blender: MediaPipe is an optional dependency (see ``requirements.txt``) that lives in an
environment of its own, and ``humanoid_g9`` starts this file there as a separate process.

    python face_landmarks.py <face_landmarker.task> <out.json> <image>...

Writes ``{image path: [[u, v], ...] or null}``: 478 points per face, as fractions of the picture's
width and height (v down), ``null`` where no face was found.
"""
import json
import sys


def main(argv):
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    model, out, images = argv[0], argv[1], argv[2:]
    options = vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=model), num_faces=1,
        min_face_detection_confidence=0.2, min_face_presence_confidence=0.2)
    result = {}
    with vision.FaceLandmarker.create_from_options(options) as detector:
        for path in images:
            found = detector.detect(mp.Image.create_from_file(path)).face_landmarks
            result[path] = [[p.x, p.y] for p in found[0]] if found else None
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh)


if __name__ == "__main__":
    main(sys.argv[1:])
